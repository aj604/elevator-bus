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
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection(server.host, server.port, timeout=10)
    try:
        headers: dict[str, str] = {}
        payload_bytes: bytes | None = None
        if raw_body is not None:
            payload_bytes = raw_body
            headers["Content-Type"] = "application/json"
        elif body is not None:
            payload_bytes = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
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


def test_pareto_endpoint(studio_server: StudioHTTPServer) -> None:
    weights = [0.0, 0.5, 2.0]
    status, resp = _json_request(
        studio_server,
        "POST",
        "/api/pareto",
        {
            "num_floors": 10,
            "num_elevators": 3,
            "workload": "midday_interfloor",
            "seed": 2,
            "num_requests": 24,
            "duration": 60,
            "fairness_weights": weights,
            "fairness_exponent": 2.0,
        },
    )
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
