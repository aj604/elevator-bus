"""Seam 2 and CLI tests for the comparison runner, sweeps, formatter, and unified CLI."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from elevator_bus import (
    BANKING_MODES,
    ComparisonRun,
    Dispatcher,
    DistributionStats,
    ElevatorSummary,
    EventLog,
    EventType,
    FairCostDispatcher,
    IdlePolicy,
    InvalidAssignmentError,
    Request,
    SimulationConfig,
    StayIdlePolicy,
    SummaryStats,
    SystemSnapshot,
    TimingConfig,
    UnknownStrategyError,
    aggregate_idle_share,
    build_banking_served_floors,
    compute_balanced_bands,
    compute_summary,
    format_comparison_table,
    generate_tall_building_stress,
    generate_up_peak,
    list_dispatchers,
    list_idle_policies,
    register_dispatcher,
    register_idle_policy,
    run_comparison,
    simulate,
    unregister_dispatcher,
    unregister_idle_policy,
    write_comparison_outputs,
)
from elevator_bus.cli import build_compare_parser, build_parser, main as cli_main

SAMPLE_CSV = (
    "time,id,source,dest\n"
    "0,p1,1,8\n"
    "0,p2,1,4\n"
    "2,p3,7,1\n"
    "4,p4,3,9\n"
    "6,p5,9,2\n"
)


class _HighestIdDispatcher(Dispatcher):
    """Custom test dispatcher that always picks the highest eligible elevator id."""

    name = "highest_id_custom"

    def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
        eligible = [e.id for e in snapshot.elevators if e.serves(request.source, request.dest)]
        return max(eligible)


def _parse_table_rows(table: str) -> tuple[list[str], list[dict[str, str]]]:
    """Parse aligned comparison table into header names and per-row column dicts."""
    lines = [line for line in table.splitlines() if line.strip()]
    assert len(lines) >= 3, f"expected header, rule, and data rows; got:\n{table}"
    rule = lines[1]
    spans: list[tuple[int, int]] = []
    idx = 0
    while idx < len(rule):
        if rule[idx] == "-":
            start = idx
            while idx < len(rule) and rule[idx] == "-":
                idx += 1
            spans.append((start, idx))
        else:
            idx += 1
    headers = [lines[0][s:e].strip() for s, e in spans]
    rows = [
        {headers[i]: line[s:e].strip() for i, (s, e) in enumerate(spans)}
        for line in lines[2:]
    ]
    return headers, rows


# ---------------------------------------------------------------------------
# Criterion 1: Programmatic comparison runner & custom dispatcher discovery
# ---------------------------------------------------------------------------


def test_run_comparison_runs_all_registered_dispatchers_deterministically() -> None:
    requests = generate_up_peak(num_floors=10, num_requests=25, duration=60, seed=42)
    config = SimulationConfig(num_floors=10, num_elevators=3, capacity=6)

    # Pass a single-use generator to prove requests are materialized once for all runs.
    res1 = run_comparison((r for r in requests), config=config)
    res2 = run_comparison(requests, config=config)

    expected_dispatchers = list_dispatchers()
    assert len(expected_dispatchers) >= 5
    assert tuple(r.dispatcher_name for r in res1.runs) == expected_dispatchers
    assert tuple(r.label for r in res1.runs) == expected_dispatchers
    assert res1.config == config

    for r1, r2 in zip(res1.runs, res2.runs, strict=True):
        assert r1.event_log.config == config
        assert r1.event_log.to_dict() == r2.event_log.to_dict()
        assert r1.summary == compute_summary(r1.event_log)
        assert r1.summary == r2.summary
        assert r1.summary.total_passengers == len(requests)
        assert r1.idle_policy_name == "stay"
        assert r1.banking_mode is None

    assert format_comparison_table(res1) == format_comparison_table(res2)


def test_run_comparison_automatically_includes_custom_registered_dispatcher() -> None:
    alias_name = "zzz_custom_alias_disp"
    register_dispatcher(alias_name, _HighestIdDispatcher)
    try:
        assert alias_name in list_dispatchers()
        reqs = [Request(0, "p1", 1, 6), Request(1, "p2", 2, 5)]
        config = SimulationConfig(num_floors=8, num_elevators=3)

        result = run_comparison(reqs, config=config)
        labels = [r.label for r in result.runs]
        assert alias_name in labels

        custom_run = next(r for r in result.runs if r.label == alias_name)
        assert custom_run.dispatcher_name == alias_name
        assert custom_run.event_log.dispatcher_name == alias_name
        assert custom_run.summary.dispatcher_name == alias_name
        assert custom_run.summary == compute_summary(custom_run.event_log)
        assigned_ids = [
            ev.elevator_id for ev in custom_run.event_log.events if ev.event_type.value == "assigned"
        ]
        assert assigned_ids == [2, 2]

        table = format_comparison_table(result)
        assert alias_name in table
    finally:
        unregister_dispatcher(alias_name)

    # Alias idle policy key differing from instance.name is preserved in EventLog and run.
    idle_alias = "zzz_custom_idle_alias"
    register_idle_policy(idle_alias, StayIdlePolicy)
    try:
        res_idle = run_comparison(
            [Request(0, "p1", 1, 5)],
            config=SimulationConfig(num_floors=6, num_elevators=2),
            dispatchers=("round_robin",),
            idle_policy=idle_alias,
        )
        assert res_idle.runs[0].idle_policy_name == idle_alias
        assert res_idle.runs[0].event_log.idle_policy_name == idle_alias
    finally:
        unregister_idle_policy(idle_alias)

    # Duplicate dispatcher instances sharing .name receive disambiguated unique labels.
    dup_res = run_comparison(
        [Request(0, "p1", 1, 5)],
        config=SimulationConfig(num_floors=6, num_elevators=2),
        dispatchers=[_HighestIdDispatcher(), _HighestIdDispatcher()],
    )
    assert [r.label for r in dup_res.runs] == ["highest_id_custom", "highest_id_custom #2"]

    # Mixing an IdlePolicy instance with a registered name string is order-independent.
    mixed_idle = run_comparison(
        [Request(0, "p1", 1, 5)],
        config=SimulationConfig(num_floors=6, num_elevators=2),
        dispatchers=("round_robin",),
        idle_policies=[StayIdlePolicy(), "stay"],
    )
    assert len(mixed_idle.runs) == 2
    assert [r.label for r in mixed_idle.runs] == ["round_robin / stay", "round_robin / stay #2"]


# ---------------------------------------------------------------------------
# Criterion 2: Idle policy, fairness Pareto, and express banking sweeps
# ---------------------------------------------------------------------------


def test_run_comparison_sweeps_idle_policies() -> None:
    reqs = [
        Request(0, "p1", 1, 8),
        Request(0, "p2", 1, 7),
        Request(40, "p3", 1, 8),
        Request(80, "p4", 1, 7),
    ]
    config = SimulationConfig(num_floors=8, num_elevators=2, capacity=1)
    policies = list_idle_policies()

    result = run_comparison(
        reqs,
        config=config,
        dispatchers=("cost_based", "round_robin"),
        idle_policies=policies,
    )

    assert len(result.runs) == 2 * len(policies)
    pairs = [(r.dispatcher_name, r.idle_policy_name) for r in result.runs]
    assert pairs == [(d, p) for p in policies for d in ("cost_based", "round_robin")]
    # Labels are unique and include the idle policy name.
    assert len({r.label for r in result.runs}) == len(result.runs)
    for run in result.runs:
        assert run.idle_policy_name in run.label
        assert run.event_log.idle_policy_name == run.idle_policy_name
        assert run.summary == compute_summary(run.event_log)

    # Verify return_to_lobby actually lowers wait for the second lobby request vs stay.
    stay_run = next(
        r for r in result.runs if r.dispatcher_name == "cost_based" and r.idle_policy_name == "stay"
    )
    lobby_run = next(
        r
        for r in result.runs
        if r.dispatcher_name == "cost_based" and r.idle_policy_name == "return_to_lobby"
    )
    assert stay_run.summary.wait_time is not None and lobby_run.summary.wait_time is not None
    assert lobby_run.summary.wait_time.avg < stay_run.summary.wait_time.avg

    # Single idle_policy parameter selects that policy without sweeping.
    single_lobby = run_comparison(
        reqs,
        config=config,
        dispatchers=("cost_based",),
        idle_policy="return_to_lobby",
    )
    assert len(single_lobby.runs) == 1
    assert single_lobby.runs[0].idle_policy_name == "return_to_lobby"
    assert single_lobby.runs[0].event_log.to_dict() == lobby_run.event_log.to_dict()


def test_run_comparison_fairness_weight_pareto_sweep(tmp_path: Path) -> None:
    # Skewed workload where higher fairness_weight prevents long wait for upper-floor passengers.
    reqs = [
        Request(0, "down1", 8, 1),
        Request(0, "down2", 8, 1),
        Request(0, "far1", 20, 1),
        Request(0, "far2", 19, 1),
        Request(2, "l1", 3, 5),
        Request(3, "l2", 4, 6),
        Request(5, "l3", 6, 8),
        Request(7, "l4", 7, 9),
        Request(9, "l5", 8, 10),
        Request(11, "l6", 9, 11),
        Request(13, "l7", 10, 12),
        Request(15, "l8", 11, 13),
        Request(17, "l9", 12, 14),
        Request(19, "l10", 13, 15),
    ]
    config = SimulationConfig(
        num_floors=20,
        num_elevators=2,
        capacity=4,
        starting_floors=(1, 8),
    )

    result = run_comparison(
        reqs,
        config=config,
        dispatchers=("cost_based", "fair_cost"),
        fairness_weights=(0.0, 0.5, 1.0, 2.0),
    )

    assert [r.label for r in result.runs] == [
        "cost_based",
        "fair_cost(w=0)",
        "fair_cost(w=0.5)",
        "fair_cost(w=1)",
        "fair_cost(w=2)",
    ]

    by_label = {r.label: r for r in result.runs}
    # fair_cost(w=0) recovers cost_based identically.
    assert by_label["fair_cost(w=0)"].event_log.ticks == by_label["cost_based"].event_log.ticks
    assert by_label["fair_cost(w=0)"].event_log.events == by_label["cost_based"].event_log.events
    assert by_label["fair_cost(w=0)"].fairness_weight == 0.0
    assert by_label["fair_cost(w=0)"].fairness_exponent == FairCostDispatcher.DEFAULT_FAIRNESS_EXPONENT

    # Positive fairness weight reduces max wait relative to w=0 (Fairness vs. Efficiency).
    w0_wait = by_label["fair_cost(w=0)"].summary.wait_time
    w1_wait = by_label["fair_cost(w=1)"].summary.wait_time
    assert w0_wait is not None and w1_wait is not None
    assert w1_wait.max < w0_wait.max

    # Writing outputs creates one distinct EventLog JSON per run (no overwrites).
    artifacts = write_comparison_outputs(result, tmp_path / "pareto")
    assert len(artifacts.event_log_paths) == 5
    assert len(set(artifacts.event_log_paths.values())) == 5
    for run in result.runs:
        path = artifacts.event_log_paths[run.label]
        assert path.exists()
        reloaded = EventLog.from_json(path.read_text(encoding="utf-8"))
        assert compute_summary(reloaded) == run.summary


def test_run_comparison_fairness_exponent_custom_and_default_dispatchers() -> None:
    reqs = [Request(0, "p1", 1, 8), Request(1, "p2", 8, 1)]
    config = SimulationConfig(num_floors=8, num_elevators=2)

    # With dispatchers=None and fairness_weights, all registered dispatchers run and fair_cost expands.
    res = run_comparison(
        reqs,
        config=config,
        fairness_weights=(0.0, 2.0),
        fairness_exponent=3.0,
    )
    labels = [r.label for r in res.runs]
    assert "cost_based" in labels
    assert "round_robin" in labels
    assert "fair_cost(w=0,a=3)" in labels
    assert "fair_cost(w=2,a=3)" in labels
    assert "fair_cost" not in labels

    # fairness_exponent alone customizes fair_cost.
    res_exp = run_comparison(
        reqs,
        config=config,
        dispatchers=("fair_cost",),
        fairness_exponent=3.0,
    )
    assert len(res_exp.runs) == 1
    assert res_exp.runs[0].label == "fair_cost(w=1,a=3)"
    assert res_exp.runs[0].fairness_exponent == 3.0


def test_build_banking_served_floors_layouts_and_car_expansion() -> None:
    assert build_banking_served_floors("unbanded", num_floors=60, num_elevators=6, num_banks=3) is None

    eq = build_banking_served_floors("equal_bands", num_floors=60, num_elevators=6, num_banks=3)
    assert eq is not None
    assert len(eq) == 6
    assert eq[0] == eq[1]
    assert eq[2] == eq[3]
    assert eq[4] == eq[5]
    # 59 non-lobby floors across 3 equal banks -> 20, 20, 19 (+ Floor 1 each)
    assert (len(eq[0]) - 1, len(eq[2]) - 1, len(eq[4]) - 1) == (20, 20, 19)
    for band in eq:
        assert 1 in band

    timing = TimingConfig(door_open_ticks=1, transfer_ticks_per_passenger=1, door_close_ticks=1)
    bal = build_banking_served_floors(
        "balanced_bands",
        num_floors=60,
        num_elevators=6,
        num_banks=3,
        capacity=8,
        timing=timing,
    )
    assert bal is not None
    assert len(bal) == 6
    expected_banks = compute_balanced_bands(
        60, 3, cars_per_bank=(2, 2, 2), capacity=8, timing=timing
    )
    assert bal == (
        expected_banks[0],
        expected_banks[0],
        expected_banks[1],
        expected_banks[1],
        expected_banks[2],
        expected_banks[2],
    )
    # Lower bank serves strictly more floors than upper bank in RTT-balanced layout.
    assert len(expected_banks[0]) > len(expected_banks[2])

    # Uneven elevator count: 5 elevators across 2 banks -> cars_per_bank = (3, 2).
    uneven = build_banking_served_floors("balanced_bands", num_floors=30, num_elevators=5, num_banks=2)
    assert uneven is not None
    assert len(uneven) == 5
    expected_uneven = compute_balanced_bands(30, 2, cars_per_bank=(3, 2))
    assert uneven[:3] == (expected_uneven[0],) * 3
    assert uneven[3:] == (expected_uneven[1],) * 2

    # Default num_banks (num_banks=None) adapts to elevator count: <=3 -> E banks, >=4 -> E//2 banks.
    default_2 = build_banking_served_floors("equal_bands", num_floors=20, num_elevators=2)
    assert default_2 is not None and len(set(default_2)) == 2
    default_4 = build_banking_served_floors("equal_bands", num_floors=20, num_elevators=4)
    assert default_4 is not None and len(set(default_4)) == 2
    default_6 = build_banking_served_floors("equal_bands", num_floors=20, num_elevators=6)
    assert default_6 is not None and len(set(default_6)) == 3

    # floor_weights is forwarded to compute_balanced_bands and shifts band boundaries.
    heavy_low = {2: 80.0}
    weighted_bal = build_banking_served_floors(
        "balanced_bands",
        num_floors=20,
        num_elevators=4,
        num_banks=2,
        floor_weights=heavy_low,
    )
    unweighted_bal = build_banking_served_floors(
        "balanced_bands",
        num_floors=20,
        num_elevators=4,
        num_banks=2,
    )
    expected_weighted = compute_balanced_bands(20, 2, cars_per_bank=(2, 2), floor_weights=heavy_low)
    assert weighted_bal == (
        expected_weighted[0],
        expected_weighted[0],
        expected_weighted[1],
        expected_weighted[1],
    )
    assert weighted_bal != unweighted_bal


def test_run_comparison_express_banking_sweep() -> None:
    reqs = generate_tall_building_stress(num_floors=40, num_requests=60, duration=150, seed=3)
    config = SimulationConfig(num_floors=40, num_elevators=6, capacity=8)

    result = run_comparison(
        reqs,
        config=config,
        dispatchers=("cost_based",),
        banking_modes=BANKING_MODES,
        num_banks=3,
    )

    assert len(result.runs) == 3
    assert [r.banking_mode for r in result.runs] == ["unbanded", "equal_bands", "balanced_bands"]
    assert [r.label for r in result.runs] == [
        "cost_based / unbanded",
        "cost_based / equal_bands",
        "cost_based / balanced_bands",
    ]

    unbanded_run, equal_run, balanced_run = result.runs
    # Unbanded serves all 40 floors on every elevator.
    assert unbanded_run.event_log.config.served_floors is None
    assert unbanded_run.event_log.config.resolved_served_floors() == (
        frozenset(range(1, 41)),
    ) * 6

    # Equal and balanced bands have 6 per-elevator served_floors and differ from each other.
    eq_served = equal_run.event_log.config.served_floors
    bal_served = balanced_run.event_log.config.served_floors
    assert eq_served is not None and bal_served is not None
    assert len(eq_served) == 6 and len(bal_served) == 6
    assert eq_served != bal_served
    assert len(bal_served[0]) > len(bal_served[-1])

    # Lobby-anchored tall_building_stress has zero rejected requests across all banking modes.
    for run in result.runs:
        assert run.summary.rejected_count == 0
        assert run.summary.total_passengers == len(reqs)
        assert run.summary == compute_summary(run.event_log)

    table = format_comparison_table(result)
    headers, rows = _parse_table_rows(table)
    assert "Banking" in headers
    assert [row["Banking"] for row in rows] == ["unbanded", "equal_bands", "balanced_bands"]


def test_run_comparison_validation_errors() -> None:
    reqs = [Request(0, "p1", 1, 5)]
    cfg = SimulationConfig(num_floors=6, num_elevators=2)

    with pytest.raises(TypeError, match="SimulationConfig"):
        run_comparison(reqs, config="bad")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="dispatchers cannot be empty"):
        run_comparison(reqs, config=cfg, dispatchers=[])
    with pytest.raises(ValueError, match="duplicate dispatcher"):
        run_comparison(reqs, config=cfg, dispatchers=["cost_based", "cost_based"])
    with pytest.raises(ValueError, match="Cannot pass both 'idle_policy' and 'idle_policies'"):
        run_comparison(reqs, config=cfg, idle_policy="stay", idle_policies=["stay"])
    with pytest.raises(ValueError, match="idle_policies cannot be empty"):
        run_comparison(reqs, config=cfg, idle_policies=[])
    with pytest.raises(ValueError, match="duplicate idle policy"):
        run_comparison(reqs, config=cfg, idle_policies=["stay", "stay"])
    with pytest.raises(ValueError, match="fairness_weights cannot be empty"):
        run_comparison(reqs, config=cfg, fairness_weights=[])
    with pytest.raises(ValueError, match="duplicate fairness_weight"):
        run_comparison(reqs, config=cfg, fairness_weights=[1.0, 1.0])
    with pytest.raises(ValueError, match="fairness_weights requires 'fair_cost'"):
        run_comparison(reqs, config=cfg, dispatchers=["cost_based"], fairness_weights=[0.5])
    with pytest.raises(ValueError, match="fairness_exponent requires 'fair_cost'"):
        run_comparison(reqs, config=cfg, dispatchers=["cost_based"], fairness_exponent=3.0)
    with pytest.raises(ValueError, match="banking_modes cannot be empty"):
        run_comparison(reqs, config=cfg, banking_modes=[])
    with pytest.raises(ValueError, match="Unknown banking mode"):
        run_comparison(reqs, config=cfg, banking_modes=["bogus"])
    with pytest.raises(ValueError, match="duplicate banking mode"):
        run_comparison(reqs, config=cfg, banking_modes=["unbanded", "unbanded"])
    with pytest.raises(ValueError, match="num_banks requires banking_modes"):
        run_comparison(reqs, config=cfg, num_banks=2)
    with pytest.raises(ValueError, match="num_banks .* cannot exceed num_elevators"):
        build_banking_served_floors("equal_bands", num_floors=10, num_elevators=2, num_banks=3)
    with pytest.raises(ValueError, match="num_banks .* cannot exceed non-lobby floor count"):
        build_banking_served_floors("equal_bands", num_floors=2, num_elevators=4, num_banks=2)
    with pytest.raises(ValueError, match="num_banks must be an integer >= 1"):
        build_banking_served_floors("unbanded", num_floors=10, num_elevators=2, num_banks=0)


# ---------------------------------------------------------------------------
# Criterion 3 & 5: Pure Seam 2 formatter consistency with compute_summary
# ---------------------------------------------------------------------------


def test_format_comparison_table_matches_compute_summary_per_event_log() -> None:
    reqs = [
        Request(0, "p1", 1, 6),
        Request(0, "p2", 1, 6),
        Request(0, "p3", 1, 6),
        Request(1, "p4", 5, 1),
        Request(3, "p5", 2, 6),
    ]
    # Small capacity=1 forces missed pickups so missed_pickups formatting is exercised.
    config = SimulationConfig(num_floors=6, num_elevators=2, capacity=1)
    result = run_comparison(reqs, config=config)

    table = format_comparison_table(result)
    headers, rows = _parse_table_rows(table)
    assert headers == [
        "Run",
        "Idle",
        "Mean Total",
        "Mean Wait",
        "P95 Wait",
        "Max Wait",
        "Mean Travel",
        "Missed",
        "Idle Share",
    ]
    assert len(rows) == len(result.runs)
    assert any(r.summary.missed_pickups > 0 for r in result.runs)

    for run, row in zip(result.runs, rows, strict=True):
        recomputed = compute_summary(run.event_log)
        assert recomputed == run.summary
        assert recomputed.total_time is not None
        assert recomputed.wait_time is not None
        assert recomputed.travel_time is not None

        assert row["Run"] == run.label
        assert row["Idle"] == recomputed.idle_policy_name
        assert row["Mean Total"] == f"{recomputed.total_time.avg:.2f}"
        assert row["Mean Wait"] == f"{recomputed.wait_time.avg:.2f}"
        assert row["P95 Wait"] == f"{recomputed.wait_time.p95:.1f}"
        assert row["Max Wait"] == f"{recomputed.wait_time.max:.1f}"
        assert row["Mean Travel"] == f"{recomputed.travel_time.avg:.2f}"
        assert row["Missed"] == str(recomputed.missed_pickups)
        expected_idle = sum(e.idle_share for e in recomputed.elevators) / len(recomputed.elevators)
        assert row["Idle Share"] == f"{expected_idle:.1%}"


def test_format_comparison_table_edge_cases_and_pure_synthetic_stats() -> None:
    assert format_comparison_table([]) == "(no comparison runs)\n"

    # Empty workload produces n/a distributions and 100.0% idle share without crashing.
    empty_res = run_comparison([], config=SimulationConfig(num_floors=5, num_elevators=2))
    headers, rows = _parse_table_rows(format_comparison_table(empty_res))
    assert "Rejected" not in headers
    assert rows[0]["Mean Total"] == "n/a"
    assert rows[0]["P95 Wait"] == "n/a"
    assert rows[0]["Max Wait"] == "n/a"
    assert rows[0]["Mean Travel"] == "n/a"
    assert rows[0]["Missed"] == "0"
    assert rows[0]["Idle Share"] == "100.0%"

    # Rejected rows surface a Rejected column automatically.
    bad_rows = [
        {"time": 0, "id": "ok", "source": 1, "dest": 4},
        {"time": 0, "id": "bad", "source": 3, "dest": 3},
    ]
    rej_res = run_comparison(
        bad_rows,
        config=SimulationConfig(num_floors=5, num_elevators=2),
        dispatchers=("round_robin",),
    )
    rej_headers, rej_rows = _parse_table_rows(format_comparison_table(rej_res))
    assert "Rejected" in rej_headers
    assert rej_rows[0]["Rejected"] == "1"

    # Pure aggregate_idle_share on synthetic SummaryStats (no simulation needed).
    synth = SummaryStats(
        dispatcher_name="synth",
        idle_policy_name="stay",
        total_passengers=2,
        rejected=(),
        total_ticks=10,
        missed_pickups=1,
        wait_time=DistributionStats(min=1.0, max=5.0, avg=3.0, median=3.0, p95=4.8),
        travel_time=DistributionStats(min=2.0, max=4.0, avg=3.0, median=3.0, p95=3.9),
        total_time=DistributionStats(min=3.0, max=9.0, avg=6.0, median=6.0, p95=8.7),
        elevators=(
            ElevatorSummary(id=0, passengers_carried=1, peak_load=1, idle_share=0.2),
            ElevatorSummary(id=1, passengers_carried=1, peak_load=1, idle_share=0.6),
        ),
    )
    assert aggregate_idle_share(synth) == pytest.approx(0.4)
    empty_elev = SummaryStats(
        dispatcher_name="empty",
        idle_policy_name="stay",
        total_passengers=0,
        rejected=(),
        total_ticks=1,
        missed_pickups=0,
        wait_time=None,
        travel_time=None,
        total_time=None,
        elevators=(),
    )
    assert aggregate_idle_share(empty_elev) == 0.0


def test_write_comparison_outputs_handles_slug_collisions(tmp_path: Path) -> None:
    empty_res = run_comparison(
        [Request(0, "p1", 1, 4)],
        config=SimulationConfig(num_floors=5, num_elevators=2),
        dispatchers=("round_robin",),
    )
    base_log = empty_res.runs[0].event_log
    base_sum = empty_res.runs[0].summary
    runs = [
        ComparisonRun(label="Alpha", dispatcher_name="a", idle_policy_name="stay", event_log=base_log, summary=base_sum),
        ComparisonRun(label="alpha", dispatcher_name="a", idle_policy_name="stay", event_log=base_log, summary=base_sum),
        ComparisonRun(label="!!!", dispatcher_name="a", idle_policy_name="stay", event_log=base_log, summary=base_sum),
    ]
    custom_summary = tmp_path / "custom" / "table.txt"
    artifacts = write_comparison_outputs(runs, tmp_path / "logs", summary_path=custom_summary)

    assert artifacts.summary_path == custom_summary
    assert custom_summary.read_text(encoding="utf-8") == format_comparison_table(runs)
    paths = list(artifacts.event_log_paths.values())
    assert len(paths) == 3
    assert len({p.name.lower() for p in paths}) == 3
    assert all(p.exists() for p in paths)


# ---------------------------------------------------------------------------
# Criterion 4 & 5: Unified CLI (single-run preservation + compare mode)
# ---------------------------------------------------------------------------


def test_cli_single_run_preserved_alongside_compare_help(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    single_help = build_parser().format_help()
    assert "compare" in single_help
    assert "--dispatcher" in single_help
    assert "--fairness-weight" in single_help

    compare_help = build_compare_parser().format_help()
    for token in (
        "--workload",
        "--seed",
        "--dispatchers",
        "--idle-policies",
        "--fairness-weights",
        "--banking-modes",
        "--num-banks",
        "--output-dir",
    ):
        assert token in compare_help

    csv_path = tmp_path / "requests.csv"
    csv_path.write_text(SAMPLE_CSV, encoding="utf-8")
    out_dir = tmp_path / "single_out"

    rc = cli_main([str(csv_path), "--floors", "10", "--elevators", "2", "--output-dir", str(out_dir)])
    assert rc == 0
    stdout = capsys.readouterr().out
    assert "Dispatcher: round_robin | Idle Policy: stay" in stdout
    assert (out_dir / "positions.csv").exists()
    assert (out_dir / "summary.txt").read_text(encoding="utf-8") == stdout


def test_cli_compare_from_csv_writes_table_and_event_logs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    csv_path = tmp_path / "requests.csv"
    csv_path.write_text(SAMPLE_CSV, encoding="utf-8")
    out_dir = tmp_path / "cmp_csv"

    rc = cli_main(
        [
            "compare",
            str(csv_path),
            "--floors",
            "10",
            "--elevators",
            "2",
            "--output-dir",
            str(out_dir),
        ]
    )
    assert rc == 0
    stdout = capsys.readouterr().out
    summary_file = out_dir / "comparison.txt"
    assert summary_file.exists()
    assert summary_file.read_text(encoding="utf-8") == stdout

    headers, rows = _parse_table_rows(stdout)
    assert "Mean Total" in headers and "P95 Wait" in headers and "Max Wait" in headers
    expected_dispatchers = list_dispatchers()
    assert tuple(row["Run"] for row in rows) == expected_dispatchers

    json_files = sorted(out_dir.glob("*.json"))
    assert len(json_files) == len(expected_dispatchers)
    for row in rows:
        log_path = out_dir / f"{row['Run']}.json"
        assert log_path.exists()
        reloaded = EventLog.from_json(log_path.read_text(encoding="utf-8"))
        stats = compute_summary(reloaded)
        assert stats.total_time is not None and stats.wait_time is not None
        assert row["Mean Total"] == f"{stats.total_time.avg:.2f}"
        assert row["P95 Wait"] == f"{stats.wait_time.p95:.1f}"
        assert row["Max Wait"] == f"{stats.wait_time.max:.1f}"


def test_cli_compare_from_workload_preset_is_deterministic_and_supports_sweeps(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out1 = tmp_path / "wk1"
    out2 = tmp_path / "wk2"
    base_args = [
        "compare",
        "--workload",
        "up_peak",
        "--seed",
        "11",
        "--num-requests",
        "18",
        "--duration",
        "40",
        "--floors",
        "10",
        "--elevators",
        "3",
    ]
    assert cli_main([*base_args, "--output-dir", str(out1)]) == 0
    stdout1 = capsys.readouterr().out
    assert cli_main([*base_args, "--output-dir", str(out2)]) == 0
    stdout2 = capsys.readouterr().out

    assert stdout1 == stdout2
    assert (out1 / "comparison.txt").read_text(encoding="utf-8") == (
        out2 / "comparison.txt"
    ).read_text(encoding="utf-8")
    for p1 in sorted(out1.glob("*.json")):
        p2 = out2 / p1.name
        assert p2.exists()
        assert p1.read_text(encoding="utf-8") == p2.read_text(encoding="utf-8")

    # Changing only --seed produces a different workload.
    out_seed_only = tmp_path / "wk_seed_only"
    assert (
        cli_main(
            [
                "compare",
                "--workload",
                "up_peak",
                "--seed",
                "99",
                "--num-requests",
                "18",
                "--duration",
                "40",
                "--floors",
                "10",
                "--elevators",
                "3",
                "--dispatchers",
                "round_robin",
                "--output-dir",
                str(out_seed_only),
            ]
        )
        == 0
    )
    capsys.readouterr()
    orig_log = EventLog.from_json((out1 / "round_robin.json").read_text(encoding="utf-8"))
    seed_only_log = EventLog.from_json(
        (out_seed_only / "round_robin.json").read_text(encoding="utf-8")
    )
    assert seed_only_log.events != orig_log.events

    # --duration and --idle-policy govern the generated workload and run policy.
    out_seed = tmp_path / "wk_seed"
    assert (
        cli_main(
            [
                "compare",
                "--workload",
                "up_peak",
                "--seed",
                "11",
                "--num-requests",
                "18",
                "--duration",
                "5",
                "--floors",
                "10",
                "--elevators",
                "3",
                "--dispatchers",
                "round_robin",
                "--idle-policy",
                "adaptive",
                "--output-dir",
                str(out_seed),
            ]
        )
        == 0
    )
    seed_out = capsys.readouterr().out
    _, seed_rows = _parse_table_rows(seed_out)
    assert seed_rows[0]["Idle"] == "adaptive"
    seed_log = EventLog.from_json((out_seed / "round_robin.json").read_text(encoding="utf-8"))
    assert seed_log.idle_policy_name == "adaptive"
    req_ticks = [ev.tick for ev in seed_log.events if ev.event_type.value == "requested"]
    assert max(req_ticks) <= 5

    # Explicit --served-floors with --workload filters generated trips so zero rows are rejected.
    served_dir = tmp_path / "wk_served"
    assert (
        cli_main(
            [
                "compare",
                "--workload",
                "midday_interfloor",
                "--seed",
                "0",
                "--num-requests",
                "25",
                "--duration",
                "40",
                "--floors",
                "10",
                "--elevators",
                "2",
                "--served-floors",
                "1-5;1,6-10",
                "--dispatchers",
                "round_robin",
                "--output-dir",
                str(served_dir),
            ]
        )
        == 0
    )
    capsys.readouterr()
    served_log = EventLog.from_json((served_dir / "round_robin.json").read_text(encoding="utf-8"))
    assert served_log.rejected == ()

    # Pareto + fairness-exponent + idle policy sweep via CLI.
    pareto_dir = tmp_path / "pareto_cli"
    rc = cli_main(
        [
            "compare",
            "--workload",
            "up_peak",
            "--seed",
            "5",
            "--num-requests",
            "12",
            "--duration",
            "30",
            "--floors",
            "10",
            "--elevators",
            "2",
            "--dispatchers",
            "fair_cost",
            "--fairness-weights",
            "0,1,2",
            "--fairness-exponent",
            "3.0",
            "--idle-policies",
            "stay,adaptive",
            "--output-dir",
            str(pareto_dir),
        ]
    )
    assert rc == 0
    pareto_out = capsys.readouterr().out
    _, pareto_rows = _parse_table_rows(pareto_out)
    assert len(pareto_rows) == 6
    assert any("a=3" in row["Run"] for row in pareto_rows)
    assert len(list(pareto_dir.glob("*.json"))) == 6

    # Banking sweep with --workload tall_building_stress using preset default 60 floors.
    bank_dir = tmp_path / "bank_cli"
    custom_summary = tmp_path / "bank_summary.txt"
    rc = cli_main(
        [
            "compare",
            "--workload",
            "tall_building_stress",
            "--seed",
            "2",
            "--num-requests",
            "20",
            "--duration",
            "80",
            "--elevators",
            "4",
            "--dispatchers",
            "cost_based",
            "--banking-modes",
            "all",
            "--num-banks",
            "2",
            "--output-dir",
            str(bank_dir),
            "--summary-out",
            str(custom_summary),
        ]
    )
    assert rc == 0
    bank_out = capsys.readouterr().out
    assert custom_summary.read_text(encoding="utf-8") == bank_out
    bank_jsons = sorted(bank_dir.glob("*.json"))
    assert len(bank_jsons) == 3
    for jf in bank_jsons:
        log = EventLog.from_json(jf.read_text(encoding="utf-8"))
        assert log.config.num_floors == 60
        assert log.config.num_elevators == 4


def test_cli_compare_includes_custom_registered_dispatcher(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    custom_name = "custom_cli_compare_disp"
    register_dispatcher(custom_name, _HighestIdDispatcher)
    try:
        assert custom_name in build_compare_parser().format_help()
        csv_path = tmp_path / "reqs.csv"
        csv_path.write_text(SAMPLE_CSV, encoding="utf-8")
        out_dir = tmp_path / "cmp_custom"

        rc = cli_main(
            [
                "compare",
                str(csv_path),
                "--floors",
                "10",
                "--elevators",
                "2",
                "--output-dir",
                str(out_dir),
            ]
        )
        assert rc == 0
        out = capsys.readouterr().out
        assert custom_name in out
        assert (out_dir / f"{custom_name}.json").exists()
    finally:
        unregister_dispatcher(custom_name)


def test_cli_compare_module_subprocess_and_error_handling(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    csv_path = tmp_path / "reqs.csv"
    csv_path.write_text(SAMPLE_CSV, encoding="utf-8")
    out_dir = tmp_path / "sub_out"

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "elevator_bus",
            "compare",
            str(csv_path),
            "--floors",
            "10",
            "--elevators",
            "2",
            "--idle-policies",
            "all",
            "--dispatchers",
            "round_robin",
            "--output-dir",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "round_robin / stay" in proc.stdout
    assert "round_robin / adaptive" in proc.stdout
    assert len(list(out_dir.glob("*.json"))) == len(list_idle_policies())

    error_cases = [
        (["compare"], "requests_csv"),
        (["compare", str(csv_path), "--workload", "up_peak"], "cannot pass both"),
        (["compare", str(csv_path), "--seed", "1"], "require --workload"),
        (["compare", str(tmp_path / "missing.csv")], "cannot read"),
        (["compare", str(csv_path), "--dispatchers", "nonexistent"], "Unknown dispatcher"),
        (["compare", str(csv_path), "--idle-policies", "nonexistent"], "Unknown idle policy"),
        (["compare", str(csv_path), "--banking-modes", "invalid_mode"], "Unknown banking mode"),
        (
            ["compare", str(csv_path), "--served-floors", "1-5;1,6-10", "--banking-modes", "all"],
            "cannot combine --served-floors with --banking-modes",
        ),
        (["compare", str(csv_path), "--num-banks", "2"], "num_banks requires banking_modes"),
        (
            ["compare", str(csv_path), "--dispatchers", "cost_based", "--fairness-weights", "0,1"],
            "fair_cost",
        ),
        (["compare", str(csv_path), "--floors", "1"], "num_floors must be >= 2"),
    ]
    for argv, expected_msg in error_cases:
        with pytest.raises(SystemExit) as exc_info:
            cli_main(argv)
        assert exc_info.value.code == 2
        err = capsys.readouterr().err
        assert expected_msg in err
        assert "Traceback" not in err

    # Non-UTF-8 CSV fails cleanly as a CLI usage error.
    bad_utf8 = tmp_path / "bad_utf8.csv"
    bad_utf8.write_bytes(b"\xff\xfe\x00\x00")
    with pytest.raises(SystemExit) as exc_info:
        cli_main(["compare", str(bad_utf8), "--output-dir", str(tmp_path / "bad_utf8_out")])
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "cannot read" in err and "Traceback" not in err

    # Output path pointing to an existing regular file fails cleanly as a CLI error.
    not_a_dir = tmp_path / "existing_file.txt"
    not_a_dir.write_text("occupied", encoding="utf-8")
    with pytest.raises(SystemExit) as exc_info:
        cli_main(
            [
                "compare",
                str(csv_path),
                "--dispatchers",
                "round_robin",
                "--output-dir",
                str(not_a_dir),
            ]
        )
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "cannot write comparison outputs" in err and "Traceback" not in err

    # A buggy custom dispatcher's InvalidAssignmentError propagates loudly (programming error).
    class _BrokenDispatcher(Dispatcher):
        name = "broken_invalid_assign"

        def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
            return 999

    register_dispatcher("broken_invalid_assign", _BrokenDispatcher)
    try:
        with pytest.raises(InvalidAssignmentError):
            cli_main(
                [
                    "compare",
                    str(csv_path),
                    "--dispatchers",
                    "broken_invalid_assign",
                    "--output-dir",
                    str(tmp_path / "broken_out"),
                ]
            )
    finally:
        unregister_dispatcher("broken_invalid_assign")


# ---------------------------------------------------------------------------
# PR #21 review regressions (fair_cost override safety, implicit stay default,
# artifact collision & input-destruction guards)
# ---------------------------------------------------------------------------


def test_fairness_tuning_rejects_custom_fair_cost_override_in_comparison_and_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    class _AlwaysCar1(Dispatcher):
        name = "fair_cost"

        def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
            return 1

    class _CustomFairSubclass(FairCostDispatcher):
        def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
            return 1

    reqs = [Request(0, "p1", 1, 4)]
    cfg = SimulationConfig(num_floors=6, num_elevators=2, starting_floors=(1, 1))
    csv_path = tmp_path / "one.csv"
    csv_path.write_text("time,id,source,dest\n0,p1,1,4\n", encoding="utf-8")

    # 1. Custom non-FairCostDispatcher override under "fair_cost".
    register_dispatcher("fair_cost", _AlwaysCar1, replace=True)
    try:
        plain = run_comparison(reqs, config=cfg, dispatchers=("fair_cost",))
        assigned_plain = [
            ev.elevator_id
            for ev in plain.runs[0].event_log.events
            if ev.event_type is EventType.ASSIGNED
        ]
        assert assigned_plain == [1]

        for kwargs in (
            {"dispatchers": ("fair_cost",), "fairness_weights": [0.5]},
            {"dispatchers": ("fair_cost",), "fairness_exponent": 2.0},
            {"fairness_weights": [0.5]},
            {"fairness_exponent": 2.0},
        ):
            with pytest.raises(ValueError, match="built-in FairCostDispatcher"):
                run_comparison(reqs, config=cfg, **kwargs)  # type: ignore[arg-type]

        # Single-run CLI: plain uses override (car 1), tuned options fail cleanly with exit 2.
        plain_log = tmp_path / "plain.json"
        assert (
            cli_main(
                [
                    str(csv_path),
                    "--floors",
                    "6",
                    "--elevators",
                    "2",
                    "--dispatcher",
                    "fair_cost",
                    "--output-dir",
                    str(tmp_path / "single_plain"),
                    "--event-log-out",
                    str(plain_log),
                ]
            )
            == 0
        )
        capsys.readouterr()
        reloaded = EventLog.from_json(plain_log.read_text(encoding="utf-8"))
        assert [
            ev.elevator_id for ev in reloaded.events if ev.event_type is EventType.ASSIGNED
        ] == [1]

        for flag, val in (("--fairness-weight", "0.5"), ("--fairness-exponent", "2.0")):
            with pytest.raises(SystemExit) as exc_info:
                cli_main(
                    [
                        str(csv_path),
                        "--floors",
                        "6",
                        "--elevators",
                        "2",
                        "--dispatcher",
                        "fair_cost",
                        flag,
                        val,
                        "--output-dir",
                        str(tmp_path / "single_err"),
                    ]
                )
            assert exc_info.value.code == 2
            err = capsys.readouterr().err
            assert "built-in FairCostDispatcher" in err and "Traceback" not in err

        with pytest.raises(SystemExit) as exc_info:
            cli_main(
                [
                    "compare",
                    str(csv_path),
                    "--floors",
                    "6",
                    "--elevators",
                    "2",
                    "--dispatchers",
                    "fair_cost",
                    "--fairness-weights",
                    "0.5",
                    "--output-dir",
                    str(tmp_path / "cmp_err"),
                ]
            )
        assert exc_info.value.code == 2
        err = capsys.readouterr().err
        assert "built-in FairCostDispatcher" in err and "Traceback" not in err

        # 2. Subclass of FairCostDispatcher is also rejected rather than silently downgraded.
        register_dispatcher("fair_cost", _CustomFairSubclass, replace=True)
        with pytest.raises(ValueError, match="built-in FairCostDispatcher"):
            run_comparison(reqs, config=cfg, dispatchers=("fair_cost",), fairness_weights=[0.5])
        with pytest.raises(ValueError, match="built-in FairCostDispatcher"):
            run_comparison(
                reqs, config=cfg, dispatchers=(_CustomFairSubclass(),), fairness_exponent=3.0
            )

        # 3. Registered factory returning exact built-in FairCostDispatcher preserves custom default weight.
        register_dispatcher(
            "fair_cost", lambda: FairCostDispatcher(fairness_weight=3.0), replace=True
        )
        res_tuned = run_comparison(
            reqs, config=cfg, dispatchers=("fair_cost",), fairness_exponent=3.0
        )
        assert res_tuned.runs[0].fairness_weight == 3.0
        assert res_tuned.runs[0].fairness_exponent == 3.0

        # 4. Unregistered fair_cost with default dispatchers=None rejects tuning options cleanly.
        unregister_dispatcher("fair_cost")
        with pytest.raises(ValueError, match="fairness_weights requires 'fair_cost'"):
            run_comparison(reqs, config=cfg, fairness_weights=[0.5])
        with pytest.raises(ValueError, match="fairness_exponent requires 'fair_cost'"):
            run_comparison(reqs, config=cfg, fairness_exponent=3.0)
    finally:
        register_dispatcher("fair_cost", FairCostDispatcher, replace=True)


def test_run_comparison_implicit_default_idle_policy_bypasses_stay_registry_override() -> None:
    class _StageToFloor4(IdlePolicy):
        name = "stay"

        def choose_targets(self, snapshot: SystemSnapshot) -> dict[int, int | None]:
            return {e.id: 4 for e in snapshot.elevators if e.is_idle_eligible}

    reqs = [Request(5, "p1", 1, 6)]
    cfg = SimulationConfig(num_floors=6, num_elevators=1, starting_floors=(1,))

    register_idle_policy("stay", _StageToFloor4, replace=True)
    try:
        single_log = simulate(reqs, config=cfg, dispatcher="round_robin")
        single_board = next(
            ev.tick for ev in single_log.events if ev.event_type is EventType.BOARDED
        )
        assert single_board == 7

        # Implicit default in run_comparison matches simulate() (boards at tick 7, not 10).
        implicit_res = run_comparison(reqs, config=cfg, dispatchers=("round_robin",))
        implicit_board = next(
            ev.tick
            for ev in implicit_res.runs[0].event_log.events
            if ev.event_type is EventType.BOARDED
        )
        assert implicit_board == 7
        assert implicit_res.runs[0].idle_policy_name == "stay"

        # Explicit "stay" name still resolves via the registry (boards at tick 10).
        explicit_res = run_comparison(
            reqs, config=cfg, dispatchers=("round_robin",), idle_policy="stay"
        )
        explicit_board = next(
            ev.tick
            for ev in explicit_res.runs[0].event_log.events
            if ev.event_type is EventType.BOARDED
        )
        assert explicit_board == 10

        # Unregistering "stay" still allows implicit default, while explicit "stay" raises.
        unregister_idle_policy("stay")
        unreg_res = run_comparison(reqs, config=cfg, dispatchers=("round_robin",))
        assert unreg_res.runs[0].idle_policy_name == "stay"
        with pytest.raises(UnknownStrategyError):
            run_comparison(reqs, config=cfg, dispatchers=("round_robin",), idle_policy="stay")
    finally:
        register_idle_policy("stay", StayIdlePolicy, replace=True)


def test_comparison_output_collision_and_input_destruction_guards(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    csv_path = tmp_path / "requests.csv"
    csv_path.write_text(SAMPLE_CSV, encoding="utf-8")

    result = run_comparison(
        [Request(0, "p1", 1, 4)],
        config=SimulationConfig(num_floors=5, num_elevators=2),
        dispatchers=("round_robin",),
    )

    # 1. Programmatic write_comparison_outputs rejects summary colliding with an EventLog path
    # BEFORE creating output_dir or writing anything.
    out_dir = tmp_path / "no_create_out"
    with pytest.raises(ValueError, match="collides with event log"):
        write_comparison_outputs(result, out_dir, summary_path=out_dir / "round_robin.json")
    assert not out_dir.exists()

    # Case-insensitive filename collision inside the same output_dir is also rejected.
    with pytest.raises(ValueError, match="collides with event log"):
        write_comparison_outputs(result, out_dir, summary_path=out_dir / "ROUND_ROBIN.JSON")
    assert not out_dir.exists()

    # Hardlink inode collision across different directories and filenames is also rejected.
    hl_dir = tmp_path / "hardlink_out"
    hl_dir.mkdir()
    existing_log = hl_dir / "round_robin.json"
    existing_log.write_text("sentinel_log", encoding="utf-8")
    hardlink_summary = tmp_path / "hardlinked_summary.txt"
    hardlink_summary.hardlink_to(existing_log)
    with pytest.raises(ValueError, match="collides with event log"):
        write_comparison_outputs(result, hl_dir, summary_path=hardlink_summary)
    assert existing_log.read_text(encoding="utf-8") == "sentinel_log"

    # summary_path matching output_dir itself is rejected cleanly.
    with pytest.raises(ValueError, match="cannot match output_dir"):
        write_comparison_outputs(result, out_dir, summary_path=out_dir)
    assert not out_dir.exists()

    # 2. CLI compare rejects --summary-out colliding with a planned EventLog path.
    cli_out = tmp_path / "cli_collide"
    with pytest.raises(SystemExit) as exc_info:
        cli_main(
            [
                "compare",
                str(csv_path),
                "--dispatchers",
                "round_robin",
                "--output-dir",
                str(cli_out),
                "--summary-out",
                str(cli_out / "round_robin.json"),
            ]
        )
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "collides" in err and "Traceback" not in err
    assert not cli_out.exists()

    # 3. CLI compare rejects --summary-out aliasing the input CSV (direct, relative .., symlink, hardlink).
    symlink_csv = tmp_path / "link_requests.csv"
    symlink_csv.symlink_to(csv_path)
    hardlink_csv = tmp_path / "hard_requests.csv"
    hardlink_csv.hardlink_to(csv_path)
    sub_dir = tmp_path / "sub"
    sub_dir.mkdir()
    rel_alias = sub_dir / ".." / "requests.csv"

    for summary_alias in (csv_path, rel_alias, symlink_csv, hardlink_csv):
        guard_out = tmp_path / f"guard_{summary_alias.name}"
        with pytest.raises(SystemExit) as exc_info:
            cli_main(
                [
                    "compare",
                    str(csv_path),
                    "--dispatchers",
                    "round_robin",
                    "--output-dir",
                    str(guard_out),
                    "--summary-out",
                    str(summary_alias),
                ]
            )
        assert exc_info.value.code == 2
        err = capsys.readouterr().err
        assert "would overwrite input file" in err and "Traceback" not in err
        assert csv_path.read_text(encoding="utf-8") == SAMPLE_CSV
        assert not guard_out.exists()

    # 4. CLI compare rejects an EventLog output path aliasing the input CSV file.
    named_like_log = tmp_path / "log_dir" / "round_robin.json"
    named_like_log.parent.mkdir()
    named_like_log.write_text(SAMPLE_CSV, encoding="utf-8")
    with pytest.raises(SystemExit) as exc_info:
        cli_main(
            [
                "compare",
                str(named_like_log),
                "--dispatchers",
                "round_robin",
                "--output-dir",
                str(named_like_log.parent),
            ]
        )
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "would overwrite input file" in err and "Traceback" not in err
    assert named_like_log.read_text(encoding="utf-8") == SAMPLE_CSV
    assert not (named_like_log.parent / "comparison.txt").exists()

    # 5. Single-run CLI also rejects input aliasing and output-to-output collisions before writing.
    single_guard = tmp_path / "single_guard"
    with pytest.raises(SystemExit) as exc_info:
        cli_main(
            [
                str(csv_path),
                "--output-dir",
                str(single_guard),
                "--summary-out",
                str(csv_path),
            ]
        )
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "would overwrite input file" in err and "Traceback" not in err
    assert csv_path.read_text(encoding="utf-8") == SAMPLE_CSV
    assert not single_guard.exists()

    with pytest.raises(SystemExit) as exc_info:
        cli_main(
            [
                str(csv_path),
                "--positions-out",
                str(single_guard / "same.out"),
                "--summary-out",
                str(single_guard / "same.out"),
            ]
        )
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "collides" in err and "Traceback" not in err
    assert not single_guard.exists()

    # Case-insensitive same-parent collision in cli._paths_alias (non-existent paths).
    with pytest.raises(SystemExit) as exc_info:
        cli_main(
            [
                str(csv_path),
                "--positions-out",
                str(single_guard / "same.out"),
                "--summary-out",
                str(single_guard / "SAME.OUT"),
            ]
        )
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "collides" in err and "Traceback" not in err
    assert not single_guard.exists()

    with pytest.raises(SystemExit) as exc_info:
        cli_main(
            [
                str(csv_path),
                "--output-dir",
                str(single_guard),
                "--summary-out",
                str(csv_path.parent / "REQUESTS.CSV"),
            ]
        )
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "would overwrite input file" in err and "Traceback" not in err
    assert not single_guard.exists()


def test_ancestor_output_path_conflicts_rejected_before_writing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Reject file/ancestor path conflicts in compare, single CLI, and _plan_comparison_outputs before creating any file."""
    csv_path = tmp_path / "requests.csv"
    csv_path.write_text("time,id,source,dest\n0,p1,1,6\n", encoding="utf-8")

    # 1. Compare CLI: viewer-out nested under a planned event-log JSON file path.
    cmp_out = tmp_path / "cmp_ancestor_out"
    with pytest.raises(SystemExit) as exc_info:
        cli_main(
            [
                "compare",
                str(csv_path),
                "--floors",
                "10",
                "--dispatchers",
                "round_robin,nearest_car",
                "--output-dir",
                str(cmp_out),
                "--viewer-out",
                str(cmp_out / "round_robin.json" / "viewer.html"),
            ]
        )
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "ancestor" in err and "Traceback" not in err
    assert not cmp_out.exists()

    # 2. Compare CLI: viewer-out is an ancestor of output-dir itself.
    cmp_nested_parent = tmp_path / "cmp_nested_parent"
    with pytest.raises(SystemExit) as exc_info:
        cli_main(
            [
                "compare",
                str(csv_path),
                "--floors",
                "10",
                "--dispatchers",
                "round_robin,nearest_car",
                "--output-dir",
                str(cmp_nested_parent / "sub"),
                "--viewer-out",
                str(cmp_nested_parent),
            ]
        )
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "ancestor" in err and "Traceback" not in err
    assert not cmp_nested_parent.exists()

    # 3. Single CLI: output path is an ancestor of another output path, or descendant of input CSV.
    single_out = tmp_path / "single_ancestor_out"
    with pytest.raises(SystemExit) as exc_info:
        cli_main(
            [
                str(csv_path),
                "--positions-out",
                str(single_out / "pos"),
                "--summary-out",
                str(single_out / "pos" / "summary.txt"),
            ]
        )
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "ancestor" in err and "Traceback" not in err
    assert not single_out.exists()

    with pytest.raises(SystemExit) as exc_info:
        cli_main(
            [
                str(csv_path),
                "--output-dir",
                str(single_out),
                "--viewer-out",
                str(csv_path / "viewer.html"),
            ]
        )
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "conflicts with input file" in err and "Traceback" not in err
    assert not single_out.exists()

    # 4. Programmatic write_comparison_outputs rejects summary_path nested under an event log or ancestor of output_dir.
    res = run_comparison(
        [(0, "p1", 1, 6)],
        config=SimulationConfig(num_floors=10, num_elevators=2),
        dispatchers=["round_robin", "nearest_car"],
    )
    prog_out = tmp_path / "prog_ancestor_out"
    with pytest.raises(ValueError, match="collides with event log"):
        write_comparison_outputs(
            res,
            prog_out,
            summary_path=prog_out / "round_robin.json" / "comparison.txt",
        )
    assert not prog_out.exists()

    prog_nested = tmp_path / "prog_nested_out"
    with pytest.raises(ValueError, match="ancestor of output_dir"):
        write_comparison_outputs(res, prog_nested / "sub", summary_path=prog_nested)
    assert not prog_nested.exists()
