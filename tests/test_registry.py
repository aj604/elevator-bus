"""Tests for the shared strategy registry, simulate() name lookup, and CLI auto-discovery."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from elevator_bus import (
    Dispatcher,
    DoorState,
    EventType,
    IdlePolicy,
    Request,
    RoundRobinDispatcher,
    StayIdlePolicy,
    SystemSnapshot,
    UnknownStrategyError,
    compute_summary,
    create_dispatcher,
    create_idle_policy,
    format_summary,
    list_dispatchers,
    list_idle_policies,
    register_dispatcher,
    register_idle_policy,
    simulate,
    unregister_dispatcher,
    unregister_idle_policy,
)
from elevator_bus.cli import build_parser, main as cli_main
from tests.test_engine import assert_log_invariants


class _LastEligibleDispatcher(Dispatcher):
    """Custom test dispatcher that always picks the highest-ID eligible elevator."""

    name = "last_eligible"

    def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
        eligible = [e.id for e in snapshot.elevators if e.serves(request.source, request.dest)]
        return eligible[-1]


class _TopFloorIdlePolicy(IdlePolicy):
    """Custom test idle policy that stages idle cars at the highest floor they serve."""

    name = "top_floor"

    def choose_targets(self, snapshot: SystemSnapshot) -> dict[int, int | None]:
        return {
            e.id: max(e.served_floors)
            for e in snapshot.elevators
            if e.is_idle_eligible
        }


@pytest.fixture()
def registered_custom_strategies() -> Iterator[tuple[str, str]]:
    """Register temporary custom strategies and cleanly remove them after the test."""
    d_name = _LastEligibleDispatcher.name
    p_name = _TopFloorIdlePolicy.name
    register_dispatcher(d_name, _LastEligibleDispatcher)
    register_idle_policy(p_name, _TopFloorIdlePolicy)
    try:
        yield d_name, p_name
    finally:
        if d_name in list_dispatchers():
            unregister_dispatcher(d_name)
        if p_name in list_idle_policies():
            unregister_idle_policy(p_name)


def test_default_registries_prepopulated() -> None:
    assert "round_robin" in list_dispatchers()
    assert "stay" in list_idle_policies()

    d1 = create_dispatcher("round_robin")
    d2 = create_dispatcher("round_robin")
    assert isinstance(d1, RoundRobinDispatcher)
    assert isinstance(d2, RoundRobinDispatcher)
    assert d1 is not d2

    p1 = create_idle_policy("stay")
    p2 = create_idle_policy("stay")
    assert isinstance(p1, StayIdlePolicy)
    assert isinstance(p2, StayIdlePolicy)
    assert p1 is not p2


def test_registry_lookup_and_validation_errors() -> None:
    temp_name = "_test_temp_dispatcher"
    bad_return_name = "_test_bad_return_dispatcher"
    try:
        register_dispatcher(temp_name, RoundRobinDispatcher)
        assert temp_name in list_dispatchers()

        with pytest.raises(UnknownStrategyError, match="Unknown dispatcher 'missing'; available:"):
            create_dispatcher("missing")

        with pytest.raises(UnknownStrategyError, match="Unknown dispatcher 'missing'"):
            unregister_dispatcher("missing")

        with pytest.raises(ValueError, match="already registered"):
            register_dispatcher(temp_name, _LastEligibleDispatcher)

        register_dispatcher(temp_name, _LastEligibleDispatcher, replace=True)
        assert isinstance(create_dispatcher(temp_name), _LastEligibleDispatcher)

        for bad_name in ("", "   ", " lead", "trail "):
            with pytest.raises(ValueError, match="non-empty string"):
                register_dispatcher(bad_name, RoundRobinDispatcher)

        with pytest.raises(TypeError, match="must be callable"):
            register_dispatcher("_test_not_callable", "oops")  # type: ignore[arg-type]

        register_dispatcher(
            bad_return_name,
            lambda: "not_a_dispatcher",  # type: ignore[arg-type,return-value]
        )
        with pytest.raises(TypeError, match="expected Dispatcher"):
            create_dispatcher(bad_return_name)
    finally:
        for name in (temp_name, bad_return_name):
            if name in list_dispatchers():
                unregister_dispatcher(name)


def test_simulate_accepts_registered_strategy_names_and_matches_instances() -> None:
    reqs = [(0, "p1", 1, 4), (1, "p2", 2, 5), (3, "p3", 5, 1)]
    log_default = simulate(reqs, num_floors=6, num_elevators=2)
    log_by_name = simulate(
        reqs,
        num_floors=6,
        num_elevators=2,
        dispatcher="round_robin",
        idle_policy="stay",
    )
    log_by_instance = simulate(
        reqs,
        num_floors=6,
        num_elevators=2,
        dispatcher=RoundRobinDispatcher(),
        idle_policy=StayIdlePolicy(),
    )

    assert_log_invariants(log_by_name)
    assert log_by_name.to_json() == log_default.to_json()
    assert log_by_name.to_json() == log_by_instance.to_json()


def test_simulate_defaults_independent_of_registry_mutation() -> None:
    """Default simulate() stays on RoundRobinDispatcher/StayIdlePolicy even if overridden."""
    register_dispatcher("round_robin", _LastEligibleDispatcher, replace=True)
    register_idle_policy("stay", _TopFloorIdlePolicy, replace=True)
    try:
        log = simulate([(0, "p1", 1, 3)], num_floors=5, num_elevators=2)
        assert_log_invariants(log)
        assert log.dispatcher_name == "round_robin"
        assert log.idle_policy_name == "stay"
        assigned = [e.elevator_id for e in log.events if e.event_type is EventType.ASSIGNED]
        assert assigned == [0]
    finally:
        register_dispatcher("round_robin", RoundRobinDispatcher, replace=True)
        register_idle_policy("stay", StayIdlePolicy, replace=True)


def test_simulate_rejects_unknown_strategy_names_and_bad_types() -> None:
    reqs = [(0, "p1", 1, 3)]
    with pytest.raises(UnknownStrategyError, match="Unknown dispatcher 'nonexistent'"):
        simulate(reqs, dispatcher="nonexistent")
    with pytest.raises(ValueError, match="Unknown idle policy 'nonexistent'"):
        simulate(reqs, idle_policy="nonexistent")
    with pytest.raises(TypeError, match="Expected Dispatcher or registered name string"):
        simulate(reqs, dispatcher=123)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="Expected IdlePolicy or registered name string"):
        simulate(reqs, idle_policy=123)  # type: ignore[arg-type]


def test_custom_strategies_auto_discovered_in_simulate(
    registered_custom_strategies: tuple[str, str],
) -> None:
    d_name, p_name = registered_custom_strategies
    assert d_name in list_dispatchers()
    assert p_name in list_idle_policies()

    # Wait until tick 2 so idle car 0 visibly repositions toward floor 5 under top_floor,
    # while both requests go to elevator 1 under last_eligible.
    log = simulate(
        [(2, "p1", 1, 4), (2, "p2", 1, 3)],
        num_floors=5,
        num_elevators=2,
        dispatcher=d_name,
        idle_policy=p_name,
    )
    assert_log_invariants(log)
    assert log.dispatcher_name == d_name
    assert log.idle_policy_name == p_name

    assigned_cars = {
        ev.elevator_id for ev in log.events if ev.event_type is EventType.ASSIGNED
    }
    assert assigned_cars == {1}
    assert log.ticks[0].elevators[0].door_state is DoorState.REPOSITIONING
    assert log.ticks[-1].elevators[0].floor == 5


def test_cli_reads_choices_from_shared_registry_and_auto_discovers_custom(
    registered_custom_strategies: tuple[str, str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    d_name, p_name = registered_custom_strategies

    parser = build_parser()
    help_text = parser.format_help()
    assert d_name in help_text
    assert p_name in help_text
    parsed = parser.parse_args(
        ["dummy.csv", "--dispatcher", d_name, "--idle-policy", p_name]
    )
    assert parsed.dispatcher == d_name
    assert parsed.idle_policy == p_name

    csv_path = tmp_path / "requests.csv"
    csv_path.write_text("time,id,source,dest\n0,p1,1,4\n1,p2,2,5\n", encoding="utf-8")
    out_dir = tmp_path / "out"

    rc = cli_main(
        [
            str(csv_path),
            "--floors",
            "5",
            "--elevators",
            "2",
            "--dispatcher",
            d_name,
            "--idle-policy",
            p_name,
            "--output-dir",
            str(out_dir),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert f"Dispatcher: {d_name} | Idle Policy: {p_name}" in out
    assert "Travel time:" in out
    assert "idle_ticks=" in out


def test_cli_rejects_unknown_strategy_names(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    csv_path = tmp_path / "requests.csv"
    csv_path.write_text("time,id,source,dest\n0,p1,1,3\n", encoding="utf-8")

    with pytest.raises(SystemExit) as exc_info:
        cli_main([str(csv_path), "--dispatcher", "unknown_disp"])
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "invalid choice: 'unknown_disp'" in err
    assert "Traceback" not in err

    with pytest.raises(SystemExit) as exc_info:
        cli_main([str(csv_path), "--idle-policy", "unknown_policy"])
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "invalid choice: 'unknown_policy'" in err
    assert "Traceback" not in err


def test_registered_alias_keys_preserved_in_event_log_summary_and_cli(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Registered keys differing from instance.name are preserved in logs, summaries, and CLI."""

    class _FixedCarDispatcher(Dispatcher):
        def __init__(self, car_id: int) -> None:
            self._car_id = car_id

        def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
            return self._car_id

    class _FixedFloorIdlePolicy(IdlePolicy):
        def __init__(self, floor: int) -> None:
            self._floor = floor

        def choose_targets(self, snapshot: SystemSnapshot) -> dict[int, int | None]:
            return {e.id: self._floor for e in snapshot.elevators if e.is_idle_eligible}

    register_dispatcher("pick_left", lambda: _FixedCarDispatcher(0))
    register_dispatcher("pick_right", lambda: _FixedCarDispatcher(1))
    register_idle_policy("stage_top", lambda: _FixedFloorIdlePolicy(5))
    try:
        reqs = [(0, "p1", 1, 4)]
        left_log = simulate(
            reqs, num_floors=5, num_elevators=2, dispatcher="pick_left", idle_policy="stage_top"
        )
        right_log = simulate(
            reqs, num_floors=5, num_elevators=2, dispatcher="pick_right", idle_policy="stage_top"
        )
        assert_log_invariants(left_log)
        assert_log_invariants(right_log)

        assert left_log.dispatcher_name == "pick_left"
        assert right_log.dispatcher_name == "pick_right"
        assert left_log.idle_policy_name == "stage_top"
        assert right_log.idle_policy_name == "stage_top"

        left_summary = compute_summary(left_log)
        right_summary = compute_summary(right_log)
        assert left_summary.dispatcher_name == "pick_left"
        assert right_summary.dispatcher_name == "pick_right"
        assert left_summary.idle_policy_name == "stage_top"
        assert "Dispatcher: pick_left | Idle Policy: stage_top" in format_summary(left_summary)
        assert "Dispatcher: pick_right | Idle Policy: stage_top" in format_summary(right_summary)

        left_assigned = [
            e.elevator_id for e in left_log.events if e.event_type is EventType.ASSIGNED
        ]
        right_assigned = [
            e.elevator_id for e in right_log.events if e.event_type is EventType.ASSIGNED
        ]
        assert left_assigned == [0]
        assert right_assigned == [1]

        csv_path = tmp_path / "requests.csv"
        csv_path.write_text("time,id,source,dest\n0,p1,1,4\n", encoding="utf-8")
        rc = cli_main(
            [
                str(csv_path),
                "--floors",
                "5",
                "--elevators",
                "2",
                "--dispatcher",
                "pick_right",
                "--idle-policy",
                "stage_top",
                "--output-dir",
                str(tmp_path / "out"),
            ]
        )
        assert rc == 0
        out = capsys.readouterr().out
        assert "Dispatcher: pick_right | Idle Policy: stage_top" in out
    finally:
        for name in ("pick_left", "pick_right"):
            if name in list_dispatchers():
                unregister_dispatcher(name)
        if "stage_top" in list_idle_policies():
            unregister_idle_policy("stage_top")
