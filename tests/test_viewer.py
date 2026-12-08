"""Seam 2 tests for the self-contained Three.js 3D replay viewer and shaft layout."""

from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from elevator_bus import (
    Dispatcher,
    EventLog,
    IdlePolicy,
    Request,
    SimulationConfig,
    SimulationSession,
    TimingConfig,
    build_banking_served_floors,
    build_comparison_viewer_payload,
    build_multi_comparison_viewer_payload,
    build_viewer_payload,
    compute_building_layout,
    compute_shaft_layout,
    create_dispatcher,
    create_idle_policy,
    register_dispatcher,
    render_comparison_viewer_html,
    render_multi_comparison_viewer_html,
    render_viewer_html,
    run_comparison,
    simulate,
    unregister_dispatcher,
    write_comparison_viewer_html,
    write_multi_comparison_viewer_html,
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


def test_viewer_inlines_analytics_and_three_mode_switcher_offline() -> None:
    log = simulate(
        [
            Request(0, "p1", 1, 8),
            Request(1, "p2", 1, 10),
            Request(3, "p3", 9, 1),
        ],
        num_floors=12,
        num_elevators=4,
        capacity=3,
    )
    html = render_viewer_html(log)

    # analytics.js is safely inlined as a classic IIFE before viewer.js with zero external URLs.
    assert "window.ElevatorAnalytics = (() => {" in html
    assert "prepareRunData" in html
    assert "computeSnapshot" in html
    assert html.index("window.ElevatorAnalytics = (() => {") < html.index("function initViewer()")
    assert not re.search(r"<script[^>]+src=", html, re.IGNORECASE)
    assert not re.search(r"<link[^>]+href=", html, re.IGNORECASE)
    urls = re.findall(r"https?://[^\s'\"<>)]+", html)
    non_xmlns = [u for u in urls if u != "http://www.w3.org/1999/xhtml"]
    assert non_xmlns == []

    # 3-mode view switcher defaults to Split and exposes 3D View / Split / 2D Dashboard buttons.
    assert 'id="app" data-view-mode="split"' in html
    for elem_id in (
        'id="view-switcher"',
        'id="btn-view-3d"',
        'id="btn-view-split"',
        'id="btn-view-dashboard"',
        'id="btn-toggle-controls"',
        # Live KPI strip
        'id="kpi-strip"',
        'id="kpi-avg-wait"',
        'id="kpi-p95-wait"',
        'id="kpi-max-wait"',
        'id="kpi-avg-total"',
        'id="kpi-p95-total"',
        'id="kpi-done"',
        'id="kpi-done-pct"',
        'id="kpi-queue"',
        'id="kpi-riding"',
        'id="kpi-missed"',
        'id="kpi-idle"',
        # Live 2D analytical canvases, controls, and tables
        'id="matrix-canvas"',
        'id="ts-canvas"',
        'id="hist-canvas"',
        'id="trend-canvas"',
        'id="tab-wait"',
        'id="tab-total"',
        'id="split-tab-banks"',
        'id="split-tab-worst"',
        'id="bank-table-body"',
        'id="worst-table-body"',
        'id="analytics-hover-tip"',
    ):
        assert elem_id in html, f"Missing expected analytical element {elem_id}"


def test_viewer_propagates_custom_dispatcher_and_idle_policy_names() -> None:
    class _CustomDispatcher(Dispatcher):
        name = "custom_priority_v9"

        def assign(self, request, snapshot) -> int:
            for e in snapshot.elevators:
                if e.serves(request.source, request.dest):
                    return e.id
            raise ValueError("no eligible car")

    class _CustomIdlePolicy(IdlePolicy):
        name = "custom_roof_park"

        def choose_targets(self, snapshot) -> dict[int, int | None]:
            return {e.id: snapshot.num_floors for e in snapshot.elevators}

    log = simulate(
        [Request(0, "p1", 1, 6), Request(2, "p2", 5, 1)],
        num_floors=8,
        num_elevators=2,
        dispatcher=_CustomDispatcher(),
        idle_policy=_CustomIdlePolicy(),
    )
    html = render_viewer_html(log)
    payload = extract_viewer_payload(html)

    assert payload["event_log"]["dispatcher"] == "custom_priority_v9"
    assert payload["event_log"]["idle_policy"] == "custom_roof_park"
    assert "custom_priority_v9" in html
    assert "custom_roof_park" in html


def test_viewer_analytics_edge_cases_single_car_zero_dwell_and_empty() -> None:
    cases = [
        simulate([], num_floors=4, num_elevators=1),
        simulate([Request(0, "solo", 1, 4)], num_floors=4, num_elevators=1, capacity=2),
        simulate(
            [Request(0, "z1", 1, 5), Request(0, "z2", 1, 5)],
            num_floors=6,
            num_elevators=1,
            capacity=1,
            door_open_ticks=0,
            transfer_ticks_per_passenger=0,
            door_close_ticks=0,
        ),
    ]
    for log in cases:
        html = render_viewer_html(log)
        payload = extract_viewer_payload(html)
        assert payload["event_log"] == log.to_dict()
        assert "window.ElevatorAnalytics = (() => {" in html
        assert 'id="ts-canvas"' in html
        assert 'id="matrix-canvas"' in html


def test_comparison_payload_validates_schemas_round_trips_and_disambiguates_labels() -> None:
    reqs = [
        Request(0, "p1", 1, 6),
        Request(0, "p2", 1, 8),
        Request(2, "p3", 7, 1),
    ]
    log_a = simulate(reqs, num_floors=10, num_elevators=2, capacity=2)
    log_b = simulate(reqs, num_floors=10, num_elevators=2, capacity=2, starting_floors=(1, 5))

    # Identical default dispatcher/idle labels are automatically disambiguated with (A) / (B).
    payload = build_comparison_viewer_payload(log_a, log_b)
    assert payload["schema_version"] == 1
    assert payload["mode"] == "comparison"
    assert len(payload["runs"]) == 2
    assert payload["runs"][0]["id"] == "a"
    assert payload["runs"][1]["id"] == "b"
    assert payload["runs"][0]["label"].endswith(" (A)")
    assert payload["runs"][1]["label"].endswith(" (B)")
    assert payload["runs"][0]["label"] != payload["runs"][1]["label"]
    assert payload["runs"][0]["layout"] == compute_shaft_layout(2, 10).to_dict()
    assert payload["runs"][1]["building_layout"] == compute_building_layout(2, 10).to_dict()

    # Round-trip both runs through rendered HTML and EventLog.from_dict.
    html = render_comparison_viewer_html(log_a, log_b, label_a="Baseline", label_b="Staggered")
    extracted = extract_viewer_payload(html)
    assert extracted["mode"] == "comparison"
    assert extracted["runs"][0]["label"] == "Baseline"
    assert extracted["runs"][1]["label"] == "Staggered"
    assert EventLog.from_dict(extracted["runs"][0]["event_log"]).to_dict() == log_a.to_dict()
    assert EventLog.from_dict(extracted["runs"][1]["event_log"]).to_dict() == log_b.to_dict()

    # Rejects empty tick logs on either side.
    empty_ticks_a = EventLog(
        config=log_a.config,
        dispatcher_name="rr",
        idle_policy_name="stay",
        ticks=(),
        events=(),
        rejected=(),
    )
    with pytest.raises(ValueError, match="event_log_a"):
        build_comparison_viewer_payload(empty_ticks_a, log_b)
    with pytest.raises(ValueError, match="event_log_b"):
        build_comparison_viewer_payload(log_a, empty_ticks_a)


def test_comparison_payload_aligns_mismatched_length_timelines() -> None:
    short_log = simulate([Request(0, "short_1", 1, 3)], num_floors=12, num_elevators=2)
    long_log = simulate(
        [
            Request(0, "long_1", 1, 12),
            Request(10, "long_2", 12, 1),
            Request(22, "long_3", 1, 12),
        ],
        num_floors=12,
        num_elevators=2,
    )
    max_a = len(short_log.ticks) - 1
    max_b = len(long_log.ticks) - 1
    assert max_a < max_b

    payload = build_comparison_viewer_payload(short_log, long_log)
    assert payload["runs"][0]["max_tick"] == max_a
    assert payload["runs"][1]["max_tick"] == max_b
    assert payload["max_tick"] == max_b

    # Reversed order (longer A, shorter B) also uses max(max_a, max_b).
    rev_payload = build_comparison_viewer_payload(long_log, short_log)
    assert rev_payload["runs"][0]["max_tick"] == max_b
    assert rev_payload["runs"][1]["max_tick"] == max_a
    assert rev_payload["max_tick"] == max_b


def test_comparison_propagates_custom_registered_dispatchers() -> None:
    class _RegisteredFastDispatcher(Dispatcher):
        name = "test_registered_fast_v2"

        def assign(self, request, snapshot) -> int:
            return min(
                (e for e in snapshot.elevators if e.serves(request.source, request.dest)),
                key=lambda e: (abs(e.floor - request.source), e.id),
            ).id

    register_dispatcher("test_registered_fast_v2", _RegisteredFastDispatcher)
    try:
        reqs = [Request(0, "p1", 1, 7), Request(1, "p2", 6, 1)]
        log_a = simulate(reqs, num_floors=8, num_elevators=2, dispatcher="round_robin")
        log_b = simulate(reqs, num_floors=8, num_elevators=2, dispatcher="test_registered_fast_v2")

        payload = build_comparison_viewer_payload(log_a, log_b)
        assert payload["runs"][0]["event_log"]["dispatcher"] == "round_robin"
        assert payload["runs"][1]["event_log"]["dispatcher"] == "test_registered_fast_v2"
        assert "test_registered_fast_v2" in payload["runs"][1]["label"]

        html = render_comparison_viewer_html(log_a, log_b)
        extracted = extract_viewer_payload(html)
        assert extracted["runs"][1]["event_log"]["dispatcher"] == "test_registered_fast_v2"
        assert "test_registered_fast_v2" in html
    finally:
        unregister_dispatcher("test_registered_fast_v2")


def test_comparison_html_is_self_contained_xss_safe_and_has_comparison_ui() -> None:
    tricky_pax = "pax<!--<script></script><img src=x onerror=alert(1)>"
    log_a = simulate([Request(0, tricky_pax, 1, 6)], num_floors=8, num_elevators=4)
    log_b = simulate([Request(0, tricky_pax, 1, 6), Request(3, "p2", 6, 1)], num_floors=8, num_elevators=4)

    html = render_comparison_viewer_html(
        log_a,
        log_b,
        label_a="Run A </script><script>evilA()</script>",
        label_b="Run B <!--<img src=x onerror=evilB()>",
        title="Compare </title><script>evilTitle()</script>",
    )

    # 100% self-contained offline (no external CDN URLs, script/link/module/import).
    assert not re.search(r"<script[^>]+src=", html, re.IGNORECASE)
    assert not re.search(r"<link[^>]+href=", html, re.IGNORECASE)
    assert not re.search(r'<script[^>]+type=["\']module["\']', html, re.IGNORECASE)
    assert "@import" not in html
    urls = re.findall(r"https?://[^\s'\"<>)]+", html)
    non_xmlns = [u for u in urls if u != "http://www.w3.org/1999/xhtml"]
    assert non_xmlns == [], f"Unexpected external URLs in comparison viewer HTML: {non_xmlns}"

    # XSS sequences escaped in both <title> and inline JSON payload, while JSON round-trips intact.
    assert "<script>evilTitle()</script>" not in html
    assert "<script>evilA()</script>" not in html
    assert "<!--<script>" not in html
    assert "<!--<img" not in html
    extracted = extract_viewer_payload(html)
    assert extracted["runs"][0]["label"] == "Run A </script><script>evilA()</script>"
    assert extracted["runs"][1]["label"] == "Run B <!--<img src=x onerror=evilB()>"
    assert extracted["runs"][0]["event_log"]["events"][0]["passenger_id"] == tricky_pax

    # Required comparison-mode UI IDs and controllers present.
    assert 'id="app" data-view-mode="split" data-viewer-mode="comparison"' in html
    assert "createComparisonController" in html
    assert "createBuildingSceneInstance" in html
    for elem_id in (
        'id="view-switcher"',
        'id="btn-cam-focus-a"',
        'id="btn-cam-focus-b"',
        'id="cmp-kpi-strip"',
        'id="cmp-kpi-avg-wait-a"',
        'id="cmp-kpi-avg-wait-b"',
        'id="cmp-kpi-avg-wait-d"',
        'id="cmp-kpi-p95-wait-d"',
        'id="cmp-kpi-max-wait-d"',
        'id="cmp-kpi-avg-total-d"',
        'id="cmp-kpi-done-d"',
        'id="cmp-kpi-missed-d"',
        'id="cmp-kpi-idle-d"',
        'id="cmp-matrix-a-canvas"',
        'id="cmp-matrix-b-canvas"',
        'id="cmp-ts-a-canvas"',
        'id="cmp-ts-b-canvas"',
        'id="cmp-hist-canvas"',
        'id="cmp-trend-canvas"',
        'id="cmp-summary-table-body"',
        'id="tab-wait"',
        'id="tab-total"',
    ):
        assert elem_id in html, f"Missing expected comparison element {elem_id}"


def test_comparison_cli_and_write_comparison_viewer_html(tmp_path: Path) -> None:
    log_a = simulate([Request(0, "p1", 1, 5)], num_floors=6, num_elevators=2)
    log_b = simulate([Request(0, "p1", 1, 5), Request(2, "p2", 5, 1)], num_floors=6, num_elevators=2)

    path_a = tmp_path / "run_a.json"
    path_b = tmp_path / "run_b.json"
    path_a.write_text(log_a.to_json(), encoding="utf-8")
    path_b.write_text(log_b.to_json(), encoding="utf-8")

    # Programmatic write_comparison_viewer_html matches render_comparison_viewer_html exactly.
    expected_html = render_comparison_viewer_html(
        log_a, log_b, label_a="Alpha", label_b="Beta", title="Alpha vs Beta"
    )
    direct_out = write_comparison_viewer_html(
        log_a, log_b, tmp_path / "direct_cmp.html", label_a="Alpha", label_b="Beta", title="Alpha vs Beta"
    )
    assert direct_out.read_text(encoding="utf-8") == expected_html

    # CLI two-log invocation produces identical output.
    cli_out = tmp_path / "cli_cmp.html"
    rc = viewer_cli_main(
        [
            str(path_a),
            str(path_b),
            "--label-a",
            "Alpha",
            "--label-b",
            "Beta",
            "--title",
            "Alpha vs Beta",
            "-o",
            str(cli_out),
        ]
    )
    assert rc == 0
    assert cli_out.is_file()
    assert cli_out.read_text(encoding="utf-8") == expected_html

    # Rejects --label-a / --label-b with only 1 log.
    proc_label_err = subprocess.run(
        [sys.executable, "-m", "elevator_bus.viewer", str(path_a), "--label-a", "OnlyOne", "-o", str(tmp_path / "x.html")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_label_err.returncode != 0
    assert "Traceback" not in proc_label_err.stderr
    assert "error:" in proc_label_err.stderr

    # Invalid JSON in either first or second argument exits cleanly with usage error.
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    for args in (
        [str(bad_json), str(path_b)],
        [str(path_a), str(bad_json)],
    ):
        proc = subprocess.run(
            [sys.executable, "-m", "elevator_bus.viewer", *args, "-o", str(tmp_path / "err.html")],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode != 0
        assert "Traceback" not in proc.stderr
        assert "error:" in proc.stderr


def test_comparison_handles_mismatched_buildings_empty_and_zero_dwell() -> None:
    # Empty run (max_tick == 0) vs active multi-bank tall building
    empty_small = simulate([], num_floors=6, num_elevators=1)
    tall_served = [list(range(1, 16))] * 6 + [[1, *range(16, 31)]] * 6
    tall_zero_dwell = simulate(
        [
            Request(0, "t1", 1, 12),
            Request(0, "t2", 1, 28),
            Request(2, "t3", 25, 1),
        ],
        num_floors=30,
        num_elevators=12,
        capacity=4,
        served_floors=tall_served,
        door_open_ticks=0,
        transfer_ticks_per_passenger=0,
        door_close_ticks=0,
    )

    payload = build_comparison_viewer_payload(empty_small, tall_zero_dwell)
    assert payload["runs"][0]["max_tick"] == 0
    assert payload["runs"][1]["max_tick"] == len(tall_zero_dwell.ticks) - 1
    assert payload["max_tick"] == payload["runs"][1]["max_tick"]
    assert payload["runs"][0]["building_layout"]["num_floors"] == 6
    assert payload["runs"][1]["building_layout"]["num_floors"] == 30
    assert len(payload["runs"][0]["building_layout"]["banks"]) == 1
    assert len(payload["runs"][1]["building_layout"]["banks"]) == 2

    html = render_comparison_viewer_html(empty_small, tall_zero_dwell)
    extracted = extract_viewer_payload(html)
    assert extracted["mode"] == "comparison"
    assert extracted["runs"][0]["max_tick"] == 0
    assert extracted["runs"][1]["max_tick"] == payload["max_tick"]

    # Both single and comparison templates expose explicit data-viewer-mode attributes.
    single_html = render_viewer_html(empty_small)
    assert 'data-viewer-mode="single"' in single_html
    assert 'data-viewer-mode="comparison"' in html


def test_building_layout_mixed_5_and_4_car_banks_non_overlapping() -> None:
    # Regression test (PR #22 nit): a 5-car bay (> single_row_max=4, splits to 3+2 -> side=3)
    # paired with a 4-car bay (<= single_row_max=4, single row -> side=4) must size cell_w
    # from per-bank max_side_cars (4), not ceil(5/2)=3, so tight bay_gap_x=0.5 never overlaps.
    low = list(range(1, 11))
    high = [1, *range(11, 21)]
    served = [low] * 5 + [high] * 4
    _assert_building_layout_non_overlapping(
        9,
        20,
        served,
        single_row_max=4,
        bay_gap_x=0.5,
    )


def test_viewer_destination_visibility_controls_and_offline_safety() -> None:
    reqs = [
        Request(0, "p1", 1, 8),
        Request(0, "p2", 1, 10),
        Request(2, "p3", 9, 2),
    ]
    log_a = simulate(reqs, num_floors=12, num_elevators=4, capacity=4)
    log_b = simulate(reqs, num_floors=12, num_elevators=4, capacity=4, starting_floors=(1, 4, 8, 12))

    single_html = render_viewer_html(log_a)
    cmp_html = render_comparison_viewer_html(log_a, log_b)

    for label, html in (("single", single_html), ("comparison", cmp_html)):
        for token in (
            'id="btn-dest-mode"',
            'id="selected-car-stops"',
            'id="pax-hover-tip"',
            "getCarDestinationsAtTick",
            "getFloorQueueDestinations",
            "buildNextStopTable",
            "computeBoundingSphere",
            "pendingCameraReframe",
            "@media (max-width: 860px)",
        ):
            assert token in html, f"Missing {token} in {label} viewer HTML"

        assert not re.search(r"<script[^>]+src=", html, re.IGNORECASE)
        assert not re.search(r"<link[^>]+href=", html, re.IGNORECASE)
        urls = re.findall(r"https?://[^\s'\"<>)]+", html)
        non_xmlns = [u for u in urls if u != "http://www.w3.org/1999/xhtml"]
        assert non_xmlns == [], f"Unexpected external URLs in {label} viewer HTML: {non_xmlns}"


def test_zero_passenger_and_mismatched_banking_comparison_viewer_html() -> None:
    from elevator_bus import build_banking_served_floors

    # 1. 0-valid-passenger single and comparison viewers (empty vs all-invalid with rejected rows).
    empty_log = simulate([], num_floors=10, num_elevators=2)
    all_invalid_log = simulate(
        [(-1, "bad1", 1, 5), (0, "bad2", 3, 3)],
        num_floors=10,
        num_elevators=2,
    )
    assert len(empty_log.ticks) == 1 and empty_log.events == ()
    assert len(all_invalid_log.ticks) == 1 and len(all_invalid_log.rejected) == 2

    for zero_log in (empty_log, all_invalid_log):
        single_html = render_viewer_html(zero_log)
        payload = extract_viewer_payload(single_html)
        assert payload["mode"] == "single"
        assert payload["event_log"]["events"] == []
        assert len(payload["event_log"]["ticks"]) == 1

    zero_cmp_html = render_comparison_viewer_html(
        empty_log, all_invalid_log, label_a="Empty", label_b="All Invalid"
    )
    zero_cmp_payload = extract_viewer_payload(zero_cmp_html)
    assert zero_cmp_payload["mode"] == "comparison"
    assert zero_cmp_payload["max_tick"] == 0
    assert zero_cmp_payload["runs"][0]["event_log"]["events"] == []
    assert len(zero_cmp_payload["runs"][1]["event_log"]["rejected"]) == 2

    # 2. Mismatched-layout comparison viewer: Run A banded (balanced_bands) vs Run B unbanded.
    banded_served = build_banking_served_floors(
        "balanced_bands", num_floors=20, num_elevators=4, num_banks=2
    )
    assert banded_served is not None
    reqs = [Request(0, "p1", 1, 6), Request(0, "p2", 1, 18), Request(3, "p3", 17, 1)]
    log_banded = simulate(reqs, num_floors=20, num_elevators=4, served_floors=banded_served)
    log_unbanded = simulate(reqs, num_floors=20, num_elevators=4, served_floors=None)

    mismatch_html = render_comparison_viewer_html(
        log_banded, log_unbanded, label_a="balanced_bands", label_b="unbanded"
    )
    mismatch_payload = extract_viewer_payload(mismatch_html)
    assert mismatch_payload["mode"] == "comparison"
    assert len(mismatch_payload["runs"][0]["building_layout"]["banks"]) == 2
    assert all(b["is_express"] for b in mismatch_payload["runs"][0]["building_layout"]["banks"])
    assert len(mismatch_payload["runs"][1]["building_layout"]["banks"]) == 1
    assert not mismatch_payload["runs"][1]["building_layout"]["banks"][0]["is_express"]
    assert not re.search(r"<script[^>]+src=", mismatch_html, re.IGNORECASE)


def test_multi_comparison_payload_from_comparison_result_and_labeled_logs(tmp_path: Path) -> None:
    reqs = [
        Request(0, "p1", 1, 6),
        Request(1, "p2", 1, 9),
        Request(2, "p3", 8, 1),
        Request(4, "p4", 5, 1),
    ]
    cfg = SimulationConfig(num_floors=10, num_elevators=4, capacity=4)
    result = run_comparison(
        reqs,
        config=cfg,
        dispatchers=["round_robin", "nearest_car", "fair_cost"],
        fairness_weights=[0.25, 1.5],
        fairness_exponent=1.5,
        banking_modes=["unbanded", "balanced_bands"],
        num_banks=2,
    )
    assert len(result.runs) == 8  # (1 + 1 + 2 fairness) * 2 banking modes

    # Default pair picks first two runs; custom default_pair works by index, id, or label.
    payload_default = build_multi_comparison_viewer_payload(result)
    assert payload_default["schema_version"] == 1
    assert payload_default["mode"] == "comparison"
    assert len(payload_default["runs"]) == len(result.runs)
    assert payload_default["active_pair"] == [
        payload_default["runs"][0]["id"],
        payload_default["runs"][1]["id"],
    ]
    assert payload_default["max_tick"] == max(
        payload_default["runs"][0]["max_tick"], payload_default["runs"][1]["max_tick"]
    )
    # Metadata (banking_mode, fairness_weight, fairness_exponent) flows from ComparisonRun into run["meta"].
    fair_entries = [r for r in payload_default["runs"] if r.get("meta", {}).get("fairness_weight") is not None]
    assert len(fair_entries) == 4
    assert {e["meta"]["fairness_weight"] for e in fair_entries} == {0.25, 1.5}
    assert all(e["meta"]["fairness_exponent"] == 1.5 for e in fair_entries)
    assert {r["meta"]["banking_mode"] for r in payload_default["runs"]} == {"unbanded", "balanced_bands"}

    # default_pair by index and by label/id
    by_idx = build_multi_comparison_viewer_payload(result, default_pair=(0, 3))
    assert by_idx["active_pair"] == [by_idx["runs"][0]["id"], by_idx["runs"][3]["id"]]
    assert by_idx["max_tick"] == max(by_idx["runs"][0]["max_tick"], by_idx["runs"][3]["max_tick"])

    target_label_a = payload_default["runs"][2]["label"]
    target_id_b = payload_default["runs"][5]["id"]
    by_name = build_multi_comparison_viewer_payload(result, default_pair=(target_label_a, target_id_b))
    assert by_name["active_pair"] == [by_name["runs"][2]["id"], target_id_b]

    # Accepts sequences of labeled EventLogs (and bare EventLogs) with duplicate label disambiguation.
    log1 = simulate(reqs, num_floors=10, num_elevators=2, dispatcher="round_robin")
    log2 = simulate(reqs, num_floors=10, num_elevators=2, dispatcher="nearest_car")
    log3 = simulate(reqs, num_floors=10, num_elevators=2, dispatcher="cost_based")
    labeled_payload = build_multi_comparison_viewer_payload(
        [("Same", log1), ("Same", log2), ("Cost </script><script>x()</script>", log3)],
        default_pair=(0, 2),
    )
    assert [r["label"] for r in labeled_payload["runs"]] == [
        "Same",
        "Same (2)",
        "Cost </script><script>x()</script>",
    ]
    assert len({r["id"] for r in labeled_payload["runs"]}) == 3

    bare_payload = build_multi_comparison_viewer_payload([log1, log2, log3])
    assert len(bare_payload["runs"]) == 3
    assert bare_payload["active_pair"] == [bare_payload["runs"][0]["id"], bare_payload["runs"][1]["id"]]

    # Self-contained offline HTML + write_multi_comparison_viewer_html round-trip & XSS escaping.
    html = render_multi_comparison_viewer_html(result, default_pair=(0, 3))
    written = write_multi_comparison_viewer_html(result, tmp_path / "multi_cmp.html", default_pair=(0, 3))
    assert written.read_text(encoding="utf-8") == html

    assert not re.search(r"<script[^>]+src=", html, re.IGNORECASE)
    assert not re.search(r"<link[^>]+href=", html, re.IGNORECASE)
    assert not re.search(r'<script[^>]+type=["\']module["\']', html, re.IGNORECASE)
    urls = re.findall(r"https?://[^\s'\"<>)]+", html)
    assert [u for u in urls if u != "http://www.w3.org/1999/xhtml"] == []

    for elem_id in (
        'id="select-run-a"',
        'id="select-run-b"',
        'id="btn-swap-runs"',
        'id="meta-fairness-pill"',
        'id="meta-idle"',
        'id="meta-banking"',
        'id="meta-dwell"',
        'id="meta-rejected-pill"',
        'id="perpetual-badge"',
    ):
        assert elem_id in html, f"Missing expected multi-comparison element {elem_id}"

    extracted = extract_viewer_payload(html)
    assert extracted == json.loads(json.dumps(by_idx))

    xss_html = render_multi_comparison_viewer_html(
        [("Safe A", log1), ("Evil </script><script>bad()</script>", log2), ("Run C", log3)],
        title="Multi </title><script>evil()</script>",
    )
    assert "<script>bad()</script>" not in xss_html
    assert "<script>evil()</script>" not in xss_html
    assert extract_viewer_payload(xss_html)["runs"][1]["label"] == "Evil </script><script>bad()</script>"


def test_multi_comparison_validation_and_zero_passenger_mismatched_layouts() -> None:
    empty_log = simulate([], num_floors=6, num_elevators=1)
    bad_only_log = simulate(
        [(-1, "neg", 1, 4), (0, "same", 2, 2)],
        num_floors=6,
        num_elevators=1,
    )
    banded_served = build_banking_served_floors("balanced_bands", num_floors=20, num_elevators=4, num_banks=2)
    assert banded_served is not None
    tall_banded = simulate(
        [Request(0, "p1", 1, 18), Request(1, "cross", 3, 18)],
        num_floors=20,
        num_elevators=4,
        served_floors=banded_served,
    )
    tall_unbanded = simulate(
        [Request(0, "p1", 1, 18), Request(1, "cross", 3, 18)],
        num_floors=20,
        num_elevators=4,
        served_floors=None,
    )

    # 0-passenger + all-invalid + mismatched-layout multi-run bundle works cleanly.
    payload = build_multi_comparison_viewer_payload(
        [
            ("Empty", empty_log),
            ("All Invalid", bad_only_log),
            ("Tall Banded", tall_banded),
            ("Tall Unbanded", tall_unbanded),
        ],
        default_pair=("Empty", "Tall Banded"),
    )
    assert len(payload["runs"]) == 4
    assert payload["runs"][0]["max_tick"] == 0
    assert len(payload["runs"][1]["event_log"]["rejected"]) == 2
    assert len(payload["runs"][2]["event_log"]["rejected"]) == 1  # cross-zone rejected
    assert len(payload["runs"][2]["building_layout"]["banks"]) == 2
    assert len(payload["runs"][3]["building_layout"]["banks"]) == 1
    assert payload["active_pair"] == ["Empty", "Tall_Banded"]

    html = render_multi_comparison_viewer_html(
        [("Empty", empty_log), ("All Invalid", bad_only_log), ("Tall Banded", tall_banded)]
    )
    assert extract_viewer_payload(html)["runs"][1]["event_log"]["rejected"][0]["reason"]

    # Validation errors
    with pytest.raises(ValueError, match="at least 2 runs"):
        build_multi_comparison_viewer_payload([("Only One", empty_log)])
    with pytest.raises(TypeError, match="runs must be"):
        build_multi_comparison_viewer_payload("not-a-sequence")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="runs\\[1\\]"):
        build_multi_comparison_viewer_payload([empty_log, 123])  # type: ignore[list-item]
    with pytest.raises(ValueError, match="out of range"):
        build_multi_comparison_viewer_payload([empty_log, bad_only_log], default_pair=(0, 5))
    with pytest.raises(ValueError, match="did not match"):
        build_multi_comparison_viewer_payload([empty_log, bad_only_log], default_pair=("Empty", "nope"))
    with pytest.raises(ValueError, match="bool"):
        build_multi_comparison_viewer_payload([empty_log, bad_only_log], default_pair=(True, 1))
    with pytest.raises(ValueError, match="2-element"):
        build_multi_comparison_viewer_payload([empty_log, bad_only_log], default_pair=(0,))  # type: ignore[arg-type]

    no_ticks = EventLog(
        config=empty_log.config,
        dispatcher_name="rr",
        idle_policy_name="stay",
        ticks=(),
        events=(),
        rejected=(),
    )
    with pytest.raises(ValueError, match="at least one tick"):
        build_multi_comparison_viewer_payload([("Valid", empty_log), ("EmptyTicks", no_ticks)])


def test_viewer_js_and_analytics_js_pass_node_syntax_check() -> None:
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node executable not available")
    assets_dir = Path(__file__).resolve().parent.parent / "elevator_bus" / "viewer_assets"
    for filename in ("analytics.js", "viewer.js"):
        proc = subprocess.run(
            [node_bin, "--check", str(assets_dir / filename)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"node --check failed for {filename}: {proc.stderr}"


def test_viewer_runtime_hot_reload_disposal_selector_live_streaming_and_topbar_in_node() -> None:
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node executable not available")

    assets_dir = Path(__file__).resolve().parent.parent / "elevator_bus" / "viewer_assets"

    # 1) Single payloads (one with fairness + banking + dwell + 0 rejected; one with rejected rows)
    reqs = [Request(0, "p1", 1, 8), Request(1, "p2", 1, 10), Request(3, "p3", 9, 1)]
    single_clean_log = simulate(
        reqs,
        num_floors=12,
        num_elevators=6,
        capacity=4,
        door_open_ticks=1,
        transfer_ticks_per_passenger=2,
        door_close_ticks=1,
        dispatcher="fair_cost",
        idle_policy="adaptive",
    )
    single_clean_payload = build_viewer_payload(
        single_clean_log,
        banking_mode="balanced_bands",
        fairness_weight=0.5,
        fairness_exponent=1.5,
    )

    banded_served = build_banking_served_floors("equal_bands", num_floors=12, num_elevators=6, num_banks=2)
    single_rejected_log = simulate(
        [Request(0, "p1", 1, 5), Request(1, "cross", 3, 11), (-1, "bad_t", 1, 4)],
        num_floors=12,
        num_elevators=6,
        capacity=4,
        served_floors=banded_served,
    )
    single_rejected_payload = build_viewer_payload(single_rejected_log, banking_mode="equal_bands")

    # Plain payloads WITHOUT explicit meta.banking_mode to exercise inferBankingMode() fallback
    single_plain_unbanded = build_viewer_payload(single_clean_log)
    single_plain_express_multi = build_viewer_payload(single_rejected_log)
    single_plain_express_one = copy.deepcopy(single_plain_unbanded)
    single_plain_express_one["building_layout"]["banks"][0]["is_express"] = True

    # 2) Multi-run comparison payload (3 runs from ComparisonResult with fairness & banking metadata)
    cmp_res = run_comparison(
        reqs,
        config=SimulationConfig(
            num_floors=12,
            num_elevators=4,
            capacity=4,
            timing=TimingConfig(door_open_ticks=1, transfer_ticks_per_passenger=1, door_close_ticks=1),
        ),
        dispatchers=["round_robin", "fair_cost"],
        fairness_weights=[0.25, 2.0],
        fairness_exponent=1.5,
        banking_modes=["unbanded"],
    )
    multi_cmp_payload = build_multi_comparison_viewer_payload(cmp_res, default_pair=(0, 1))

    # 3) Real SimulationSession live tick streams (Single and Comparison) > sliding window size (20)
    live_cfg = SimulationConfig(num_floors=10, num_elevators=4, capacity=4)
    sess_single = SimulationSession(live_cfg, create_dispatcher("fair_cost"), create_idle_policy("adaptive"))
    live_single_init = {
        "mode": "single",
        "event_log": {
            "config": live_cfg.to_dict(),
            "dispatcher": "fair_cost",
            "idle_policy": "adaptive",
            "ticks": [],
            "events": [],
            "rejected": [],
        },
        "building_layout": compute_building_layout(4, 10).to_dict(),
        "meta": {"banking_mode": "unbanded", "fairness_weight": 1.0},
        "window_ticks": 20,
    }
    live_single_frames = []
    for t in range(36):
        batch = []
        if t % 3 == 0:
            src = 1 if (t // 3) % 2 == 0 else 8
            dst = 9 if src == 1 else 1
            batch.append(Request(t, f"lp_{t}", src, dst))
        if t == 10:
            batch.append((-1, "bad_live_row", 1, 5))
        live_single_frames.append(sess_single.step(batch).to_dict())

    live_single_extra_frames = []
    for t in range(36, 42):
        batch = []
        if t % 3 == 0:
            src = 1 if (t // 3) % 2 == 0 else 8
            dst = 9 if src == 1 else 1
            batch.append(Request(t, f"lp_{t}", src, dst))
        live_single_extra_frames.append(sess_single.step(batch).to_dict())

    sess_a = SimulationSession(live_cfg, create_dispatcher("round_robin"), create_idle_policy("stay"))
    sess_b = SimulationSession(live_cfg, create_dispatcher("nearest_car"), create_idle_policy("stay"))
    live_cmp_init = {
        "mode": "comparison",
        "window_ticks": 20,
        "runs": [
            {
                "id": "rr",
                "label": "round_robin",
                "event_log": {
                    "config": live_cfg.to_dict(),
                    "dispatcher": "round_robin",
                    "idle_policy": "stay",
                    "ticks": [],
                    "events": [],
                    "rejected": [],
                },
                "building_layout": compute_building_layout(4, 10).to_dict(),
                "meta": {"banking_mode": "unbanded"},
            },
            {
                "id": "nc",
                "label": "nearest_car",
                "event_log": {
                    "config": live_cfg.to_dict(),
                    "dispatcher": "nearest_car",
                    "idle_policy": "stay",
                    "ticks": [],
                    "events": [],
                    "rejected": [],
                },
                "building_layout": compute_building_layout(4, 10).to_dict(),
                "meta": {"banking_mode": "unbanded"},
            },
        ],
    }
    live_cmp_frames = []
    for t in range(30):
        batch = [Request(t, f"cp_{t}", 1, 7)] if t % 3 == 0 else []
        batch_a = list(batch)
        batch_b = list(batch)
        if t == 18:
            # Extra request on session B after mid-stream swap so A & B request totals diverge
            batch_b.append(Request(t, "cp_b_only_18", 1, 4))
        if t == 20:
            # Post-swap rejected row only on session A to prove frame routing follows swapped liveSlot/id
            batch_a.append((-1, "bad_cmp_a_20", 1, 5))
        live_cmp_frames.append({"a": sess_a.step(batch_a).to_dict(), "b": sess_b.step(batch_b).to_dict()})

    # Burst frame with 8 simultaneous arrivals for fixed paxCapacity overflow clamping check
    sess_burst = SimulationSession(live_cfg, create_dispatcher("fair_cost"), create_idle_policy("stay"))
    live_burst_frame = sess_burst.step(
        [Request(0, f"burst_{k}", 1, 8) for k in range(8)]
    ).to_dict()

    fixture = {
        "singleClean": single_clean_payload,
        "singleRejected": single_rejected_payload,
        "singlePlainUnbanded": single_plain_unbanded,
        "singlePlainExpressMulti": single_plain_express_multi,
        "singlePlainExpressOne": single_plain_express_one,
        "multiCmp": multi_cmp_payload,
        "liveSingleInit": live_single_init,
        "liveSingleFrames": live_single_frames,
        "liveSingleExtraFrames": live_single_extra_frames,
        "liveCmpInit": live_cmp_init,
        "liveCmpFrames": live_cmp_frames,
        "liveBurstFrame": live_burst_frame,
    }

    harness_js = r"""
const fs = require("fs");
const assert = require("assert");
const fixture = JSON.parse(fs.readFileSync(0, "utf8"));

// Minimal DOM & Canvas2D mock with listener leak tracking
const elementsById = new Map();
let activeWindowListeners = 0;

function makeClassList(initial = "") {
  const set = new Set(String(initial).split(/\s+/).filter(Boolean));
  return {
    add: (...cls) => cls.forEach((c) => set.add(c)),
    remove: (...cls) => cls.forEach((c) => set.delete(c)),
    toggle: (c, force) => {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    },
    contains: (c) => set.has(c),
    toString: () => Array.from(set).join(" "),
  };
}

function makeCtx2d() {
  const noop = () => {};
  return {
    texts: [],
    rects: [],
    strokes: [],
    _curPath: null,
    save: noop, restore: noop, scale: noop,
    clearRect() { this.texts = []; this.rects = []; this.strokes = []; this._curPath = null; },
    beginPath() { this._curPath = []; },
    closePath: noop,
    moveTo(x, y) { if (!this._curPath) this._curPath = []; this._curPath.push({ x, y }); },
    lineTo(x, y) { if (!this._curPath) this._curPath = []; this._curPath.push({ x, y }); },
    arc: noop, fill: noop,
    stroke() { if (this._curPath && this._curPath.length > 0) this.strokes.push(this._curPath.slice()); },
    fillRect(x, y, w, h) { this.rects.push({ x, y, w, h }); },
    strokeRect: noop,
    fillText(text, x, y) { this.texts.push({ text: String(text), x, y }); },
    roundRect: noop, setLineDash: noop,
    measureText: (s) => ({ width: String(s).length * 8 }),
  };
}

function countListeners(el) {
  if (!el || !el.listeners) return 0;
  let total = 0;
  for (const set of el.listeners.values()) total += set.size;
  return total;
}

function makeElement(tag, id = null, cls = "") {
  const el = {
    tagName: String(tag).toUpperCase(),
    _id: null,
    classList: makeClassList(cls),
    dataset: {},
    style: {},
    children: [],
    parentNode: null,
    _textContent: "",
    title: "",
    value: "",
    min: "0",
    max: "0",
    step: "0.05",
    disabled: false,
    clientWidth: 420,
    clientHeight: 280,
    width: 420,
    height: 280,
    offsetParent: {},
    offsetWidth: 160,
    offsetHeight: 30,
    listeners: new Map(),
    get id() { return this._id; },
    set id(v) {
      if (this._id && elementsById.get(this._id) === this) elementsById.delete(this._id);
      this._id = v;
      if (v) elementsById.set(v, this);
    },
    get className() { return this.classList.toString(); },
    set className(v) { this.classList = makeClassList(v); },
    get textContent() { return this._textContent; },
    set textContent(v) {
      this._textContent = String(v);
      if (v === "") {
        for (const ch of this.children) {
          unregisterSubtree(ch);
          ch.parentNode = null;
        }
        this.children = [];
      }
    },
    setAttribute(k, v) {
      if (k === "id") this.id = v;
      else if (k === "class") this.className = v;
      else this[k] = v;
    },
    appendChild(child) {
      if (child && child._isFragment) {
        for (const c of child.children) this.appendChild(c);
        return child;
      }
      if (typeof child === "string") child = { tagName: "#TEXT", textContent: child, children: [] };
      if (child) {
        child.parentNode = this;
        this.children.push(child);
        registerSubtree(child);
      }
      return child;
    },
    append(...nodes) {
      for (const n of nodes) this.appendChild(n);
    },
    addEventListener(type, fn) {
      if (!this.listeners.has(type)) this.listeners.set(type, new Set());
      this.listeners.get(type).add(fn);
    },
    removeEventListener(type, fn) {
      if (this.listeners.has(type)) this.listeners.get(type).delete(fn);
    },
    dispatchEvent(ev) {
      const set = this.listeners.get(ev.type);
      if (set) for (const fn of Array.from(set)) fn(ev);
    },
    click() { this.dispatchEvent({ type: "click", stopPropagation() {} }); },
    _ctx2d: null,
    getContext() {
      if (!this._ctx2d) this._ctx2d = makeCtx2d();
      return this._ctx2d;
    },
    getBoundingClientRect() { return { left: 0, top: 0, width: this.clientWidth, height: this.clientHeight }; },
    querySelector(sel) { return querySubtree(this, sel)[0] || null; },
    querySelectorAll(sel) { return querySubtree(this, sel); },
  };
  if (id) el.id = id;
  return el;
}

function registerSubtree(node) {
  if (!node || typeof node !== "object") return;
  if (node._id) elementsById.set(node._id, node);
  if (Array.isArray(node.children)) node.children.forEach(registerSubtree);
}

function unregisterSubtree(node) {
  if (!node || typeof node !== "object") return;
  if (node._id && elementsById.get(node._id) === node) elementsById.delete(node._id);
  if (Array.isArray(node.children)) node.children.forEach(unregisterSubtree);
}

function querySubtree(root, sel) {
  const out = [];
  const walk = (n) => {
    if (!n || typeof n !== "object") return;
    if (sel === "#view-switcher .view-tab" && n.classList && n.classList.contains("view-tab")) out.push(n);
    else if (sel === ".hud-card" && n.classList && n.classList.contains("hud-card")) out.push(n);
    else if (sel === "#floor-rail .rail-title" && n.classList && n.classList.contains("rail-title")) out.push(n);
    else if (sel === ".meta-pills" && n.classList && n.classList.contains("meta-pills")) out.push(n);
    if (Array.isArray(n.children)) n.children.forEach(walk);
  };
  walk(root);
  return out;
}

// Seed initial single-mode DOM matching viewer.py
const docRoot = makeElement("div", "root");
const appEl = makeElement("div", "app");
appEl.dataset.viewMode = "split";
appEl.dataset.viewerMode = "single";
docRoot.appendChild(appEl);

const topbar = makeElement("header", "topbar");
topbar.append(
  makeElement("span", "brand-mode-tag", "brand-tag"),
  makeElement("div", "meta-pills", "meta-pills"),
  makeElement("div", "bank-pills", "bank-pills")
);
const metaPills = elementsById.get("meta-pills");
for (const [id, cls] of [
  ["meta-dispatcher", ""], ["meta-idle", ""], ["meta-banking", ""],
  ["meta-building", ""], ["meta-dwell", ""],
]) metaPills.appendChild(makeElement("span", id, cls));
const rejPill = makeElement("span", "meta-rejected-pill", "pill pill-rejected collapsed");
rejPill.appendChild(makeElement("span", "meta-rejected"));
metaPills.appendChild(rejPill);
const perpBadge = makeElement("span", "perpetual-badge", "pill pill-live collapsed");
perpBadge.appendChild(makeElement("span", "perpetual-counter-text"));
metaPills.appendChild(perpBadge);

const viewSwitcher = makeElement("div", "view-switcher");
for (const m of ["3d", "split", "dashboard"]) {
  const b = makeElement("button", `btn-view-${m}`, "view-tab");
  b.dataset.viewMode = m;
  viewSwitcher.appendChild(b);
}
topbar.appendChild(viewSwitcher);
for (const id of ["btn-toggle-controls", "btn-dest-mode", "btn-morph", "btn-toggle-ortho", "btn-cutaway"]) {
  topbar.appendChild(makeElement("button", id, "btn"));
}
appEl.appendChild(topbar);

const rail = makeElement("aside", "floor-rail");
rail.append(makeElement("div", null, "rail-title"), makeElement("canvas", "floor-heat-canvas"), makeElement("div", "floor-hover-tip"));
appEl.appendChild(rail);

const stage = makeElement("main", "stage");
stage.append(
  makeElement("div", "viewport"),
  makeElement("div", "webgl-fallback", "collapsed"),
  makeElement("div", "selected-car-pill"),
  makeElement("span", "selected-car-text"),
  makeElement("span", "selected-car-stops", "collapsed"),
  makeElement("button", "btn-follow-car"),
  makeElement("button", "btn-clear-car")
);
appEl.appendChild(stage);

const sidebar = makeElement("aside", "hud-sidebar");
const card1 = makeElement("section", null, "hud-card");
card1.append(makeElement("button", "btn-add-pin"), makeElement("div", "preset-pins"), makeElement("div", "custom-pins", "collapsed"));
const card2 = makeElement("section", null, "hud-card");
card2.append(makeElement("span", "roster-title"), makeElement("span", "roster-hint"), makeElement("div", "bank-list"), makeElement("div", "car-roster"));
const card3 = makeElement("section", null, "hud-card");
card3.append(makeElement("button", "btn-toggle-legend"), makeElement("div", "legend-body"));
sidebar.append(card1, card2, card3, makeElement("div", "stage-hint"));
appEl.appendChild(sidebar);

const ws = makeElement("section", "analytics-workspace");
const kpiStrip = makeElement("section", "kpi-strip");
for (const id of [
  "kpi-avg-wait", "kpi-p95-wait", "kpi-max-wait", "kpi-avg-total", "kpi-p95-total",
  "kpi-done", "kpi-done-pct", "kpi-queue", "kpi-riding", "kpi-missed", "kpi-idle",
]) kpiStrip.appendChild(makeElement("span", id));
ws.appendChild(kpiStrip);
for (const id of [
  "matrix-canvas", "ts-canvas", "hist-canvas", "trend-canvas", "ts-sub",
  "tab-wait", "tab-total", "split-tab-banks", "split-tab-worst",
  "bank-table-body", "worst-table-body",
]) ws.appendChild(makeElement(id.includes("canvas") ? "canvas" : "div", id));
appEl.appendChild(ws);

const footer = makeElement("footer", "hud-playback");
for (const id of [
  "btn-step-back", "btn-play", "btn-step-fwd", "scrubber", "tick-readout",
  "speed-select", "count-waiting", "count-onboard", "count-delivered", "fps-chip",
]) footer.appendChild(makeElement("div", id));
appEl.appendChild(footer);

docRoot.append(makeElement("div", "analytics-hover-tip"), makeElement("div", "pax-hover-tip"));
const dataScript = makeElement("script", "elevator-bus-data");
dataScript.textContent = JSON.stringify(fixture.singleClean);
docRoot.appendChild(dataScript);

global.document = {
  readyState: "complete",
  getElementById: (id) => elementsById.get(id) || null,
  querySelector: (sel) => querySubtree(docRoot, sel)[0] || null,
  querySelectorAll: (sel) => querySubtree(docRoot, sel),
  createElement: (tag) => makeElement(tag),
  createTextNode: (txt) => ({ tagName: "#TEXT", textContent: String(txt), children: [] }),
  createDocumentFragment: () => ({ _isFragment: true, children: [], appendChild(c) { this.children.push(c); return c; } }),
  addEventListener: () => {},
};

const winListeners = new Map();
global.window = {
  devicePixelRatio: 1,
  innerWidth: 1280,
  innerHeight: 800,
  addEventListener(type, fn) {
    if (!winListeners.has(type)) winListeners.set(type, new Set());
    if (!winListeners.get(type).has(fn)) {
      winListeners.get(type).add(fn);
      activeWindowListeners++;
    }
  },
  removeEventListener(type, fn) {
    if (winListeners.has(type) && winListeners.get(type).delete(fn)) {
      activeWindowListeners--;
    }
  },
};

// Track EVERY Three.js Geometry, Material, Texture, and InstancedMesh created & disposed!
const stats = {
  geoCreated: 0, geoDisposed: 0,
  matCreated: 0, matDisposed: 0,
  texCreated: 0, texDisposed: 0,
  instCreated: 0, instDisposed: 0,
  sceneChildrenAdded: 0,
  renderCalls: 0,
  lastRenderedCam: null,
  controlsRef: null,
  paxBodyMeshes: [],
};

class Vec3 {
  constructor(x = 0, y = 0, z = 0) { this.x = x; this.y = y; this.z = z; }
  set(x, y, z) { this.x = x; this.y = y; this.z = z; return this; }
  copy(v) { this.x = v.x; this.y = v.y; this.z = v.z; return this; }
  clone() { return new Vec3(this.x, this.y, this.z); }
  normalize() { const l = Math.hypot(this.x, this.y, this.z) || 1; this.x /= l; this.y /= l; this.z /= l; return this; }
  addScaledVector(v, s) { this.x += v.x * s; this.y += v.y * s; this.z += v.z * s; return this; }
  lerp(v, t) { this.x += (v.x - this.x) * t; this.y += (v.y - this.y) * t; this.z += (v.z - this.z) * t; return this; }
  lerpVectors(a, b, t) { this.x = a.x + (b.x - a.x) * t; this.y = a.y + (b.y - a.y) * t; this.z = a.z + (b.z - a.z) * t; return this; }
}
class Color {
  constructor(v) { this._v = v || 0; }
  copy(c) { this._v = c._v; return this; }
  set(v) { this._v = v; return this; }
  setHex(h) { this._v = h; return this; }
  lerp() { return this; }
  getHexString() { return "38bdf8"; }
}
class Object3D {
  constructor() {
    this.position = new Vec3();
    this.rotation = new Vec3();
    this.scale = new Vec3(1, 1, 1);
    this.matrix = {};
    this.children = [];
    this.visible = true;
  }
  add(...objs) {
    for (const o of objs) {
      this.children.push(o);
      if (this._isScene) stats.sceneChildrenAdded++;
    }
  }
  remove(o) { this.children = this.children.filter((c) => c !== o); }
  clear() { this.children = []; }
  updateMatrix() {}
  traverse(fn) { fn(this); for (const c of this.children) if (c && c.traverse) c.traverse(fn); }
}
class Geometry {
  constructor(kind = "geo") { this._kind = kind; this._disposed = false; stats.geoCreated++; }
  dispose() { if (!this._disposed) { this._disposed = true; stats.geoDisposed++; } }
}
class CylinderGeometry extends Geometry { constructor() { super("cylinder"); } }
class SphereGeometry extends Geometry { constructor() { super("sphere"); } }
class Material {
  constructor(opts = {}) { Object.assign(this, opts); this._disposed = false; stats.matCreated++; }
  dispose() { if (!this._disposed) { this._disposed = true; stats.matDisposed++; } }
}
class CanvasTexture {
  constructor() { this._disposed = false; stats.texCreated++; }
  dispose() { if (!this._disposed) { this._disposed = true; stats.texDisposed++; } }
}
class Mesh extends Object3D {
  constructor(geometry, material) { super(); this.geometry = geometry; this.material = material; }
}
class Sprite extends Object3D {
  constructor(material) { super(); this.material = material; }
}
class InstancedMesh extends Mesh {
  constructor(geometry, material, count) {
    super(geometry, material);
    this.isInstancedMesh = true;
    this._capacity = count;
    this.count = count;
    this.instanceMatrix = { needsUpdate: false };
    this.instanceColor = { needsUpdate: false };
    this._disposed = false;
    stats.instCreated++;
    if (geometry && geometry._kind === "cylinder") {
      stats.paxBodyMeshes.push(this);
    }
  }
  setMatrixAt(idx) {
    assert(idx >= 0 && idx < this._capacity, `InstancedMesh.setMatrixAt OOB: ${idx} >= ${this._capacity}`);
  }
  setColorAt(idx) {
    assert(idx >= 0 && idx < this._capacity, `InstancedMesh.setColorAt OOB: ${idx} >= ${this._capacity}`);
  }
  computeBoundingSphere() {}
  dispose() { if (!this._disposed) { this._disposed = true; stats.instDisposed++; } }
}
class Scene extends Object3D { constructor() { super(); this._isScene = true; } }
class Camera extends Object3D {
  constructor() { super(); this.fov = 40; this.aspect = 1.3; this.top = 50; this.zoom = 1; }
  updateProjectionMatrix() {}
}
class PerspectiveCamera extends Camera {
  constructor() { super(); this.isPerspectiveCamera = true; this.isOrthographicCamera = false; }
}
class OrthographicCamera extends Camera {
  constructor() { super(); this.isPerspectiveCamera = false; this.isOrthographicCamera = true; }
}

global.THREE = {
  Color, Vector2: Vec3, Vector3: Vec3, Object3D, Group: Object3D, Scene,
  HemisphereLight: Object3D, DirectionalLight: Object3D,
  PerspectiveCamera, OrthographicCamera,
  BoxGeometry: Geometry, ConeGeometry: Geometry, CylinderGeometry, SphereGeometry,
  MeshBasicMaterial: Material, MeshStandardMaterial: Material, SpriteMaterial: Material,
  CanvasTexture, Mesh, Sprite, InstancedMesh,
  Raycaster: class { setFromCamera() {} intersectObjects() { return []; } },
  WebGLRenderer: class {
    constructor() {
      this.domElement = makeElement("canvas");
      this.shadowMap = { enabled: true };
      this.info = { render: { calls: 12 } };
    }
    setPixelRatio() {}
    setSize() {}
    render(_sc, cam) { stats.renderCalls++; stats.lastRenderedCam = cam; }
    dispose() {}
  },
  SRGBColorSpace: "srgb",
  MOUSE: { PAN: 0, DOLLY: 1, ROTATE: 2 },
  MathUtils: { degToRad: (d) => (d * Math.PI) / 180 },
};
global.OrbitControls = class {
  constructor(obj) { this.object = obj; this.target = new Vec3(); this.mouseButtons = {}; stats.controlsRef = this; }
  addEventListener() {}
  update() {}
  dispose() {}
};

// Load analytics.js and viewer.js directly
const analyticsSrc = fs.readFileSync(process.argv[1], "utf8");
const viewerSrc = fs.readFileSync(process.argv[2], "utf8");
eval(analyticsSrc);
eval(viewerSrc);

const viewer = window.ElevatorBusViewer;
assert(viewer && typeof viewer.loadPayload === "function", "missing loadPayload");
assert(typeof viewer.resetLive === "function", "missing resetLive");
assert(typeof viewer.appendLiveTick === "function", "missing appendLiveTick");
assert(typeof viewer.setComparisonPair === "function", "missing setComparisonPair");

// 1) Initial single load: check topbar metadata & hidden rejected pill
assert.strictEqual(viewer.getState().mode, "single");
assert(elementsById.get("meta-dispatcher").textContent.includes("λ=0.5"), "dispatcher should show λ=0.5");
assert(elementsById.get("meta-dispatcher").textContent.includes("α=1.5"), "dispatcher should show α=1.5");
assert.strictEqual(elementsById.get("meta-idle").textContent, "adaptive");
assert.strictEqual(elementsById.get("meta-banking").textContent, "balanced_bands");
assert.strictEqual(elementsById.get("meta-dwell").textContent, "1/2/1t");
assert(elementsById.get("meta-rejected-pill").classList.contains("collapsed"), "rejected pill hidden when 0");

const listenersAfterInit = activeWindowListeners;
const createdBeforeReload1 = { ...stats };

// 2) Hot-reload single payload with rejected rows; verify viewMode/morph/projection preserved & old resources disposed
assert.strictEqual(stats.lastRenderedCam.isPerspectiveCamera, true, "starts in perspective camera");
// Flip isOrtho on a same-bounds reload with preserveCameraPose: true -> activeCam & controls.object must switch to orthoCam
viewer.loadPayload(fixture.singleClean, { preserveCameraPose: true, isOrtho: true });
assert.strictEqual(viewer.getState().isOrtho, true, "same-bounds reload flipped state.isOrtho to true");
assert.strictEqual(stats.lastRenderedCam.isOrthographicCamera, true, "activeCam switched to orthoCam on same-bounds reload");
assert.strictEqual(stats.controlsRef.object.isOrthographicCamera, true, "controls.object switched to orthoCam on same-bounds reload");

// Subsequent loadPayload WITHOUT options.isOrtho must preserve state.isOrtho === true automatically
viewer.loadPayload(fixture.singlePlainUnbanded);
assert.strictEqual(viewer.getState().isOrtho, true, "isOrtho preserved automatically when opts.isOrtho omitted");
assert.strictEqual(stats.lastRenderedCam.isOrthographicCamera, true, "activeCam stays orthoCam when opts.isOrtho omitted");

// Banking-mode fallback inference when meta.banking_mode is absent
assert.strictEqual(elementsById.get("meta-banking").textContent, "unbanded", "fallback infers unbanded for 1 non-express bank");
viewer.loadPayload(fixture.singlePlainExpressMulti);
assert.strictEqual(elementsById.get("meta-banking").textContent, "express (2 banks)", "fallback infers express (2 banks)");
viewer.loadPayload(fixture.singlePlainExpressOne);
assert.strictEqual(elementsById.get("meta-banking").textContent, "express (1 bank)", "fallback infers express (1 bank)");

const createdBeforeDashReload = { ...stats };
viewer.setViewMode("dashboard");
elementsById.get("btn-morph").click(); // flips targetMorph from 1.0 -> 0.0 on 6-car building
assert.strictEqual(viewer.getState().targetMorph, 0.0, "morph toggled to flat wall");
viewer.loadPayload(fixture.singleRejected);
assert.strictEqual(viewer.getState().viewMode, "dashboard", "viewMode preserved across loadPayload");
assert.strictEqual(viewer.getState().targetMorph, 0.0, "morph state preserved when new payload supports morph");
assert.strictEqual(viewer.getState().isOrtho, true, "camera projection preserved across dashboard reload");
assert.strictEqual(stats.geoDisposed, createdBeforeDashReload.geoCreated, "all previous geometries disposed");
assert.strictEqual(stats.matDisposed, createdBeforeDashReload.matCreated, "all previous materials disposed");
assert.strictEqual(stats.texDisposed, createdBeforeDashReload.texCreated, "all previous textures disposed");
assert.strictEqual(stats.instDisposed, createdBeforeDashReload.instCreated, "all previous InstancedMeshes disposed");
assert.strictEqual(activeWindowListeners, listenersAfterInit, "no leaked window listeners on reload");
assert(!elementsById.get("meta-rejected-pill").classList.contains("collapsed"), "rejected pill shown when > 0");
assert.strictEqual(elementsById.get("meta-rejected").textContent, "2 rows");
assert(elementsById.get("meta-rejected-pill").title.includes("2 rejected rows"), "rejected tooltip summarizes reasons");
assert.strictEqual(elementsById.get("meta-banking").textContent, "equal_bands");

// 3) Hot-swap Single -> Multi-run Comparison (3 runs) & test selector dropdowns + setComparisonPair + Swap A <-> B
viewer.setViewMode("split");
const createdBeforeCmp = { ...stats };
viewer.loadPayload(fixture.multiCmp);
assert.strictEqual(viewer.getState().mode, "comparison");
assert.strictEqual(viewer.getState().isOrtho, true, "ortho projection preserved into comparison mode");
assert.strictEqual(stats.lastRenderedCam.isOrthographicCamera, true, "comparison renders with orthoCam");
assert.strictEqual(viewer.getState().targetMorph, 1.0, "morph resets cleanly when new 4-car payload cannot morph");
assert.strictEqual(stats.geoDisposed, createdBeforeCmp.geoCreated, "single scene disposed when switching to comparison");
assert.strictEqual(stats.texDisposed, createdBeforeCmp.texCreated, "single textures disposed");
const selA = elementsById.get("select-run-a");
const selB = elementsById.get("select-run-b");
const btnSwap = elementsById.get("btn-swap-runs");
assert(!selA.classList.contains("collapsed"), "Run A dropdown visible for 3+ runs");
assert(!selB.classList.contains("collapsed"), "Run B dropdown visible for 3+ runs");
assert.strictEqual(selA.children.length, 3, "Run A dropdown has all 3 runs");
assert.strictEqual(selB.children.length, 3, "Run B dropdown has all 3 runs");
assert(!elementsById.get("meta-fairness-pill").classList.contains("collapsed"), "comparison fairness pill visible");
assert(elementsById.get("meta-fairness").textContent.includes("λ=0.25"));
assert.strictEqual(elementsById.get("meta-banking").textContent, "unbanded");
assert.strictEqual(elementsById.get("meta-dwell").textContent, "1/1/1t");

const cmpListenerBaseline = {
  selA: countListeners(selA),
  selB: countListeners(selB),
  btnSwap: countListeners(btnSwap),
  tsA: countListeners(elementsById.get("cmp-ts-a-canvas")),
  tsB: countListeners(elementsById.get("cmp-ts-b-canvas")),
  hist: countListeners(elementsById.get("cmp-hist-canvas")),
  trend: countListeners(elementsById.get("cmp-trend-canvas")),
};
assert(cmpListenerBaseline.selA >= 1 && cmpListenerBaseline.selB >= 1 && cmpListenerBaseline.btnSwap >= 1);

// Change Run B to run #2 via DOM <select> change event & verify disposal + topbar update
const createdBeforePair = { ...stats };
selB.value = fixture.multiCmp.runs[2].id;
selB.dispatchEvent({ type: "change" });
assert.deepStrictEqual(
  viewer.getState().activePair,
  [fixture.multiCmp.runs[0].id, fixture.multiCmp.runs[2].id],
  "Run B dropdown change updates activePair"
);
assert.strictEqual(stats.geoDisposed, createdBeforePair.geoCreated, "previous pair geometries disposed");
assert.strictEqual(stats.texDisposed, createdBeforePair.texCreated, "previous pair textures disposed");
assert(elementsById.get("meta-fairness").textContent.includes("λ=2"), "fairness pill updates on pair switch");

// Change Run A to run #1 via DOM <select> change event
selA.value = fixture.multiCmp.runs[1].id;
selA.dispatchEvent({ type: "change" });
assert.deepStrictEqual(
  viewer.getState().activePair,
  [fixture.multiCmp.runs[1].id, fixture.multiCmp.runs[2].id],
  "Run A dropdown change updates activePair"
);
assert(elementsById.get("meta-fairness").textContent.includes("λ=0.25"), "Run A fairness updates on #select-run-a change");

// Direct setComparisonPair flipping isOrtho true -> false on same-bounds pair must reframe activeCam & controls.object
const pairRes = viewer.setComparisonPair(fixture.multiCmp.runs[1].id, fixture.multiCmp.runs[2].id, { isOrtho: false });
assert.strictEqual(pairRes.runIdA, fixture.multiCmp.runs[1].id);
assert.strictEqual(pairRes.runIdB, fixture.multiCmp.runs[2].id);
assert.strictEqual(viewer.getState().isOrtho, false, "setComparisonPair flipped isOrtho to false");
assert.strictEqual(stats.lastRenderedCam.isPerspectiveCamera, true, "setComparisonPair switched activeCam to perspCam");
assert.strictEqual(stats.controlsRef.object.isPerspectiveCamera, true, "setComparisonPair switched controls.object to perspCam");

// Repeated swaps must NOT leak DOM mode listeners or analytics canvas listeners
for (let s = 0; s < 3; s++) {
  btnSwap.click();
}
assert.deepStrictEqual(
  viewer.getState().activePair,
  [fixture.multiCmp.runs[2].id, fixture.multiCmp.runs[1].id],
  "Swap button swaps Run A and Run B"
);
assert.strictEqual(countListeners(selA), cmpListenerBaseline.selA, "no leaked listeners on #select-run-a");
assert.strictEqual(countListeners(selB), cmpListenerBaseline.selB, "no leaked listeners on #select-run-b");
assert.strictEqual(countListeners(btnSwap), cmpListenerBaseline.btnSwap, "no leaked listeners on #btn-swap-runs");
assert.strictEqual(countListeners(elementsById.get("cmp-ts-a-canvas")), cmpListenerBaseline.tsA, "no leaked listeners on cmp-ts-a-canvas");
assert.strictEqual(countListeners(elementsById.get("cmp-ts-b-canvas")), cmpListenerBaseline.tsB, "no leaked listeners on cmp-ts-b-canvas");
assert.strictEqual(countListeners(elementsById.get("cmp-hist-canvas")), cmpListenerBaseline.hist, "no leaked listeners on cmp-hist-canvas");
assert.strictEqual(countListeners(elementsById.get("cmp-trend-canvas")), cmpListenerBaseline.trend, "no leaked listeners on cmp-trend-canvas");

// 2-run comparison hides dropdowns, keeps static pills + swap button, and shows comparison rejected pill when > 0
const twoRunCmp = {
  schema_version: 1,
  mode: "comparison",
  max_tick: Math.max(fixture.singleClean.event_log.ticks.length - 1, fixture.singleRejected.event_log.ticks.length - 1),
  runs: [
    { id: "a", label: "Clean A", ...fixture.singleClean, max_tick: fixture.singleClean.event_log.ticks.length - 1 },
    { id: "b", label: "Rej B", ...fixture.singleRejected, max_tick: fixture.singleRejected.event_log.ticks.length - 1 },
  ],
};
viewer.loadPayload(twoRunCmp);
assert(elementsById.get("select-run-a").classList.contains("collapsed"), "dropdown hidden for 2-run comparison");
assert(!elementsById.get("meta-run-a").classList.contains("collapsed"), "static label shown for 2-run comparison");
assert(!elementsById.get("meta-rejected-pill").classList.contains("collapsed"), "comparison rejected pill visible");
assert.strictEqual(elementsById.get("meta-rejected").textContent, "A:0 · B:2");
assert.strictEqual(elementsById.get("meta-banking").textContent, "balanced_bands vs equal_bands");
assert.strictEqual(elementsById.get("meta-dwell").textContent, "1/2/1t vs 1/1/1t");

// 4) Perpetual Live Feed — Single Mode (> windowTicks=20, 36 frames + live rejected row)
viewer.resetLive(fixture.liveSingleInit, { windowTicks: 20 });
assert.strictEqual(viewer.getState().mode, "single");
assert.strictEqual(viewer.getState().liveMode, true);
const sceneCountBeforeLive = stats.sceneChildrenAdded;
const instCountBeforeLive = stats.instCreated;
assert(!elementsById.get("perpetual-badge").classList.contains("collapsed"), "perpetual badge visible in live mode");
assert(elementsById.get("meta-rejected-pill").classList.contains("collapsed"), "no rejected rows yet");

for (const frame of fixture.liveSingleFrames) {
  viewer.appendLiveTick(frame, { immediate: true });
}
const liveSingleState = viewer.getState();
assert.strictEqual(liveSingleState.maxTick, 35);
assert.strictEqual(liveSingleState.windowStartTick, 15, "sliding window shifts cleanly (35 - 20 = 15)");
assert.strictEqual(stats.sceneChildrenAdded, sceneCountBeforeLive, "zero new scene objects during live ticks");
assert.strictEqual(stats.instCreated, instCountBeforeLive, "constant WebGL InstancedMesh draw calls during live ticks");
assert(liveSingleState.liveCounters.totalDelivered > 0, "live totalDelivered increments");
assert(liveSingleState.liveCounters.throughputPer100 > 0, "live throughput_per_100_ticks computed");
assert(elementsById.get("perpetual-counter-text").textContent.includes("t35"));
assert(elementsById.get("perpetual-counter-text").textContent.includes("/100t"));
assert(!elementsById.get("meta-rejected-pill").classList.contains("collapsed"), "live rejected row reveals badge");
assert.strictEqual(elementsById.get("meta-rejected").textContent, "1 row");
assert.notStrictEqual(elementsById.get("kpi-avg-wait").textContent, "—");
assert.notStrictEqual(elementsById.get("kpi-p95-wait").textContent, "—");
assert.notStrictEqual(elementsById.get("kpi-max-wait").textContent, "0t");

// Verify shifted time-space axis labels AND trajectory buffer shift (slot 0 reflects tick 15 floors, not tick 0)
const tsCtx = elementsById.get("ts-canvas")._ctx2d;
const tsTexts = tsCtx.texts.map((t) => t.text);
assert(tsTexts.includes("t15"), `expected shifted window start t15 in ts-canvas, got ${JSON.stringify(tsTexts)}`);
assert(tsTexts.includes("t35"), `expected shifted window end t35 in ts-canvas, got ${JSON.stringify(tsTexts)}`);
const trajStrokes = tsCtx.strokes.filter((pts) => pts.length >= 20);
assert.strictEqual(trajStrokes.length, 4, "all 4 elevator trajectories drawn across sliding window");
const padT = 8;
const ph = 280 - 8 - 18;
const yDenom = 10 - 1;
const drawnStartFloors = trajStrokes.map((pts) => Math.round(1 + (1 - (pts[0].y - padT) / ph) * yDenom));
const expectedT15Floors = fixture.liveSingleFrames[15].snapshot.elevators.map((e) => e.floor);
assert.deepStrictEqual(
  drawnStartFloors,
  expectedT15Floors,
  `shifted time-space slot 0 floors must match tick 15 (${expectedT15Floors}), not tick 0`
);

// Verify live wait histogram actually renders non-empty bars and n=... sample count
const histCtx = elementsById.get("hist-canvas")._ctx2d;
const histTexts = histCtx.texts.map((t) => t.text);
assert(!histTexts.includes("No boardings yet at this tick"), "live wait histogram must not show empty placeholder");
assert(histTexts.some((t) => /^n=[1-9]\d*$/.test(t)), `live wait histogram missing n>0 count: ${JSON.stringify(histTexts)}`);
assert(histCtx.rects.length > 0, "live wait histogram must draw non-empty bars");

// Finding 5 & 6: Paused backward scrub in live mode stays pinned across incoming frames,
// renders historical per-tick KPIs while keeping the Perpetual badge on latest counters,
// and clamps to windowStartTick (not maxTick) once evicted.
const scrubberEl = elementsById.get("scrubber");
const expectedT20 = fixture.liveSingleFrames[20].metrics;
const expectedT36 = fixture.liveSingleExtraFrames[0].metrics;
assert.notStrictEqual(
  expectedT20.total_delivered,
  expectedT36.total_delivered,
  "fixture sanity: tick 20 and tick 36 must have distinct delivered counts"
);
scrubberEl.value = "20";
scrubberEl.dispatchEvent({ type: "input" });
assert.strictEqual(viewer.getState().playing, false, "scrubber input pauses live playback");
assert.strictEqual(viewer.getState().currentTick, 20, "playhead moved to scrubbed tick 20");

// Append ticks 36..40 (windowStartTick moves 16..20): playhead must stay pinned at 20!
for (let k = 0; k < 5; k++) {
  viewer.appendLiveTick(fixture.liveSingleExtraFrames[k], { immediate: k % 2 === 0 });
  const st = viewer.getState();
  assert.strictEqual(st.currentTick, 20, `paused playhead must stay pinned at 20 on frame ${36 + k}`);
  assert.strictEqual(st.maxTick, 36 + k);
}
// Historical KPIs & footer counts reflect tick 20, NOT latest tick 40!
const expectedT40 = fixture.liveSingleExtraFrames[4].metrics;
assert.strictEqual(
  elementsById.get("kpi-done").textContent,
  String(expectedT20.total_delivered),
  "timeline KPI done must reflect scrubbed tick 20, not latest tick 40"
);
assert.strictEqual(
  elementsById.get("count-delivered").textContent,
  String(expectedT20.total_delivered),
  "3D footer delivered count must reflect scrubbed tick 20, not latest tick 40"
);
// Perpetual badge MUST stay on latest live counters (t40)!
assert(
  elementsById.get("perpetual-counter-text").textContent.includes("t40"),
  "perpetual badge stays on latest tick t40 while scrubbed backward"
);
assert.strictEqual(
  viewer.getState().liveCounters.totalDelivered,
  expectedT40.total_delivered,
  "liveCounters stays on latest tick 40"
);
// Append tick 41 (windowStartTick becomes 21 > 20, evicting tick 20): clamp to windowStartTick (21), NOT maxTick (41)!
viewer.appendLiveTick(fixture.liveSingleExtraFrames[5], { immediate: true });
assert.strictEqual(viewer.getState().windowStartTick, 21);
assert.strictEqual(viewer.getState().maxTick, 41);
assert.strictEqual(
  viewer.getState().currentTick,
  21,
  "evicted paused playhead must clamp to windowStartTick (21), not jump to maxTick (41)"
);
// Also verify scrubbing back to tick 0 before any boarding keeps avgWait/p95Wait null (no future sample leak)
const EA = window.ElevatorAnalytics;
const liveRunDirect = EA.createLiveRunData(
  fixture.liveSingleInit.event_log,
  fixture.liveSingleInit.building_layout,
  null,
  { windowTicks: 40 }
);
for (let i = 0; i < 20; i++) EA.appendLiveTick(liveRunDirect, fixture.liveSingleFrames[i]);
const snapT0 = EA.computeSnapshot(liveRunDirect, 0, { activeBank: -1 });
assert.strictEqual(snapT0.doneTotal, fixture.liveSingleFrames[0].metrics.total_delivered);
assert.strictEqual(snapT0.avgWait, fixture.liveSingleFrames[0].metrics.avg_wait);
assert.strictEqual(snapT0.p95Wait, fixture.liveSingleFrames[0].metrics.p95_wait);

// Fixed-capacity paxCapacity overflow clamping during burst live arrivals (8 waiting > paxCapacity=3)
stats.paxBodyMeshes.length = 0;
viewer.resetLive(fixture.liveSingleInit, { windowTicks: 20, paxCapacity: 3 });
const burstMesh = stats.paxBodyMeshes[stats.paxBodyMeshes.length - 1];
assert.strictEqual(burstMesh._capacity, 3, "paxBodyMesh allocated with requested paxCapacity=3");
viewer.appendLiveTick(fixture.liveBurstFrame, { immediate: true });
assert.strictEqual(viewer.getState().liveCounters.activeQueue, 8, "all 8 burst passengers tracked logically");
assert.strictEqual(burstMesh.count, 3, "3D passenger InstancedMesh count clamped to fixed paxCapacity=3");

// 5) Perpetual Live Feed — Comparison Mode (30 paired frames, windowTicks=20, mid-stream Swap A <-> B)
const createdBeforeLiveCmp = { ...stats };
stats.paxBodyMeshes.length = 0;
viewer.resetLive(fixture.liveCmpInit, { windowTicks: 20, paxCapacity: 7 });
assert.strictEqual(viewer.getState().mode, "comparison");
assert.strictEqual(viewer.getState().liveMode, true);
assert.strictEqual(stats.geoDisposed, createdBeforeLiveCmp.geoCreated, "single live scene disposed");
assert.deepStrictEqual(
  stats.paxBodyMeshes.map((m) => m._capacity),
  [7, 7],
  "live comparison passenger meshes use requested paxCapacity=7"
);
const liveCmpInstBefore = stats.instCreated;

// Stream ticks 0..14 before swapping
for (let i = 0; i < 15; i++) {
  const f = fixture.liveCmpFrames[i];
  const payload = i % 2 === 0 ? f : { runs: [f.a, f.b] };
  viewer.appendLiveTick(payload, { immediate: true });
}
assert.strictEqual(stats.instCreated, liveCmpInstBefore, "constant InstancedMeshes during live comparison");

// Reject self-comparison in live mode
assert.throws(
  () => viewer.setComparisonPair("rr", "rr"),
  /same live run/i,
  "setComparisonPair(sameId, sameId) must throw in live mode"
);

// Click visible Swap A <-> B button mid-stream during Perpetual Live Feed Comparison Mode
stats.paxBodyMeshes.length = 0;
elementsById.get("btn-swap-runs").click();
assert.strictEqual(viewer.getState().liveMode, true, "liveMode stays true after mid-stream Swap A <-> B");
assert(!elementsById.get("perpetual-badge").classList.contains("collapsed"), "perpetual badge stays visible after swap");
assert.deepStrictEqual(viewer.getState().activePair, ["nc", "rr"], "activePair swapped cleanly in live mode");
assert.strictEqual(elementsById.get("meta-run-a").textContent, "nearest_car");
assert.strictEqual(elementsById.get("meta-run-b").textContent, "round_robin");
assert.deepStrictEqual(
  stats.paxBodyMeshes.map((m) => m._capacity),
  [7, 7],
  "paxCapacity preserved across live comparison swap"
);

// Stream ticks 15..29 after swap across all 5 frame formats; frames must route by id/liveSlot (NOT positionally!)
const liveCmpInstAfterSwap = stats.instCreated;
for (let i = 15; i < fixture.liveCmpFrames.length; i++) {
  const f = fixture.liveCmpFrames[i];
  let payload;
  if (i % 5 === 0) payload = f; // { a, b }
  else if (i % 5 === 1) payload = { runs: [f.a, f.b] }; // positional array indexed by original liveSlot
  else if (i % 5 === 2) payload = { runs: { a: f.a, b: f.b } }; // object with slot keys
  else if (i % 5 === 3) payload = { runs: { rr: f.a, nc: f.b } }; // runs object keyed by run id
  else payload = { rr: f.a, nc: f.b }; // top-level object keyed by run id
  viewer.appendLiveTick(payload, { immediate: true });
}
const liveCmpState = viewer.getState();
const expectedFinalA = fixture.liveCmpFrames[fixture.liveCmpFrames.length - 1].a.metrics;
const expectedFinalB = fixture.liveCmpFrames[fixture.liveCmpFrames.length - 1].b.metrics;
assert.strictEqual(liveCmpState.maxTick, 29);
assert.strictEqual(liveCmpState.windowStartTick, 9, "comparison sliding window shifts cleanly (29 - 20 = 9)");
assert.strictEqual(stats.instCreated, liveCmpInstAfterSwap, "constant InstancedMeshes after live swap");
assert(liveCmpState.liveCounters.a.totalDelivered > 0 && liveCmpState.liveCounters.b.totalDelivered > 0);
// After swap: slot A holds original session B ("nc"), slot B holds original session A ("rr")
assert.strictEqual(
  liveCmpState.liveCounters.a.totalRequested,
  expectedFinalB.total_requested,
  "swapped Run A receives session B's requests"
);
assert.strictEqual(
  liveCmpState.liveCounters.b.totalRequested,
  expectedFinalA.total_requested,
  "swapped Run B receives session A's requests"
);
assert.strictEqual(
  liveCmpState.liveCounters.a.totalDelivered,
  expectedFinalB.total_delivered,
  "swapped Run A matches session B's delivered count"
);
assert.strictEqual(
  liveCmpState.liveCounters.b.totalDelivered,
  expectedFinalA.total_delivered,
  "swapped Run B matches session A's delivered count"
);
assert.deepStrictEqual(
  liveCmpState.rejectedCount,
  { a: 0, b: 1 },
  "post-swap rejected row from session A routes to Run B, not Run A"
);
assert.strictEqual(elementsById.get("meta-rejected").textContent, "A:0 · B:1");
assert(elementsById.get("perpetual-counter-text").textContent.includes("Served "));
assert.notStrictEqual(elementsById.get("cmp-kpi-avg-wait-a").textContent, "—");
assert.notStrictEqual(elementsById.get("cmp-kpi-avg-wait-b").textContent, "—");
assert.notStrictEqual(elementsById.get("cmp-kpi-p95-wait-a").textContent, "—");
assert.notStrictEqual(elementsById.get("cmp-kpi-p95-wait-b").textContent, "—");

// Verify comparison live sliding-window canvases and histogram render real data
const cmpTsATexts = elementsById.get("cmp-ts-a-canvas")._ctx2d.texts.map((t) => t.text);
const cmpTsBTexts = elementsById.get("cmp-ts-b-canvas")._ctx2d.texts.map((t) => t.text);
assert(cmpTsATexts.includes("t9") && cmpTsATexts.includes("t29"), "cmp-ts-a-canvas shows shifted window t9..t29");
assert(cmpTsBTexts.includes("t9") && cmpTsBTexts.includes("t29"), "cmp-ts-b-canvas shows shifted window t9..t29");
const cmpHistCtx = elementsById.get("cmp-hist-canvas")._ctx2d;
const cmpHistTexts = cmpHistCtx.texts.map((t) => t.text);
assert(!cmpHistTexts.includes("No boardings yet in either run"), "live comparison histogram not empty");
assert(cmpHistCtx.rects.length > 0, "live comparison histogram draws bars");

// Final full disposal check (Three.js resources + DOM mode listeners)
const cmpSwapBtnRef = elementsById.get("btn-swap-runs");
const cmpSelARef = elementsById.get("select-run-a");
const cmpSelBRef = elementsById.get("select-run-b");
viewer.dispose();
assert.strictEqual(stats.geoDisposed, stats.geoCreated, "100% geometries disposed after viewer.dispose()");
assert.strictEqual(stats.matDisposed, stats.matCreated, "100% materials disposed after viewer.dispose()");
assert.strictEqual(stats.texDisposed, stats.texCreated, "100% textures disposed after viewer.dispose()");
assert.strictEqual(stats.instDisposed, stats.instCreated, "100% InstancedMeshes disposed after viewer.dispose()");
assert.strictEqual(countListeners(cmpSwapBtnRef), 0, "btn-swap-runs listeners cleaned on dispose()");
assert.strictEqual(countListeners(cmpSelARef), 0, "select-run-a listeners cleaned on dispose()");
assert.strictEqual(countListeners(cmpSelBRef), 0, "select-run-b listeners cleaned on dispose()");

console.log("OK");
"""

    proc = subprocess.run(
        [
            node_bin,
            "-e",
            harness_js,
            str(assets_dir / "analytics.js"),
            str(assets_dir / "viewer.js"),
        ],
        input=json.dumps(fixture),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node runtime harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "OK" in proc.stdout


def test_viewer_js_direct_comparison_dom_boot() -> None:
    """Direct comparison-mode DOM boot (pre-rendered multi-run HTML without prior single-mode load)."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not installed")

    assets_dir = Path(__file__).resolve().parent.parent / "elevator_bus" / "viewer_assets"
    reqs = [
        Request(0, "p1", 1, 8),
        Request(1, "p2", 1, 6),
        Request(3, "p3", 8, 1),
        Request(5, "p4", 5, 1),
    ]
    cmp_res = run_comparison(
        reqs,
        config=SimulationConfig(num_floors=10, num_elevators=4, capacity=4),
        dispatchers=["round_robin", "fair_cost"],
        fairness_weights=[0.5, 2.0],
        fairness_exponent=1.5,
        banking_modes=["unbanded"],
    )
    multi_cmp_payload = build_multi_comparison_viewer_payload(cmp_res, default_pair=(0, 1))

    harness_js = r"""
const fs = require("fs");
const assert = require("assert");
const payload = JSON.parse(fs.readFileSync(0, "utf8"));

const elementsById = new Map();
function makeClassList(initial = "") {
  const set = new Set(String(initial).split(/\s+/).filter(Boolean));
  return {
    add: (...cls) => cls.forEach((c) => set.add(c)),
    remove: (...cls) => cls.forEach((c) => set.delete(c)),
    toggle: (c, force) => {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    },
    contains: (c) => set.has(c),
    toString: () => Array.from(set).join(" "),
  };
}
function makeCtx2d() {
  const noop = () => {};
  return {
    texts: [], rects: [],
    save: noop, restore: noop, scale: noop,
    clearRect() { this.texts = []; this.rects = []; },
    beginPath: noop, closePath: noop, moveTo: noop, lineTo: noop,
    arc: noop, fill: noop, stroke: noop, strokeRect: noop,
    fillRect(x, y, w, h) { this.rects.push({ x, y, w, h }); },
    fillText(text, x, y) { this.texts.push({ text: String(text), x, y }); },
    roundRect: noop, setLineDash: noop,
    measureText: (s) => ({ width: String(s).length * 8 }),
  };
}
function countListeners(el) {
  if (!el || !el.listeners) return 0;
  let n = 0;
  for (const s of el.listeners.values()) n += s.size;
  return n;
}
function registerSubtree(node) {
  if (!node || typeof node !== "object") return;
  if (node._id) elementsById.set(node._id, node);
  if (Array.isArray(node.children)) node.children.forEach(registerSubtree);
}
function unregisterSubtree(node) {
  if (!node || typeof node !== "object") return;
  if (node._id && elementsById.get(node._id) === node) elementsById.delete(node._id);
  if (Array.isArray(node.children)) node.children.forEach(unregisterSubtree);
}
function makeElement(tag, id = null, cls = "") {
  const el = {
    tagName: String(tag).toUpperCase(), _id: null, classList: makeClassList(cls),
    dataset: {}, style: {}, children: [], parentNode: null, _textContent: "",
    title: "", value: "", min: "0", max: "0", step: "0.05", disabled: false,
    clientWidth: 420, clientHeight: 280, width: 420, height: 280,
    offsetParent: {}, offsetWidth: 160, offsetHeight: 30, listeners: new Map(), _ctx2d: null,
    get id() { return this._id; },
    set id(v) {
      if (this._id && elementsById.get(this._id) === this) elementsById.delete(this._id);
      this._id = v;
      if (v) elementsById.set(v, this);
    },
    get className() { return this.classList.toString(); },
    set className(v) { this.classList = makeClassList(v); },
    get textContent() { return this._textContent; },
    set textContent(v) {
      this._textContent = String(v);
      if (v === "") {
        for (const ch of this.children) { unregisterSubtree(ch); ch.parentNode = null; }
        this.children = [];
      }
    },
    setAttribute(k, v) { if (k === "id") this.id = v; else if (k === "class") this.className = v; else this[k] = v; },
    appendChild(child) {
      if (child && child._isFragment) { for (const c of child.children) this.appendChild(c); return child; }
      if (typeof child === "string") child = { tagName: "#TEXT", textContent: child, children: [] };
      if (child) { child.parentNode = this; this.children.push(child); registerSubtree(child); }
      return child;
    },
    append(...nodes) { for (const n of nodes) this.appendChild(n); },
    addEventListener(t, fn) { if (!this.listeners.has(t)) this.listeners.set(t, new Set()); this.listeners.get(t).add(fn); },
    removeEventListener(t, fn) { if (this.listeners.has(t)) this.listeners.get(t).delete(fn); },
    dispatchEvent(ev) { const s = this.listeners.get(ev.type); if (s) for (const fn of Array.from(s)) fn(ev); },
    click() { this.dispatchEvent({ type: "click", stopPropagation() {} }); },
    getContext() { if (!this._ctx2d) this._ctx2d = makeCtx2d(); return this._ctx2d; },
    getBoundingClientRect() { return { left: 0, top: 0, width: this.clientWidth, height: this.clientHeight }; },
    querySelector(sel) { return querySubtree(this, sel)[0] || null; },
    querySelectorAll(sel) { return querySubtree(this, sel); },
  };
  if (id) el.id = id;
  return el;
}
function querySubtree(root, sel) {
  const out = [];
  const walk = (n) => {
    if (!n || typeof n !== "object") return;
    if (sel === "#view-switcher .view-tab" && n.classList && n.classList.contains("view-tab")) out.push(n);
    else if (sel === ".hud-card" && n.classList && n.classList.contains("hud-card")) out.push(n);
    else if (sel === "#floor-rail .rail-title" && n.classList && n.classList.contains("rail-title")) out.push(n);
    else if (sel === ".meta-pills" && n.classList && n.classList.contains("meta-pills")) out.push(n);
    if (Array.isArray(n.children)) n.children.forEach(walk);
  };
  walk(root);
  return out;
}

// Seed pre-rendered comparison-mode DOM matching render_multi_comparison_viewer_html()
const docRoot = makeElement("div", "root");
const appEl = makeElement("div", "app");
appEl.dataset.viewMode = "split";
appEl.dataset.viewerMode = "comparison";
docRoot.appendChild(appEl);

const topbar = makeElement("header", "topbar");
const metaPills = makeElement("div", "meta-pills", "meta-pills");
for (const [tag, id, cls] of [
  ["span", "meta-run-a", ""], ["select", "select-run-a", "cmp-run-select collapsed"], ["span", "meta-run-a-done", "collapsed"],
  ["button", "btn-swap-runs", "btn btn-sm btn-swap-runs"],
  ["span", "meta-run-b", ""], ["select", "select-run-b", "cmp-run-select collapsed"], ["span", "meta-run-b-done", "collapsed"],
  ["span", "meta-fairness-pill", "pill collapsed"], ["span", "meta-fairness", ""],
  ["span", "meta-idle", ""], ["span", "meta-banking", ""], ["span", "meta-building", ""], ["span", "meta-dwell", ""],
  ["span", "meta-rejected-pill", "pill collapsed"], ["span", "meta-rejected", ""],
  ["span", "perpetual-badge", "pill collapsed"], ["span", "perpetual-counter-text", ""],
]) metaPills.appendChild(makeElement(tag, id, cls));
topbar.append(makeElement("span", "brand-mode-tag", "brand-tag brand-tag-cmp"), metaPills, makeElement("div", "bank-pills", "bank-pills"));
const viewSwitcher = makeElement("div", "view-switcher");
for (const m of ["3d", "split", "dashboard"]) {
  const b = makeElement("button", `btn-view-${m}`, "view-tab");
  b.dataset.viewMode = m;
  viewSwitcher.appendChild(b);
}
topbar.appendChild(viewSwitcher);
for (const id of ["btn-toggle-controls", "btn-dest-mode", "btn-morph", "btn-toggle-ortho", "btn-cutaway"]) {
  topbar.appendChild(makeElement("button", id, "btn"));
}
appEl.appendChild(topbar);

const rail = makeElement("aside", "floor-rail");
rail.append(makeElement("div", null, "rail-title"), makeElement("canvas", "floor-heat-canvas"), makeElement("div", "floor-hover-tip"));
appEl.appendChild(rail);

const stage = makeElement("main", "stage");
stage.append(
  makeElement("div", "viewport"), makeElement("div", "webgl-fallback", "collapsed"),
  makeElement("div", "selected-car-pill"), makeElement("span", "selected-car-text"),
  makeElement("span", "selected-car-stops", "collapsed"),
  makeElement("button", "btn-follow-car"), makeElement("button", "btn-clear-car")
);
appEl.appendChild(stage);

const sidebar = makeElement("aside", "hud-sidebar");
const card1 = makeElement("section", null, "hud-card");
card1.append(makeElement("button", "btn-add-pin"), makeElement("div", "preset-pins"), makeElement("div", "custom-pins", "collapsed"));
const card2 = makeElement("section", null, "hud-card");
card2.append(makeElement("div", "cmp-sidebar-runs"));
const card3 = makeElement("section", null, "hud-card");
card3.append(makeElement("button", "btn-toggle-legend"), makeElement("div", "legend-body"));
sidebar.append(card1, card2, card3, makeElement("div", "stage-hint"));
appEl.appendChild(sidebar);

const ws = makeElement("section", "analytics-workspace");
const cmpKpiStrip = makeElement("section", "cmp-kpi-strip");
for (const m of ["avg-wait", "p95-wait", "max-wait", "avg-total", "done", "missed", "idle"]) {
  for (const s of ["a", "b", "d"]) cmpKpiStrip.appendChild(makeElement("span", `cmp-kpi-${m}-${s}`));
}
ws.appendChild(cmpKpiStrip);
for (const id of [
  "cmp-matrix-a-title", "cmp-matrix-a-status", "cmp-matrix-a-canvas",
  "cmp-matrix-b-title", "cmp-matrix-b-status", "cmp-matrix-b-canvas",
  "cmp-ts-a-label", "cmp-ts-a-status", "cmp-ts-a-canvas",
  "cmp-ts-b-label", "cmp-ts-b-status", "cmp-ts-b-canvas",
  "cmp-ts-sub", "cmp-hist-canvas", "cmp-trend-canvas",
  "tab-wait", "tab-total", "cmp-worst-body-a", "cmp-worst-body-b",
]) ws.appendChild(makeElement(id.includes("canvas") ? "canvas" : "div", id));
appEl.appendChild(ws);

const footer = makeElement("footer", "hud-playback");
for (const id of [
  "btn-step-back", "btn-play", "btn-step-fwd", "scrubber", "tick-readout",
  "speed-select", "count-waiting", "count-onboard", "count-delivered", "fps-chip",
]) footer.appendChild(makeElement("div", id));
appEl.appendChild(footer);
docRoot.append(makeElement("div", "analytics-hover-tip"), makeElement("div", "pax-hover-tip"));

const dataScript = makeElement("script", "elevator-bus-data");
dataScript.textContent = JSON.stringify(payload);
docRoot.appendChild(dataScript);

global.document = {
  readyState: "complete",
  getElementById: (id) => elementsById.get(id) || null,
  querySelector: (sel) => querySubtree(docRoot, sel)[0] || null,
  querySelectorAll: (sel) => querySubtree(docRoot, sel),
  createElement: (tag) => makeElement(tag),
  createTextNode: (txt) => ({ tagName: "#TEXT", textContent: String(txt), children: [] }),
  createDocumentFragment: () => ({ _isFragment: true, children: [], appendChild(c) { this.children.push(c); return c; } }),
  addEventListener: () => {},
};
global.window = { devicePixelRatio: 1, innerWidth: 1280, innerHeight: 800, addEventListener() {}, removeEventListener() {} };

const stats = { geoCreated: 0, geoDisposed: 0, matCreated: 0, matDisposed: 0, texCreated: 0, texDisposed: 0, instCreated: 0, instDisposed: 0 };
class Vec3 {
  constructor(x = 0, y = 0, z = 0) { this.x = x; this.y = y; this.z = z; }
  set(x, y, z) { this.x = x; this.y = y; this.z = z; return this; }
  copy(v) { this.x = v.x; this.y = v.y; this.z = v.z; return this; }
  clone() { return new Vec3(this.x, this.y, this.z); }
  normalize() { const l = Math.hypot(this.x, this.y, this.z) || 1; this.x /= l; this.y /= l; this.z /= l; return this; }
  addScaledVector(v, s) { this.x += v.x * s; this.y += v.y * s; this.z += v.z * s; return this; }
  lerp() { return this; }
  lerpVectors() { return this; }
}
class Color { constructor(v) { this._v = v || 0; } copy(c) { this._v = c._v; return this; } set(v) { this._v = v; return this; } setHex(h) { this._v = h; return this; } lerp() { return this; } getHexString() { return "38bdf8"; } }
class Object3D {
  constructor() { this.position = new Vec3(); this.rotation = new Vec3(); this.scale = new Vec3(1, 1, 1); this.matrix = {}; this.children = []; this.visible = true; }
  add(...o) { this.children.push(...o); }
  remove(o) { this.children = this.children.filter((c) => c !== o); }
  clear() { this.children = []; }
  updateMatrix() {}
  traverse(fn) { fn(this); for (const c of this.children) if (c && c.traverse) c.traverse(fn); }
}
class Geometry { constructor() { this._disposed = false; stats.geoCreated++; } dispose() { if (!this._disposed) { this._disposed = true; stats.geoDisposed++; } } }
class Material { constructor(o = {}) { Object.assign(this, o); this._disposed = false; stats.matCreated++; } dispose() { if (!this._disposed) { this._disposed = true; stats.matDisposed++; } } }
class CanvasTexture { constructor() { this._disposed = false; stats.texCreated++; } dispose() { if (!this._disposed) { this._disposed = true; stats.texDisposed++; } } }
class Mesh extends Object3D { constructor(g, m) { super(); this.geometry = g; this.material = m; } }
class Sprite extends Object3D { constructor(m) { super(); this.material = m; } }
class InstancedMesh extends Mesh {
  constructor(g, m, c) { super(g, m); this.isInstancedMesh = true; this.count = c; this.instanceMatrix = { needsUpdate: false }; this.instanceColor = { needsUpdate: false }; this._disposed = false; stats.instCreated++; }
  setMatrixAt() {} setColorAt() {} computeBoundingSphere() {}
  dispose() { if (!this._disposed) { this._disposed = true; stats.instDisposed++; } }
}
class Scene extends Object3D {}
class Camera extends Object3D { constructor() { super(); this.fov = 40; this.aspect = 1.3; this.top = 50; this.zoom = 1; } updateProjectionMatrix() {} }
global.THREE = {
  Color, Vector2: Vec3, Vector3: Vec3, Object3D, Group: Object3D, Scene,
  HemisphereLight: Object3D, DirectionalLight: Object3D,
  PerspectiveCamera: Camera, OrthographicCamera: Camera,
  BoxGeometry: Geometry, ConeGeometry: Geometry, CylinderGeometry: Geometry, SphereGeometry: Geometry,
  MeshBasicMaterial: Material, MeshStandardMaterial: Material, SpriteMaterial: Material,
  CanvasTexture, Mesh, Sprite, InstancedMesh,
  Raycaster: class { setFromCamera() {} intersectObjects() { return []; } },
  WebGLRenderer: class { constructor() { this.domElement = makeElement("canvas"); this.shadowMap = { enabled: true }; this.info = { render: { calls: 10 } }; } setPixelRatio() {} setSize() {} render() {} dispose() {} },
  SRGBColorSpace: "srgb", MOUSE: { PAN: 0, DOLLY: 1, ROTATE: 2 }, MathUtils: { degToRad: (d) => (d * Math.PI) / 180 },
};
global.OrbitControls = class { constructor(obj) { this.object = obj; this.target = new Vec3(); this.mouseButtons = {}; } addEventListener() {} update() {} dispose() {} };

eval(fs.readFileSync(process.argv[1], "utf8"));
eval(fs.readFileSync(process.argv[2], "utf8"));

const viewer = window.ElevatorBusViewer;
assert.strictEqual(viewer.getState().mode, "comparison", "booted directly in comparison mode");
assert.deepStrictEqual(viewer.getState().activePair, [payload.runs[0].id, payload.runs[1].id]);
const selA = elementsById.get("select-run-a");
const selB = elementsById.get("select-run-b");
const btnSwap = elementsById.get("btn-swap-runs");
assert(!selA.classList.contains("collapsed") && !selB.classList.contains("collapsed"));
assert.strictEqual(selA.children.length, 3);
assert.strictEqual(selB.children.length, 3);

// Exercise Run A dropdown & Swap on direct-booted comparison DOM
const baseSelAListeners = countListeners(selA);
const baseSwapListeners = countListeners(btnSwap);
selA.value = payload.runs[2].id;
selA.dispatchEvent({ type: "change" });
assert.deepStrictEqual(viewer.getState().activePair, [payload.runs[2].id, payload.runs[1].id]);
btnSwap.click();
assert.deepStrictEqual(viewer.getState().activePair, [payload.runs[1].id, payload.runs[2].id]);
assert.strictEqual(countListeners(selA), baseSelAListeners, "no listener leaks after direct-boot comparison swaps");
assert.strictEqual(countListeners(btnSwap), baseSwapListeners, "no swap button listener leaks");
assert(elementsById.get("cmp-ts-a-canvas")._ctx2d.texts.length > 0, "cmp-ts-a-canvas rendered on direct boot");

viewer.dispose();
assert.strictEqual(stats.geoDisposed, stats.geoCreated);
assert.strictEqual(stats.matDisposed, stats.matCreated);
assert.strictEqual(stats.texDisposed, stats.texCreated);
assert.strictEqual(stats.instDisposed, stats.instCreated);
console.log("OK");
"""

    proc = subprocess.run(
        [
            node_bin,
            "-e",
            harness_js,
            str(assets_dir / "analytics.js"),
            str(assets_dir / "viewer.js"),
        ],
        input=json.dumps(multi_cmp_payload),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Direct comparison DOM boot failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "OK" in proc.stdout


def test_viewer_html_embeds_clamped_grid_css() -> None:
    """Offline single & comparison viewers clamp row-2 grid height to prevent footer clipping."""
    cfg = SimulationConfig(num_floors=6, num_elevators=2)
    reqs = [Request(time=0, id="p1", source=1, dest=5)]
    log_a = simulate(reqs, config=cfg, dispatcher="round_robin")
    log_b = simulate(reqs, config=cfg, dispatcher="nearest_car")

    single_html = render_viewer_html(log_a)
    cmp_html = render_comparison_viewer_html(log_a, log_b, label_a="RR", label_b="NC")

    for html in (single_html, cmp_html):
        assert "grid-template-rows: auto minmax(0, 1fr) auto;" in html

    css_path = Path(__file__).resolve().parent.parent / "elevator_bus" / "viewer_assets" / "viewer.css"
    css = css_path.read_text(encoding="utf-8")
    for selector in ("#floor-rail {", "#stage {", "#hud-sidebar {"):
        start = css.index(selector)
        block = css[start : css.index("}", start)]
        assert "min-height: 0;" in block, f"{selector} must set min-height: 0 to prevent footer clipping"
