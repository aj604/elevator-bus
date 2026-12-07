"""Self-contained Three.js 3D replay viewer generator (pure EventLog -> HTML)."""

from __future__ import annotations

import argparse
import html as html_lib
import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from elevator_bus.io import write_text
from elevator_bus.models import EventLog

_ASSETS_DIR = Path(__file__).resolve().parent / "viewer_assets"
_PAYLOAD_SCRIPT_RE = re.compile(
    r'<script\s+id="elevator-bus-data"\s+type="application/json">(.*?)</script>',
    re.DOTALL,
)
_ORBIT_IMPORT_RE = re.compile(r"import\s*\{([^}]+)\}\s*from\s*['\"]three['\"]\s*;")
_ORBIT_EXPORT_RE = re.compile(r"export\s*\{\s*OrbitControls\s*\}\s*;")


def _validate_positive_finite(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive finite number, got {value!r}")
    return float(value)


@dataclass(frozen=True, slots=True)
class ShaftPosition:
    """3D placement and orientation of one elevator shaft."""

    elevator_id: int
    bank: int
    slot_in_bank: int
    x: float
    z: float
    facing: int  # +1 faces +Z, -1 faces -Z
    width: float
    depth: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "elevator_id": self.elevator_id,
            "bank": self.bank,
            "slot_in_bank": self.slot_in_bank,
            "x": self.x,
            "z": self.z,
            "facing": self.facing,
            "width": self.width,
            "depth": self.depth,
        }


@dataclass(frozen=True, slots=True)
class BoundingBox3D:
    """Axis-aligned 3D bounding box of the generated building."""

    min_x: float
    max_x: float
    min_y: float
    max_y: float
    min_z: float
    max_z: float

    @property
    def width(self) -> float:
        return self.max_x - self.min_x

    @property
    def height(self) -> float:
        return self.max_y - self.min_y

    @property
    def depth(self) -> float:
        return self.max_z - self.min_z

    @property
    def center(self) -> tuple[float, float, float]:
        return (
            (self.min_x + self.max_x) * 0.5,
            (self.min_y + self.max_y) * 0.5,
            (self.min_z + self.max_z) * 0.5,
        )

    def to_dict(self) -> dict[str, float]:
        return {
            "min_x": self.min_x,
            "max_x": self.max_x,
            "min_y": self.min_y,
            "max_y": self.max_y,
            "min_z": self.min_z,
            "max_z": self.max_z,
        }


@dataclass(frozen=True, slots=True)
class ShaftLayout:
    """Complete building shaft arrangement and bounding box."""

    num_elevators: int
    num_floors: int
    num_banks: int
    floor_height: float
    shaft_width: float
    shaft_depth: float
    shaft_gap: float
    corridor_depth: float
    shafts: tuple[ShaftPosition, ...]
    bounds: BoundingBox3D

    def to_dict(self) -> dict[str, Any]:
        return {
            "num_elevators": self.num_elevators,
            "num_floors": self.num_floors,
            "num_banks": self.num_banks,
            "floor_height": self.floor_height,
            "shaft_width": self.shaft_width,
            "shaft_depth": self.shaft_depth,
            "shaft_gap": self.shaft_gap,
            "corridor_depth": self.corridor_depth,
            "shafts": [s.to_dict() for s in self.shafts],
            "bounds": self.bounds.to_dict(),
        }


def _build_bank_shafts(
    *,
    start_id: int,
    bank: int,
    count: int,
    z: float,
    facing: int,
    pitch_x: float,
    width: float,
    depth: float,
) -> list[ShaftPosition]:
    return [
        ShaftPosition(
            elevator_id=start_id + slot,
            bank=bank,
            slot_in_bank=slot,
            x=(slot - (count - 1) * 0.5) * pitch_x,
            z=z,
            facing=facing,
            width=width,
            depth=depth,
        )
        for slot in range(count)
    ]


def compute_shaft_layout(
    num_elevators: int,
    num_floors: int = 10,
    *,
    single_row_max: int = 4,
    floor_height: float = 2.4,
    shaft_width: float = 2.2,
    shaft_depth: float = 2.0,
    shaft_gap: float = 0.7,
    corridor_depth: float = 4.4,
) -> ShaftLayout:
    """Arrange elevator shafts automatically for any elevator count without overlap.

    - Small counts (`<= single_row_max`, default 4): one centred row facing `+Z`.
    - Larger counts (`> single_row_max`): two facing banks separated by a central
      hallway corridor of depth `corridor_depth`, with bank 0 facing `+Z` and
      bank 1 facing `-Z`.
    """
    if isinstance(num_elevators, bool) or not isinstance(num_elevators, int) or num_elevators < 1:
        raise ValueError(f"num_elevators must be >= 1, got {num_elevators!r}")
    if isinstance(num_floors, bool) or not isinstance(num_floors, int) or num_floors < 2:
        raise ValueError(f"num_floors must be >= 2, got {num_floors!r}")
    if isinstance(single_row_max, bool) or not isinstance(single_row_max, int) or single_row_max < 1:
        raise ValueError(f"single_row_max must be >= 1, got {single_row_max!r}")

    fh = _validate_positive_finite("floor_height", floor_height)
    sw = _validate_positive_finite("shaft_width", shaft_width)
    sd = _validate_positive_finite("shaft_depth", shaft_depth)
    sg = _validate_positive_finite("shaft_gap", shaft_gap)
    cd = _validate_positive_finite("corridor_depth", corridor_depth)

    pitch_x = sw + sg
    if num_elevators <= single_row_max:
        num_banks = 1
        z_row = -(cd * 0.25 + sd * 0.5)
        shafts = _build_bank_shafts(
            start_id=0,
            bank=0,
            count=num_elevators,
            z=z_row,
            facing=1,
            pitch_x=pitch_x,
            width=sw,
            depth=sd,
        )
        min_z = z_row - sd * 0.5 - 0.8
        max_z = z_row + sd * 0.5 + cd
    else:
        num_banks = 2
        bank0_count = math.ceil(num_elevators / 2)
        bank1_count = num_elevators - bank0_count
        bank_z = cd * 0.5 + sd * 0.5
        shafts = [
            *_build_bank_shafts(
                start_id=0,
                bank=0,
                count=bank0_count,
                z=-bank_z,
                facing=1,
                pitch_x=pitch_x,
                width=sw,
                depth=sd,
            ),
            *_build_bank_shafts(
                start_id=bank0_count,
                bank=1,
                count=bank1_count,
                z=bank_z,
                facing=-1,
                pitch_x=pitch_x,
                width=sw,
                depth=sd,
            ),
        ]
        min_z = -(bank_z + sd * 0.5 + 0.8)
        max_z = bank_z + sd * 0.5 + 0.8

    pad_x = 2.0
    min_x = min(s.x - s.width * 0.5 for s in shafts) - pad_x
    max_x = max(s.x + s.width * 0.5 for s in shafts) + pad_x
    bounds = BoundingBox3D(
        min_x=min_x,
        max_x=max_x,
        min_y=0.0,
        max_y=num_floors * fh,
        min_z=min_z,
        max_z=max_z,
    )

    return ShaftLayout(
        num_elevators=num_elevators,
        num_floors=num_floors,
        num_banks=num_banks,
        floor_height=fh,
        shaft_width=sw,
        shaft_depth=sd,
        shaft_gap=sg,
        corridor_depth=cd,
        shafts=tuple(shafts),
        bounds=bounds,
    )


def build_viewer_payload(event_log: EventLog) -> dict[str, Any]:
    """Build the JSON-serializable viewer payload purely from an EventLog."""
    if not event_log.ticks:
        raise ValueError("EventLog must contain at least one tick snapshot")
    layout = compute_shaft_layout(
        event_log.config.num_elevators,
        event_log.config.num_floors,
    )
    return {
        "schema_version": 1,
        "mode": "single",
        "event_log": event_log.to_dict(),
        "layout": layout.to_dict(),
    }


def _escape_inline_json(json_text: str) -> str:
    """Escape HTML-significant sequences inside an inline JSON `<script>` tag."""
    return (
        json_text.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _assert_safe_inline_js(name: str, js_text: str) -> str:
    """Verify static JS assets contain no raw HTML script-closing or comment-open tokens."""
    lowered = js_text.lower()
    if "</script" in lowered or "<!--" in lowered:
        raise RuntimeError(f"Asset {name} contains unsafe inline <script> sequence")
    return js_text


def _wrap_three_as_iife(three_module_src: str) -> str:
    """Convert the vendored Three.js r169 ES module into a classic script IIFE.

    This avoids ES-module CORS failures when opening the self-contained HTML
    directly via `file://` in any desktop browser.
    """
    export_idx = three_module_src.rfind("export{")
    if export_idx == -1:
        raise RuntimeError("Vendored three.module.min.js missing expected trailing export{...}")
    body = three_module_src[:export_idx]
    export_tail = three_module_src[export_idx + len("export{") :].strip()
    export_tail = export_tail.rstrip(";").rstrip("}").strip()

    pairs: list[str] = []
    for item in export_tail.split(","):
        spec = item.strip()
        if not spec:
            continue
        if " as " in spec:
            local_name, exported_name = spec.split(" as ", 1)
            pairs.append(f"{exported_name.strip()}:{local_name.strip()}")
        else:
            pairs.append(f"{spec}:{spec}")

    return (
        "const THREE = (() => {\n"
        '"use strict";\n'
        f"{body}\n"
        f"return {{{','.join(pairs)}}};\n"
        "})();"
    )


def _wrap_orbit_controls_as_iife(orbit_src: str) -> str:
    """Convert the vendored Three.js r169 OrbitControls ESM into a classic script IIFE."""
    match = _ORBIT_IMPORT_RE.search(orbit_src)
    if match is None:
        raise RuntimeError("Vendored OrbitControls.js missing expected import from 'three'")
    imported_names = match.group(1)
    body = orbit_src[: match.start()] + f"const {{{imported_names}}} = THREE;" + orbit_src[match.end() :]
    if _ORBIT_EXPORT_RE.search(body) is None:
        raise RuntimeError("Vendored OrbitControls.js missing expected export { OrbitControls }")
    body = _ORBIT_EXPORT_RE.sub("return OrbitControls;", body, count=1)
    return (
        "const OrbitControls = ((THREE) => {\n"
        '"use strict";\n'
        f"{body}\n"
        "})(THREE);"
    )


@lru_cache(maxsize=1)
def _load_inlined_assets() -> tuple[str, str, str, str]:
    three_raw = (_ASSETS_DIR / "three.module.min.js").read_text(encoding="utf-8")
    orbit_raw = (_ASSETS_DIR / "OrbitControls.js").read_text(encoding="utf-8")
    css_raw = (_ASSETS_DIR / "viewer.css").read_text(encoding="utf-8")
    js_raw = (_ASSETS_DIR / "viewer.js").read_text(encoding="utf-8")

    three_iife = _assert_safe_inline_js("three.module.min.js", _wrap_three_as_iife(three_raw))
    orbit_iife = _assert_safe_inline_js("OrbitControls.js", _wrap_orbit_controls_as_iife(orbit_raw))
    viewer_js = _assert_safe_inline_js("viewer.js", js_raw)
    return three_iife, orbit_iife, css_raw, viewer_js


def render_viewer_html(event_log: EventLog, *, title: str | None = None) -> str:
    """Render a self-contained offline Three.js 3D replay HTML page from an EventLog."""
    payload = build_viewer_payload(event_log)
    payload_json = _escape_inline_json(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    )
    three_iife, orbit_iife, css_raw, viewer_js = _load_inlined_assets()

    page_title = title or (
        f"elevator-bus · 3D Replay ({event_log.dispatcher_name} / {event_log.idle_policy_name})"
    )
    safe_title = html_lib.escape(page_title)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{safe_title}</title>
  <style>
{css_raw}
  </style>
</head>
<body>
  <div id="app">
    <div id="viewport"></div>
    <div id="webgl-fallback" class="collapsed"></div>

    <header id="hud-header" class="hud-card">
      <div class="brand-row">
        <span class="brand-title">elevator-bus</span>
        <span class="brand-tag">3D Replay</span>
      </div>
      <div class="meta-pills">
        <span class="pill"><span class="pill-label">Dispatcher</span><span id="meta-dispatcher"></span></span>
        <span class="pill"><span class="pill-label">Idle</span><span id="meta-idle"></span></span>
        <span class="pill"><span class="pill-label">Building</span><span id="meta-building"></span></span>
        <span class="pill"><span class="pill-label">Dwell</span><span id="meta-dwell"></span></span>
      </div>
    </header>

    <aside id="hud-sidebar">
      <section class="hud-card">
        <div class="section-header">
          <span class="section-title">Camera</span>
        </div>
        <div class="cam-buttons">
          <button type="button" id="btn-cam-iso" class="btn">Reset</button>
          <button type="button" id="btn-cam-front" class="btn">Front</button>
          <button type="button" id="btn-cam-top" class="btn">Top</button>
        </div>
      </section>

      <section class="hud-card">
        <div class="section-header">
          <span class="section-title">Elevators</span>
        </div>
        <div id="car-roster"></div>
      </section>

      <section class="hud-card">
        <div class="section-header">
          <span class="section-title">Legend</span>
          <button type="button" id="btn-toggle-legend" class="btn btn-toggle">Hide</button>
        </div>
        <div id="legend-body" class="legend-group">
          <div>
            <div class="legend-bar legend-load-bar"></div>
            <div class="legend-labels"><span>Car Load 0%</span><span>50%</span><span>100%</span></div>
          </div>
          <div>
            <div class="legend-bar legend-wait-bar"></div>
            <div class="legend-labels"><span>Assigned Car</span><span>Long Wait → Red</span></div>
          </div>
          <div class="legend-items">
            <span class="legend-item"><span class="legend-dot" style="background:#64748b"></span>IDLE</span>
            <span class="legend-item"><span class="legend-dot" style="background:#a855f7"></span>REPOS</span>
            <span class="legend-item"><span class="legend-dot" style="background:#06b6d4"></span>MOVING</span>
            <span class="legend-item"><span class="legend-dot" style="background:#f59e0b"></span>OPENING</span>
            <span class="legend-item"><span class="legend-dot" style="background:#38bdf8"></span>ALIGHTING</span>
            <span class="legend-item"><span class="legend-dot" style="background:#10b981"></span>BOARDING</span>
            <span class="legend-item"><span class="legend-dot" style="background:#fb923c"></span>CLOSING</span>
            <span class="legend-item"><span class="legend-dot" style="background:#b45309;border:1px solid #f59e0b"></span>Express Skip</span>
          </div>
        </div>
      </section>
    </aside>

    <footer id="hud-playback" class="hud-card">
      <div class="transport-group">
        <button type="button" id="btn-step-back" class="btn btn-icon" title="Previous tick (Left Arrow)">-1</button>
        <button type="button" id="btn-play" class="btn btn-primary" title="Play / Pause (Space)">Pause</button>
        <button type="button" id="btn-step-fwd" class="btn btn-icon" title="Next tick (Right Arrow)">+1</button>
      </div>

      <div class="scrubber-group">
        <input type="range" id="scrubber" min="0" max="0" step="0.05" value="0" aria-label="Simulation tick scrubber">
        <span id="tick-readout">Tick 0 / 0</span>
      </div>

      <div class="speed-group">
        <label class="speed-label" for="speed-select">Speed</label>
        <select id="speed-select" aria-label="Playback speed (ticks per second)">
          <option value="0.5">0.5 t/s</option>
          <option value="1">1 t/s</option>
          <option value="2" selected>2 t/s</option>
          <option value="4">4 t/s</option>
          <option value="8">8 t/s</option>
          <option value="16">16 t/s</option>
          <option value="32">32 t/s</option>
        </select>
      </div>

      <div class="live-counts">
        <span>Wait <strong id="count-waiting">0</strong></span>
        <span>Ride <strong id="count-onboard">0</strong></span>
        <span>Done <strong id="count-delivered">0/0</strong></span>
      </div>
    </footer>
  </div>

  <script id="elevator-bus-data" type="application/json">{payload_json}</script>
  <script>
{three_iife}
  </script>
  <script>
{orbit_iife}
  </script>
  <script>
{viewer_js}
  </script>
</body>
</html>
"""


def write_viewer_html(
    event_log: EventLog,
    path: str | Path,
    *,
    title: str | None = None,
) -> Path:
    """Write a self-contained offline 3D replay viewer HTML file to `path`."""
    dest = Path(path)
    write_text(dest, render_viewer_html(event_log, title=title))
    return dest


def extract_viewer_payload(html: str) -> dict[str, Any]:
    """Extract and parse the embedded JSON payload from a rendered viewer HTML string."""
    match = _PAYLOAD_SCRIPT_RE.search(html)
    if match is None:
        raise ValueError("HTML does not contain an #elevator-bus-data JSON script block")
    return json.loads(match.group(1))


def build_viewer_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m elevator_bus.viewer",
        description="Render a self-contained offline 3D replay viewer HTML file from an EventLog JSON.",
    )
    parser.add_argument("event_log_json", type=Path, help="Path to EventLog JSON produced by a simulation")
    parser.add_argument(
        "-o",
        "--out",
        type=Path,
        default=Path("viewer.html"),
        help="Output path for the self-contained viewer HTML (default: viewer.html)",
    )
    parser.add_argument(
        "--title",
        type=str,
        default=None,
        help="Optional custom HTML page title",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_viewer_parser()
    args = parser.parse_args(argv)
    try:
        raw = args.event_log_json.read_text(encoding="utf-8")
    except OSError as exc:
        parser.error(f"cannot read {args.event_log_json}: {exc.strerror}")
    except UnicodeDecodeError as exc:
        parser.error(f"cannot read {args.event_log_json}: {exc}")

    try:
        event_log = EventLog.from_json(raw)
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        parser.error(f"invalid event log JSON in {args.event_log_json}: {exc}")

    out_path = write_viewer_html(event_log, args.out, title=args.title)
    print(f"Wrote 3D replay viewer to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
