"""Seam 2 tests for the self-contained Three.js 3D replay viewer and shaft layout."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from elevator_bus import (
    EventLog,
    Request,
    build_viewer_payload,
    compute_building_layout,
    compute_shaft_layout,
    render_viewer_html,
    simulate,
    write_viewer_html,
)
from elevator_bus.cli import main as cli_main
from elevator_bus.viewer import extract_viewer_payload, main as viewer_cli_main


def _assert_non_overlapping_layout(num_elevators: int, num_floors: int = 12) -> None:
    layout = compute_shaft_layout(num_elevators, num_floors)
    assert layout.num_elevators == num_elevators
    assert layout.num_floors == num_floors
    assert len(layout.shafts) == num_elevators
    assert [s.elevator_id for s in layout.shafts] == list(range(num_elevators))

    if num_elevators <= 4:
        assert layout.num_banks == 1
        assert all(s.bank == 0 and s.facing == 1 for s in layout.shafts)
    else:
        assert layout.num_banks == 2
        bank0 = [s for s in layout.shafts if s.bank == 0]
        bank1 = [s for s in layout.shafts if s.bank == 1]
        assert len(bank0) >= len(bank1) >= 1
        assert len(bank0) - len(bank1) <= 1
        assert all(s.facing == 1 for s in bank0)
        assert all(s.facing == -1 for s in bank1)
        # Opposite banks face each other across the central corridor.
        assert all(s.z < 0 for s in bank0)
        assert all(s.z > 0 for s in bank1)

    # Pairwise strict non-overlap in XZ footprint.
    for i, a in enumerate(layout.shafts):
        for b in layout.shafts[i + 1 :]:
            dx = abs(a.x - b.x)
            dz = abs(a.z - b.z)
            min_dx = (a.width + b.width) * 0.5
            min_dz = (a.depth + b.depth) * 0.5
            assert dx >= min_dx + 1e-6 or dz >= min_dz + 1e-6, (
                f"Shafts {a.elevator_id} and {b.elevator_id} overlap for n={num_elevators}"
            )

    # Every shaft sits inside the building bounding box, centred along X.
    b = layout.bounds
    assert b.min_y == 0.0
    assert b.max_y == pytest.approx(num_floors * layout.floor_height)
    assert abs(b.center[0]) < 1e-9
    for s in layout.shafts:
        assert s.x - s.width * 0.5 > b.min_x
        assert s.x + s.width * 0.5 < b.max_x
        assert s.z - s.depth * 0.5 > b.min_z
        assert s.z + s.depth * 0.5 < b.max_z


@pytest.mark.parametrize("num_elevators", [*range(1, 21), 24, 32])
def test_shaft_layout_non_overlapping_across_elevator_counts(num_elevators: int) -> None:
    _assert_non_overlapping_layout(num_elevators, num_floors=20)


def test_shaft_layout_handles_100_floor_tower() -> None:
    _assert_non_overlapping_layout(16, num_floors=100)


def test_shaft_layout_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="num_elevators"):
        compute_shaft_layout(0, 10)
    with pytest.raises(ValueError, match="num_floors"):
        compute_shaft_layout(2, 1)
    with pytest.raises(ValueError, match="single_row_max"):
        compute_shaft_layout(2, 10, single_row_max=0)
    with pytest.raises(ValueError, match="floor_height"):
        compute_shaft_layout(2, 10, floor_height=0)
    with pytest.raises(ValueError, match="corridor_depth"):
        compute_shaft_layout(2, 10, corridor_depth=-1.0)


def test_viewer_payload_matches_event_log_schema_and_round_trips() -> None:
    requests = [
        Request(0, "p1", 1, 5),
        Request(0, "p2", 1, 5),
        Request(1, "p3", 1, 8),
        Request(2, "p4", 5, 1),
        (3, "bad_same", 4, 4),
        (4, "p5", 8, 1),
    ]
    log = simulate(
        requests,
        num_floors=10,
        num_elevators=2,
        capacity=1,  # triggers missed_pickup
        starting_floors=(1, 1),
        served_floors=(range(1, 7), {1, *range(6, 11)}),
        idle_prior_weights={1: 3.0, 6: 1.5},
    )

    payload = build_viewer_payload(log)
    assert payload["schema_version"] == 1
    assert payload["mode"] == "single"
    assert payload["event_log"] == log.to_dict()
    assert payload["layout"] == compute_shaft_layout(2, 10).to_dict()

    # Validate EventLog JSON schema round-trip directly from rendered HTML.
    html = render_viewer_html(log)
    extracted = extract_viewer_payload(html)
    assert extracted == json.loads(json.dumps(payload))

    reconstructed = EventLog.from_dict(extracted["event_log"])
    assert reconstructed.to_dict() == log.to_dict()
    assert len(reconstructed.rejected) == 1
    assert any(ev.event_type.value == "missed_pickup" for ev in reconstructed.events)


def test_viewer_html_is_self_contained_offline_and_has_no_cdn_links() -> None:
    log = simulate(
        [Request(0, "p1", 1, 10), Request(2, "p2", 10, 1)],
        num_floors=12,
        num_elevators=6,
        capacity=4,
    )
    html = render_viewer_html(log)

    # No external scripts, stylesheets, ES module tags, or CDN URLs.
    assert not re.search(r"<script[^>]+src=", html, re.IGNORECASE)
    assert not re.search(r"<link[^>]+href=", html, re.IGNORECASE)
    assert not re.search(r'<script[^>]+type=["\']module["\']', html, re.IGNORECASE)
    assert "@import" not in html

    # Check that no network URLs appear anywhere in the HTML (except the W3C XMLNS string in Three.js).
    urls = re.findall(r"https?://[^\s'\"<>)]+", html)
    non_xmlns = [u for u in urls if u != "http://www.w3.org/1999/xhtml"]
    assert non_xmlns == [], f"Unexpected external URLs in self-contained viewer HTML: {non_xmlns}"

    # Verify Three.js r169, OrbitControls, instancing, and WebGL plumbing are inlined.
    assert "const THREE = (() => {" in html
    assert "const OrbitControls = ((THREE) => {" in html
    assert 'REVISION:"169"' in html or '"169"' in html
    assert "THREE.InstancedMesh" in html
    assert "renderer.shadowMap.enabled = false" in html
    assert "renderer.setPixelRatio" in html
    assert 'id="scrubber"' in html
    assert 'id="btn-play"' in html
    assert 'id="speed-select"' in html


def test_viewer_handles_empty_run_zero_dwell_and_script_injection_escaping() -> None:
    empty_log = simulate([], num_floors=5, num_elevators=1)
    empty_html = render_viewer_html(empty_log)
    empty_payload = extract_viewer_payload(empty_html)
    assert empty_payload["event_log"] == empty_log.to_dict()
    assert len(empty_payload["event_log"]["ticks"]) == 1

    tricky_id = "p1<!--<script></script><img src=x onerror=alert(1)>"
    zero_dwell_log = simulate(
        [Request(0, tricky_id, 1, 4)],
        num_floors=5,
        num_elevators=2,
        door_open_ticks=0,
        transfer_ticks_per_passenger=0,
        door_close_ticks=0,
    )
    tricky_html = render_viewer_html(zero_dwell_log, title="Run </title><script>bad()</script>")
    extracted = extract_viewer_payload(tricky_html)
    assert extracted["event_log"]["events"][0]["passenger_id"] == tricky_id
    assert "<script>bad()</script>" not in tricky_html
    assert "<!--<script>" not in tricky_html


def test_viewer_cli_flags_and_standalone_module(tmp_path: Path) -> None:
    csv_path = tmp_path / "requests.csv"
    csv_path.write_text("time,id,source,dest\n0,p1,1,6\n1,p2,6,1\n", encoding="utf-8")

    out_dir = tmp_path / "out"
    event_log_path = out_dir / "event_log.json"
    viewer_from_sim = out_dir / "sim_viewer.html"

    rc = cli_main(
        [
            str(csv_path),
            "--floors",
            "8",
            "--elevators",
            "2",
            "--output-dir",
            str(out_dir),
            "--event-log-out",
            str(event_log_path),
            "--viewer-out",
            str(viewer_from_sim),
        ]
    )
    assert rc == 0
    assert viewer_from_sim.is_file()

    saved_event_log = json.loads(event_log_path.read_text(encoding="utf-8"))
    sim_payload = extract_viewer_payload(viewer_from_sim.read_text(encoding="utf-8"))
    assert sim_payload["event_log"] == saved_event_log

    # Also render directly from the saved EventLog JSON via python -m elevator_bus.viewer.
    viewer_from_json = out_dir / "json_viewer.html"
    rc_viewer = viewer_cli_main([str(event_log_path), "--out", str(viewer_from_json)])
    assert rc_viewer == 0
    assert viewer_from_json.is_file()
    json_payload = extract_viewer_payload(viewer_from_json.read_text(encoding="utf-8"))
    assert json_payload == sim_payload

    # Direct programmatic write_viewer_html produces matching payload.
    direct_path = write_viewer_html(EventLog.from_dict(saved_event_log), out_dir / "direct.html")
    assert extract_viewer_payload(direct_path.read_text(encoding="utf-8")) == sim_payload


@pytest.mark.parametrize(
    "raw_json",
    [
        "{not-json",
        "[]",
        '{"config": []}',
        '{"config": {"num_floors": 5, "num_elevators": 1, "capacity": 4, "door_open_ticks": 1, "transfer_ticks_per_passenger": 1, "door_close_ticks": 1, "idle_prior_weights": []}}',
        '{"config": {"num_floors": 5, "num_elevators": 1, "capacity": 4, "door_open_ticks": 1, "transfer_ticks_per_passenger": 1, "door_close_ticks": 1}, "dispatcher": "rr", "idle_policy": "stay", "ticks": [], "events": []}',
    ],
)
def test_viewer_cli_invalid_json_is_usage_error(tmp_path: Path, raw_json: str) -> None:
    bad_json = tmp_path / "bad.json"
    bad_json.write_text(raw_json, encoding="utf-8")

    proc = subprocess.run(
        [sys.executable, "-m", "elevator_bus.viewer", str(bad_json), "--out", str(tmp_path / "v.html")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "Traceback" not in proc.stderr
    assert "error:" in proc.stderr


def _assert_building_layout_non_overlapping(
    num_elevators: int,
    num_floors: int,
    served_floors: list[list[int]] | None = None,
    **kwargs,
) -> None:
    layout = compute_building_layout(num_elevators, num_floors, served_floors, **kwargs)
    assert layout.num_elevators == num_elevators
    assert layout.num_floors == num_floors
    assert len(layout.shafts) == num_elevators
    assert [s.elevator_id for s in layout.shafts] == list(range(num_elevators))

    # Every elevator belongs to exactly one bank.
    seen_eids = [eid for b in layout.banks for eid in b.elevator_ids]
    assert sorted(seen_eids) == list(range(num_elevators))

    # Pairwise strict non-overlap in BOTH flat and core coordinates.
    for mode in ("flat", "core"):
        for i, a in enumerate(layout.shafts):
            ca = getattr(a, mode)
            for b in layout.shafts[i + 1 :]:
                cb = getattr(b, mode)
                dx = abs(ca.x - cb.x)
                dz = abs(ca.z - cb.z)
                min_dx = (a.width + b.width) * 0.5
                min_dz = (a.depth + b.depth) * 0.5
                assert dx >= min_dx + 1e-6 or dz >= min_dz + 1e-6, (
                    f"{mode} shafts {a.elevator_id} and {b.elevator_id} overlap (n={num_elevators})"
                )

        overall = layout.flat_bounds if mode == "flat" else layout.core_bounds
        assert overall.min_y == 0.0
        assert overall.max_y == pytest.approx(num_floors * layout.floor_height)
        for s in layout.shafts:
            c = getattr(s, mode)
            bank = layout.banks[s.bank_id]
            bb = bank.flat_bounds if mode == "flat" else bank.core_bounds
            assert c.x - s.width * 0.5 > bb.min_x >= overall.min_x
            assert c.x + s.width * 0.5 < bb.max_x <= overall.max_x
            assert c.z - s.depth * 0.5 > bb.min_z >= overall.min_z
            assert c.z + s.depth * 0.5 < bb.max_z <= overall.max_z

    # Pairwise non-overlap of bank core bounding boxes (corridors never collide across bays).
    for i, ba in enumerate(layout.banks):
        for bb in layout.banks[i + 1 :]:
            a = ba.core_bounds
            b = bb.core_bounds
            separated_x = a.max_x <= b.min_x + 1e-6 or b.max_x <= a.min_x + 1e-6
            separated_z = a.max_z <= b.min_z + 1e-6 or b.max_z <= a.min_z + 1e-6
            assert separated_x or separated_z, (
                f"Bank core bounds {ba.bank_id} and {bb.bank_id} overlap"
            )


@pytest.mark.parametrize("num_elevators", [1, 2, 4, 5, 8, 10, 12, 16, 32, 50, 64, 100])
def test_building_layout_non_overlapping_up_to_100_elevators(num_elevators: int) -> None:
    _assert_building_layout_non_overlapping(num_elevators, num_floors=50)


def test_building_layout_groups_express_zones_and_chunks_large_banks() -> None:
    # Deliberately out-of-order served_floors to verify low-to-high zone sorting:
    # 10 sky cars, 12 mid cars (chunked into 2 balanced bays of 6), 8 low cars.
    sky = [1, *range(36, 51)]
    mid = [1, *range(16, 36)]
    low = list(range(1, 16))
    served = [sky] * 10 + [mid] * 12 + [low] * 8

    layout = compute_building_layout(30, 50, served, max_cars_per_bay=10)
    _assert_building_layout_non_overlapping(30, 50, served, max_cars_per_bay=10)

    assert len(layout.banks) == 4
    # Low-Rise first, then Mid-Rise A & B (6 + 6), then High-Rise / Sky last.
    assert layout.banks[0].elevator_ids == tuple(range(22, 30))
    assert layout.banks[0].band_label == "F1–15"
    assert len(layout.banks[1].elevator_ids) == 6
    assert len(layout.banks[2].elevator_ids) == 6
    assert layout.banks[3].elevator_ids == tuple(range(0, 10))
    assert layout.banks[3].band_label == "F1, F36–50"
    assert all(b.is_express for b in layout.banks)


def test_building_layout_50_elevators_100_floors_and_viewer_controls() -> None:
    served = (
        [list(range(1, 21))] * 10
        + [[1, *range(21, 41)]] * 10
        + [[1, *range(41, 61)]] * 10
        + [[1, *range(61, 81)]] * 10
        + [[1, *range(81, 101)]] * 10
    )
    _assert_building_layout_non_overlapping(50, 100, served)

    log = simulate(
        [Request(0, "p1", 1, 15), Request(1, "p2", 1, 95), Request(2, "p3", 55, 1)],
        num_floors=100,
        num_elevators=50,
        capacity=6,
        served_floors=served,
    )
    html = render_viewer_html(log)
    payload = extract_viewer_payload(html)

    assert "building_layout" in payload
    assert payload["building_layout"] == compute_building_layout(50, 100, served).to_dict()
    assert len(payload["building_layout"]["banks"]) == 5

    # Verify hybrid morph, floor heatmap rail, and camera pin controls are rendered.
    for control_id in (
        'id="btn-morph"',
        'id="btn-toggle-ortho"',
        'id="btn-cutaway"',
        'id="floor-heat-canvas"',
        'id="btn-cam-iso"',
        'id="btn-cam-front"',
        'id="btn-cam-lobby"',
        'id="btn-cam-mid"',
        'id="btn-cam-sky"',
        'id="btn-cam-top"',
        'id="btn-cam-corridor"',
        'id="btn-cam-hotspot"',
        'id="btn-add-pin"',
    ):
        assert control_id in html


def test_building_layout_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="num_elevators"):
        compute_building_layout(0, 10)
    with pytest.raises(ValueError, match="num_floors"):
        compute_building_layout(4, 1)
    with pytest.raises(ValueError, match="max_cars_per_bay"):
        compute_building_layout(4, 10, max_cars_per_bay=0)
    with pytest.raises(ValueError, match="served_floors length"):
        compute_building_layout(4, 10, [[1, 2], [1, 2]])
