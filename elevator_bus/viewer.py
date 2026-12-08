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

from elevator_bus.comparison import ComparisonResult, ComparisonRun
from elevator_bus.io import write_text
from elevator_bus.models import EventLog

_ASSETS_DIR = Path(__file__).resolve().parent / "viewer_assets"
_RUN_ID_INVALID_RE = re.compile(r"[^A-Za-z0-9._-]+")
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


_BANK_PALETTE = (
    "#38bdf8",  # sky
    "#34d399",  # emerald
    "#a78bfa",  # violet
    "#fbbf24",  # amber
    "#f472b6",  # pink
    "#2dd4bf",  # teal
    "#fb923c",  # orange
    "#818cf8",  # indigo
)


@dataclass(frozen=True, slots=True)
class ShaftCoord:
    """XZ placement and facing direction of one shaft in a layout mode."""

    x: float
    z: float
    facing: int  # +1 faces +Z, -1 faces -Z

    def to_dict(self) -> dict[str, Any]:
        return {"x": self.x, "z": self.z, "facing": self.facing}


@dataclass(frozen=True, slots=True)
class DualShaftPosition:
    """Shaft geometry in both unfolded elevation (`flat`) and 3D multi-bay (`core`) modes."""

    elevator_id: int
    bank_id: int
    slot_in_bank: int
    width: float
    depth: float
    flat: ShaftCoord
    core: ShaftCoord

    def to_dict(self) -> dict[str, Any]:
        return {
            "elevator_id": self.elevator_id,
            "bank_id": self.bank_id,
            "slot_in_bank": self.slot_in_bank,
            "width": self.width,
            "depth": self.depth,
            "flat": self.flat.to_dict(),
            "core": self.core.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class BankLayout:
    """Logical express bank / bay grouping with bounds in both flat and core layouts."""

    bank_id: int
    short_name: str
    name: str
    band_label: str
    color: str
    served_floors: tuple[int, ...]
    min_zone_floor: int
    max_zone_floor: int
    elevator_ids: tuple[int, ...]
    is_express: bool
    flat_bounds: BoundingBox3D
    core_bounds: BoundingBox3D

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.bank_id,
            "short": self.short_name,
            "name": self.name,
            "band_label": self.band_label,
            "color": self.color,
            "served_floors": list(self.served_floors),
            "min_zone_floor": self.min_zone_floor,
            "max_zone_floor": self.max_zone_floor,
            "elevator_ids": list(self.elevator_ids),
            "is_express": self.is_express,
            "flat_bounds": self.flat_bounds.to_dict(),
            "core_bounds": self.core_bounds.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class BuildingLayout:
    """Bank-aware dual layout supporting arbitrary elevator and floor counts."""

    num_elevators: int
    num_floors: int
    floor_height: float
    shaft_width: float
    shaft_depth: float
    corridor_depth: float
    banks: tuple[BankLayout, ...]
    shafts: tuple[DualShaftPosition, ...]
    flat_bounds: BoundingBox3D
    core_bounds: BoundingBox3D

    def to_dict(self) -> dict[str, Any]:
        return {
            "num_elevators": self.num_elevators,
            "num_floors": self.num_floors,
            "floor_height": self.floor_height,
            "shaft_width": self.shaft_width,
            "shaft_depth": self.shaft_depth,
            "corridor_depth": self.corridor_depth,
            "banks": [b.to_dict() for b in self.banks],
            "shafts": [s.to_dict() for s in self.shafts],
            "flat_bounds": self.flat_bounds.to_dict(),
            "core_bounds": self.core_bounds.to_dict(),
        }


def _format_floor_band(floors: Sequence[int], num_floors: int) -> str:
    ordered = sorted(set(floors))
    if not ordered:
        return "F1"
    if len(ordered) == num_floors and ordered[0] == 1 and ordered[-1] == num_floors:
        return f"F1–{num_floors}"
    # Collapse contiguous runs into readable ranges, e.g. F1, F13–22
    runs: list[str] = []
    start = prev = ordered[0]
    for fl in ordered[1:]:
        if fl == prev + 1:
            prev = fl
        else:
            runs.append(f"F{start}" if start == prev else f"F{start}–{prev}")
            start = prev = fl
    runs.append(f"F{start}" if start == prev else f"F{start}–{prev}")
    if len(runs) <= 3:
        return ", ".join(runs)
    return f"{runs[0]} … {runs[-1]} ({len(ordered)}F)"


def _zone_display_name(zone_index: int, num_zones: int, is_express: bool) -> str:
    if num_zones == 1:
        return "Express" if is_express else "All Floors"
    if num_zones == 2:
        return ("Low-Rise", "High-Rise")[zone_index]
    if num_zones == 3:
        return ("Low-Rise", "Mid-Rise", "High-Rise")[zone_index]
    if num_zones == 4:
        return ("Low-Rise", "Mid-Low", "Mid-High", "Sky-Express")[zone_index]
    if num_zones == 5:
        return ("Low-Rise", "Low-Mid", "Mid-Rise", "High-Rise", "Sky-Express")[zone_index]
    return f"Zone {zone_index + 1}"


def compute_building_layout(
    num_elevators: int,
    num_floors: int,
    served_floors: Sequence[Sequence[int] | frozenset[int]] | None = None,
    *,
    max_cars_per_bay: int = 10,
    single_row_max: int = 4,
    floor_height: float = 2.3,
    shaft_width: float = 2.1,
    shaft_depth: float = 1.95,
    shaft_gap: float = 0.6,
    corridor_depth: float = 4.5,
    bank_gap_flat: float = 4.0,
    bay_gap_x: float = 6.2,
    bay_gap_z: float = 6.2,
) -> BuildingLayout:
    """Compute a bank-aware dual layout (`flat` elevation + `core` 3D multi-bay).

    Elevators sharing identical `served_floors` are grouped into logical service
    zones sorted bottom-to-top, and any group larger than `max_cars_per_bay` is
    automatically split into balanced bays so 1 through 100+ elevators stay
    non-overlapping and readable in both modes.
    """
    if isinstance(num_elevators, bool) or not isinstance(num_elevators, int) or num_elevators < 1:
        raise ValueError(f"num_elevators must be >= 1, got {num_elevators!r}")
    if isinstance(num_floors, bool) or not isinstance(num_floors, int) or num_floors < 2:
        raise ValueError(f"num_floors must be >= 2, got {num_floors!r}")
    if isinstance(max_cars_per_bay, bool) or not isinstance(max_cars_per_bay, int) or max_cars_per_bay < 1:
        raise ValueError(f"max_cars_per_bay must be >= 1, got {max_cars_per_bay!r}")
    if isinstance(single_row_max, bool) or not isinstance(single_row_max, int) or single_row_max < 1:
        raise ValueError(f"single_row_max must be >= 1, got {single_row_max!r}")

    fh = _validate_positive_finite("floor_height", floor_height)
    sw = _validate_positive_finite("shaft_width", shaft_width)
    sd = _validate_positive_finite("shaft_depth", shaft_depth)
    sg = _validate_positive_finite("shaft_gap", shaft_gap)
    cd = _validate_positive_finite("corridor_depth", corridor_depth)
    bg_flat = _validate_positive_finite("bank_gap_flat", bank_gap_flat)
    bg_x = _validate_positive_finite("bay_gap_x", bay_gap_x)
    bg_z = _validate_positive_finite("bay_gap_z", bay_gap_z)

    all_floors = tuple(range(1, num_floors + 1))
    if served_floors is None:
        normalized_served = [all_floors for _ in range(num_elevators)]
    else:
        if len(served_floors) != num_elevators:
            raise ValueError(
                f"served_floors length ({len(served_floors)}) must equal num_elevators ({num_elevators})"
            )
        normalized_served = [tuple(sorted(set(fs))) for fs in served_floors]

    # 1) Group elevators by identical served_floors signature, sorted low-to-high
    groups: dict[tuple[int, ...], list[int]] = {}
    for eid, key in enumerate(normalized_served):
        groups.setdefault(key, []).append(eid)

    sorted_groups = sorted(
        groups.items(),
        key=lambda item: (
            min((f for f in item[0] if f > 1), default=1),
            max(item[0]) if item[0] else 1,
            item[1][0],
        ),
    )

    # Chunk large zones into balanced bays of <= max_cars_per_bay
    raw_banks: list[dict[str, Any]] = []
    num_zones = len(sorted_groups)
    for z_idx, (floors_key, eids) in enumerate(sorted_groups):
        is_express = len(floors_key) < num_floors
        n_chunks = max(1, math.ceil(len(eids) / max_cars_per_bay))
        base_size, rem = divmod(len(eids), n_chunks)
        base_name = _zone_display_name(z_idx, num_zones, is_express)
        non_lobby = [f for f in floors_key if f > 1]
        min_zone_floor = min(non_lobby) if non_lobby else (min(floors_key) if floors_key else 1)
        max_zone_floor = max(floors_key) if floors_key else num_floors
        offset = 0
        for c in range(n_chunks):
            size = base_size + (1 if c < rem else 0)
            sub_eids = tuple(eids[offset : offset + size])
            offset += size
            b_idx = len(raw_banks)
            suffix = (
                ""
                if n_chunks == 1
                else f" {chr(65 + c)}"
                if c < 26
                else f" #{c + 1}"
            )
            raw_banks.append(
                {
                    "bank_id": b_idx,
                    "short_name": f"B{b_idx + 1}",
                    "name": f"{base_name}{suffix}",
                    "band_label": _format_floor_band(floors_key, num_floors),
                    "color": _BANK_PALETTE[b_idx % len(_BANK_PALETTE)],
                    "served_floors": floors_key,
                    "min_zone_floor": min_zone_floor,
                    "max_zone_floor": max_zone_floor,
                    "elevator_ids": sub_eids,
                    "is_express": is_express,
                }
            )

    pitch_x = sw + sg
    flat_coords: dict[int, ShaftCoord] = {}
    core_coords: dict[int, ShaftCoord] = {}
    shaft_meta: dict[int, tuple[int, int]] = {}  # eid -> (bank_id, slot_in_bank)

    # 2) Unfolded Flat Elevation layout (single unobstructed plane Z=0, grouped by bank)
    cursor_x = 0.0
    flat_spans: list[tuple[float, float]] = []
    for rb in raw_banks:
        eids = rb["elevator_ids"]
        start_x = cursor_x
        for slot, eid in enumerate(eids):
            x = cursor_x + slot * pitch_x
            flat_coords[eid] = ShaftCoord(x=x, z=0.0, facing=1)
            shaft_meta[eid] = (rb["bank_id"], slot)
        end_x = cursor_x + (len(eids) - 1) * pitch_x
        flat_spans.append((start_x, end_x))
        cursor_x = end_x + pitch_x + bg_flat

    flat_min_x_raw = min(c.x for c in flat_coords.values())
    flat_max_x_raw = max(c.x for c in flat_coords.values())
    flat_mid_x = (flat_min_x_raw + flat_max_x_raw) * 0.5
    for eid, coord in list(flat_coords.items()):
        flat_coords[eid] = ShaftCoord(x=coord.x - flat_mid_x, z=coord.z, facing=coord.facing)

    # 3) Architectural 3D Multi-Bay Core layout (cols x rows grid of facing bays)
    n_banks = len(raw_banks)
    grid_cols = max(1, math.ceil(math.sqrt(n_banks)))
    grid_rows = math.ceil(n_banks / grid_cols)
    max_bay_cars = max(len(rb["elevator_ids"]) for rb in raw_banks)
    max_side_cars = max(
        math.ceil(len(rb["elevator_ids"]) / 2)
        if len(rb["elevator_ids"]) > single_row_max
        else len(rb["elevator_ids"])
        for rb in raw_banks
    )
    cell_w = max_side_cars * pitch_x + 2.2
    cell_d = (
        max(cd + 2.0 * sd + 2.4, 1.5 * cd + 2.4)
        if max_bay_cars > single_row_max
        else max(cd + sd + 2.2, 1.5 * cd + 2.2)
    )

    bank_layouts: list[BankLayout] = []
    max_y = num_floors * fh
    for idx, rb in enumerate(raw_banks):
        col = idx % grid_cols
        row = idx // grid_cols
        row_count = min(grid_cols, n_banks - row * grid_cols)
        bay_cx = (col - (row_count - 1) * 0.5) * (cell_w + bg_x)
        bay_cz = (row - (grid_rows - 1) * 0.5) * (cell_d + bg_z)

        eids = rb["elevator_ids"]
        if len(eids) <= single_row_max:
            z_row = bay_cz - (cd * 0.25 + sd * 0.5)
            for slot, eid in enumerate(eids):
                x = bay_cx + (slot - (len(eids) - 1) * 0.5) * pitch_x
                core_coords[eid] = ShaftCoord(x=x, z=z_row, facing=1)
            c_min_z = z_row - sd * 0.5 - 0.85
            c_max_z = z_row + sd * 0.5 + cd
        else:
            side0 = math.ceil(len(eids) / 2)
            side1 = len(eids) - side0
            z_off = cd * 0.5 + sd * 0.5
            for slot, eid in enumerate(eids[:side0]):
                x = bay_cx + (slot - (side0 - 1) * 0.5) * pitch_x
                core_coords[eid] = ShaftCoord(x=x, z=bay_cz - z_off, facing=1)
            for slot, eid in enumerate(eids[side0:]):
                x = bay_cx + (slot - (side1 - 1) * 0.5) * pitch_x
                core_coords[eid] = ShaftCoord(x=x, z=bay_cz + z_off, facing=-1)
            c_min_z = bay_cz - z_off - sd * 0.5 - 0.85
            c_max_z = bay_cz + z_off + sd * 0.5 + 0.85

        xs_core = [core_coords[eid].x for eid in eids]
        sx_flat, ex_flat = flat_spans[idx]
        flat_bb = BoundingBox3D(
            min_x=sx_flat - flat_mid_x - sw * 0.5 - 0.8,
            max_x=ex_flat - flat_mid_x + sw * 0.5 + 0.8,
            min_y=0.0,
            max_y=max_y,
            min_z=-sd * 0.5 - 0.8,
            max_z=sd * 0.5 + 4.0,
        )
        core_bb = BoundingBox3D(
            min_x=min(xs_core) - sw * 0.5 - 1.2,
            max_x=max(xs_core) + sw * 0.5 + 1.2,
            min_y=0.0,
            max_y=max_y,
            min_z=c_min_z,
            max_z=c_max_z,
        )
        bank_layouts.append(
            BankLayout(
                bank_id=rb["bank_id"],
                short_name=rb["short_name"],
                name=rb["name"],
                band_label=rb["band_label"],
                color=rb["color"],
                served_floors=rb["served_floors"],
                min_zone_floor=rb["min_zone_floor"],
                max_zone_floor=rb["max_zone_floor"],
                elevator_ids=eids,
                is_express=rb["is_express"],
                flat_bounds=flat_bb,
                core_bounds=core_bb,
            )
        )

    shafts = tuple(
        DualShaftPosition(
            elevator_id=eid,
            bank_id=shaft_meta[eid][0],
            slot_in_bank=shaft_meta[eid][1],
            width=sw,
            depth=sd,
            flat=flat_coords[eid],
            core=core_coords[eid],
        )
        for eid in range(num_elevators)
    )

    flat_bounds = BoundingBox3D(
        min_x=min(b.flat_bounds.min_x for b in bank_layouts) - 1.6,
        max_x=max(b.flat_bounds.max_x for b in bank_layouts) + 1.6,
        min_y=0.0,
        max_y=max_y,
        min_z=min(b.flat_bounds.min_z for b in bank_layouts) - 0.4,
        max_z=max(b.flat_bounds.max_z for b in bank_layouts) + 0.4,
    )
    core_bounds = BoundingBox3D(
        min_x=min(b.core_bounds.min_x for b in bank_layouts) - 1.6,
        max_x=max(b.core_bounds.max_x for b in bank_layouts) + 1.6,
        min_y=0.0,
        max_y=max_y,
        min_z=min(b.core_bounds.min_z for b in bank_layouts) - 1.2,
        max_z=max(b.core_bounds.max_z for b in bank_layouts) + 1.2,
    )

    return BuildingLayout(
        num_elevators=num_elevators,
        num_floors=num_floors,
        floor_height=fh,
        shaft_width=sw,
        shaft_depth=sd,
        corridor_depth=cd,
        banks=tuple(bank_layouts),
        shafts=shafts,
        flat_bounds=flat_bounds,
        core_bounds=core_bounds,
    )


def _build_meta_dict(
    *,
    banking_mode: str | None = None,
    fairness_weight: float | None = None,
    fairness_exponent: float | None = None,
) -> dict[str, Any] | None:
    meta: dict[str, Any] = {}
    if banking_mode is not None:
        meta["banking_mode"] = banking_mode
    if fairness_weight is not None:
        meta["fairness_weight"] = fairness_weight
    if fairness_exponent is not None:
        meta["fairness_exponent"] = fairness_exponent
    return meta or None


def build_viewer_payload(
    event_log: EventLog,
    *,
    banking_mode: str | None = None,
    fairness_weight: float | None = None,
    fairness_exponent: float | None = None,
) -> dict[str, Any]:
    """Build the JSON-serializable viewer payload purely from an EventLog."""
    if not event_log.ticks:
        raise ValueError("EventLog must contain at least one tick snapshot")
    cfg = event_log.config
    layout = compute_shaft_layout(cfg.num_elevators, cfg.num_floors)
    building_layout = compute_building_layout(
        cfg.num_elevators,
        cfg.num_floors,
        cfg.served_floors,
    )
    payload: dict[str, Any] = {
        "schema_version": 1,
        "mode": "single",
        "event_log": event_log.to_dict(),
        "layout": layout.to_dict(),
        "building_layout": building_layout.to_dict(),
    }
    meta = _build_meta_dict(
        banking_mode=banking_mode,
        fairness_weight=fairness_weight,
        fairness_exponent=fairness_exponent,
    )
    if meta is not None:
        payload["meta"] = meta
    return payload


def _build_comparison_run_entry(
    run_id: str,
    label: str,
    event_log: EventLog,
    *,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = event_log.config
    layout = compute_shaft_layout(cfg.num_elevators, cfg.num_floors)
    building_layout = compute_building_layout(
        cfg.num_elevators,
        cfg.num_floors,
        cfg.served_floors,
    )
    entry: dict[str, Any] = {
        "id": run_id,
        "label": label,
        "event_log": event_log.to_dict(),
        "layout": layout.to_dict(),
        "building_layout": building_layout.to_dict(),
        "max_tick": len(event_log.ticks) - 1,
    }
    if meta:
        entry["meta"] = meta
    return entry


def build_comparison_viewer_payload(
    event_log_a: EventLog,
    event_log_b: EventLog,
    *,
    label_a: str | None = None,
    label_b: str | None = None,
) -> dict[str, Any]:
    """Build a JSON-serializable side-by-side comparison payload from two EventLogs."""
    if not event_log_a.ticks:
        raise ValueError("event_log_a must contain at least one tick snapshot")
    if not event_log_b.ticks:
        raise ValueError("event_log_b must contain at least one tick snapshot")

    default_a = f"{event_log_a.dispatcher_name} / {event_log_a.idle_policy_name}"
    default_b = f"{event_log_b.dispatcher_name} / {event_log_b.idle_policy_name}"
    resolved_a = label_a or default_a
    resolved_b = label_b or default_b
    if not label_a and not label_b and resolved_a == resolved_b:
        resolved_a = f"{resolved_a} (A)"
        resolved_b = f"{resolved_b} (B)"

    run_a = _build_comparison_run_entry("a", resolved_a, event_log_a)
    run_b = _build_comparison_run_entry("b", resolved_b, event_log_b)
    max_tick = max(run_a["max_tick"], run_b["max_tick"])

    return {
        "schema_version": 1,
        "mode": "comparison",
        "max_tick": max_tick,
        "runs": [run_a, run_b],
    }


def _make_unique_run_id(label: str, used_lower: set[str], fallback_index: int) -> str:
    cleaned = _RUN_ID_INVALID_RE.sub("_", label).strip("._-")
    if not cleaned:
        cleaned = f"run_{fallback_index}"
    candidate = cleaned
    suffix = 2
    while candidate.lower() in used_lower:
        candidate = f"{cleaned}_{suffix}"
        suffix += 1
    used_lower.add(candidate.lower())
    return candidate


def _make_unique_display_label(base: str, used: set[str]) -> str:
    if base not in used:
        used.add(base)
        return base
    idx = 2
    while f"{base} ({idx})" in used:
        idx += 1
    candidate = f"{base} ({idx})"
    used.add(candidate)
    return candidate


def _normalize_multi_comparison_runs(
    runs: ComparisonResult | Sequence[ComparisonRun | tuple[str, EventLog] | EventLog],
) -> list[tuple[str, EventLog, dict[str, Any] | None]]:
    if isinstance(runs, ComparisonResult):
        raw_items: Sequence[Any] = runs.runs
    elif isinstance(runs, (str, bytes)) or not isinstance(runs, Sequence):
        raise TypeError(
            "runs must be a ComparisonResult or a sequence of ComparisonRun, (label, EventLog), or EventLog"
        )
    else:
        raw_items = runs

    if len(raw_items) < 2:
        raise ValueError(f"multi-comparison viewer requires at least 2 runs, got {len(raw_items)}")

    normalized: list[tuple[str, EventLog, dict[str, Any] | None]] = []
    for idx, item in enumerate(raw_items):
        if isinstance(item, ComparisonRun):
            label = item.label.strip() or f"{item.dispatcher_name} / {item.idle_policy_name}"
            meta = _build_meta_dict(
                banking_mode=item.banking_mode,
                fairness_weight=item.fairness_weight,
                fairness_exponent=item.fairness_exponent,
            )
            event_log = item.event_log
        elif isinstance(item, EventLog):
            label = f"{item.dispatcher_name} / {item.idle_policy_name}"
            meta = None
            event_log = item
        elif (
            isinstance(item, tuple)
            and len(item) == 2
            and isinstance(item[0], str)
            and isinstance(item[1], EventLog)
        ):
            raw_label, event_log = item
            label = raw_label.strip() or f"{event_log.dispatcher_name} / {event_log.idle_policy_name}"
            meta = None
        else:
            raise TypeError(
                f"runs[{idx}] must be a ComparisonRun, (label, EventLog) tuple, or EventLog, "
                f"got {type(item).__name__}"
            )

        if not event_log.ticks:
            raise ValueError(
                f"runs[{idx}] ({label!r}) must contain at least one tick snapshot"
            )
        normalized.append((label, event_log, meta))
    return normalized


def _resolve_pair_entry(
    selector: int | str,
    entries: Sequence[dict[str, Any]],
    side: str,
) -> dict[str, Any]:
    if isinstance(selector, bool):
        raise ValueError(f"default_pair {side} selector cannot be a bool")
    if isinstance(selector, int):
        if selector < 0 or selector >= len(entries):
            raise ValueError(
                f"default_pair {side} index {selector} out of range for {len(entries)} runs"
            )
        return entries[selector]
    if isinstance(selector, str):
        for entry in entries:
            if entry["id"] == selector:
                return entry
        for entry in entries:
            if entry["label"] == selector:
                return entry
        raise ValueError(f"default_pair {side} selector {selector!r} did not match any run id or label")
    raise ValueError(f"default_pair {side} selector must be an int or str, got {type(selector).__name__}")


def build_multi_comparison_viewer_payload(
    runs: ComparisonResult | Sequence[ComparisonRun | tuple[str, EventLog] | EventLog],
    *,
    default_pair: tuple[int | str, int | str] | Sequence[int | str] | None = None,
) -> dict[str, Any]:
    """Build a multi-run comparison viewer payload with an active A/B pair and full run catalog."""
    normalized = _normalize_multi_comparison_runs(runs)
    used_labels: set[str] = set()
    used_ids: set[str] = set()
    entries: list[dict[str, Any]] = []

    for idx, (raw_label, event_log, meta) in enumerate(normalized):
        label = _make_unique_display_label(raw_label, used_labels)
        run_id = _make_unique_run_id(label, used_ids, idx)
        entries.append(_build_comparison_run_entry(run_id, label, event_log, meta=meta))

    if default_pair is None:
        entry_a, entry_b = entries[0], entries[1]
    else:
        if (
            isinstance(default_pair, (str, bytes))
            or not isinstance(default_pair, Sequence)
            or len(default_pair) != 2
        ):
            raise ValueError("default_pair must be a 2-element sequence of (run_a, run_b) selectors")
        entry_a = _resolve_pair_entry(default_pair[0], entries, "A")
        entry_b = _resolve_pair_entry(default_pair[1], entries, "B")

    max_tick = max(entry_a["max_tick"], entry_b["max_tick"])
    return {
        "schema_version": 1,
        "mode": "comparison",
        "max_tick": max_tick,
        "active_pair": [entry_a["id"], entry_b["id"]],
        "runs": entries,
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
def _load_inlined_assets() -> tuple[str, str, str, str, str]:
    three_raw = (_ASSETS_DIR / "three.module.min.js").read_text(encoding="utf-8")
    orbit_raw = (_ASSETS_DIR / "OrbitControls.js").read_text(encoding="utf-8")
    css_raw = (_ASSETS_DIR / "viewer.css").read_text(encoding="utf-8")
    analytics_raw = (_ASSETS_DIR / "analytics.js").read_text(encoding="utf-8")
    js_raw = (_ASSETS_DIR / "viewer.js").read_text(encoding="utf-8")

    three_iife = _assert_safe_inline_js("three.module.min.js", _wrap_three_as_iife(three_raw))
    orbit_iife = _assert_safe_inline_js("OrbitControls.js", _wrap_orbit_controls_as_iife(orbit_raw))
    analytics_js = _assert_safe_inline_js("analytics.js", analytics_raw)
    viewer_js = _assert_safe_inline_js("viewer.js", js_raw)
    return three_iife, orbit_iife, css_raw, analytics_js, viewer_js


def render_viewer_html(
    event_log: EventLog,
    *,
    title: str | None = None,
    banking_mode: str | None = None,
    fairness_weight: float | None = None,
    fairness_exponent: float | None = None,
) -> str:
    """Render a self-contained offline Three.js 3D replay HTML page from an EventLog."""
    payload = build_viewer_payload(
        event_log,
        banking_mode=banking_mode,
        fairness_weight=fairness_weight,
        fairness_exponent=fairness_exponent,
    )
    payload_json = _escape_inline_json(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    )
    three_iife, orbit_iife, css_raw, analytics_js, viewer_js = _load_inlined_assets()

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
  <div id="app" data-view-mode="split" data-viewer-mode="single">
    <header id="topbar">
      <div class="brand-group">
        <span class="brand-title">elevator-bus</span>
        <span class="brand-tag" id="brand-mode-tag">Split View</span>
        <div class="meta-pills" id="meta-pills">
          <span class="pill"><span class="pill-label">Dispatcher</span><span id="meta-dispatcher"></span></span>
          <span class="pill"><span class="pill-label">Idle</span><span id="meta-idle"></span></span>
          <span class="pill"><span class="pill-label">Banking</span><span id="meta-banking"></span></span>
          <span class="pill"><span class="pill-label">Building</span><span id="meta-building"></span></span>
          <span class="pill"><span class="pill-label">Dwell</span><span id="meta-dwell"></span></span>
          <span class="pill pill-rejected collapsed" id="meta-rejected-pill"><span class="pill-label">Rejected</span><span id="meta-rejected">0</span></span>
          <span class="pill pill-live collapsed" id="perpetual-badge"><span class="live-dot"></span><span id="perpetual-counter-text">LIVE</span></span>
        </div>
      </div>

      <div id="bank-pills" class="bank-pills"></div>

      <div class="topbar-right">
        <div id="view-switcher" class="view-switcher" role="tablist" aria-label="Viewer layout mode">
          <button type="button" id="btn-view-3d" class="view-tab" data-view-mode="3d" role="tab" aria-selected="false" title="Full 3D building view (1)">3D View</button>
          <button type="button" id="btn-view-split" class="view-tab active" data-view-mode="split" role="tab" aria-selected="true" title="3D building + live analytical panel (2)">Split</button>
          <button type="button" id="btn-view-dashboard" class="view-tab" data-view-mode="dashboard" role="tab" aria-selected="false" title="Full-viewport 2D mission-control dashboard (3)">2D Dashboard</button>
        </div>

        <div class="mode-actions" id="mode-actions-3d">
          <button type="button" id="btn-toggle-controls" class="btn" title="Toggle 3D Camera Pins &amp; Roster drawer">3D Controls</button>
          <button type="button" id="btn-dest-mode" class="btn" title="Cycle 3D destination overlays: Auto / All / Focus / Off (D)">Dest: Auto</button>
          <button type="button" id="btn-morph" class="btn btn-accent" title="Morph between 3D Core and Flat Wall (M)">Morph → Flat Wall (M)</button>
          <button type="button" id="btn-toggle-ortho" class="btn" title="Switch Perspective / Orthographic projection">View: 3D Persp</button>
          <button type="button" id="btn-cutaway" class="btn" title="Toggle Cutaway vs Ghost Dim when isolating a bank">Isolate: Ghost Dim</button>
        </div>
      </div>
    </header>

    <aside id="floor-rail" aria-label="Floor queue heatmap">
      <div class="rail-title">Floors</div>
      <canvas id="floor-heat-canvas"></canvas>
      <div id="floor-hover-tip">Click<br>floor</div>
    </aside>

    <main id="stage">
      <div id="viewport"></div>
      <div id="webgl-fallback" class="collapsed"></div>

      <div id="selected-car-pill">
        <div class="sel-car-main">
          <span id="selected-car-text">E0</span>
          <span id="selected-car-stops" class="sel-car-stops collapsed"></span>
        </div>
        <button type="button" id="btn-follow-car" class="btn btn-sm">Follow</button>
        <button type="button" id="btn-clear-car" class="btn btn-sm" title="Clear selection">×</button>
      </div>
    </main>

    <aside id="hud-sidebar">
      <section class="hud-card">
        <div class="section-header">
          <span class="section-title">Camera Pins</span>
          <button type="button" id="btn-add-pin" class="btn btn-toggle btn-primary" title="Save current camera viewpoint as a reusable pin">+ Pin View</button>
        </div>
        <div id="preset-pins" class="pin-grid">
          <button type="button" id="btn-cam-iso" class="btn pin-btn" title="Full building overview (R)">Full Tower</button>
          <button type="button" id="btn-cam-front" class="btn pin-btn" title="Straight-on elevation">Front</button>
          <button type="button" id="btn-cam-lobby" class="btn pin-btn" title="Ground floor lobby (F1)">Lobby F1</button>
          <button type="button" id="btn-cam-mid" class="btn pin-btn" title="Mid-tower floors">Mid-Tower</button>
          <button type="button" id="btn-cam-sky" class="btn pin-btn" title="Upper floors & penthouse">Sky / Roof</button>
          <button type="button" id="btn-cam-top" class="btn pin-btn" title="Overhead core plan">Top Plan</button>
          <button type="button" id="btn-cam-corridor" class="btn pin-btn" title="Step inside active bank corridor">Inside Bay</button>
          <button type="button" id="btn-cam-hotspot" class="btn pin-btn btn-hotspot" title="Fly to floor with worst live queue (H)">Hotspot</button>
        </div>
        <div id="custom-pins" class="custom-pins collapsed"></div>
      </section>

      <section class="hud-card">
        <div class="section-header">
          <span class="section-title" id="roster-title">Elevators</span>
          <span class="section-hint" id="roster-hint">Click to follow</span>
        </div>
        <div id="bank-list"></div>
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
            <div class="legend-labels"><span>Fresh Wait</span><span>Urgent</span><span>Long Wait → Red</span></div>
          </div>
          <div class="legend-items">
            <span class="legend-item"><span class="legend-dot" style="background:#64748b"></span>IDLE</span>
            <span class="legend-item"><span class="legend-dot" style="background:#a855f7"></span>REPOS</span>
            <span class="legend-item"><span class="legend-dot" style="background:#06b6d4"></span>MOVING</span>
            <span class="legend-item"><span class="legend-dot" style="background:#f59e0b"></span>OPENING</span>
            <span class="legend-item"><span class="legend-dot" style="background:#38bdf8"></span>ALIGHTING</span>
            <span class="legend-item"><span class="legend-dot" style="background:#10b981"></span>BOARDING</span>
            <span class="legend-item"><span class="legend-dot" style="background:#fb923c"></span>CLOSING</span>
          </div>
        </div>
      </section>

      <div id="stage-hint">Drag to orbit/pan · Scroll to zoom · Hover/click pax or car · 1/2/3 view · D dest · M morph · H hotspot · R reset</div>
    </aside>

    <section id="analytics-workspace" data-split-table="banks" aria-label="Live analytical overlay">
      <section id="kpi-strip" aria-label="Live KPI summary">
        <div class="kpi-card">
          <div class="kpi-label">Avg Wait</div>
          <div class="kpi-main"><span class="kpi-val" id="kpi-avg-wait">—</span></div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">P95 Wait</div>
          <div class="kpi-main"><span class="kpi-val" id="kpi-p95-wait">—</span></div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Max Wait</div>
          <div class="kpi-main"><span class="kpi-val" id="kpi-max-wait">0t</span></div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Avg Total</div>
          <div class="kpi-main"><span class="kpi-val" id="kpi-avg-total">—</span><span class="kpi-sub" id="kpi-p95-total">p95 —</span></div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Delivered</div>
          <div class="kpi-main"><span class="kpi-val ok" id="kpi-done">0/0</span><span class="kpi-sub" id="kpi-done-pct">—</span></div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Active Queue</div>
          <div class="kpi-main"><span class="kpi-val warn" id="kpi-queue">0</span><span class="kpi-sub" id="kpi-riding">0 riding</span></div>
        </div>
        <div class="kpi-card kpi-card-wide">
          <div class="kpi-label">Missed / Idle</div>
          <div class="kpi-main"><span class="kpi-val ok" id="kpi-missed">0</span><span class="kpi-sub" id="kpi-idle">0% idle</span></div>
        </div>
      </section>

      <div id="dash-grid">
        <section id="panel-matrix" class="a-panel">
          <div class="a-panel-head">
            <span class="a-panel-title">Live 2D Shaft × Floor Matrix</span>
            <span class="a-panel-sub">Click bank header or car</span>
          </div>
          <div class="a-panel-body no-pad">
            <canvas id="matrix-canvas" class="chart-canvas"></canvas>
          </div>
        </section>

        <section id="panel-timespace" class="a-panel">
          <div class="a-panel-head">
            <span class="a-panel-title">Time–Space Trajectories</span>
            <span class="a-panel-sub" id="ts-sub">Drag to scrub</span>
          </div>
          <div class="a-panel-body">
            <canvas id="ts-canvas" class="chart-canvas"></canvas>
          </div>
        </section>

        <div id="panel-bottom-mid">
          <section id="panel-hist" class="a-panel">
            <div class="a-panel-head">
              <span class="a-panel-title">Distribution</span>
              <div class="seg-tabs">
                <button type="button" id="tab-wait" class="seg-btn active">Wait</button>
                <button type="button" id="tab-total" class="seg-btn">Total</button>
              </div>
            </div>
            <div class="a-panel-body">
              <canvas id="hist-canvas" class="chart-canvas"></canvas>
            </div>
          </section>

          <section id="panel-trend" class="a-panel">
            <div class="a-panel-head">
              <span class="a-panel-title">Queue &amp; Fleet Util</span>
              <span class="a-panel-sub">Drag to scrub</span>
            </div>
            <div class="a-panel-body">
              <canvas id="trend-canvas" class="chart-canvas"></canvas>
            </div>
          </section>
        </div>

        <div id="split-table-switcher" class="split-table-bar">
          <div class="seg-tabs">
            <button type="button" id="split-tab-banks" class="seg-btn active">Bank Performance</button>
            <button type="button" id="split-tab-worst" class="seg-btn">Longest Waits (Live)</button>
          </div>
          <span class="a-panel-sub">Click row to filter / select</span>
        </div>

        <section id="panel-banks" class="a-panel">
          <div class="a-panel-head">
            <span class="a-panel-title">Bank Performance</span>
            <span class="a-panel-sub">Click row to filter</span>
          </div>
          <div class="a-panel-body no-pad table-wrap">
            <table class="a-table">
              <thead>
                <tr><th>Bank</th><th>Load</th><th>Q</th><th>Avg W</th><th>Max W</th><th>Miss</th><th>Idle</th></tr>
              </thead>
              <tbody id="bank-table-body"></tbody>
            </table>
          </div>
        </section>

        <section id="panel-worst" class="a-panel">
          <div class="a-panel-head">
            <span class="a-panel-title">Longest Waits (Live)</span>
            <span class="a-panel-sub">Click to highlight car</span>
          </div>
          <div class="a-panel-body no-pad table-wrap">
            <table class="a-table">
              <thead>
                <tr><th>Pax</th><th>Trip</th><th>Car</th><th>Wait</th><th>State</th></tr>
              </thead>
              <tbody id="worst-table-body"></tbody>
            </table>
          </div>
        </section>
      </div>
    </section>

    <footer id="hud-playback">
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

      <span id="fps-chip">60 FPS</span>
    </footer>
  </div>

  <div id="analytics-hover-tip"></div>
  <div id="pax-hover-tip"></div>
  <script id="elevator-bus-data" type="application/json">{payload_json}</script>
  <script>
{three_iife}
  </script>
  <script>
{orbit_iife}
  </script>
  <script>
{analytics_js}
  </script>
  <script>
{viewer_js}
  </script>
</body>
</html>
"""


def _render_comparison_html_from_payload(
    payload: dict[str, Any],
    *,
    title: str | None = None,
) -> str:
    payload_json = _escape_inline_json(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    )
    three_iife, orbit_iife, css_raw, analytics_js, viewer_js = _load_inlined_assets()

    runs_list = payload["runs"]
    active_pair = payload.get("active_pair")
    by_id = {r["id"]: r for r in runs_list}
    if active_pair and len(active_pair) == 2 and active_pair[0] in by_id and active_pair[1] in by_id:
        run_a_label = by_id[active_pair[0]]["label"]
        run_b_label = by_id[active_pair[1]]["label"]
    else:
        run_a_label = runs_list[0]["label"]
        run_b_label = runs_list[1]["label"]

    if title:
        page_title = title
    elif len(runs_list) > 2:
        page_title = f"elevator-bus · Compare ({len(runs_list)} runs: {run_a_label} vs {run_b_label})"
    else:
        page_title = f"elevator-bus · Compare ({run_a_label} vs {run_b_label})"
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
  <div id="app" data-view-mode="split" data-viewer-mode="comparison">
    <header id="topbar">
      <div class="brand-group">
        <span class="brand-title">elevator-bus</span>
        <span class="brand-tag brand-tag-cmp" id="brand-mode-tag">Compare · Split</span>
        <div class="meta-pills" id="meta-pills">
          <span class="pill pill-run-a"><span class="run-dot run-dot-a"></span><span class="pill-label">A</span><span id="meta-run-a"></span><select id="select-run-a" class="cmp-run-select collapsed" aria-label="Select Run A algorithm"></select><span id="meta-run-a-done" class="run-done-badge collapsed"></span></span>
          <button type="button" id="btn-swap-runs" class="btn btn-sm btn-swap-runs" title="Swap Run A and Run B">⇄</button>
          <span class="pill pill-run-b"><span class="run-dot run-dot-b"></span><span class="pill-label">B</span><span id="meta-run-b"></span><select id="select-run-b" class="cmp-run-select collapsed" aria-label="Select Run B algorithm"></select><span id="meta-run-b-done" class="run-done-badge collapsed"></span></span>
          <span class="pill pill-fairness collapsed" id="meta-fairness-pill"><span class="pill-label">Fairness</span><span id="meta-fairness"></span></span>
          <span class="pill"><span class="pill-label">Idle</span><span id="meta-idle"></span></span>
          <span class="pill"><span class="pill-label">Banking</span><span id="meta-banking"></span></span>
          <span class="pill"><span class="pill-label">Building</span><span id="meta-building"></span></span>
          <span class="pill"><span class="pill-label">Dwell</span><span id="meta-dwell"></span></span>
          <span class="pill pill-rejected collapsed" id="meta-rejected-pill"><span class="pill-label">Rejected</span><span id="meta-rejected">0</span></span>
          <span class="pill pill-live collapsed" id="perpetual-badge"><span class="live-dot"></span><span id="perpetual-counter-text">LIVE</span></span>
        </div>
      </div>

      <div id="bank-pills" class="bank-pills"></div>

      <div class="topbar-right">
        <div id="view-switcher" class="view-switcher" role="tablist" aria-label="Viewer layout mode">
          <button type="button" id="btn-view-3d" class="view-tab" data-view-mode="3d" role="tab" aria-selected="false" title="Full 3D side-by-side view (1)">3D View</button>
          <button type="button" id="btn-view-split" class="view-tab active" data-view-mode="split" role="tab" aria-selected="true" title="Side-by-side 3D + live comparison analytics (2)">Split</button>
          <button type="button" id="btn-view-dashboard" class="view-tab" data-view-mode="dashboard" role="tab" aria-selected="false" title="Full-viewport 2D comparison dashboard (3)">2D Dashboard</button>
        </div>

        <div class="mode-actions" id="mode-actions-3d">
          <button type="button" id="btn-toggle-controls" class="btn" title="Toggle 3D Camera Pins &amp; Run Summary drawer">3D Controls</button>
          <button type="button" id="btn-dest-mode" class="btn" title="Cycle 3D destination overlays: Auto / All / Focus / Off (D)">Dest: Auto</button>
          <button type="button" id="btn-morph" class="btn btn-accent" title="Morph both towers between 3D Core and Flat Wall (M)">Morph → Flat Wall (M)</button>
          <button type="button" id="btn-toggle-ortho" class="btn" title="Switch Perspective / Orthographic projection">View: 3D Persp</button>
          <button type="button" id="btn-cutaway" class="btn collapsed" title="Toggle Cutaway vs Ghost Dim">Isolate: Ghost Dim</button>
        </div>
      </div>
    </header>

    <aside id="floor-rail" aria-label="Paired floor queue heatmap">
      <div class="rail-title">A | B</div>
      <canvas id="floor-heat-canvas"></canvas>
      <div id="floor-hover-tip">Click<br>floor</div>
    </aside>

    <main id="stage">
      <div id="viewport"></div>
      <div id="webgl-fallback" class="collapsed"></div>

      <div id="selected-car-pill">
        <div class="sel-car-main">
          <span id="selected-car-text">A · E0</span>
          <span id="selected-car-stops" class="sel-car-stops collapsed"></span>
        </div>
        <button type="button" id="btn-follow-car" class="btn btn-sm">Follow</button>
        <button type="button" id="btn-clear-car" class="btn btn-sm" title="Clear selection">×</button>
      </div>
    </main>

    <aside id="hud-sidebar">
      <section class="hud-card">
        <div class="section-header">
          <span class="section-title">Camera Pins</span>
          <button type="button" id="btn-add-pin" class="btn btn-toggle btn-primary" title="Save current camera viewpoint as a reusable pin">+ Pin View</button>
        </div>
        <div id="preset-pins" class="pin-grid">
          <button type="button" id="btn-cam-iso" class="btn pin-btn" title="Both towers overview (R)">Full Tower</button>
          <button type="button" id="btn-cam-front" class="btn pin-btn" title="Straight-on elevation">Front</button>
          <button type="button" id="btn-cam-focus-a" class="btn pin-btn btn-focus-a" title="Frame Run A tower (A)">Focus A</button>
          <button type="button" id="btn-cam-focus-b" class="btn pin-btn btn-focus-b" title="Frame Run B tower (B)">Focus B</button>
          <button type="button" id="btn-cam-lobby" class="btn pin-btn" title="Ground floor lobby (F1)">Lobby F1</button>
          <button type="button" id="btn-cam-mid" class="btn pin-btn" title="Mid-tower floors">Mid-Tower</button>
          <button type="button" id="btn-cam-sky" class="btn pin-btn" title="Upper floors &amp; penthouse">Sky / Roof</button>
          <button type="button" id="btn-cam-top" class="btn pin-btn" title="Overhead core plan">Top Plan</button>
          <button type="button" id="btn-cam-hotspot" class="btn pin-btn btn-hotspot pin-span-2" title="Fly to floor with worst live queue across either run (H)">Hotspot</button>
        </div>
        <div id="custom-pins" class="custom-pins collapsed"></div>
      </section>

      <section class="hud-card">
        <div class="section-header">
          <span class="section-title">Runs</span>
          <span class="section-hint">Click to focus</span>
        </div>
        <div id="cmp-sidebar-runs" class="cmp-sidebar-runs"></div>
      </section>

      <section class="hud-card">
        <div class="section-header">
          <span class="section-title">Legend</span>
          <button type="button" id="btn-toggle-legend" class="btn btn-toggle">Hide</button>
        </div>
        <div id="legend-body" class="legend-group">
          <div class="legend-items">
            <span class="legend-item"><span class="legend-dot" style="background:#38bdf8"></span>Run A (Left)</span>
            <span class="legend-item"><span class="legend-dot" style="background:#f59e0b"></span>Run B (Right)</span>
          </div>
          <div>
            <div class="legend-bar legend-load-bar"></div>
            <div class="legend-labels"><span>Car Load 0%</span><span>50%</span><span>100%</span></div>
          </div>
          <div>
            <div class="legend-bar legend-wait-bar"></div>
            <div class="legend-labels"><span>Fresh Wait</span><span>Urgent</span><span>Long Wait → Red</span></div>
          </div>
          <div class="legend-items">
            <span class="legend-item"><span class="legend-dot" style="background:#64748b"></span>IDLE</span>
            <span class="legend-item"><span class="legend-dot" style="background:#a855f7"></span>REPOS</span>
            <span class="legend-item"><span class="legend-dot" style="background:#06b6d4"></span>MOVING</span>
            <span class="legend-item"><span class="legend-dot" style="background:#f59e0b"></span>OPENING</span>
            <span class="legend-item"><span class="legend-dot" style="background:#38bdf8"></span>ALIGHTING</span>
            <span class="legend-item"><span class="legend-dot" style="background:#10b981"></span>BOARDING</span>
            <span class="legend-item"><span class="legend-dot" style="background:#fb923c"></span>CLOSING</span>
          </div>
        </div>
      </section>

      <div id="stage-hint">Drag to orbit/pan · Scroll to zoom · Hover/click pax or car · 1/2/3 view · A/B focus · D dest · M morph · H hotspot · R reset</div>
    </aside>

    <section id="analytics-workspace" data-compare-mode="true" aria-label="Live comparison analytical overlay">
      <section id="cmp-kpi-strip" aria-label="Live head-to-head KPI delta summary">
        <div class="kpi-card cmp-kpi-card">
          <div class="cmp-kpi-top"><span class="kpi-label">Avg Wait</span><span class="cmp-delta delta-neutral" id="cmp-kpi-avg-wait-d">—</span></div>
          <div class="cmp-kpi-vals"><span class="cmp-val-a" id="cmp-kpi-avg-wait-a">—</span><span class="cmp-val-b" id="cmp-kpi-avg-wait-b">—</span></div>
        </div>
        <div class="kpi-card cmp-kpi-card">
          <div class="cmp-kpi-top"><span class="kpi-label">P95 Wait</span><span class="cmp-delta delta-neutral" id="cmp-kpi-p95-wait-d">—</span></div>
          <div class="cmp-kpi-vals"><span class="cmp-val-a" id="cmp-kpi-p95-wait-a">—</span><span class="cmp-val-b" id="cmp-kpi-p95-wait-b">—</span></div>
        </div>
        <div class="kpi-card cmp-kpi-card">
          <div class="cmp-kpi-top"><span class="kpi-label">Max Wait</span><span class="cmp-delta delta-neutral" id="cmp-kpi-max-wait-d">—</span></div>
          <div class="cmp-kpi-vals"><span class="cmp-val-a" id="cmp-kpi-max-wait-a">0t</span><span class="cmp-val-b" id="cmp-kpi-max-wait-b">0t</span></div>
        </div>
        <div class="kpi-card cmp-kpi-card">
          <div class="cmp-kpi-top"><span class="kpi-label">Avg Total</span><span class="cmp-delta delta-neutral" id="cmp-kpi-avg-total-d">—</span></div>
          <div class="cmp-kpi-vals"><span class="cmp-val-a" id="cmp-kpi-avg-total-a">—</span><span class="cmp-val-b" id="cmp-kpi-avg-total-b">—</span></div>
        </div>
        <div class="kpi-card cmp-kpi-card">
          <div class="cmp-kpi-top"><span class="kpi-label">Delivered</span><span class="cmp-delta delta-neutral" id="cmp-kpi-done-d">0</span></div>
          <div class="cmp-kpi-vals"><span class="cmp-val-a" id="cmp-kpi-done-a">0/0</span><span class="cmp-val-b" id="cmp-kpi-done-b">0/0</span></div>
        </div>
        <div class="kpi-card cmp-kpi-card">
          <div class="cmp-kpi-top"><span class="kpi-label">Missed</span><span class="cmp-delta delta-neutral" id="cmp-kpi-missed-d">0</span></div>
          <div class="cmp-kpi-vals"><span class="cmp-val-a" id="cmp-kpi-missed-a">0</span><span class="cmp-val-b" id="cmp-kpi-missed-b">0</span></div>
        </div>
        <div class="kpi-card cmp-kpi-card kpi-card-wide">
          <div class="cmp-kpi-top"><span class="kpi-label">Idle %</span><span class="cmp-delta delta-neutral" id="cmp-kpi-idle-d">0%</span></div>
          <div class="cmp-kpi-vals"><span class="cmp-val-a" id="cmp-kpi-idle-a">0%</span><span class="cmp-val-b" id="cmp-kpi-idle-b">0%</span></div>
        </div>
      </section>

      <div id="cmp-dash-grid">
        <section id="panel-cmp-matrices" class="a-panel">
          <div class="a-panel-head">
            <span class="a-panel-title">Side-by-Side 2D Shaft Matrices</span>
            <span class="a-panel-sub">Synced tick-for-tick</span>
          </div>
          <div class="a-panel-body no-pad cmp-matrix-pair">
            <div class="cmp-matrix-col">
              <div class="cmp-subhead cmp-subhead-a">
                <span class="cmp-subhead-label"><span class="run-dot run-dot-a"></span><span id="cmp-matrix-a-title">Run A</span></span>
                <span class="cmp-subhead-status" id="cmp-matrix-a-status"></span>
              </div>
              <div class="cmp-canvas-wrap"><canvas id="cmp-matrix-a-canvas" class="chart-canvas cmp-matrix-canvas"></canvas></div>
            </div>
            <div class="cmp-matrix-col">
              <div class="cmp-subhead cmp-subhead-b">
                <span class="cmp-subhead-label"><span class="run-dot run-dot-b"></span><span id="cmp-matrix-b-title">Run B</span></span>
                <span class="cmp-subhead-status" id="cmp-matrix-b-status"></span>
              </div>
              <div class="cmp-canvas-wrap"><canvas id="cmp-matrix-b-canvas" class="chart-canvas cmp-matrix-canvas"></canvas></div>
            </div>
          </div>
        </section>

        <section id="panel-cmp-timespace" class="a-panel">
          <div class="a-panel-head">
            <span class="a-panel-title">Paired Time–Space Trajectories</span>
            <span class="a-panel-sub" id="cmp-ts-sub">Shared time axis · drag either chart to scrub</span>
          </div>
          <div class="a-panel-body cmp-ts-stack">
            <div class="cmp-ts-row">
              <div class="cmp-ts-tag cmp-ts-tag-a"><span class="run-dot run-dot-a"></span><span id="cmp-ts-a-label">Run A</span><span class="cmp-subhead-status" id="cmp-ts-a-status"></span></div>
              <div class="cmp-canvas-wrap"><canvas id="cmp-ts-a-canvas" class="chart-canvas cmp-scrub-canvas"></canvas></div>
            </div>
            <div class="cmp-ts-row">
              <div class="cmp-ts-tag cmp-ts-tag-b"><span class="run-dot run-dot-b"></span><span id="cmp-ts-b-label">Run B</span><span class="cmp-subhead-status" id="cmp-ts-b-status"></span></div>
              <div class="cmp-canvas-wrap"><canvas id="cmp-ts-b-canvas" class="chart-canvas cmp-scrub-canvas"></canvas></div>
            </div>
          </div>
        </section>

        <div id="panel-cmp-bottom-mid">
          <section id="panel-cmp-hist" class="a-panel">
            <div class="a-panel-head">
              <span class="a-panel-title">Distribution (A vs B)</span>
              <div class="seg-tabs">
                <button type="button" id="tab-wait" class="seg-btn active">Wait</button>
                <button type="button" id="tab-total" class="seg-btn">Total</button>
              </div>
            </div>
            <div class="a-panel-body">
              <canvas id="cmp-hist-canvas" class="chart-canvas"></canvas>
            </div>
          </section>

          <section id="panel-cmp-trend" class="a-panel">
            <div class="a-panel-head">
              <span class="a-panel-title">Queue Depth Overlay</span>
              <span class="a-panel-sub" id="cmp-trend-sub">Drag to scrub</span>
            </div>
            <div class="a-panel-body">
              <canvas id="cmp-trend-canvas" class="chart-canvas cmp-scrub-canvas"></canvas>
            </div>
          </section>
        </div>

        <section id="panel-cmp-table" class="a-panel">
          <div class="a-panel-head">
            <span class="a-panel-title">Head-to-Head Summary</span>
            <span class="a-panel-sub">Live Δ (B − A)</span>
          </div>
          <div class="a-panel-body no-pad table-wrap">
            <table class="a-table cmp-table">
              <thead>
                <tr>
                  <th>Metric</th>
                  <th class="col-a" id="cmp-tbl-head-a">Run A</th>
                  <th class="col-b" id="cmp-tbl-head-b">Run B</th>
                  <th>Δ (B−A)</th>
                  <th>% Chg</th>
                </tr>
              </thead>
              <tbody id="cmp-summary-table-body"></tbody>
            </table>
          </div>
        </section>
      </div>
    </section>

    <footer id="hud-playback">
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
        <span>Wait <strong id="count-waiting">0 | 0</strong></span>
        <span>Ride <strong id="count-onboard">0 | 0</strong></span>
        <span>Done <strong id="count-delivered">0 | 0</strong></span>
      </div>

      <span id="fps-chip">60 FPS</span>
    </footer>
  </div>

  <div id="analytics-hover-tip"></div>
  <div id="pax-hover-tip"></div>
  <script id="elevator-bus-data" type="application/json">{payload_json}</script>
  <script>
{three_iife}
  </script>
  <script>
{orbit_iife}
  </script>
  <script>
{analytics_js}
  </script>
  <script>
{viewer_js}
  </script>
</body>
</html>
"""


def render_comparison_viewer_html(
    event_log_a: EventLog,
    event_log_b: EventLog,
    *,
    label_a: str | None = None,
    label_b: str | None = None,
    title: str | None = None,
) -> str:
    """Render a self-contained offline side-by-side 3D + analytical comparison HTML page."""
    payload = build_comparison_viewer_payload(
        event_log_a,
        event_log_b,
        label_a=label_a,
        label_b=label_b,
    )
    return _render_comparison_html_from_payload(payload, title=title)


def render_multi_comparison_viewer_html(
    runs: ComparisonResult | Sequence[ComparisonRun | tuple[str, EventLog] | EventLog],
    *,
    default_pair: tuple[int | str, int | str] | Sequence[int | str] | None = None,
    title: str | None = None,
) -> str:
    """Render a self-contained offline comparison HTML with interactive Run A / Run B selectors."""
    payload = build_multi_comparison_viewer_payload(runs, default_pair=default_pair)
    return _render_comparison_html_from_payload(payload, title=title)


def write_viewer_html(
    event_log: EventLog,
    path: str | Path,
    *,
    title: str | None = None,
    banking_mode: str | None = None,
    fairness_weight: float | None = None,
    fairness_exponent: float | None = None,
) -> Path:
    """Write a self-contained offline 3D replay viewer HTML file to `path`."""
    dest = Path(path)
    write_text(
        dest,
        render_viewer_html(
            event_log,
            title=title,
            banking_mode=banking_mode,
            fairness_weight=fairness_weight,
            fairness_exponent=fairness_exponent,
        ),
    )
    return dest


def write_comparison_viewer_html(
    event_log_a: EventLog,
    event_log_b: EventLog,
    path: str | Path,
    *,
    label_a: str | None = None,
    label_b: str | None = None,
    title: str | None = None,
) -> Path:
    """Write a self-contained offline side-by-side comparison viewer HTML file to `path`."""
    dest = Path(path)
    write_text(
        dest,
        render_comparison_viewer_html(
            event_log_a,
            event_log_b,
            label_a=label_a,
            label_b=label_b,
            title=title,
        ),
    )
    return dest


def write_multi_comparison_viewer_html(
    runs: ComparisonResult | Sequence[ComparisonRun | tuple[str, EventLog] | EventLog],
    path: str | Path,
    *,
    default_pair: tuple[int | str, int | str] | Sequence[int | str] | None = None,
    title: str | None = None,
) -> Path:
    """Write a self-contained offline multi-run comparison viewer HTML file to `path`."""
    dest = Path(path)
    write_text(
        dest,
        render_multi_comparison_viewer_html(runs, default_pair=default_pair, title=title),
    )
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
        description=(
            "Render a self-contained offline 3D replay viewer HTML file from one EventLog JSON, "
            "or a side-by-side comparison HTML file from two EventLog JSONs."
        ),
    )
    parser.add_argument(
        "event_log_json",
        type=Path,
        help="Path to EventLog JSON produced by a simulation (Run A in comparison mode)",
    )
    parser.add_argument(
        "event_log_b_json",
        type=Path,
        nargs="?",
        default=None,
        help="Optional second EventLog JSON (Run B) to render side-by-side comparison mode",
    )
    parser.add_argument(
        "-o",
        "--out",
        type=Path,
        default=Path("viewer.html"),
        help="Output path for the self-contained viewer HTML (default: viewer.html)",
    )
    parser.add_argument(
        "--label-a",
        type=str,
        default=None,
        help="Optional display label for Run A (requires two EventLog JSON paths)",
    )
    parser.add_argument(
        "--label-b",
        type=str,
        default=None,
        help="Optional display label for Run B (requires two EventLog JSON paths)",
    )
    parser.add_argument(
        "--title",
        type=str,
        default=None,
        help="Optional custom HTML page title",
    )
    return parser


def _load_event_log_cli(parser: argparse.ArgumentParser, path: Path) -> EventLog:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        parser.error(f"cannot read {path}: {exc.strerror}")
    except UnicodeDecodeError as exc:
        parser.error(f"cannot read {path}: {exc}")

    try:
        event_log = EventLog.from_json(raw)
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        parser.error(f"invalid event log JSON in {path}: {exc}")

    if not event_log.ticks:
        parser.error(f"invalid event log JSON in {path}: EventLog must contain at least one tick snapshot")
    return event_log


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_viewer_parser()
    args = parser.parse_args(argv)

    if args.event_log_b_json is None and (args.label_a is not None or args.label_b is not None):
        parser.error("--label-a and --label-b require a second EventLog JSON path")

    event_log_a = _load_event_log_cli(parser, args.event_log_json)

    if args.event_log_b_json is None:
        out_path = write_viewer_html(event_log_a, args.out, title=args.title)
        print(f"Wrote 3D replay viewer to {out_path}")
        return 0

    event_log_b = _load_event_log_cli(parser, args.event_log_b_json)
    out_path = write_comparison_viewer_html(
        event_log_a,
        event_log_b,
        args.out,
        label_a=args.label_a,
        label_b=args.label_b,
        title=args.title,
    )
    print(f"Wrote side-by-side comparison viewer to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
