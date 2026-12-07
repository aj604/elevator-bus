"""Seam 1, registry, CLI, and unit tests for return_to_lobby, spread, and adaptive idle policies."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from elevator_bus import (
    AdaptiveIdlePolicy,
    Direction,
    Dispatcher,
    DoorState,
    ElevatorSnapshot,
    EventLog,
    EventType,
    Request,
    ReturnToLobbyIdlePolicy,
    SimulationConfig,
    SpreadIdlePolicy,
    SystemSnapshot,
    TimingConfig,
    create_idle_policy,
    generate_down_peak,
    generate_midday_interfloor,
    generate_up_peak,
    list_idle_policies,
    simulate,
)
from elevator_bus.cli import build_parser, main as cli_main
from tests.test_engine import assert_log_invariants


class _FixedCarDispatcher(Dispatcher):
    """Test dispatcher that always assigns requests to a fixed elevator id."""

    name = "fixed_car"

    def __init__(self, car_id: int) -> None:
        self._car_id = car_id

    def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
        return self._car_id


def _make_car(
    eid: int,
    floor: int,
    *,
    num_floors: int = 10,
    served_floors: frozenset[int] | None = None,
    door_state: DoorState = DoorState.IDLE,
    direction: Direction = Direction.IDLE,
    idle_target: int | None = None,
    idle_since_tick: int | None = 0,
) -> ElevatorSnapshot:
    return ElevatorSnapshot(
        id=eid,
        floor=floor,
        direction=direction,
        door_state=door_state,
        phase_ticks_remaining=0,
        capacity=8,
        served_floors=(
            served_floors
            if served_floors is not None
            else frozenset(range(1, num_floors + 1))
        ),
        onboard=(),
        waiting=(),
        idle_target=idle_target,
        idle_since_tick=idle_since_tick,
    )


def _make_snapshot(
    tick: int,
    cars: tuple[ElevatorSnapshot, ...],
    *,
    num_floors: int = 10,
    revealed: tuple[Request, ...] = (),
) -> SystemSnapshot:
    return SystemSnapshot(
        tick=tick,
        num_floors=num_floors,
        timing=TimingConfig(),
        elevators=cars,
        revealed_requests=revealed,
    )


# ---------------------------------------------------------------------------
# Registry, simulate(), and CLI integration
# ---------------------------------------------------------------------------


def test_all_idle_policies_registered_and_instantiated_fresh() -> None:
    names = list_idle_policies()
    assert names == ("adaptive", "return_to_lobby", "spread", "stay")

    expected_types = {
        "return_to_lobby": ReturnToLobbyIdlePolicy,
        "spread": SpreadIdlePolicy,
        "adaptive": AdaptiveIdlePolicy,
    }
    for name, cls in expected_types.items():
        p1 = create_idle_policy(name)
        p2 = create_idle_policy(name)
        assert isinstance(p1, cls)
        assert isinstance(p2, cls)
        assert p1.name == name
        assert p1 is not p2


@pytest.mark.parametrize(
    ("name", "factory"),
    [
        ("return_to_lobby", ReturnToLobbyIdlePolicy),
        ("spread", SpreadIdlePolicy),
        ("adaptive", AdaptiveIdlePolicy),
    ],
)
def test_simulate_name_matches_instance(name: str, factory: type) -> None:
    reqs = [(0, "p1", 1, 8), (2, "p2", 6, 2), (25, "p3", 1, 5)]
    log_by_name = simulate(reqs, num_floors=10, num_elevators=2, idle_policy=name)
    log_by_inst = simulate(reqs, num_floors=10, num_elevators=2, idle_policy=factory())

    assert_log_invariants(log_by_name)
    assert log_by_name.idle_policy_name == name
    assert log_by_name.to_json() == log_by_inst.to_json()


@pytest.mark.parametrize("policy_name", ["return_to_lobby", "spread", "adaptive"])
def test_cli_runs_each_idle_policy(
    policy_name: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = build_parser()
    assert policy_name in parser.format_help()

    csv_path = tmp_path / "requests.csv"
    csv_path.write_text("time,id,source,dest\n0,p1,1,6\n15,p2,6,1\n", encoding="utf-8")
    out_dir = tmp_path / f"out_{policy_name}"

    rc = cli_main(
        [
            str(csv_path),
            "--floors",
            "8",
            "--elevators",
            "2",
            "--idle-policy",
            policy_name,
            "--output-dir",
            str(out_dir),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert f"Idle Policy: {policy_name}" in out
    assert (out_dir / "positions.csv").exists()
    assert (out_dir / "summary.txt").exists()


@pytest.mark.parametrize(
    ("raw_arg", "expected_weights"),
    [
        ("1:5,8:2.5", {1: 5.0, 8: 2.5}),
        ('{"1": 5, "8": 2.5}', {1: 5.0, 8: 2.5}),
        ("{}", {}),
    ],
)
def test_cli_idle_prior_weights_end_to_end(
    raw_arg: str,
    expected_weights: dict[int, float],
    tmp_path: Path,
) -> None:
    csv_path = tmp_path / "requests.csv"
    csv_path.write_text("time,id,source,dest\n20,p1,1,5\n", encoding="utf-8")
    log_path = tmp_path / "event_log.json"

    rc = cli_main(
        [
            str(csv_path),
            "--floors",
            "10",
            "--elevators",
            "2",
            "--idle-policy",
            "adaptive",
            "--idle-prior-weights",
            raw_arg,
            "--output-dir",
            str(tmp_path / "out"),
            "--event-log-out",
            str(log_path),
        ]
    )
    assert rc == 0

    data = json.loads(log_path.read_text(encoding="utf-8"))
    log = EventLog.from_dict(data)
    assert_log_invariants(log)
    assert log.idle_policy_name == "adaptive"
    assert log.config.idle_prior_weights is not None
    assert dict(log.config.idle_prior_weights) == expected_weights


@pytest.mark.parametrize(
    "bad_arg",
    [
        "",
        "   ",
        "1",
        "1:abc",
        "a:2",
        "1:2,1:3",
        "{bad json",
        '["1", 2]',
        '{"not_int": 2}',
        '{"1": true}',
        '{"1": 2, "1": 3}',
        '{"1": 2, "01": 3}',
        "1:-1",
        "99:2",
        "1:nan",
    ],
)
def test_cli_rejects_invalid_idle_prior_weights(
    bad_arg: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    csv_path = tmp_path / "requests.csv"
    csv_path.write_text("time,id,source,dest\n0,p1,1,4\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exc_info:
        cli_main(
            [
                str(csv_path),
                "--floors",
                "10",
                "--idle-policy",
                "adaptive",
                "--idle-prior-weights",
                bad_arg,
                "--output-dir",
                str(tmp_path / "out"),
            ]
        )
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "error:" in err
    assert "Traceback" not in err


# ---------------------------------------------------------------------------
# Universal Seam 1 invariants: workloads, express banks, and preemption
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("policy_name", ["return_to_lobby", "spread", "adaptive"])
def test_universal_invariants_across_traffic_regimes(policy_name: str) -> None:
    workloads = [
        generate_up_peak(num_floors=12, num_requests=30, duration=80, seed=1),
        generate_down_peak(num_floors=12, num_requests=30, duration=80, seed=2),
        generate_midday_interfloor(num_floors=12, num_requests=30, duration=80, seed=3),
    ]
    for reqs in workloads:
        log = simulate(reqs, num_floors=12, num_elevators=3, capacity=6, idle_policy=policy_name)
        assert_log_invariants(log)


@pytest.mark.parametrize("policy_name", ["return_to_lobby", "spread", "adaptive"])
def test_universal_invariants_with_express_banks(policy_name: str) -> None:
    served = (
        frozenset({1, 2, 3, 4, 5}),
        frozenset({1, 2, 3, 4, 5}),
        frozenset({1, 6, 7, 8, 9, 10}),
        frozenset({1, 6, 7, 8, 9, 10}),
        frozenset({6, 7, 8, 9, 10}),  # shuttle that does not serve Floor 1
    )
    reqs = [
        (0, "p1", 1, 5),
        (1, "p2", 1, 10),
        (2, "p3", 6, 9),
        (3, "p4", 10, 1),
        (4, "p5", 4, 1),
        (35, "p6", 7, 10),
        (40, "p7", 1, 3),
    ]
    log = simulate(
        reqs,
        num_floors=10,
        num_elevators=5,
        starting_floors=(3, 5, 8, 10, 9),
        served_floors=served,
        idle_policy=policy_name,
    )
    assert_log_invariants(log)
    # Whenever any car settles into IDLE after tick 0, its floor must be in its served_floors.
    for tick_snap in log.ticks:
        for car_state in tick_snap.elevators:
            if car_state.door_state is DoorState.IDLE:
                assert car_state.floor in served[car_state.id]


@pytest.mark.parametrize(
    ("policy", "start_floor", "prior", "preempt_tick", "req_source", "req_dest"),
    [
        # return_to_lobby: car at 10 repositions DOWN toward 1; preempted mid-flight by 9->10
        ("return_to_lobby", 10, None, 2, 9, 10),
        # spread: 1 car on 10 floors starting at 10 repositions DOWN toward 5; preempted by 9->10
        ("spread", 10, None, 2, 9, 10),
        # adaptive: car at 10 waits out cooldown (3 ticks), starts repositioning DOWN toward 1
        # at tick 3; preempted at tick 5 while at floor 8 by 9->10
        ("adaptive", 10, {1: 10.0}, 5, 9, 10),
    ],
)
def test_repositioning_preemption_for_all_policies(
    policy: str,
    start_floor: int,
    prior: dict[int, float] | None,
    preempt_tick: int,
    req_source: int,
    req_dest: int,
) -> None:
    log = simulate(
        [(preempt_tick, "p1", req_source, req_dest)],
        num_floors=10,
        num_elevators=1,
        starting_floors=(start_floor,),
        idle_prior_weights=prior,
        idle_policy=policy,
    )
    assert_log_invariants(log)

    # Car must have entered REPOSITIONING moving DOWN before preemption.
    before = log.ticks[preempt_tick - 1].elevators[0]
    assert before.door_state is DoorState.REPOSITIONING
    assert before.direction is Direction.DOWN

    # On the preemption tick, REPOSITIONING is immediately cancelled and the car heads UP to 9.
    at_preempt = log.ticks[preempt_tick].elevators[0]
    assert at_preempt.door_state is DoorState.MOVING
    assert at_preempt.direction is Direction.UP
    assert at_preempt.floor < req_source


@pytest.mark.parametrize(
    "policy",
    [
        ReturnToLobbyIdlePolicy(),
        SpreadIdlePolicy(),
        AdaptiveIdlePolicy(idle_cooldown_ticks=0, deadband_floors=0),
    ],
)
def test_closing_door_car_not_targeted_or_counted_as_idle(policy) -> None:
    closing_car = _make_car(
        0,
        floor=9,
        door_state=DoorState.CLOSING,
        direction=Direction.IDLE,
        idle_since_tick=None,
    )
    idle_car = _make_car(1, floor=1, door_state=DoorState.IDLE, idle_since_tick=0)
    assert closing_car.is_idle_eligible  # engine subtlety: empty car in CLOSING

    snap = _make_snapshot(tick=5, cars=(closing_car, idle_car), num_floors=10)
    targets = policy.choose_targets(snap)

    assert 0 not in targets
    assert 1 in targets
    # For spread, with only 1 repositionable car (car 1), target is the single-car median (5),
    # not the 2-car lower quantile (3).
    if isinstance(policy, SpreadIdlePolicy):
        assert targets[1] == 5


# ---------------------------------------------------------------------------
# Characteristic tests: return_to_lobby
# ---------------------------------------------------------------------------


def test_return_to_lobby_stages_at_floor_1() -> None:
    # Car 0 delivers p1 from 1 -> 8, then sits idle until p2 at tick 40.
    log = simulate(
        [(0, "p1", 1, 8), (40, "p2", 1, 3)],
        num_floors=10,
        num_elevators=1,
        idle_policy="return_to_lobby",
    )
    assert_log_invariants(log)

    # Confirm the car enters REPOSITIONING moving DOWN and reaches Floor 1 before tick 40.
    repositioning_ticks = [
        t.tick
        for t in log.ticks
        if t.tick < 40 and t.elevators[0].door_state is DoorState.REPOSITIONING
    ]
    assert repositioning_ticks
    assert log.ticks[39].elevators[0].floor == 1
    assert log.ticks[39].elevators[0].door_state is DoorState.IDLE


def test_return_to_lobby_express_car_without_floor_1_uses_lowest_served() -> None:
    # Car 0 serves {1..5}; Car 1 is an upper shuttle serving {6..10} (no Floor 1).
    served = (frozenset({1, 2, 3, 4, 5}), frozenset({6, 7, 8, 9, 10}))
    log = simulate(
        [(0, "p1", 1, 5), (0, "p2", 6, 10), (30, "p3", 6, 7)],
        num_floors=10,
        num_elevators=2,
        starting_floors=(1, 6),
        served_floors=served,
        idle_policy="return_to_lobby",
    )
    assert_log_invariants(log)

    # Before tick 30, Car 0 settled at Floor 1 and Car 1 settled at Floor 6 (lowest served).
    assert log.ticks[29].elevators[0].floor == 1
    assert log.ticks[29].elevators[1].floor == 6
    assert all(t.elevators[1].floor >= 6 for t in log.ticks)


# ---------------------------------------------------------------------------
# Characteristic tests: spread
# ---------------------------------------------------------------------------


def test_spread_distributes_cars_evenly_across_served_floors() -> None:
    # 2 cars starting at Floor 1 in a 10-floor building -> quantiles (0.25, 0.75) -> floors 3, 8.
    log2 = simulate(
        [(20, "p1", 1, 2)],
        num_floors=10,
        num_elevators=2,
        starting_floors=(1, 1),
        idle_policy="spread",
    )
    assert_log_invariants(log2)
    assert [e.floor for e in log2.ticks[19].elevators] == [3, 8]
    assert all(e.door_state is DoorState.IDLE for e in log2.ticks[19].elevators)

    # 3 cars starting at Floor 1 in a 10-floor building -> quantiles (1/6, 3/6, 5/6) -> 2, 5, 9.
    log3 = simulate(
        [(20, "p1", 1, 2)],
        num_floors=10,
        num_elevators=3,
        starting_floors=(1, 1, 1),
        idle_policy="spread",
    )
    assert_log_invariants(log3)
    assert [e.floor for e in log3.ticks[19].elevators] == [2, 5, 9]


def test_spread_uses_min_distance_1d_assignment_without_crossing() -> None:
    # Car 0 starts at 9, Car 1 starts at 2; targets [3, 8] -> Car 0 -> 8, Car 1 -> 3 (no crossing).
    log = simulate(
        [(10, "p1", 1, 2)],
        num_floors=10,
        num_elevators=2,
        starting_floors=(9, 2),
        idle_policy="spread",
    )
    assert_log_invariants(log)
    assert log.ticks[5].elevators[0].floor == 8
    assert log.ticks[5].elevators[1].floor == 3


def test_spread_express_banks_stage_within_each_bank() -> None:
    served = (
        frozenset({1, 2, 3, 4, 5}),
        frozenset({1, 2, 3, 4, 5}),
        frozenset({1, 6, 7, 8, 9, 10}),
        frozenset({1, 6, 7, 8, 9, 10}),
        frozenset({6, 7, 8, 9, 10}),
    )
    log = simulate(
        [(20, "p1", 1, 2)],
        num_floors=10,
        num_elevators=5,
        starting_floors=(1, 1, 1, 1, 6),
        served_floors=served,
        idle_policy="spread",
    )
    assert_log_invariants(log)
    settled = [e.floor for e in log.ticks[19].elevators]
    # Low bank {1..5}: [2, 4]; High bank {1,6..10}: [6, 9]; Shuttle {6..10} (k=1): [8]
    assert settled == [2, 4, 6, 9, 8]
    for eid, fl in enumerate(settled):
        assert fl in served[eid]


# ---------------------------------------------------------------------------
# Characteristic tests: adaptive
# ---------------------------------------------------------------------------


def test_adaptive_reset_ensures_determinism_across_repeated_runs() -> None:
    policy = AdaptiveIdlePolicy()

    # Pollute internal state with heavy Floor 10 demand.
    noisy_reqs = [(t, f"n{t}", 10, 1) for t in range(10)]
    simulate(noisy_reqs, num_floors=10, num_elevators=2, idle_policy=policy)

    # Now run a clean workload on the reused policy vs a brand-new policy.
    clean_reqs = [(0, "p1", 1, 4), (25, "p2", 1, 5)]
    log_reused = simulate(
        clean_reqs,
        num_floors=10,
        num_elevators=2,
        idle_prior_weights={1: 1.0, 7: 9.0},
        idle_policy=policy,
    )
    log_fresh = simulate(
        clean_reqs,
        num_floors=10,
        num_elevators=2,
        idle_prior_weights={1: 1.0, 7: 9.0},
        idle_policy=AdaptiveIdlePolicy(),
    )
    assert_log_invariants(log_reused)
    assert log_reused.to_json() == log_fresh.to_json()

    # Also verify changing idle_prior_weights and resetting retarget cooldown across runs:
    # Run 1 triggers a late retarget at tick >= 15 (after a Floor 10 burst on tick 15),
    # then Run 2 must immediately allow repositioning at tick 3 (stale last_retarget cleared).
    simulate(
        [(15, "b1", 10, 1), (15, "b2", 10, 1), (15, "b3", 10, 1), (30, "end", 1, 2)],
        num_floors=10,
        num_elevators=2,
        starting_floors=(1, 1),
        dispatcher=_FixedCarDispatcher(0),
        idle_prior_weights={1: 1.0},
        idle_policy=policy,
    )
    log_second_prior = simulate(
        [(20, "p1", 1, 2)],
        num_floors=10,
        num_elevators=2,
        starting_floors=(5, 5),
        idle_prior_weights={1: 10.0},
        idle_policy=policy,
    )
    assert log_second_prior.ticks[3].elevators[1].door_state is DoorState.REPOSITIONING
    assert log_second_prior.ticks[19].elevators[0].floor == 1


def test_adaptive_reset_clears_last_tick_for_early_burst_on_reuse() -> None:
    policy = AdaptiveIdlePolicy(decay=0.90, idle_cooldown_ticks=2, deadband_floors=1)

    # First run advances internal _last_tick past tick 30.
    simulate(
        [(30, "late", 1, 2)],
        num_floors=10,
        num_elevators=2,
        idle_policy=policy,
    )

    # Second run on the same policy has an early Floor 9 burst (ticks 0..5 < prev_last_tick).
    # If reset() failed to clear _last_tick, _observe_tick would drop the burst and Car 1
    # would stay at the Floor 1 default prior instead of shifting to Floor 9.
    early_burst = [(t, f"b{t}", 9, 8) for t in range(6)] + [(25, "end", 1, 2)]
    log_reused = simulate(
        early_burst,
        num_floors=10,
        num_elevators=2,
        starting_floors=(1, 1),
        dispatcher=_FixedCarDispatcher(0),
        idle_policy=policy,
    )
    log_fresh = simulate(
        early_burst,
        num_floors=10,
        num_elevators=2,
        starting_floors=(1, 1),
        dispatcher=_FixedCarDispatcher(0),
        idle_policy=AdaptiveIdlePolicy(decay=0.90, idle_cooldown_ticks=2, deadband_floors=1),
    )
    assert_log_invariants(log_reused)
    assert log_reused.to_json() == log_fresh.to_json()
    assert log_reused.ticks[12].elevators[1].floor == 9


def test_adaptive_reset_clears_config_prior_weights_when_none() -> None:
    policy = AdaptiveIdlePolicy()

    # First run sets an explicit non-lobby config prior favouring Floor 10.
    simulate(
        [(20, "p1", 1, 2)],
        num_floors=10,
        num_elevators=3,
        starting_floors=(5, 5, 5),
        idle_prior_weights={10: 10.0},
        idle_policy=policy,
    )

    # Second run omits idle_prior_weights (None): must revert to the default lobby-favoured prior
    # and match a fresh AdaptiveIdlePolicy() rather than retaining stale {10: 10.0}.
    reqs = [(25, "p1", 1, 2)]
    log_reused = simulate(
        reqs,
        num_floors=10,
        num_elevators=3,
        starting_floors=(10, 10, 10),
        idle_prior_weights=None,
        idle_policy=policy,
    )
    log_fresh = simulate(
        reqs,
        num_floors=10,
        num_elevators=3,
        starting_floors=(10, 10, 10),
        idle_prior_weights=None,
        idle_policy=AdaptiveIdlePolicy(),
    )
    assert_log_invariants(log_reused)
    assert log_reused.to_json() == log_fresh.to_json()
    settled = sorted(e.floor for e in log_reused.ticks[24].elevators)
    assert settled.count(1) == 2


def test_adaptive_zero_peeking() -> None:
    base_reqs = [
        (0, "p1", 1, 4),
        (2, "p2", 1, 5),
        (45, "sentinel", 1, 2),
    ]
    future_burst = [(25, f"fut{i}", 10, 1) for i in range(15)]

    log_a = simulate(base_reqs, num_floors=10, num_elevators=2, idle_policy="adaptive")
    log_b = simulate(
        base_reqs + future_burst,
        num_floors=10,
        num_elevators=2,
        idle_policy="adaptive",
    )
    assert_log_invariants(log_a)
    assert_log_invariants(log_b)

    # Strictly identical before tick 25 (zero peeking at future requests).
    for t in range(25):
        assert log_a.ticks[t] == log_b.ticks[t]


def test_adaptive_shifts_toward_observed_demand_and_decays_back() -> None:
    # Car 0 handles all traffic via _FixedCarDispatcher(0); Car 1 stays idle to reveal staging.
    # Starting from default prior (favouring Floor 1), a burst of requests originating at Floor 9
    # shifts Car 1 from Floor 1 up to Floor 9.
    burst = [(t, f"b{t}", 9, 8) for t in range(0, 6)]
    sentinel = [(80, "end", 1, 2)]

    log_no_burst = simulate(
        sentinel,
        num_floors=10,
        num_elevators=2,
        starting_floors=(1, 1),
        dispatcher=_FixedCarDispatcher(0),
        idle_policy=AdaptiveIdlePolicy(decay=0.90, idle_cooldown_ticks=2, deadband_floors=1),
    )
    log_with_burst = simulate(
        burst + sentinel,
        num_floors=10,
        num_elevators=2,
        starting_floors=(1, 1),
        dispatcher=_FixedCarDispatcher(0),
        idle_policy=AdaptiveIdlePolicy(decay=0.90, idle_cooldown_ticks=2, deadband_floors=1),
    )
    assert_log_invariants(log_no_burst)
    assert_log_invariants(log_with_burst)

    # Right after the Floor 9 burst (by tick 12), Car 1 shifts all the way up to Floor 9,
    # whereas without the burst Car 1 stays well below Floor 9.
    assert log_with_burst.ticks[12].elevators[1].floor == 9
    assert log_no_burst.ticks[12].elevators[1].floor < 9

    # After 60+ quiet ticks with decay=0.90, observed demand decays away and Car 1 drifts
    # back toward the default building prior.
    assert log_with_burst.ticks[75].elevators[1].floor < 9


def test_adaptive_observes_requests_while_all_cars_are_busy() -> None:
    # Single-car run: car 0 is busy (MOVING / door phases) throughout the entire Floor 9 burst
    # at ticks 0..7, so idle_cars is empty on every reveal tick. After delivering all burst
    # passengers to Floor 1 and becoming IDLE there, adaptive must still shift staging to Floor 9
    # rather than staying at the Floor 1 default prior.
    burst = [(t, f"b{t}", 9, 1) for t in range(8)]
    sentinel = [(55, "end", 1, 2)]
    log = simulate(
        burst + sentinel,
        num_floors=10,
        num_elevators=1,
        starting_floors=(1,),
        idle_policy="adaptive",
    )
    assert_log_invariants(log)

    # Confirm no car was idle or repositioning on any tick when burst requests were revealed.
    for t in range(8):
        assert all(
            car.door_state not in (DoorState.IDLE, DoorState.REPOSITIONING)
            for car in log.ticks[t].elevators
        )

    # Confirm the car delivered everyone to Floor 1 and went IDLE there before repositioning.
    last_burst_alight = max(
        ev.tick
        for ev in log.events
        if ev.event_type is EventType.ALIGHTED and ev.passenger_id.startswith("b")
    )
    idle_at_lobby = next(
        t.tick
        for t in log.ticks[last_burst_alight:55]
        if t.elevators[0].door_state is DoorState.IDLE
    )
    assert log.ticks[idle_at_lobby].elevators[0].floor == 1

    # Once cooldown expires, observed Floor 9 demand shifts the car up to Floor 9 before tick 55.
    assert log.ticks[54].elevators[0].floor == 9
    assert log.ticks[54].elevators[0].door_state is DoorState.IDLE


def test_adaptive_stacks_multiple_cars_at_lobby_when_share_exceeds_one_over_k() -> None:
    # 3 idle cars with lobby prior share = 80% (> 1/3, in fact > 1.5/3 and < 2.5/3 -> 2 cars at 1;
    # with 90% lobby share -> all 3 cars stack at Floor 1).
    log_two = simulate(
        [(25, "p1", 1, 2)],
        num_floors=10,
        num_elevators=3,
        starting_floors=(10, 10, 10),
        idle_prior_weights={1: 7.0, 2: 0.3, 3: 0.3, 4: 0.3, 5: 0.3, 6: 0.3, 7: 0.3, 8: 0.3, 9: 0.3, 10: 0.3},
        idle_policy="adaptive",
    )
    assert_log_invariants(log_two)
    settled_two = sorted(e.floor for e in log_two.ticks[24].elevators)
    assert settled_two.count(1) == 2
    assert settled_two[-1] > 1

    # Lobby share > 5/6 (83.3%) stacks all 3 cars at Floor 1.
    log_all = simulate(
        [(25, "p1", 1, 2)],
        num_floors=10,
        num_elevators=3,
        starting_floors=(10, 10, 10),
        idle_prior_weights={1: 9.0, 10: 1.0},
        idle_policy="adaptive",
    )
    assert_log_invariants(log_all)
    assert [e.floor for e in log_all.ticks[24].elevators] == [1, 1, 1]


def test_adaptive_default_prior_favours_lobby_and_zero_prior_falls_back_to_spread() -> None:
    # Default prior (60% lobby, 40% uniform baseline across 2..10) with 3 cars:
    # quantiles (1/6, 3/6, 5/6) = (0.167, 0.5, 0.833) -> 2 cars stack at Floor 1, 1 car in upper floors.
    log_default = simulate(
        [(25, "p1", 1, 2)],
        num_floors=10,
        num_elevators=3,
        starting_floors=(10, 10, 10),
        idle_policy="adaptive",
    )
    assert_log_invariants(log_default)
    floors_default = sorted(e.floor for e in log_default.ticks[24].elevators)
    assert floors_default.count(1) == 2
    assert floors_default[2] >= 5

    # Empty prior weights {} (all 0) with no requests falls back to uniform spread [3, 8].
    log_zero = simulate(
        [(25, "p1", 1, 2)],
        num_floors=10,
        num_elevators=2,
        starting_floors=(1, 1),
        idle_prior_weights={},
        idle_policy="adaptive",
    )
    assert_log_invariants(log_zero)
    assert [e.floor for e in log_zero.ticks[24].elevators] == [3, 8]


def test_adaptive_respects_idle_cooldown_after_trip() -> None:
    # Single car delivers p1 from 1 -> 8, then waits until tick 40.
    # With idle_cooldown_ticks=4 and prior={1: 10.0}, once the car becomes IDLE at floor 8
    # at tick t_idle, it must remain IDLE at floor 8 for 4 ticks before REPOSITIONING down to 1.
    cooldown = 4
    log = simulate(
        [(0, "p1", 1, 8), (40, "p2", 1, 2)],
        num_floors=10,
        num_elevators=1,
        idle_prior_weights={1: 10.0},
        idle_policy=AdaptiveIdlePolicy(idle_cooldown_ticks=cooldown, deadband_floors=1),
    )
    assert_log_invariants(log)

    # Find first tick after alighting where car is IDLE at floor 8.
    alight_tick = next(
        ev.tick for ev in log.events if ev.passenger_id == "p1" and ev.event_type is EventType.ALIGHTED
    )
    idle_start = next(
        t.tick
        for t in log.ticks[alight_tick:]
        if t.elevators[0].door_state is DoorState.IDLE
    )
    # Must stay IDLE at floor 8 throughout the cooldown window.
    for offset in range(cooldown):
        st = log.ticks[idle_start + offset].elevators[0]
        assert st.door_state is DoorState.IDLE
        assert st.floor == 8

    # On the exact tick cooldown expires, it starts REPOSITIONING toward Floor 1.
    st_after = log.ticks[idle_start + cooldown].elevators[0]
    assert st_after.door_state is DoorState.REPOSITIONING
    assert st_after.direction is Direction.DOWN


def test_adaptive_respects_floor_deadband_when_idle() -> None:
    # Car starts at Floor 2, desired target is Floor 1 (distance = 1).
    # With deadband_floors=1, car must stay IDLE at Floor 2.
    log_deadband = simulate(
        [(15, "p1", 1, 5)],
        num_floors=10,
        num_elevators=1,
        starting_floors=(2,),
        idle_prior_weights={1: 10.0},
        idle_policy=AdaptiveIdlePolicy(idle_cooldown_ticks=1, deadband_floors=1),
    )
    assert_log_invariants(log_deadband)
    for t in range(15):
        assert log_deadband.ticks[t].elevators[0].floor == 2
        assert log_deadband.ticks[t].elevators[0].door_state is DoorState.IDLE

    # With deadband_floors=0, the exact same setup repositions to Floor 1!
    log_no_deadband = simulate(
        [(15, "p1", 1, 5)],
        num_floors=10,
        num_elevators=1,
        starting_floors=(2,),
        idle_prior_weights={1: 10.0},
        idle_policy=AdaptiveIdlePolicy(idle_cooldown_ticks=1, deadband_floors=0),
    )
    assert_log_invariants(log_no_deadband)
    assert log_no_deadband.ticks[14].elevators[0].floor == 1


def test_adaptive_preserves_in_flight_repositioning_during_cooldown_and_deadband() -> None:
    # Verify cooldown and deadband omit car.id (preserving REPOSITIONING) rather than
    # returning None (which would cancel the active move in engine._resolve_movement_and_idle).
    policy = AdaptiveIdlePolicy(
        decay=1.0,
        idle_cooldown_ticks=3,
        deadband_floors=1,
        prior_weights={10: 1.0},
    )

    # Tick 3: idle car at Floor 1 exceeds cooldown -> starts REPOSITIONING toward 10.
    car_idle = _make_car(0, floor=1, door_state=DoorState.IDLE, idle_since_tick=0)
    t3 = policy.choose_targets(_make_snapshot(3, (car_idle,)))
    assert t3 == {0: 10}

    # Tick 4 (within retarget cooldown of tick 3): massive demand shift to Floor 1.
    # Must OMIT car 0 so engine does NOT cancel its in-flight move prematurely.
    car_repo = _make_car(
        0,
        floor=2,
        door_state=DoorState.REPOSITIONING,
        direction=Direction.UP,
        idle_target=10,
        idle_since_tick=0,
    )
    t4 = policy.choose_targets(
        _make_snapshot(4, (car_repo,), revealed=tuple(Request(4, f"r{i}", 1, 2) for i in range(5)))
    )
    assert 0 not in t4

    # Tick 6 (cooldown elapsed: 6 - 3 == 3): demand is still at Floor 1 (|1 - 10| > 1).
    # Car is at Floor 4 (|1 - 4| > 1) -> retargets to Floor 1 and starts a fresh cooldown.
    car_repo_6 = _make_car(
        0,
        floor=4,
        door_state=DoorState.REPOSITIONING,
        direction=Direction.UP,
        idle_target=10,
        idle_since_tick=0,
    )
    t6 = policy.choose_targets(_make_snapshot(6, (car_repo_6,)))
    assert t6 == {0: 1}

    # Tick 7 (within fresh cooldown of tick 6: 7 - 6 == 1 < 3): strong opposing burst at Floor 10.
    # Must omit car 0 so the fresh cooldown prevents immediate reversal.
    car_repo_7 = _make_car(
        0,
        floor=3,
        door_state=DoorState.REPOSITIONING,
        direction=Direction.DOWN,
        idle_target=1,
        idle_since_tick=0,
    )
    t7 = policy.choose_targets(
        _make_snapshot(
            7,
            (car_repo_7,),
            revealed=tuple(Request(7, f"opp{i}", 10, 1) for i in range(20)),
        )
    )
    assert 0 not in t7

    # Tick 8 (still within fresh cooldown: 8 - 6 == 2 < 3): still omitted.
    car_repo_8 = _make_car(
        0,
        floor=2,
        door_state=DoorState.REPOSITIONING,
        direction=Direction.DOWN,
        idle_target=1,
        idle_since_tick=0,
    )
    t8 = policy.choose_targets(_make_snapshot(8, (car_repo_8,)))
    assert 0 not in t8

    # Tick 9 (fresh cooldown elapsed: 9 - 6 == 3): car may now retarget to Floor 10.
    car_at_9 = _make_car(
        0,
        floor=1,
        door_state=DoorState.IDLE,
        direction=Direction.IDLE,
        idle_target=None,
        idle_since_tick=0,
    )
    t9 = policy.choose_targets(_make_snapshot(9, (car_at_9,)))
    assert t9 == {0: 10}


def test_adaptive_midflight_cancel_starts_fresh_retarget_cooldown() -> None:
    # Mid-flight REPOSITIONING cancellation (when desired is within deadband of current floor)
    # must also record _last_retarget_tick so the newly stopped car does not immediately thrash.
    policy = AdaptiveIdlePolicy(
        decay=1.0,
        idle_cooldown_ticks=3,
        deadband_floors=1,
        prior_weights={10: 1.0},
    )
    car_at_4 = _make_car(
        0,
        floor=4,
        door_state=DoorState.REPOSITIONING,
        direction=Direction.UP,
        idle_target=10,
        idle_since_tick=0,
    )
    # Tick 4: demand shifts to Floor 5 (|5 - 10| > 1, |5 - 4| <= 1) -> cancels move ({0: None}).
    t4 = policy.choose_targets(
        _make_snapshot(4, (car_at_4,), revealed=tuple(Request(4, f"c{i}", 5, 1) for i in range(5)))
    )
    assert t4 == {0: None}

    # Ticks 5-6 (within fresh cooldown of tick 4): opposing Floor 10 burst must keep car IDLE.
    car_idle_4 = _make_car(0, floor=4, door_state=DoorState.IDLE, idle_since_tick=0)
    t5 = policy.choose_targets(
        _make_snapshot(
            5,
            (car_idle_4,),
            revealed=tuple(Request(5, f"o{i}", 10, 1) for i in range(20)),
        )
    )
    assert t5 == {0: None}
    assert policy.choose_targets(_make_snapshot(6, (car_idle_4,))) == {0: None}

    # Tick 7 (7 - 4 == 3): cooldown elapsed -> departs toward Floor 10.
    assert policy.choose_targets(_make_snapshot(7, (car_idle_4,))) == {0: 10}


def test_adaptive_midflight_deadband_preserves_small_target_jitter_and_stops_when_near_new_target() -> None:
    policy = AdaptiveIdlePolicy(
        decay=1.0,
        idle_cooldown_ticks=0,
        deadband_floors=1,
        prior_weights={9: 1.0},
    )

    # Car is REPOSITIONING toward 10 while desired is 9 (|9 - 10| == 1 <= deadband).
    # Must omit car 0 so it finishes smoothly without jittering.
    car_moving = _make_car(
        0,
        floor=3,
        door_state=DoorState.REPOSITIONING,
        direction=Direction.UP,
        idle_target=10,
        idle_since_tick=0,
    )
    assert 0 not in policy.choose_targets(_make_snapshot(1, (car_moving,)))

    # Now demand jumps to Floor 5 (|5 - 10| == 5 > deadband), while car is at Floor 4
    # (|5 - 4| == 1 <= deadband): policy cancels repositioning (returns None) so car stops at 4.
    car_at_4 = _make_car(
        0,
        floor=4,
        door_state=DoorState.REPOSITIONING,
        direction=Direction.UP,
        idle_target=10,
        idle_since_tick=0,
    )
    res = policy.choose_targets(
        _make_snapshot(2, (car_at_4,), revealed=tuple(Request(2, f"r{i}", 5, 1) for i in range(5)))
    )
    assert res == {0: None}


def test_adaptive_express_banks_restrict_weights_to_served_floors() -> None:
    served = (
        frozenset({1, 2, 3, 4, 5}),
        frozenset({6, 7, 8, 9, 10}),
    )
    # Huge prior on Floor 1 and Floor 9: Car 0 stages at 1, Car 1 stages at 9 (within its bank).
    log = simulate(
        [(25, "p1", 1, 2)],
        num_floors=10,
        num_elevators=2,
        starting_floors=(5, 6),
        served_floors=served,
        idle_prior_weights={1: 10.0, 9: 10.0},
        idle_policy="adaptive",
    )
    assert_log_invariants(log)
    assert log.ticks[24].elevators[0].floor == 1
    assert log.ticks[24].elevators[1].floor == 9


def test_adaptive_min_distance_matching_avoids_crossing() -> None:
    policy = AdaptiveIdlePolicy(
        idle_cooldown_ticks=0,
        deadband_floors=0,
        prior_weights={1: 5.0, 10: 5.0},
    )
    # Car 0 is already at 10, Car 1 is already at 1 -> targets match their current floors.
    cars = (
        _make_car(0, floor=10, idle_since_tick=0),
        _make_car(1, floor=1, idle_since_tick=0),
    )
    targets = policy.choose_targets(_make_snapshot(1, cars))
    assert targets == {0: None, 1: None}


def test_adaptive_same_tick_call_is_idempotent_and_multi_tick_gap_decays() -> None:
    policy = AdaptiveIdlePolicy(
        decay=0.5,
        idle_cooldown_ticks=0,
        deadband_floors=0,
        prior_weights={1: 0.4},
    )
    car = _make_car(0, floor=5, idle_since_tick=0)
    # At tick 0, 1 request from floor 10 -> w(1)=0.4, w(10)=1.0 -> target 10.
    snap0 = _make_snapshot(0, (car,), revealed=(Request(0, "p1", 10, 1),))
    assert policy.choose_targets(snap0) == {0: 10}
    # Re-calling on tick 0 must NOT double-count floor 10 (if doubled to 2.0,
    # tick 2 decay 2.0 * 0.25 = 0.5 > 0.4 would fail to flip to floor 1).
    assert policy.choose_targets(snap0) == {0: 10}

    # Jump to tick 2 (dt=2): w(10) decays by 0.5**2 = 0.25 < w(1)=0.4 -> target flips to 1.
    snap2 = _make_snapshot(2, (car,))
    assert policy.choose_targets(snap2) == {0: 1}


def test_adaptive_retarget_cooldown_holds_idle_car_after_short_hop() -> None:
    # Car starts IDLE at floor 1 (idle_since_tick=0), hops 2 floors to floor 3 at tick 4
    # (arriving IDLE at tick 6). With cooldown=4, retarget cooldown holds it IDLE at floor 3
    # on ticks 6-7 even when demand shifts to floor 10, then allows departure on tick 8.
    policy = AdaptiveIdlePolicy(
        decay=1.0,
        idle_cooldown_ticks=4,
        deadband_floors=1,
        prior_weights={3: 1.0},
    )
    assert policy.choose_targets(_make_snapshot(4, (_make_car(0, floor=1, idle_since_tick=0),))) == {
        0: 3
    }
    # Tick 6: arrived IDLE at floor 3; massive burst at floor 10, still within cooldown (6 - 4 < 4).
    burst = tuple(Request(6, f"b{i}", 10, 1) for i in range(5))
    assert policy.choose_targets(
        _make_snapshot(6, (_make_car(0, floor=3, idle_since_tick=0),), revealed=burst)
    ) == {0: None}
    assert policy.choose_targets(
        _make_snapshot(7, (_make_car(0, floor=3, idle_since_tick=0),))
    ) == {0: None}
    # Tick 8: 8 - 4 == 4 -> retarget cooldown elapsed, departs toward floor 10.
    assert policy.choose_targets(
        _make_snapshot(8, (_make_car(0, floor=3, idle_since_tick=0),))
    ) == {0: 10}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"decay": -0.1},
        {"decay": 1.1},
        {"decay": math.nan},
        {"decay": True},
        {"idle_cooldown_ticks": -1},
        {"idle_cooldown_ticks": True},
        {"deadband_floors": -1},
        {"deadband_floors": False},
        {"default_prior_total": -1.0},
        {"default_prior_total": math.inf},
        {"default_lobby_share": -0.1},
        {"default_lobby_share": 1.1},
        {"prior_weights": {0: 1.0}},
        {"prior_weights": {1: -1.0}},
        {"prior_weights": {1: math.nan}},
        {"prior_weights": {1: True}},
    ],
)
def test_adaptive_constructor_validation(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        AdaptiveIdlePolicy(**kwargs)
