"""Seam 2 tests for the self-contained Three.js 3D replay viewer and shaft layout."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from elevator_bus import (
    Dispatcher,
    EventLog,
    IdlePolicy,
    Request,
    build_comparison_viewer_payload,
    build_viewer_payload,
    compute_building_layout,
    compute_shaft_layout,
    register_dispatcher,
    render_comparison_viewer_html,
    render_viewer_html,
    simulate,
    unregister_dispatcher,
    write_comparison_viewer_html,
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
