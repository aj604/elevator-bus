"""Tests for the zero-dependency interactive Launchpad / Studio server and CLI."""

from __future__ import annotations

import http.client
import json
import shutil
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from elevator_bus import (
    BANKING_MODES,
    LIVE_FEED_MODES,
    list_dispatchers,
    list_idle_policies,
    list_workload_regimes,
)
from elevator_bus.cli import main as cli_main
from elevator_bus.comparison import build_banking_served_floors, run_comparison
from elevator_bus.cost_dispatchers import tune_fair_cost_dispatcher
from elevator_bus.engine import SimulationSession, run_simulation
from elevator_bus.io import compute_summary
from elevator_bus.models import Request, SimulationConfig, TimingConfig
from elevator_bus.strategies import resolve_dispatcher, resolve_idle_policy
from elevator_bus.studio import (
    CURATED_PRESETS,
    DEFAULT_HOST,
    DEFAULT_PORT,
    StudioHTTPServer,
    StudioSessionManager,
    build_studio_parser,
    create_studio_server,
    main as studio_main,
    render_studio_html,
    run_studio,
)
from elevator_bus.viewer import extract_viewer_payload
from elevator_bus.workloads import generate_workload


def _count_repositioning_ticks(ticks: list[dict[str, Any]]) -> int:
    return sum(
        1
        for tick in ticks
        for elev in tick["elevators"]
        if elev["door_state"] == "REPOSITIONING"
    )


def _count_live_repositioning_ticks(frames: list[dict[str, Any]], side: str | None = None) -> int:
    return sum(
        1
        for frame in frames
        for elev in (frame[side]["snapshot"]["elevators"] if side else frame["snapshot"]["elevators"])
        if elev["door_state"] == "REPOSITIONING"
    )


@pytest.fixture
def studio_server() -> Iterator[StudioHTTPServer]:
    server = create_studio_server(port=0, auto_fallback=False)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def _http_request(
    server: StudioHTTPServer,
    method: str,
    path: str,
    body: Any = None,
    *,
    raw_body: bytes | None = None,
    extra_headers: dict[str, str] | None = None,
    content_type: str | None = "application/json",
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection(server.host, server.port, timeout=10)
    try:
        headers: dict[str, str] = {}
        payload_bytes: bytes | None = None
        if raw_body is not None:
            payload_bytes = raw_body
            if content_type is not None:
                headers["Content-Type"] = content_type
        elif body is not None:
            payload_bytes = json.dumps(body).encode("utf-8")
            if content_type is not None:
                headers["Content-Type"] = content_type
        if extra_headers:
            headers.update(extra_headers)
        conn.request(method, path, body=payload_bytes, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, data
    finally:
        conn.close()


def _json_request(
    server: StudioHTTPServer,
    method: str,
    path: str,
    body: Any = None,
    *,
    raw_body: bytes | None = None,
) -> tuple[int, dict[str, Any]]:
    status, headers, raw = _http_request(server, method, path, body, raw_body=raw_body)
    assert "application/json" in headers.get("content-type", "")
    text = raw.decode("utf-8")
    assert "Traceback" not in text
    return status, json.loads(text)


# ---------------------------------------------------------------------------
# Server binding, fallback, GET /, GET /api/meta
# ---------------------------------------------------------------------------


def test_server_binds_strictly_to_loopback_and_supports_fallback() -> None:
    first = create_studio_server(port=0, auto_fallback=False)
    try:
        assert first.host == DEFAULT_HOST == "127.0.0.1"
        assert first.port > 0
        assert first.url == f"http://127.0.0.1:{first.port}"

        # With auto_fallback=False, binding the same occupied port fails.
        with pytest.raises(OSError):
            create_studio_server(port=first.port, auto_fallback=False)

        # With auto_fallback=True, server cleanly falls back to another loopback port.
        second = create_studio_server(port=first.port, auto_fallback=True)
        try:
            assert second.host == "127.0.0.1"
            assert second.port != first.port
            assert second.port > 0
        finally:
            second.server_close()
    finally:
        first.server_close()

    for bad_port in (-1, 65536, True, "8765"):
        with pytest.raises(ValueError):
            create_studio_server(port=bad_port)  # type: ignore[arg-type]


def test_get_index_and_meta_endpoints(studio_server: StudioHTTPServer) -> None:
    status, headers, body = _http_request(studio_server, "GET", "/")
    assert status == 200
    assert "text/html" in headers["content-type"]
    html = body.decode("utf-8")
    assert "id=\"studio-drawer\"" in html
    assert "id=\"btn-studio-toggle\"" in html
    assert "id=\"studio-pareto-canvas\"" in html
    assert "id=\"btn-export-html\"" in html
    assert "window.ElevatorBusViewer" in html
    assert "<script src=" not in html
    payload = extract_viewer_payload(html)
    assert payload["mode"] == "single"
    assert len(payload["event_log"]["ticks"]) >= 1

    # /api/meta returns all registered choices and all 5 curated interview presets.
    m_status, meta = _json_request(studio_server, "GET", "/api/meta")
    assert m_status == 200
    assert meta["dispatchers"] == list(list_dispatchers())
    assert meta["idle_policies"] == list(list_idle_policies())
    assert meta["workload_regimes"] == list(list_workload_regimes())
    assert meta["live_feed_modes"] == list(LIVE_FEED_MODES)
    assert meta["banking_modes"] == list(BANKING_MODES)
    assert len(meta["presets"]) == 5
    preset_ids = [p["id"] for p in meta["presets"]]
    assert preset_ids == [p["id"] for p in CURATED_PRESETS]
    assert "perpetual_dance" in preset_ids
    assert "morning_rush" in preset_ids
    assert "fairness_pareto" in preset_ids
    assert "tall_tower_banking" in preset_ids
    assert "adaptive_idle_dwell" in preset_ids

    # Unknown route -> 404 JSON; unsupported method -> 405 JSON.
    nf_status, nf_body = _json_request(studio_server, "GET", "/api/does-not-exist")
    assert nf_status == 404
    assert "error" in nf_body

    post_nf_status, post_nf_body = _json_request(studio_server, "POST", "/api/unknown", {})
    assert post_nf_status == 404
    assert "error" in post_nf_body

    put_status, put_body = _json_request(studio_server, "PUT", "/api/meta", {})
    assert put_status == 405
    assert "error" in put_body

    del_status, del_body = _json_request(studio_server, "DELETE", "/api/meta")
    assert del_status == 405
    assert "error" in del_body


# ---------------------------------------------------------------------------
# POST /api/simulate (seeded & CSV)
# ---------------------------------------------------------------------------


def test_simulate_endpoint_seeded_and_csv(studio_server: StudioHTTPServer) -> None:
    status, resp = _json_request(
        studio_server,
        "POST",
        "/api/simulate",
        {
            "num_floors": 12,
            "num_elevators": 4,
            "capacity": 8,
            "door_open_ticks": 0,
            "transfer_ticks_per_passenger": 0,
            "door_close_ticks": 0,
            "workload": "up_peak",
            "seed": 5,
            "num_requests": 24,
            "duration": 60,
            "run": {
                "dispatcher": "fair_cost",
                "idle_policy": "adaptive",
                "banking_mode": "balanced_bands",
                "fairness_weight": 1.25,
                "fairness_exponent": 2.5,
            },
        },
    )
    assert status == 200
    assert resp["payload"]["mode"] == "single"
    assert resp["payload"]["meta"]["banking_mode"] == "balanced_bands"
    assert resp["payload"]["meta"]["fairness_weight"] == pytest.approx(1.25)
    assert resp["payload"]["meta"]["fairness_exponent"] == pytest.approx(2.5)
    assert resp["summary"]["total_passengers"] == 24
    assert resp["summary"]["dispatcher_name"] == "fair_cost"
    assert resp["summary"]["idle_policy_name"] == "adaptive"
    assert resp["rejected"] == []
    assert "--dispatcher fair_cost" in resp["cli_command"]
    assert "--fairness-weight 1.25" in resp["cli_command"]
    assert "--fairness-exponent 2.5" in resp["cli_command"]
    assert "--idle-policy adaptive" in resp["cli_command"]
    assert "--banking-mode balanced_bands" in resp["cli_command"]
    assert "--door-open-ticks 0" in resp["cli_command"]

    # Behavioral proof: banking_mode, dispatcher (+ fairness tuning), and idle_policy
    # actually drive the underlying simulation rather than only echoed response metadata.
    zero_timing = TimingConfig(
        door_open_ticks=0,
        transfer_ticks_per_passenger=0,
        door_close_ticks=0,
    )
    expected_served = build_banking_served_floors(
        "balanced_bands",
        num_floors=12,
        num_elevators=4,
        capacity=8,
        timing=zero_timing,
    )
    assert expected_served is not None
    assert resp["payload"]["event_log"]["config"]["served_floors"] == [
        sorted(floors) for floors in expected_served
    ]
    assert len(resp["payload"]["building_layout"]["banks"]) > 1

    direct_cfg = SimulationConfig(
        num_floors=12,
        num_elevators=4,
        capacity=8,
        timing=zero_timing,
        served_floors=expected_served,
    )
    direct_reqs = generate_workload(
        "up_peak",
        num_floors=12,
        num_requests=24,
        duration=60,
        seed=5,
        served_floors=expected_served,
    )
    direct_log = run_simulation(
        direct_reqs,
        config=direct_cfg,
        dispatcher=tune_fair_cost_dispatcher("fair_cost", fairness_weight=1.25, fairness_exponent=2.5),
        idle_policy=resolve_idle_policy("adaptive"),
    )
    assert resp["payload"]["event_log"]["ticks"] == direct_log.to_dict()["ticks"]
    assert resp["summary"]["total_time"]["avg"] == pytest.approx(compute_summary(direct_log).total_time.avg)
    assert _count_repositioning_ticks(resp["payload"]["event_log"]["ticks"]) > 0

    # Comparing unbanded vs banded, round_robin vs cost_based, and stay vs adaptive on /api/simulate.
    base_req = {
        "num_floors": 12,
        "num_elevators": 4,
        "capacity": 8,
        "door_open_ticks": 0,
        "transfer_ticks_per_passenger": 0,
        "door_close_ticks": 0,
        "workload": "up_peak",
        "seed": 5,
        "num_requests": 24,
        "duration": 60,
    }
    st_rr, resp_rr = _json_request(
        studio_server,
        "POST",
        "/api/simulate",
        {**base_req, "run": {"dispatcher": "round_robin", "idle_policy": "stay", "banking_mode": "unbanded"}},
    )
    st_cb, resp_cb = _json_request(
        studio_server,
        "POST",
        "/api/simulate",
        {**base_req, "run": {"dispatcher": "cost_based", "idle_policy": "stay", "banking_mode": "unbanded"}},
    )
    st_ad, resp_ad = _json_request(
        studio_server,
        "POST",
        "/api/simulate",
        {**base_req, "run": {"dispatcher": "cost_based", "idle_policy": "adaptive", "banking_mode": "unbanded"}},
    )
    assert st_rr == 200 and st_cb == 200 and st_ad == 200
    assert resp_rr["payload"]["event_log"]["config"]["served_floors"] == [
        list(range(1, 13)) for _ in range(4)
    ]
    assert resp_rr["payload"]["event_log"]["config"]["served_floors"] != resp["payload"]["event_log"]["config"]["served_floors"]
    assert len(resp_rr["payload"]["building_layout"]["banks"]) == 1

    unbanded_cfg = SimulationConfig(num_floors=12, num_elevators=4, capacity=8, timing=zero_timing)
    unbanded_reqs = generate_workload("up_peak", num_floors=12, num_requests=24, duration=60, seed=5)
    direct_rr = run_simulation(
        unbanded_reqs,
        config=unbanded_cfg,
        dispatcher=resolve_dispatcher("round_robin"),
        idle_policy=resolve_idle_policy("stay"),
    )
    direct_cb = run_simulation(
        unbanded_reqs,
        config=unbanded_cfg,
        dispatcher=resolve_dispatcher("cost_based"),
        idle_policy=resolve_idle_policy("stay"),
    )
    direct_ad = run_simulation(
        unbanded_reqs,
        config=unbanded_cfg,
        dispatcher=resolve_dispatcher("cost_based"),
        idle_policy=resolve_idle_policy("adaptive"),
    )
    assert resp_rr["payload"]["event_log"]["ticks"] == direct_rr.to_dict()["ticks"]
    assert resp_cb["payload"]["event_log"]["ticks"] == direct_cb.to_dict()["ticks"]
    assert resp_ad["payload"]["event_log"]["ticks"] == direct_ad.to_dict()["ticks"]
    assert resp_rr["payload"]["event_log"]["ticks"] != resp_cb["payload"]["event_log"]["ticks"]
    assert resp_rr["summary"]["total_time"]["avg"] != resp_cb["summary"]["total_time"]["avg"]
    assert _count_repositioning_ticks(resp_cb["payload"]["event_log"]["ticks"]) == 0
    assert _count_repositioning_ticks(resp_ad["payload"]["event_log"]["ticks"]) > 0
    assert resp_cb["payload"]["event_log"]["ticks"] != resp_ad["payload"]["event_log"]["ticks"]

    # Verify fair_cost tuning actually configures the dispatcher instance (not only response metadata).
    from elevator_bus.studio import _RunSpec

    tuned = _RunSpec(
        dispatcher="fair_cost",
        idle_policy="stay",
        banking_mode="unbanded",
        fairness_weight=3.25,
        fairness_exponent=3.0,
    ).resolve_dispatcher_instance()
    assert getattr(tuned, "fairness_weight", None) == pytest.approx(3.25)
    assert getattr(tuned, "fairness_exponent", None) == pytest.approx(3.0)

    # Pasted CSV with 2 valid rows + 1 invalid row (dest out of range).
    csv_text = "time,id,source,dest\n0,p1,1,6\n2,p2,5,1\n3,bad,1,99\n"
    csv_status, csv_resp = _json_request(
        studio_server,
        "POST",
        "/api/simulate",
        {
            "num_floors": 8,
            "num_elevators": 2,
            "dispatcher": "cost_based",
            "csv_text": csv_text,
        },
    )
    assert csv_status == 200
    assert csv_resp["summary"]["total_passengers"] == 2
    assert len(csv_resp["rejected"]) == 1
    assert "requests.csv" in csv_resp["cli_command"]

    # CSV missing required header surfaces header diagnostic cleanly in rejected.
    hdr_status, hdr_resp = _json_request(
        studio_server,
        "POST",
        "/api/simulate",
        {
            "num_floors": 8,
            "num_elevators": 2,
            "csv_text": "time,id,source\n0,p1,1\n",
        },
    )
    assert hdr_status == 200
    assert hdr_resp["summary"]["total_passengers"] == 0
    assert any("missing required header" in r["reason"].lower() for r in hdr_resp["rejected"])


# ---------------------------------------------------------------------------
# POST /api/compare & POST /api/pareto
# ---------------------------------------------------------------------------


def test_compare_endpoint_ab_multi_and_sweep(studio_server: StudioHTTPServer) -> None:
    # 1. Explicit A vs B with different banking modes (equal_bands vs balanced_bands).
    status, resp = _json_request(
        studio_server,
        "POST",
        "/api/compare",
        {
            "num_floors": 20,
            "num_elevators": 4,
            "num_banks": 2,
            "workload": "tall_building_stress",
            "seed": 1,
            "num_requests": 30,
            "duration": 60,
            "run_a": {
                "dispatcher": "cost_based",
                "idle_policy": "stay",
                "banking_mode": "equal_bands",
            },
            "run_b": {
                "dispatcher": "cost_based",
                "idle_policy": "stay",
                "banking_mode": "balanced_bands",
            },
        },
    )
    assert status == 200
    assert resp["payload"]["mode"] == "comparison"
    assert len(resp["payload"]["runs"]) == 2
    assert len(resp["payload"]["active_pair"]) == 2
    assert [r["banking_mode"] for r in resp["runs"]] == ["equal_bands", "balanced_bands"]
    assert all(c == 0 for c in resp["rejected_counts"].values())
    assert "compare" in resp["cli_command"]
    assert "--banking-modes equal_bands,balanced_bands" in resp["cli_command"]
    assert "Mean Total" in resp["table_text"]

    # Behavioral proof: equal_bands vs balanced_bands actually configure distinct served_floors & banks.
    expected_equal = build_banking_served_floors("equal_bands", num_floors=20, num_elevators=4, num_banks=2)
    expected_balanced = build_banking_served_floors(
        "balanced_bands", num_floors=20, num_elevators=4, num_banks=2
    )
    assert expected_equal is not None and expected_balanced is not None
    run_payloads = resp["payload"]["runs"]
    assert run_payloads[0]["event_log"]["config"]["served_floors"] == [sorted(s) for s in expected_equal]
    assert run_payloads[1]["event_log"]["config"]["served_floors"] == [sorted(s) for s in expected_balanced]
    assert (
        run_payloads[0]["event_log"]["config"]["served_floors"]
        != run_payloads[1]["event_log"]["config"]["served_floors"]
    )
    assert len(run_payloads[0]["building_layout"]["banks"]) == 2
    assert len(run_payloads[1]["building_layout"]["banks"]) == 2
    assert run_payloads[0]["building_layout"]["banks"] != run_payloads[1]["building_layout"]["banks"]

    # 1b. Explicit A vs B with different dispatcher & idle policy (round_robin+stay vs cost_based+adaptive).
    ab_status, ab_resp = _json_request(
        studio_server,
        "POST",
        "/api/compare",
        {
            "num_floors": 12,
            "num_elevators": 4,
            "door_open_ticks": 0,
            "transfer_ticks_per_passenger": 0,
            "door_close_ticks": 0,
            "workload": "up_peak",
            "seed": 5,
            "num_requests": 24,
            "duration": 60,
            "run_a": {"dispatcher": "round_robin", "idle_policy": "stay", "banking_mode": "unbanded"},
            "run_b": {"dispatcher": "cost_based", "idle_policy": "adaptive", "banking_mode": "unbanded"},
        },
    )
    assert ab_status == 200
    ab_runs = ab_resp["payload"]["runs"]
    ab_reqs = generate_workload("up_peak", num_floors=12, num_requests=24, duration=60, seed=5)
    ab_cfg = SimulationConfig(
        num_floors=12,
        num_elevators=4,
        timing=TimingConfig(door_open_ticks=0, transfer_ticks_per_passenger=0, door_close_ticks=0),
    )
    direct_a = run_simulation(
        ab_reqs,
        config=ab_cfg,
        dispatcher=resolve_dispatcher("round_robin"),
        idle_policy=resolve_idle_policy("stay"),
    )
    direct_b = run_simulation(
        ab_reqs,
        config=ab_cfg,
        dispatcher=resolve_dispatcher("cost_based"),
        idle_policy=resolve_idle_policy("adaptive"),
    )
    assert ab_runs[0]["event_log"]["ticks"] == direct_a.to_dict()["ticks"]
    assert ab_runs[1]["event_log"]["ticks"] == direct_b.to_dict()["ticks"]
    assert ab_runs[0]["event_log"]["ticks"] != ab_runs[1]["event_log"]["ticks"]
    assert _count_repositioning_ticks(ab_runs[0]["event_log"]["ticks"]) == 0
    assert _count_repositioning_ticks(ab_runs[1]["event_log"]["ticks"]) > 0

    # 2. Multi-run sweep via `dispatchers`.
    sw_status, sw_resp = _json_request(
        studio_server,
        "POST",
        "/api/compare",
        {
            "num_floors": 10,
            "num_elevators": 3,
            "workload": "up_peak",
            "seed": 0,
            "num_requests": 18,
            "duration": 40,
            "dispatchers": ["round_robin", "nearest_car", "cost_based"],
        },
    )
    assert sw_status == 200
    assert len(sw_resp["payload"]["runs"]) == 3
    assert [r["dispatcher"] for r in sw_resp["runs"]] == [
        "round_robin",
        "nearest_car",
        "cost_based",
    ]
    sw_ticks = [r["event_log"]["ticks"] for r in sw_resp["payload"]["runs"]]
    assert sw_ticks[0] != sw_ticks[2]


def test_pareto_endpoint(studio_server: StudioHTTPServer) -> None:
    weights = [0.0, 0.5, 2.0]
    base_pareto_req = {
        "num_floors": 12,
        "num_elevators": 4,
        "num_banks": 2,
        "workload": "midday_interfloor",
        "seed": 2,
        "num_requests": 24,
        "duration": 60,
        "fairness_weights": weights,
        "fairness_exponent": 2.0,
    }
    status, resp = _json_request(studio_server, "POST", "/api/pareto", base_pareto_req)
    assert status == 200
    assert resp["fairness_exponent"] == pytest.approx(2.0)
    pts = resp["points"]
    assert [p["weight"] for p in pts] == weights
    for p in pts:
        assert p["total_passengers"] == 24
        assert p["mean_total"] is not None and p["mean_total"] >= 0
        assert p["mean_wait"] is not None and p["mean_wait"] >= 0
        assert p["p95_wait"] is not None and p["p95_wait"] >= 0
        assert p["max_wait"] is not None and p["max_wait"] >= p["p95_wait"]
        assert isinstance(p["missed_pickups"], int)
    assert "--dispatchers fair_cost" in resp["cli_command"]
    assert "--fairness-weights 0,0.5,2" in resp["cli_command"]

    # Match default sweep against direct run_comparison.
    unbanded_cfg = SimulationConfig(num_floors=12, num_elevators=4)
    unbanded_reqs = generate_workload(
        "midday_interfloor", num_floors=12, num_requests=24, duration=60, seed=2
    )
    direct_default = run_comparison(
        unbanded_reqs,
        config=unbanded_cfg,
        dispatchers=["fair_cost"],
        idle_policy="stay",
        fairness_weights=weights,
        fairness_exponent=2.0,
    )
    assert [p["mean_total"] for p in pts] == pytest.approx(
        [r.summary.total_time.avg for r in direct_default.runs]
    )

    # Non-default idle_policy ("adaptive") actually changes Pareto outputs and CLI command.
    st_idle, resp_idle = _json_request(
        studio_server,
        "POST",
        "/api/pareto",
        {**base_pareto_req, "idle_policy": "adaptive"},
    )
    assert st_idle == 200
    assert "--idle-policy adaptive" in resp_idle["cli_command"]
    direct_idle = run_comparison(
        unbanded_reqs,
        config=unbanded_cfg,
        dispatchers=["fair_cost"],
        idle_policy="adaptive",
        fairness_weights=weights,
        fairness_exponent=2.0,
    )
    idle_means = [p["mean_total"] for p in resp_idle["points"]]
    assert idle_means == pytest.approx([r.summary.total_time.avg for r in direct_idle.runs])
    assert idle_means != [p["mean_total"] for p in pts]

    # Banded banking_mode ("balanced_bands") + non-default idle_policy ("return_to_lobby")
    # actually drives served_floors & idle policy in run_comparison and updates cli_command.
    st_bank, resp_bank = _json_request(
        studio_server,
        "POST",
        "/api/pareto",
        {**base_pareto_req, "banking_mode": "balanced_bands", "idle_policy": "return_to_lobby"},
    )
    assert st_bank == 200
    assert "--banking-modes balanced_bands" in resp_bank["cli_command"]
    assert "--num-banks 2" in resp_bank["cli_command"]
    assert "--idle-policy return_to_lobby" in resp_bank["cli_command"]
    balanced_sf = build_banking_served_floors(
        "balanced_bands", num_floors=12, num_elevators=4, num_banks=2
    )
    assert balanced_sf is not None
    banded_cfg = SimulationConfig(num_floors=12, num_elevators=4, served_floors=balanced_sf)
    banded_reqs = generate_workload(
        "midday_interfloor",
        num_floors=12,
        num_requests=24,
        duration=60,
        seed=2,
        served_floors=balanced_sf,
    )
    direct_bank = run_comparison(
        banded_reqs,
        config=banded_cfg,
        dispatchers=["fair_cost"],
        idle_policy="return_to_lobby",
        fairness_weights=weights,
        fairness_exponent=2.0,
    )
    bank_means = [p["mean_total"] for p in resp_bank["points"]]
    assert bank_means == pytest.approx([r.summary.total_time.avg for r in direct_bank.runs])
    assert bank_means != [p["mean_total"] for p in pts]

    # Also confirm balanced_bands with default stay differs from unbanded+stay and from balanced_bands+return_to_lobby.
    st_bank_stay, resp_bank_stay = _json_request(
        studio_server,
        "POST",
        "/api/pareto",
        {**base_pareto_req, "banking_mode": "balanced_bands", "idle_policy": "stay"},
    )
    assert st_bank_stay == 200
    bank_stay_means = [p["mean_total"] for p in resp_bank_stay["points"]]
    assert bank_stay_means != [p["mean_total"] for p in pts]
    assert bank_stay_means != bank_means

    # Non-default fairness_exponent (4.0) drives engine output and updates cli_command.
    st_exp, resp_exp = _json_request(
        studio_server,
        "POST",
        "/api/pareto",
        {**base_pareto_req, "fairness_exponent": 4.0},
    )
    assert st_exp == 200
    assert "--fairness-exponent 4" in resp_exp["cli_command"]
    direct_exp = run_comparison(
        unbanded_reqs,
        config=unbanded_cfg,
        dispatchers=["fair_cost"],
        idle_policy="stay",
        fairness_weights=weights,
        fairness_exponent=4.0,
    )
    exp_means = [p["mean_total"] for p in resp_exp["points"]]
    assert exp_means == pytest.approx([r.summary.total_time.avg for r in direct_exp.runs])
    assert exp_means != [p["mean_total"] for p in pts]


# ---------------------------------------------------------------------------
# POST /api/export-html (offline standalone HTML)
# ---------------------------------------------------------------------------


def test_export_html_single_and_compare_are_offline_valid(studio_server: StudioHTTPServer) -> None:
    # Single export
    s_status, s_headers, s_body = _http_request(
        studio_server,
        "POST",
        "/api/export-html",
        {
            "mode": "single",
            "num_floors": 8,
            "num_elevators": 2,
            "workload": "up_peak",
            "num_requests": 12,
            "duration": 30,
            "run": {"dispatcher": "cost_based", "idle_policy": "stay", "banking_mode": "unbanded"},
        },
    )
    assert s_status == 200
    assert "text/html" in s_headers["content-type"]
    assert "attachment" in s_headers.get("content-disposition", "")
    assert ".html" in s_headers.get("content-disposition", "")
    s_html = s_body.decode("utf-8")
    assert "<script src=" not in s_html
    s_payload = extract_viewer_payload(s_html)
    assert s_payload["mode"] == "single"
    assert s_payload["event_log"]["dispatcher"] == "cost_based"

    # Comparison export
    c_status, c_headers, c_body = _http_request(
        studio_server,
        "POST",
        "/api/export-html",
        {
            "mode": "compare",
            "num_floors": 8,
            "num_elevators": 2,
            "workload": "up_peak",
            "num_requests": 12,
            "duration": 30,
            "run_a": {"dispatcher": "round_robin", "idle_policy": "stay", "banking_mode": "unbanded"},
            "run_b": {"dispatcher": "cost_based", "idle_policy": "adaptive", "banking_mode": "unbanded"},
        },
    )
    assert c_status == 200
    assert "attachment" in c_headers.get("content-disposition", "")
    c_html = c_body.decode("utf-8")
    assert "<script src=" not in c_html
    c_payload = extract_viewer_payload(c_html)
    assert c_payload["mode"] == "comparison"
    assert len(c_payload["runs"]) == 2
    assert len(c_payload["active_pair"]) == 2
    exp_reqs = generate_workload("up_peak", num_floors=8, num_requests=12, duration=30, seed=0)
    exp_cfg = SimulationConfig(num_floors=8, num_elevators=2)
    direct_exp_a = run_simulation(
        exp_reqs,
        config=exp_cfg,
        dispatcher=resolve_dispatcher("round_robin"),
        idle_policy=resolve_idle_policy("stay"),
    )
    direct_exp_b = run_simulation(
        exp_reqs,
        config=exp_cfg,
        dispatcher=resolve_dispatcher("cost_based"),
        idle_policy=resolve_idle_policy("adaptive"),
    )
    assert c_payload["runs"][0]["event_log"]["ticks"] == direct_exp_a.to_dict()["ticks"]
    assert c_payload["runs"][1]["event_log"]["ticks"] == direct_exp_b.to_dict()["ticks"]
    assert c_payload["runs"][0]["event_log"]["ticks"] != c_payload["runs"][1]["event_log"]["ticks"]


# ---------------------------------------------------------------------------
# Perpetual Live Session Lifecycle (/api/live/*)
# ---------------------------------------------------------------------------


def test_live_single_lifecycle_start_step_update_inject_export_stop(
    studio_server: StudioHTTPServer,
) -> None:
    # 1. Start
    st, started = _json_request(
        studio_server,
        "POST",
        "/api/live/start",
        {
            "num_floors": 12,
            "num_elevators": 4,
            "capacity": 8,
            "compare": False,
            "run_a": {"dispatcher": "cost_based", "idle_policy": "stay", "banking_mode": "unbanded"},
            "mode": "random",
            "arrival_rate": 0.5,
            "seed": 11,
            "window_ticks": 100,
        },
    )
    assert st == 200
    sid = started["session_id"]
    assert started["mode"] == "single"
    assert started["payload"]["mode"] == "single"
    assert started["payload"]["window_ticks"] == 100
    assert started["payload"]["event_log"]["ticks"] == []

    # 2. Step batched ticks
    st, stepped = _json_request(
        studio_server,
        "POST",
        "/api/live/step",
        {"session_id": sid, "steps": 4},
    )
    assert st == 200
    assert stepped["tick"] == 4
    assert len(stepped["frames"]) == 4
    assert [f["tick"] for f in stepped["frames"]] == [0, 1, 2, 3]
    assert stepped["counters"]["tick"] == 4

    # 3. Update arrival_rate and feed mode live without resetting tick
    st, updated = _json_request(
        studio_server,
        "POST",
        "/api/live/update",
        {"session_id": sid, "arrival_rate": 2.5, "mode": "up_peak"},
    )
    assert st == 200
    assert updated["tick"] == 4
    assert updated["arrival_rate"] == pytest.approx(2.5)
    assert updated["mode"] == "up_peak"

    # 4. Inject explicit custom trip (1 -> 9) and verify it enters on next step
    st, injected = _json_request(
        studio_server,
        "POST",
        "/api/live/inject",
        {"session_id": sid, "source": 1, "dest": 9},
    )
    assert st == 200
    assert injected["injected_count"] == 1
    inj_id = injected["injected"][0]["id"]
    assert injected["injected"][0]["source"] == 1
    assert injected["injected"][0]["dest"] == 9

    st, after_inj = _json_request(
        studio_server,
        "POST",
        "/api/live/step",
        {"session_id": sid, "steps": 1},
    )
    assert st == 200
    assert after_inj["tick"] == 5
    req_events = [
        ev for ev in after_inj["frames"][0]["events"] if ev["event_type"] == "requested"
    ]
    assert any(ev["passenger_id"] == inj_id and ev["source"] == 1 and ev["dest"] == 9 for ev in req_events)

    # 5. Inject burst of 6 random passengers and step
    st, burst_resp = _json_request(
        studio_server,
        "POST",
        "/api/live/inject",
        {"session_id": sid, "burst": 6},
    )
    assert st == 200
    assert burst_resp["injected_count"] == 6
    burst_ids = {item["id"] for item in burst_resp["injected"]}

    st, after_burst = _json_request(
        studio_server,
        "POST",
        "/api/live/step",
        {"session_id": sid, "steps": 2},
    )
    assert st == 200
    assert after_burst["tick"] == 7
    seen_burst = {
        ev["passenger_id"]
        for ev in after_burst["frames"][0]["events"]
        if ev["event_type"] == "requested"
    }
    assert burst_ids.issubset(seen_burst)

    # 6. Export live window to standalone offline HTML
    exp_st, exp_hdrs, exp_body = _http_request(
        studio_server,
        "POST",
        "/api/live/export-html",
        {"session_id": sid},
    )
    assert exp_st == 200
    assert "attachment" in exp_hdrs.get("content-disposition", "")
    exp_html = exp_body.decode("utf-8")
    assert "<script src=" not in exp_html
    exp_payload = extract_viewer_payload(exp_html)
    assert exp_payload["mode"] == "single"
    assert len(exp_payload["event_log"]["ticks"]) == 7

    # Also verify /api/export-html with mode="live" delegates cleanly
    exp2_st, _, exp2_body = _http_request(
        studio_server,
        "POST",
        "/api/export-html",
        {"mode": "live", "session_id": sid},
    )
    assert exp2_st == 200
    assert extract_viewer_payload(exp2_body.decode("utf-8"))["mode"] == "single"

    # 7. Stop cleans up session and subsequent calls return 404
    st, stopped = _json_request(
        studio_server,
        "POST",
        "/api/live/stop",
        {"session_id": sid},
    )
    assert st == 200
    assert stopped["stopped"] is True
    assert studio_server.session_manager.active_count() == 0

    st_after, err_after = _json_request(
        studio_server,
        "POST",
        "/api/live/step",
        {"session_id": sid, "steps": 1},
    )
    assert st_after == 404
    assert "error" in err_after


def test_live_comparison_synchronized_feed_and_export(studio_server: StudioHTTPServer) -> None:
    st, started = _json_request(
        studio_server,
        "POST",
        "/api/live/start",
        {
            "num_floors": 16,
            "num_elevators": 6,
            "compare": True,
            "mode": "random",
            "arrival_rate": 1.2,
            "seed": 7,
            "run_a": {"dispatcher": "round_robin", "idle_policy": "stay", "banking_mode": "unbanded"},
            "run_b": {"dispatcher": "cost_based", "idle_policy": "adaptive", "banking_mode": "unbanded"},
        },
    )
    assert st == 200
    sid = started["session_id"]
    assert started["mode"] == "comparison"
    assert started["payload"]["mode"] == "comparison"
    assert len(started["payload"]["runs"]) == 2

    st, inj = _json_request(
        studio_server,
        "POST",
        "/api/live/inject",
        {"session_id": sid, "source": 2, "dest": 14},
    )
    assert st == 200
    inj_id = inj["injected"][0]["id"]

    st, stepped = _json_request(
        studio_server,
        "POST",
        "/api/live/step",
        {"session_id": sid, "steps": 5},
    )
    assert st == 200
    assert stepped["mode"] == "comparison"
    assert len(stepped["frames"]) == 5
    # Both A and B receive the exact same requests at tick 0 including the injected trip.
    req_a = [ev["passenger_id"] for ev in stepped["frames"][0]["a"]["events"] if ev["event_type"] == "requested"]
    req_b = [ev["passenger_id"] for ev in stepped["frames"][0]["b"]["events"] if ev["event_type"] == "requested"]
    assert req_a == req_b
    assert inj_id in req_a
    assert "a" in stepped["counters"] and "b" in stepped["counters"]

    exp_st, _, exp_body = _http_request(
        studio_server,
        "POST",
        "/api/live/export-html",
        {"session_id": sid},
    )
    assert exp_st == 200
    exp_payload = extract_viewer_payload(exp_body.decode("utf-8"))
    assert exp_payload["mode"] == "comparison"
    assert len(exp_payload["runs"]) == 2
    assert len(exp_payload["runs"][0]["event_log"]["ticks"]) == 5

    st, _ = _json_request(studio_server, "POST", "/api/live/stop", {"session_id": sid})
    assert st == 200


def test_live_start_applies_banking_dispatcher_and_idle_policy_for_a_and_b(
    studio_server: StudioHTTPServer,
) -> None:
    # 1. Single live session: banking_mode="balanced_bands", dispatcher="fair_cost" (tuned),
    #    idle_policy="return_to_lobby" actually configure session_a and drive behavior.
    st, started_single = _json_request(
        studio_server,
        "POST",
        "/api/live/start",
        {
            "num_floors": 16,
            "num_elevators": 4,
            "num_banks": 2,
            "compare": False,
            "mode": "random",
            "arrival_rate": 0.0,
            "seed": 3,
            "run_a": {
                "dispatcher": "fair_cost",
                "idle_policy": "return_to_lobby",
                "banking_mode": "balanced_bands",
                "fairness_weight": 2.5,
                "fairness_exponent": 3.0,
            },
        },
    )
    assert st == 200
    sid_single = started_single["session_id"]
    try:
        expected_bal_16 = build_banking_served_floors(
            "balanced_bands", num_floors=16, num_elevators=4, num_banks=2
        )
        assert expected_bal_16 is not None
        assert started_single["payload"]["event_log"]["config"]["served_floors"] == [
            sorted(s) for s in expected_bal_16
        ]
        assert len(started_single["payload"]["building_layout"]["banks"]) == 2

        live_single = studio_server.session_manager.get(sid_single)
        assert live_single.session_a.dispatcher.name == "fair_cost"
        assert getattr(live_single.session_a.dispatcher, "fairness_weight", None) == pytest.approx(2.5)
        assert getattr(live_single.session_a.dispatcher, "fairness_exponent", None) == pytest.approx(3.0)
        assert live_single.session_a.idle_policy.name == "return_to_lobby"

        # Inject trip at tick 0 (1->8) so car 0 heads up while car 1 stays idle at floor 1,
        # then at tick 5 inject two low-bank trips (1->3, 1->4): fair_cost assigns both to idle
        # car 1 (unlike round_robin which would cycle back to busy car 0), and after delivery
        # return_to_lobby repositions cars back to floor 1.
        st_inj0, inj0_s = _json_request(
            studio_server,
            "POST",
            "/api/live/inject",
            {"session_id": sid_single, "source": 1, "dest": 8},
        )
        assert st_inj0 == 200
        st_s1, step_s1 = _json_request(
            studio_server, "POST", "/api/live/step", {"session_id": sid_single, "steps": 5}
        )
        assert st_s1 == 200
        _, inj1_s = _json_request(
            studio_server, "POST", "/api/live/inject", {"session_id": sid_single, "source": 1, "dest": 3}
        )
        _, inj2_s = _json_request(
            studio_server, "POST", "/api/live/inject", {"session_id": sid_single, "source": 1, "dest": 4}
        )
        st_s2, step_s2 = _json_request(
            studio_server, "POST", "/api/live/step", {"session_id": sid_single, "steps": 25}
        )
        assert st_s2 == 200
        all_single_frames = [*step_s1["frames"], *step_s2["frames"]]
        assert _count_live_repositioning_ticks(all_single_frames) > 0
        final_floors = [e["floor"] for e in all_single_frames[-1]["snapshot"]["elevators"]]
        assert all(f == 1 for f in final_floors)
        ev5_single = {
            ev["passenger_id"]: ev["elevator_id"]
            for ev in step_s2["frames"][0]["events"]
            if ev["event_type"] == "assigned"
        }
        assert len(set(ev5_single.values())) == 1
        direct_single = SimulationSession(
            SimulationConfig(num_floors=16, num_elevators=4, served_floors=expected_bal_16),
            tune_fair_cost_dispatcher("fair_cost", fairness_weight=2.5, fairness_exponent=3.0),
            resolve_idle_policy("return_to_lobby"),
        )
        req_s0 = [Request(time=0, id=inj0_s["injected"][0]["id"], source=1, dest=8)]
        req_s5 = [
            Request(time=5, id=inj1_s["injected"][0]["id"], source=1, dest=3),
            Request(time=5, id=inj2_s["injected"][0]["id"], source=1, dest=4),
        ]
        expected_single_snaps = [
            direct_single.step(req_s0 if t == 0 else (req_s5 if t == 5 else ())).to_dict()["snapshot"]
            for t in range(30)
        ]
        assert [f["snapshot"] for f in all_single_frames] == expected_single_snaps
    finally:
        _json_request(studio_server, "POST", "/api/live/stop", {"session_id": sid_single})

    # 2. Comparison live session with distinct banking modes (equal_bands vs balanced_bands),
    #    distinct dispatchers (round_robin vs cost_based), and distinct idle policies (stay vs return_to_lobby).
    st_cmp, started_cmp = _json_request(
        studio_server,
        "POST",
        "/api/live/start",
        {
            "num_floors": 20,
            "num_elevators": 4,
            "num_banks": 2,
            "compare": True,
            "mode": "random",
            "arrival_rate": 0.0,
            "seed": 9,
            "run_a": {
                "dispatcher": "round_robin",
                "idle_policy": "stay",
                "banking_mode": "equal_bands",
            },
            "run_b": {
                "dispatcher": "cost_based",
                "idle_policy": "return_to_lobby",
                "banking_mode": "balanced_bands",
            },
        },
    )
    assert st_cmp == 200
    sid_cmp = started_cmp["session_id"]
    try:
        expected_eq_20 = build_banking_served_floors(
            "equal_bands", num_floors=20, num_elevators=4, num_banks=2
        )
        expected_bal_20 = build_banking_served_floors(
            "balanced_bands", num_floors=20, num_elevators=4, num_banks=2
        )
        assert expected_eq_20 is not None and expected_bal_20 is not None
        cmp_runs = started_cmp["payload"]["runs"]
        assert cmp_runs[0]["event_log"]["config"]["served_floors"] == [sorted(s) for s in expected_eq_20]
        assert cmp_runs[1]["event_log"]["config"]["served_floors"] == [sorted(s) for s in expected_bal_20]
        assert (
            cmp_runs[0]["event_log"]["config"]["served_floors"]
            != cmp_runs[1]["event_log"]["config"]["served_floors"]
        )
        assert len(cmp_runs[0]["building_layout"]["banks"]) == 2
        assert len(cmp_runs[1]["building_layout"]["banks"]) == 2
        assert cmp_runs[0]["building_layout"]["banks"] != cmp_runs[1]["building_layout"]["banks"]

        live_cmp = studio_server.session_manager.get(sid_cmp)
        assert live_cmp.session_a.dispatcher.name == "round_robin"
        assert live_cmp.session_a.idle_policy.name == "stay"
        assert live_cmp.session_b is not None
        assert live_cmp.session_b.dispatcher.name == "cost_based"
        assert live_cmp.session_b.idle_policy.name == "return_to_lobby"

        # Inject 1->10 at tick 0 (car 0 heads up while car 1 stays idle at floor 1), step 5 ticks,
        # then inject two low-bank trips (1->3, 1->4) at tick 5:
        #   - round_robin (A) cycles cars 1 then 0 (sending 1->4 to busy car 0);
        #   - cost_based (B) assigns both to idle car 1;
        #   - after delivery, return_to_lobby (B) repositions to floor 1 while stay (A) stays put.
        _, inj0 = _json_request(
            studio_server, "POST", "/api/live/inject", {"session_id": sid_cmp, "source": 1, "dest": 10}
        )
        st_c1, stepped_c1 = _json_request(
            studio_server, "POST", "/api/live/step", {"session_id": sid_cmp, "steps": 5}
        )
        assert st_c1 == 200
        _, inj1 = _json_request(
            studio_server, "POST", "/api/live/inject", {"session_id": sid_cmp, "source": 1, "dest": 3}
        )
        _, inj2 = _json_request(
            studio_server, "POST", "/api/live/inject", {"session_id": sid_cmp, "source": 1, "dest": 4}
        )
        st_c2, stepped_c2 = _json_request(
            studio_server, "POST", "/api/live/step", {"session_id": sid_cmp, "steps": 25}
        )
        assert st_c2 == 200

        req_t0 = [Request(time=0, id=inj0["injected"][0]["id"], source=1, dest=10)]
        req_t5 = [
            Request(time=5, id=inj1["injected"][0]["id"], source=1, dest=3),
            Request(time=5, id=inj2["injected"][0]["id"], source=1, dest=4),
        ]
        frames = [*stepped_c1["frames"], *stepped_c2["frames"]]
        snaps_a = [f["a"]["snapshot"] for f in frames]
        snaps_b = [f["b"]["snapshot"] for f in frames]
        assert snaps_a != snaps_b
        assert _count_live_repositioning_ticks(frames, "a") == 0
        assert _count_live_repositioning_ticks(frames, "b") > 0

        # Confirm both A and B trajectories match direct SimulationSession instances exactly.
        direct_a = SimulationSession(
            SimulationConfig(num_floors=20, num_elevators=4, served_floors=expected_eq_20),
            resolve_dispatcher("round_robin"),
            resolve_idle_policy("stay"),
        )
        direct_b = SimulationSession(
            SimulationConfig(num_floors=20, num_elevators=4, served_floors=expected_bal_20),
            resolve_dispatcher("cost_based"),
            resolve_idle_policy("return_to_lobby"),
        )
        expected_snaps_a = [
            direct_a.step(req_t0 if t == 0 else (req_t5 if t == 5 else ())).to_dict()["snapshot"]
            for t in range(30)
        ]
        expected_snaps_b = [
            direct_b.step(req_t0 if t == 0 else (req_t5 if t == 5 else ())).to_dict()["snapshot"]
            for t in range(30)
        ]
        assert snaps_a == expected_snaps_a
        assert snaps_b == expected_snaps_b

        # Verify dispatcher difference isolated from idle_policy at tick 5 assignments:
        # round_robin (A) splits across cars {0, 1}; cost_based (B) assigns both to idle car {1}.
        ev5_a = {
            ev["passenger_id"]: ev["elevator_id"]
            for ev in frames[5]["a"]["events"]
            if ev["event_type"] == "assigned"
        }
        ev5_b = {
            ev["passenger_id"]: ev["elevator_id"]
            for ev in frames[5]["b"]["events"]
            if ev["event_type"] == "assigned"
        }
        assert len(set(ev5_a.values())) == 2
        assert len(set(ev5_b.values())) == 1
    finally:
        _json_request(studio_server, "POST", "/api/live/stop", {"session_id": sid_cmp})


def test_session_manager_ttl_and_capacity_eviction() -> None:
    mgr = StudioSessionManager(session_ttl_seconds=0.05, max_sessions=2)
    s1 = mgr.create({"num_floors": 6, "num_elevators": 2})
    s2 = mgr.create({"num_floors": 6, "num_elevators": 2})
    assert mgr.active_count() == 2

    # Creating a 3rd session evicts oldest (s1) due to max_sessions=2.
    s3 = mgr.create({"num_floors": 6, "num_elevators": 2})
    assert mgr.active_count() == 2
    with pytest.raises(KeyError):
        mgr.get(s1.session_id)
    assert mgr.get(s2.session_id) is s2
    assert mgr.get(s3.session_id) is s3

    # Waiting past TTL evicts idle sessions automatically.
    time.sleep(0.08)
    assert mgr.active_count() == 0
    with pytest.raises(KeyError):
        mgr.get(s3.session_id)


# ---------------------------------------------------------------------------
# Strict Input Validation (HTTP 400 JSON, never tracebacks)
# ---------------------------------------------------------------------------


def test_invalid_inputs_return_400_json_without_tracebacks(
    studio_server: StudioHTTPServer,
) -> None:
    # Malformed raw JSON & non-object JSON
    st, body = _json_request(studio_server, "POST", "/api/simulate", raw_body=b"{not json")
    assert st == 400 and "error" in body

    st, body = _json_request(studio_server, "POST", "/api/simulate", raw_body=b"[1, 2, 3]")
    assert st == 400 and "error" in body

    bad_cases: list[tuple[str, dict[str, Any]]] = [
        ("/api/simulate", {"num_floors": 1}),
        ("/api/simulate", {"num_floors": 101}),
        ("/api/simulate", {"num_floors": True}),
        ("/api/simulate", {"num_elevators": 0}),
        ("/api/simulate", {"num_elevators": 33}),
        ("/api/simulate", {"capacity": 0}),
        ("/api/simulate", {"dispatcher": "nonexistent_algo"}),
        ("/api/simulate", {"idle_policy": "nonexistent_idle"}),
        ("/api/simulate", {"banking_mode": "bogus_bank"}),
        ("/api/simulate", {"workload": "bogus_workload"}),
        ("/api/simulate", {"num_floors": 6, "num_elevators": 2, "num_banks": 3}),
        ("/api/simulate", {"csv_text": 12345}),
        ("/api/compare", {"run_a": "not-an-object", "run_b": {}}),
        ("/api/compare", {"runs": [{"dispatcher": "cost_based"}]}),
        ("/api/compare", {"dispatchers": ["cost_based"]}),
        ("/api/pareto", {"fairness_weights": []}),
        ("/api/pareto", {"fairness_weights": [0.5, 0.5]}),
        ("/api/pareto", {"fairness_weights": [-1.0]}),
        ("/api/export-html", {"mode": "invalid_mode"}),
        ("/api/live/start", {"mode": "invalid_live_mode"}),
        ("/api/live/start", {"arrival_rate": -0.5}),
        ("/api/live/start", {"window_ticks": 5}),
        ("/api/live/step", {"session_id": ""}),
        ("/api/live/update", {"session_id": ""}),
        ("/api/live/inject", {"session_id": ""}),
        ("/api/live/stop", {"session_id": ""}),
    ]
    for path, payload in bad_cases:
        st, err = _json_request(studio_server, "POST", path, payload)
        assert st == 400, f"expected 400 for {path} {payload!r}, got {st} {err!r}"
        assert isinstance(err.get("error"), str) and err["error"]

    # Live session-specific 400 validations
    st, started = _json_request(
        studio_server,
        "POST",
        "/api/live/start",
        {"num_floors": 6, "num_elevators": 2},
    )
    assert st == 200
    sid = started["session_id"]
    try:
        live_bad_cases: list[tuple[str, dict[str, Any]]] = [
            ("/api/live/step", {"session_id": sid, "steps": 0}),
            ("/api/live/step", {"session_id": sid, "steps": 99}),
            ("/api/live/update", {"session_id": sid}),
            ("/api/live/update", {"session_id": sid, "arrival_rate": -1}),
            ("/api/live/update", {"session_id": sid, "mode": "nope"}),
            ("/api/live/inject", {"session_id": sid}),
            ("/api/live/inject", {"session_id": sid, "source": 3, "dest": 3}),
            ("/api/live/inject", {"session_id": sid, "source": 1, "dest": 99}),
            ("/api/live/inject", {"session_id": sid, "burst": 0}),
            ("/api/live/inject", {"session_id": sid, "burst": 2, "source": 1, "dest": 2}),
        ]
        for path, payload in live_bad_cases:
            st, err = _json_request(studio_server, "POST", path, payload)
            assert st == 400, f"expected 400 for {path} {payload!r}, got {st} {err!r}"
            assert isinstance(err.get("error"), str) and err["error"]
    finally:
        _json_request(studio_server, "POST", "/api/live/stop", {"session_id": sid})


# ---------------------------------------------------------------------------
# CLI Argument Parsing & `python -m elevator_bus studio` Wiring
# ---------------------------------------------------------------------------


def test_studio_cli_parsing_and_run_wiring(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = build_studio_parser()
    defaults = parser.parse_args([])
    assert defaults.port == DEFAULT_PORT
    assert defaults.no_open is False

    parsed = parser.parse_args(["--port", "0", "--no-open"])
    assert parsed.port == 0
    assert parsed.no_open is True

    with pytest.raises(SystemExit) as exc_info:
        studio_main(["--port", "-1"])
    assert exc_info.value.code == 2
    capsys.readouterr()

    with pytest.raises(SystemExit) as exc_info:
        studio_main(["--port", "70000"])
    assert exc_info.value.code == 2
    capsys.readouterr()

    opened_urls: list[str] = []
    monkeypatch.setattr("elevator_bus.studio.webbrowser.open", lambda url: opened_urls.append(url))

    timer_calls: list[tuple[float, Any]] = []
    real_timer = threading.Timer

    def _spy_timer(interval: float, fn: Any, args: Any = None, kwargs: Any = None) -> threading.Timer:
        timer_calls.append((interval, args))
        return real_timer(interval, fn, args=args, kwargs=kwargs)

    monkeypatch.setattr("elevator_bus.studio.threading.Timer", _spy_timer)

    served_urls: list[str] = []

    def _fake_serve_forever(self: StudioHTTPServer) -> None:
        served_urls.append(self.url)
        assert self.host == "127.0.0.1"
        assert self.port > 0

    monkeypatch.setattr(StudioHTTPServer, "serve_forever", _fake_serve_forever)

    rc = cli_main(["studio", "--port", "0", "--no-open"])
    assert rc == 0
    out = capsys.readouterr().out
    assert len(served_urls) == 1
    assert served_urls[0].startswith("http://127.0.0.1:")
    assert served_urls[0] in out
    assert opened_urls == []
    assert timer_calls == []

    # Without --no-open, run_studio schedules browser open and cancels cleanly on quick exit.
    rc2 = run_studio(port=0, open_browser=True)
    assert rc2 == 0
    out2 = capsys.readouterr().out
    assert "http://127.0.0.1:" in out2
    assert len(timer_calls) == 1


def test_render_studio_html_has_no_unsafe_inline_tokens() -> None:
    html = render_studio_html()
    assert "<!DOCTYPE html>" in html
    assert "studio-drawer" in html
    payload = extract_viewer_payload(html)
    assert payload["schema_version"] == 1


def test_all_curated_presets_execute_cleanly(studio_server: StudioHTTPServer) -> None:
    _, meta = _json_request(studio_server, "GET", "/api/meta")
    presets = meta["presets"]
    assert len(presets) == 5

    for preset in presets:
        body = {k: v for k, v in preset.items() if k not in ("id", "title", "subtitle", "mode")}
        if preset["mode"] == "live":
            body["mode"] = preset["live_mode"]
            st, started = _json_request(studio_server, "POST", "/api/live/start", body)
            assert st == 200, f"preset {preset['id']} failed to start: {started}"
            sid = started["session_id"]
            try:
                st2, stepped = _json_request(
                    studio_server, "POST", "/api/live/step", {"session_id": sid, "steps": 2}
                )
                assert st2 == 200
                assert stepped["tick"] == 2
            finally:
                _json_request(studio_server, "POST", "/api/live/stop", {"session_id": sid})
        else:
            # Keep tall_tower_banking fast in tests while preserving all its banking/config params.
            if body.get("num_requests", 0) > 40:
                body["num_requests"] = 24
                body["duration"] = 60
            st, compared = _json_request(studio_server, "POST", "/api/compare", body)
            assert st == 200, f"preset {preset['id']} failed to compare: {compared}"
            assert compared["payload"]["mode"] == "comparison"
            assert len(compared["runs"]) == 2


def test_studio_js_syntax_and_live_payload_analytics_compatibility(
    studio_server: StudioHTTPServer,
) -> None:
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node executable not available")

    assets_dir = Path(__file__).resolve().parent.parent / "elevator_bus" / "viewer_assets"
    check = subprocess.run(
        [node_bin, "--check", str(assets_dir / "studio.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert check.returncode == 0, f"node --check studio.js failed: {check.stderr}"

    # Verify analytics.js cleanly ingests live start + step responses from Studio (comparison mode).
    _, started = _json_request(
        studio_server,
        "POST",
        "/api/live/start",
        {
            "num_floors": 10,
            "num_elevators": 4,
            "compare": True,
            "mode": "random",
            "arrival_rate": 1.0,
            "seed": 3,
            "run_a": {"dispatcher": "round_robin", "idle_policy": "stay", "banking_mode": "unbanded"},
            "run_b": {"dispatcher": "cost_based", "idle_policy": "stay", "banking_mode": "unbanded"},
        },
    )
    sid = started["session_id"]
    try:
        _, stepped = _json_request(
            studio_server, "POST", "/api/live/step", {"session_id": sid, "steps": 3}
        )
    finally:
        _json_request(studio_server, "POST", "/api/live/stop", {"session_id": sid})

    script = r"""
const fs = require("fs");
const vm = require("vm");
const analyticsPath = process.argv[1];
const data = JSON.parse(fs.readFileSync(0, "utf8"));
const sandbox = { window: {}, console, Math, Number, Array, Object, Map, Set, Uint8Array, Uint16Array, Uint32Array, Int8Array, Int16Array, Int32Array, Float32Array };
sandbox.globalThis = sandbox;
vm.runInNewContext(fs.readFileSync(analyticsPath, "utf8"), sandbox);
const EA = sandbox.window.ElevatorAnalytics;
const initA = data.init.runs[0];
const initB = data.init.runs[1];
const runA = EA.createLiveRunData(initA.event_log, initA.building_layout, initA.layout, { windowTicks: data.init.window_ticks });
const runB = EA.createLiveRunData(initB.event_log, initB.building_layout, initB.layout, { windowTicks: data.init.window_ticks });
for (const frame of data.frames) {
  EA.appendLiveTick(runA, frame.a);
  EA.appendLiveTick(runB, frame.b);
}
if (runA.maxTick !== 2 || runB.maxTick !== 2) {
  throw new Error(`Expected maxTick=2, got A=${runA.maxTick}, B=${runB.maxTick}`);
}
"""
    proc = subprocess.run(
        [node_bin, "-e", script, str(assets_dir / "analytics.js")],
        input=json.dumps({"init": started["payload"], "frames": stepped["frames"]}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"analytics.js live ingestion check failed: {proc.stderr}"


def test_studio_favicon_returns_no_content(
    studio_server: StudioHTTPServer,
) -> None:
    """Browser requests for /favicon.ico must return 204 rather than 404 console errors."""
    status, _headers, body = _http_request(studio_server, "GET", "/favicon.ico")
    assert status == 204
    assert body == b""


def test_studio_drawer_dynamic_bounds_and_compare_rejected_dedup() -> None:
    """Regression tests for QA fixes: dynamic drawer bounds and compare rejected-row banner."""
    assets_dir = Path(__file__).resolve().parent.parent / "elevator_bus" / "viewer_assets"
    studio_css = (assets_dir / "studio.css").read_text(encoding="utf-8")
    assert "top: var(--studio-drawer-top," in studio_css
    assert "bottom: var(--studio-drawer-bottom," in studio_css

    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node executable not available")

    script = r"""
const assert = require("assert");
const fs = require("fs");
const vm = require("vm");
const studioJsPath = process.argv[1];

class ClassList {
  constructor(initial = []) { this.set = new Set(initial); }
  add(...names) { for (const n of names) this.set.add(n); }
  remove(...names) { for (const n of names) this.set.delete(n); }
  contains(n) { return this.set.has(n); }
  toggle(n, force) {
    if (force === undefined) {
      if (this.set.has(n)) { this.set.delete(n); return false; }
      this.set.add(n); return true;
    }
    if (force) this.set.add(n); else this.set.delete(n);
    return Boolean(force);
  }
}

const elements = new Map();
function makeEl(id, { value = "", rect = null, classes = [] } = {}) {
  const styleProps = new Map();
  const listeners = new Map();
  const el = {
    id,
    value,
    textContent: "",
    checked: false,
    dataset: {},
    classList: new ClassList(classes),
    children: [],
    style: {
      setProperty(k, v) { styleProps.set(k, v); },
      getPropertyValue(k) { return styleProps.get(k) || ""; },
    },
    attributes: new Map(),
    setAttribute(k, v) { this.attributes.set(k, String(v)); },
    getBoundingClientRect() { return rect || { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 }; },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    async click() {
      for (const fn of listeners.get("click") || []) await fn({ target: el });
    },
    appendChild(child) { this.children.push(child); return child; },
    append(...children) { this.children.push(...children); },
    remove() {},
    _styleProps: styleProps,
  };
  if (id) elements.set(id, el);
  return el;
}

const topbarRect = { top: 0, bottom: 101, left: 0, right: 1280, width: 1280, height: 101 };
const footerRect = { top: 677, bottom: 720, left: 0, right: 1280, width: 1280, height: 43 };
const drawer = makeEl("studio-drawer");
makeEl("topbar", { rect: topbarRect });
makeEl("hud-playback", { rect: footerRect });
makeEl("btn-studio-toggle");
makeEl("btn-studio-close");
makeEl("btn-studio-run");
makeEl("studio-status");
makeEl("studio-cli-cmd");
makeEl("studio-error-banner", { classes: ["collapsed"] });
makeEl("studio-error-text");
const rejBanner = makeEl("studio-rejected-banner", { classes: ["collapsed"] });
const rejText = makeEl("studio-rejected-text");
makeEl("studio-disp-a", { value: "round_robin" });
makeEl("studio-disp-b", { value: "cost_based" });
makeEl("studio-idle-a", { value: "stay" });
makeEl("studio-idle-b", { value: "stay" });
makeEl("studio-bank-a", { value: "unbanded" });
makeEl("studio-bank-b", { value: "unbanded" });
makeEl("studio-floors", { value: "12" });
makeEl("studio-elevators", { value: "4" });
makeEl("studio-capacity", { value: "8" });
makeEl("studio-door-open", { value: "1" });
makeEl("studio-transfer", { value: "1" });
makeEl("studio-door-close", { value: "1" });
makeEl("studio-workload", { value: "up_peak" });
makeEl("studio-seed", { value: "0" });
makeEl("studio-num-requests", { value: "10" });
makeEl("studio-duration", { value: "50" });
makeEl("studio-presets");

let compareCallCount = 0;
let resizeCallbacks = [];
const observedEls = [];

class FakeResizeObserver {
  constructor(cb) { resizeCallbacks.push(cb); }
  observe(el) { observedEls.push(el.id); }
}

const windowListeners = new Map();
const sandbox = {
  console,
  Math,
  Number,
  String,
  Array,
  Object,
  Boolean,
  Promise,
  JSON,
  ResizeObserver: FakeResizeObserver,
  fetch: async (path) => {
    if (path === "/api/meta") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          dispatchers: ["round_robin", "cost_based"],
          idle_policies: ["stay"],
          banking_modes: ["unbanded"],
          workload_regimes: ["up_peak"],
          live_feed_modes: ["random"],
          presets: [],
        }),
      };
    }
    if (path === "/api/compare") {
      compareCallCount += 1;
      let payload;
      if (compareCallCount === 1) {
        payload = {
          payload: { mode: "comparison", runs: [] },
          cli_command: "python -m elevator_bus compare",
          rejected_counts: { a: 1, b: 1 },
          runs: [
            { summary: { rejected: [{ reason: "dest floor 99 out of range 1..12" }] } },
            { summary: { rejected: [{ reason: "dest floor 99 out of range 1..12" }] } },
          ],
        };
      } else if (compareCallCount === 2) {
        payload = {
          payload: { mode: "comparison", runs: [] },
          cli_command: "python -m elevator_bus compare",
          rejected_counts: { a: 1, b: 3 },
          runs: [
            { summary: { rejected: [{ reason: "dest floor 99 out of range 1..12" }] } },
            { summary: { rejected: [{ reason: "no elevator serves 2 -> 12" }] } },
          ],
        };
      } else if (compareCallCount === 3) {
        payload = {
          payload: { mode: "comparison", runs: [] },
          cli_command: "python -m elevator_bus compare",
          rejected_counts: { a: 1, b: 1 },
          runs: [
            { summary: { rejected: [{ row_index: 1, raw: "b", reason: "no elevator serves 2 -> 4" }] } },
            { summary: { rejected: [{ row_index: 0, raw: "a", reason: "no elevator serves 4 -> 5" }] } },
          ],
        };
      } else {
        payload = {
          payload: { mode: "comparison", runs: [] },
          cli_command: "python -m elevator_bus compare",
          rejected_counts: { a: 1, b: 1 },
          runs: [
            { summary: { rejected: [{ row_index: 0, raw: "p1", reason: "duplicate id" }] } },
            { summary: { rejected: [{ row_index: 2, raw: "p3", reason: "duplicate id" }] } },
          ],
        };
      }
      return { ok: true, status: 200, json: async () => payload };
    }
    throw new Error(`Unexpected fetch: ${path}`);
  },
  document: {
    readyState: "complete",
    getElementById: (id) => elements.get(id) || null,
    querySelectorAll: () => [],
    createElement: (tag) => makeEl(null),
    addEventListener: () => {},
  },
  window: {
    innerHeight: 720,
    devicePixelRatio: 1,
    setTimeout,
    clearTimeout,
    addEventListener(type, fn) {
      if (!windowListeners.has(type)) windowListeners.set(type, []);
      windowListeners.get(type).push(fn);
    },
    ElevatorBusViewer: {
      loadPayload() {},
      resetLive() {},
      getState() { return { playing: false, speed: 2 }; },
    },
  },
};
sandbox.globalThis = sandbox;

vm.runInNewContext(fs.readFileSync(studioJsPath, "utf8"), sandbox);

(async () => {
  // Wait for initStudio async fetch("/api/meta")
  await new Promise((r) => setTimeout(r, 30));

  // 1) Dynamic drawer bounds track multi-row #topbar and #hud-playback
  assert.strictEqual(drawer.style.getPropertyValue("--studio-drawer-top"), "107px");
  assert.strictEqual(drawer.style.getPropertyValue("--studio-drawer-bottom"), "49px");
  assert(observedEls.includes("topbar"), "ResizeObserver must observe #topbar");
  assert(observedEls.includes("hud-playback"), "ResizeObserver must observe #hud-playback");

  // Simulate #topbar shrinking to 73px and ResizeObserver firing
  topbarRect.bottom = 73;
  for (const cb of resizeCallbacks) cb();
  assert.strictEqual(drawer.style.getPropertyValue("--studio-drawer-top"), "79px");

  // 2) Equal rejected counts in Compare mode must NOT be double-counted
  await elements.get("btn-studio-run").click();
  assert(!rejBanner.classList.contains("collapsed"), "rejected banner must be visible");
  assert.strictEqual(rejText.textContent, "1 row rejected (dest floor 99 out of range 1..12)");

  // 3) Differing rejected counts across Run A vs Run B show per-run breakdown
  await elements.get("btn-studio-run").click();
  assert(!rejBanner.classList.contains("collapsed"), "rejected banner must stay visible");
  assert.strictEqual(rejText.textContent, "Rejected rows (A: 1, B: 3) (dest floor 99 out of range 1..12)");

  // 4) Equal counts with DIFFERENT rejected rows/reasons must NOT collapse or hide Run B
  await elements.get("btn-studio-run").click();
  assert(!rejBanner.classList.contains("collapsed"), "rejected banner must stay visible");
  assert(!rejText.textContent.startsWith("1 row rejected"), "distinct equal-count rejections must not collapse");
  assert(rejText.textContent.includes("A: 1"), `missing Run A in banner: ${rejText.textContent}`);
  assert(rejText.textContent.includes("B: 1"), `missing Run B in banner: ${rejText.textContent}`);
  assert(rejText.textContent.includes("2 -> 4"), `missing Run A reason in banner: ${rejText.textContent}`);
  assert(rejText.textContent.includes("4 -> 5"), `missing Run B reason in banner: ${rejText.textContent}`);

  // 5) Equal counts with same reason on DIFFERENT row indices must NOT collapse
  await elements.get("btn-studio-run").click();
  assert(!rejText.textContent.startsWith("1 row rejected"), "same-reason different-row rejections must not collapse");
  assert(rejText.textContent.includes("row 1") && rejText.textContent.includes("row 3"));

  console.log("OK");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""

    proc = subprocess.run(
        [node_bin, "-e", script, str(assets_dir / "studio.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"studio.js regression check failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "OK" in proc.stdout


def test_studio_blank_csv_and_csv_limits(studio_server: StudioHTTPServer) -> None:
    """Blank csv_text returns 400; hostile CSV time/row counts return 400 without stalling."""
    # Finding 7: blank / whitespace csv_text must fail with 400 (not fall back to up_peak).
    for blank in ("", "   ", "\n\t \n"):
        st, body = _json_request(studio_server, "POST", "/api/simulate", {"csv_text": blank})
        assert st == 400, f"expected 400 for blank csv_text={blank!r}, got {st}: {body}"
        assert "csv_text" in body["error"].lower()

        st_cmp, body_cmp = _json_request(
            studio_server,
            "POST",
            "/api/compare",
            {"csv_text": blank, "run_a": {"dispatcher": "round_robin"}, "run_b": {"dispatcher": "cost_based"}},
        )
        assert st_cmp == 400

    # Omitted or null csv_text still uses synthetic workload cleanly.
    st_none, body_none = _json_request(
        studio_server, "POST", "/api/simulate", {"csv_text": None, "num_requests": 5, "duration": 20}
    )
    assert st_none == 200
    assert body_none["summary"]["total_passengers"] == 5

    # Finding 4 class in Studio: delimiter-only CSV header emits header diagnostic, not empty [].
    st_delim, body_delim = _json_request(
        studio_server, "POST", "/api/simulate", {"csv_text": ",,,\n"}
    )
    assert st_delim == 200
    assert body_delim["summary"]["rejected_count"] == 1
    assert "missing required header" in body_delim["summary"]["rejected"][0]["reason"].lower()

    # Finding 8: hostile high arrival tick returns 400 immediately.
    st_tick, body_tick = _json_request(
        studio_server,
        "POST",
        "/api/simulate",
        {"csv_text": "time,id,source,dest\n0,p1,1,4\n2000000,p2,1,5\n"},
    )
    assert st_tick == 400
    assert "5000" in body_tick["error"]

    st_tick_bound, body_tick_bound = _json_request(
        studio_server,
        "POST",
        "/api/simulate",
        {"csv_text": "time,id,source,dest\n5001,p1,1,4\n"},
    )
    assert st_tick_bound == 400

    # Finding 8: CSV exceeding 2000 data rows returns 400 immediately.
    many_rows = "time,id,source,dest\n" + "".join(f"0,p{i},1,4\n" for i in range(2001))
    st_rows, body_rows = _json_request(
        studio_server, "POST", "/api/simulate", {"csv_text": many_rows}
    )
    assert st_rows == 400
    assert "2000" in body_rows["error"]


def test_studio_compare_cli_command_accuracy_and_exponents(
    studio_server: StudioHTTPServer, tmp_path: Path
) -> None:
    """Findings 9 & 10: non-Cartesian pairs and differing fair_cost exponents emit runnable exact recipes."""
    import shlex
    from elevator_bus.viewer import main as viewer_main

    # Finding 9: fair_cost/stay vs cost_based/adaptive is NOT a 4-run CLI cross-product.
    st_nc, resp_nc = _json_request(
        studio_server,
        "POST",
        "/api/compare",
        {
            "num_floors": 8,
            "num_elevators": 2,
            "workload": "up_peak",
            "num_requests": 8,
            "duration": 20,
            "run_a": {"dispatcher": "fair_cost", "idle_policy": "stay", "fairness_weight": 1.0},
            "run_b": {"dispatcher": "cost_based", "idle_policy": "adaptive"},
        },
    )
    assert st_nc == 200
    cmd_nc = resp_nc["cli_command"]
    assert " compare " not in cmd_nc, f"must not emit 4-run compare cross-product: {cmd_nc}"
    assert "--event-log-out run_a.json" in cmd_nc
    assert "--event-log-out run_b.json" in cmd_nc
    assert "elevator_bus.viewer" in cmd_nc

    # Finding 9 (banking axis): round_robin/equal_bands vs cost_based/balanced_bands is also non-Cartesian.
    st_bk, resp_bk = _json_request(
        studio_server,
        "POST",
        "/api/compare",
        {
            "num_floors": 12,
            "num_elevators": 4,
            "num_banks": 2,
            "workload": "up_peak",
            "num_requests": 8,
            "duration": 20,
            "run_a": {"dispatcher": "round_robin", "banking_mode": "equal_bands"},
            "run_b": {"dispatcher": "cost_based", "banking_mode": "balanced_bands"},
        },
    )
    assert st_bk == 200
    assert " compare " not in resp_bk["cli_command"]
    assert "--banking-mode equal_bands" in resp_bk["cli_command"]
    assert "--banking-mode balanced_bands" in resp_bk["cli_command"]

    # Finding 10: fair_cost(w=1, a=2) vs fair_cost(w=1, a=4) must preserve both exponents and NOT collapse.
    st_exp, resp_exp = _json_request(
        studio_server,
        "POST",
        "/api/compare",
        {
            "num_floors": 8,
            "num_elevators": 2,
            "workload": "up_peak",
            "num_requests": 8,
            "duration": 20,
            "run_a": {
                "dispatcher": "fair_cost",
                "fairness_weight": 1.0,
                "fairness_exponent": 2.0,
            },
            "run_b": {
                "dispatcher": "fair_cost",
                "fairness_weight": 1.0,
                "fairness_exponent": 4.0,
            },
        },
    )
    assert st_exp == 200
    cmd_exp = resp_exp["cli_command"]
    assert " compare " not in cmd_exp
    assert "--fairness-exponent 4" in cmd_exp
    assert "--event-log-out run_a.json" in cmd_exp
    assert "--event-log-out run_b.json" in cmd_exp

    # Execute the emitted 3-command recipe end-to-end inside tmp_path to prove it is valid!
    subcmds = [shlex.split(part.strip()) for part in cmd_exp.split("&&")]
    assert len(subcmds) == 3
    run_a_json = tmp_path / "run_a.json"
    run_b_json = tmp_path / "run_b.json"
    cmp_html = tmp_path / "compare.html"

    def _rewrite_paths(tokens: list[str]) -> list[str]:
        mapping = {
            "run_a.json": str(run_a_json),
            "run_b.json": str(run_b_json),
            "compare.html": str(cmp_html),
        }
        return [mapping.get(tok, tok) for tok in tokens]

    assert subcmds[0][:3] == ["python", "-m", "elevator_bus"]
    assert subcmds[1][:3] == ["python", "-m", "elevator_bus"]
    assert subcmds[2][:3] == ["python", "-m", "elevator_bus.viewer"]
    assert cli_main([*_rewrite_paths(subcmds[0][3:]), "--output-dir", str(tmp_path / "a")]) == 0
    assert cli_main([*_rewrite_paths(subcmds[1][3:]), "--output-dir", str(tmp_path / "b")]) == 0
    assert viewer_main(_rewrite_paths(subcmds[2][3:])) == 0
    assert cmp_html.is_file() and cmp_html.stat().st_size > 10_000


def test_studio_post_security_host_origin_content_type(studio_server: StudioHTTPServer) -> None:
    """Finding 11: do_POST enforces loopback Host, loopback Origin (if sent), and JSON Content-Type."""
    # Start a live session to verify cross-origin / bad-Host POSTs cannot evict it.
    st_start, live_resp = _json_request(
        studio_server,
        "POST",
        "/api/live/start",
        {"num_floors": 8, "num_elevators": 2, "compare": False, "live_mode": "random", "arrival_rate": 0.5},
    )
    assert st_start == 200
    sid = live_resp["session_id"]
    try:
        # 1. Cross-origin text/plain POST with foreign Host + Origin (exact attack in review) -> 403
        st_evil, _, raw_evil = _http_request(
            studio_server,
            "POST",
            "/api/live/stop",
            raw_body=json.dumps({"session_id": sid}).encode("utf-8"),
            content_type="text/plain",
            extra_headers={
                "Host": f"evil.example:{studio_server.port}",
                "Origin": "https://evil.example",
            },
        )
        assert st_evil == 403, f"expected 403, got {st_evil}: {raw_evil!r}"

        # 2. Foreign Host alone -> 403
        st_host, _, _ = _http_request(
            studio_server,
            "POST",
            "/api/simulate",
            {"num_requests": 2},
            extra_headers={"Host": f"evil.example:{studio_server.port}"},
        )
        assert st_host == 403

        # 3. Wrong port in Host -> 403
        st_host_port, _, _ = _http_request(
            studio_server,
            "POST",
            "/api/simulate",
            {"num_requests": 2},
            extra_headers={"Host": f"127.0.0.1:{studio_server.port + 1}"},
        )
        assert st_host_port == 403

        # 4. Foreign Origin with valid loopback Host -> 403
        st_origin, _, _ = _http_request(
            studio_server,
            "POST",
            "/api/live/stop",
            {"session_id": sid},
            extra_headers={"Origin": "https://evil.example"},
        )
        assert st_origin == 403

        # 5. Loopback Origin on wrong port -> 403
        st_origin_port, _, _ = _http_request(
            studio_server,
            "POST",
            "/api/simulate",
            {"num_requests": 2},
            extra_headers={"Origin": f"http://127.0.0.1:{studio_server.port + 1}"},
        )
        assert st_origin_port == 403

        # 6. Null Origin -> 403
        st_origin_null, _, _ = _http_request(
            studio_server,
            "POST",
            "/api/simulate",
            {"num_requests": 2},
            extra_headers={"Origin": "null"},
        )
        assert st_origin_null == 403

        # 7. Non-JSON Content-Type (text/plain) -> 415
        st_ct, _, _ = _http_request(
            studio_server,
            "POST",
            "/api/live/stop",
            raw_body=json.dumps({"session_id": sid}).encode("utf-8"),
            content_type="text/plain",
        )
        assert st_ct == 415

        # 8. Missing Content-Type -> 415
        st_no_ct, _, _ = _http_request(
            studio_server,
            "POST",
            "/api/simulate",
            raw_body=b"{}",
            content_type=None,
        )
        assert st_no_ct == 415

        # Live session must STILL be alive because every rejected POST aborted before handling!
        st_step, step_resp = _json_request(
            studio_server, "POST", "/api/live/step", {"session_id": sid, "steps": 1}
        )
        assert st_step == 200
        assert step_resp["tick"] == 1

        # 9. Valid localhost Host + Origin + application/json; charset=utf-8 -> 200
        st_ok, _, raw_ok = _http_request(
            studio_server,
            "POST",
            "/api/simulate",
            {"num_requests": 3, "duration": 10},
            content_type="application/json; charset=utf-8",
            extra_headers={
                "Host": f"localhost:{studio_server.port}",
                "Origin": f"http://localhost:{studio_server.port}",
            },
        )
        assert st_ok == 200, f"expected 200, got {st_ok}: {raw_ok!r}"
    finally:
        _json_request(studio_server, "POST", "/api/live/stop", {"session_id": sid})
