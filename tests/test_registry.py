"""Tests for the shared strategy registry, simulate() name lookup, and CLI auto-discovery."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from elevator_bus import (
    DISPATCHER_REGISTRY,
    IDLE_POLICY_REGISTRY,
    Dispatcher,
    DoorState,
    EventType,
    IdlePolicy,
    Request,
    RoundRobinDispatcher,
    StayIdlePolicy,
    StrategyRegistry,
    SystemSnapshot,
    UnknownStrategyError,
    get_dispatcher,
    get_idle_policy,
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
        if d_name in DISPATCHER_REGISTRY:
            unregister_dispatcher(d_name)
        if p_name in IDLE_POLICY_REGISTRY:
            unregister_idle_policy(p_name)


def test_default_registries_prepopulated() -> None:
    assert "round_robin" in DISPATCHER_REGISTRY
    assert "round_robin" in list_dispatchers()
    assert "stay" in IDLE_POLICY_REGISTRY
    assert "stay" in list_idle_policies()

    d1 = get_dispatcher("round_robin")
    d2 = get_dispatcher("round_robin")
    assert isinstance(d1, RoundRobinDispatcher)
    assert isinstance(d2, RoundRobinDispatcher)
    assert d1 is not d2

    p1 = get_idle_policy("stay")
    p2 = get_idle_policy("stay")
    assert isinstance(p1, StayIdlePolicy)
    assert isinstance(p2, StayIdlePolicy)
    assert p1 is not p2


def test_registry_lookup_and_validation_errors() -> None:
    reg: StrategyRegistry[Dispatcher] = StrategyRegistry("dispatcher", Dispatcher)
    reg.register("alpha", RoundRobinDispatcher)
    assert list(reg) == ["alpha"]
    assert len(reg) == 1

    with pytest.raises(UnknownStrategyError, match="Unknown dispatcher 'missing'; available: alpha"):
        reg.create("missing")

    with pytest.raises(UnknownStrategyError, match="Unknown dispatcher 'missing'"):
        reg.unregister("missing")

    with pytest.raises(ValueError, match="already registered"):
        reg.register("alpha", _LastEligibleDispatcher)

    reg.register("alpha", _LastEligibleDispatcher, replace=True)
    assert isinstance(reg.create("alpha"), _LastEligibleDispatcher)

    for bad_name in ("", "   ", " lead", "trail "):
        with pytest.raises(ValueError, match="non-empty string"):
            reg.register(bad_name, RoundRobinDispatcher)

    with pytest.raises(TypeError, match="must be callable"):
        reg.register("not_callable", "oops")  # type: ignore[arg-type]

    reg.register("bad_return", lambda: "not_a_dispatcher")  # type: ignore[arg-type,return-value]
    with pytest.raises(TypeError, match="expected Dispatcher"):
        reg.create("bad_return")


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
    actions = {a.dest: a for a in parser._actions}
    assert tuple(actions["dispatcher"].choices) == list_dispatchers()  # type: ignore[arg-type]
    assert tuple(actions["idle_policy"].choices) == list_idle_policies()  # type: ignore[arg-type]
    assert d_name in actions["dispatcher"].choices  # type: ignore[operator]
    assert p_name in actions["idle_policy"].choices  # type: ignore[operator]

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
