"""Tests for stop-jumping single-car rollout, cost_based, and fair_cost dispatchers."""

from __future__ import annotations

import random
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import pytest

from elevator_bus import (
    CostBasedDispatcher,
    Direction,
    Dispatcher,
    DoorState,
    ElevatorSnapshot,
    EventLog,
    EventType,
    FairCostDispatcher,
    IdlePolicy,
    PassengerProjection,
    PassengerSnapshot,
    Request,
    SimulationConfig,
    StayIdlePolicy,
    SystemSnapshot,
    TimingConfig,
    compute_summary,
    create_dispatcher,
    generate_down_peak,
    generate_midday_interfloor,
    generate_tall_building_stress,
    generate_up_peak,
    list_dispatchers,
    register_dispatcher,
    rollout_car,
    run_comparison,
    run_simulation,
    simulate,
    unregister_dispatcher,
)
from elevator_bus.cli import build_parser, main as cli_main
from elevator_bus.cost_dispatchers import (
    _SimPassenger,
    _next_stop_floor,
    tune_fair_cost_dispatcher,
)
from tests.test_engine import assert_log_invariants


def _car(
    eid: int,
    *,
    floor: int = 1,
    direction: Direction = Direction.IDLE,
    door_state: DoorState = DoorState.IDLE,
    rem: int = 0,
    capacity: int = 4,
    served: frozenset[int] | None = None,
    num_floors: int = 10,
    onboard: tuple[PassengerSnapshot, ...] = (),
    waiting: tuple[PassengerSnapshot, ...] = (),
) -> ElevatorSnapshot:
    return ElevatorSnapshot(
        id=eid,
        floor=floor,
        direction=direction,
        door_state=door_state,
        phase_ticks_remaining=rem,
        capacity=capacity,
        served_floors=served if served is not None else frozenset(range(1, num_floors + 1)),
        onboard=onboard,
        waiting=waiting,
        idle_target=None,
        idle_since_tick=0 if not onboard and not waiting else None,
    )


def _passenger_ticks(log: EventLog) -> dict[str, tuple[int, int]]:
    boarded: dict[str, int] = {}
    alighted: dict[str, int] = {}
    for ev in log.events:
        if ev.event_type is EventType.BOARDED:
            boarded[ev.passenger_id] = ev.tick
        elif ev.event_type is EventType.ALIGHTED:
            alighted[ev.passenger_id] = ev.tick
    assert set(boarded) == set(alighted)
    return {pid: (boarded[pid], alighted[pid]) for pid in boarded}


def _assignments(log: EventLog) -> dict[str, int]:
    return {
        ev.passenger_id: ev.elevator_id
        for ev in log.events
        if ev.event_type is EventType.ASSIGNED and ev.elevator_id is not None
    }


class _CaptureLastRolloutDispatcher(Dispatcher):
    name = "capture_rollout"

    def __init__(self, last_id: str) -> None:
        self._last_id = last_id
        self.captured_state: DoorState | None = None
        self.base_projection: dict[str, PassengerProjection] | None = None
        self.with_projection: dict[str, PassengerProjection] | None = None

    def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
        if request.id == self._last_id:
            car = snapshot.elevators[0]
            self.captured_state = car.door_state
            self.base_projection = rollout_car(car, current_tick=snapshot.tick, timing=snapshot.timing)
            self.with_projection = rollout_car(
                car, current_tick=snapshot.tick, timing=snapshot.timing, extra_request=request
            )
        return 0


class _TargetFloorIdlePolicy(IdlePolicy):
    name = "target_floor"

    def __init__(self, target_floor: int) -> None:
        self._target = target_floor

    def choose_targets(self, snapshot: SystemSnapshot) -> dict[int, int | None]:
        return {e.id: self._target for e in snapshot.elevators if e.is_idle_eligible}


def _assert_rollout_matches_engine(
    requests: Sequence[tuple[int, str, int, int]],
    *,
    num_floors: int = 10,
    capacity: int = 4,
    timing: TimingConfig = TimingConfig(),
    starting_floor: int = 1,
    served_floors: frozenset[int] | None = None,
    idle_policy: IdlePolicy | None = None,
    expected_door_state: DoorState | None = None,
) -> dict[str, PassengerProjection]:
    spy = _CaptureLastRolloutDispatcher(requests[-1][1])
    config = SimulationConfig(
        num_floors=num_floors,
        num_elevators=1,
        capacity=capacity,
        timing=timing,
        starting_floors=(starting_floor,),
        served_floors=(served_floors,) if served_floors is not None else None,
    )
    policy = StayIdlePolicy() if idle_policy is None else idle_policy

    full_log = run_simulation(requests, config=config, dispatcher=spy, idle_policy=policy)
    assert_log_invariants(full_log)
    assert spy.with_projection is not None and spy.base_projection is not None
    if expected_door_state is not None:
        assert spy.captured_state is expected_door_state

    actual_full = _passenger_ticks(full_log)
    for pid, proj in spy.with_projection.items():
        assert (proj.board_tick, proj.alight_tick) == actual_full[pid]

    if len(requests) > 1:
        prefix_log = run_simulation(
            requests[:-1], config=config, dispatcher=_CaptureLastRolloutDispatcher("__none__"), idle_policy=policy
        )
        assert_log_invariants(prefix_log)
        actual_prefix = _passenger_ticks(prefix_log)
        for pid, proj in spy.base_projection.items():
            assert (proj.board_tick, proj.alight_tick) == actual_prefix[pid]
    else:
        assert spy.base_projection == {}

    return spy.with_projection


# ---------------------------------------------------------------------------
# 1. Stop-jumping rollout exact equivalence tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "timing",
    [TimingConfig(1, 1, 1), TimingConfig(2, 0, 2), TimingConfig(0, 0, 0), TimingConfig(3, 2, 1)],
)
def test_rollout_matches_engine_across_dwell_models(timing: TimingConfig) -> None:
    reqs = [(0, "p1", 1, 6), (0, "p2", 1, 4), (2, "p3", 3, 7), (4, "p4", 5, 2), (5, "p5", 4, 8)]
    _assert_rollout_matches_engine(reqs, num_floors=10, capacity=3, timing=timing)


def test_rollout_matches_engine_mid_stop_phases() -> None:
    # Mid-OPENING (rem=1): late arrival boards on the same stop.
    proj_open = _assert_rollout_matches_engine(
        [(0, "p1", 1, 4), (1, "p2", 1, 5)],
        num_floors=6, timing=TimingConfig(2, 1, 1), expected_door_state=DoorState.OPENING,
    )
    assert (proj_open["p1"].board_tick, proj_open["p2"].board_tick) == (3, 4)

    # Mid-ALIGHTING (rem=0 and LIFO order): p2 alights at 8, p1 at 9, p3 boards at 10.
    proj_alight = _assert_rollout_matches_engine(
        [(0, "p1", 1, 3), (0, "p2", 1, 3), (8, "p3", 3, 5)],
        num_floors=6, timing=TimingConfig(1, 1, 1), expected_door_state=DoorState.ALIGHTING,
    )
    assert (proj_alight["p2"].alight_tick, proj_alight["p1"].alight_tick, proj_alight["p3"].board_tick) == (8, 9, 10)

    # Mid-ALIGHTING with nonzero phase_ticks_remaining (rem=2 under transfer_ticks=3).
    _assert_rollout_matches_engine(
        [(0, "p1", 1, 3), (0, "p2", 1, 3), (12, "p3", 3, 5)],
        num_floors=6, timing=TimingConfig(1, 3, 1), expected_door_state=DoorState.ALIGHTING,
    )

    # Mid-BOARDING (FIFO + capacity overflow onto second sweep).
    proj_board = _assert_rollout_matches_engine(
        [(0, "p1", 1, 4), (0, "p2", 1, 5), (2, "p3", 1, 3)],
        num_floors=6, capacity=2, timing=TimingConfig(1, 2, 1), expected_door_state=DoorState.BOARDING,
    )
    assert proj_board["p1"].board_tick < proj_board["p2"].board_tick < proj_board["p3"].board_tick


def test_rollout_matches_engine_closing_and_repositioning() -> None:
    # Mid-sweep CLOSING (dir=UP): late arrival misses stop and waits for next sweep.
    proj_miss = _assert_rollout_matches_engine(
        [(0, "p1", 1, 5), (3, "p2", 1, 4)],
        num_floors=6, timing=TimingConfig(1, 1, 2), expected_door_state=DoorState.CLOSING,
    )
    assert proj_miss["p2"].board_tick > proj_miss["p1"].alight_tick

    # Idle CLOSING (dir=IDLE) at same floor: finishes closing at t=10 and reopens at t=10.
    proj_reopen = _assert_rollout_matches_engine(
        [(0, "p1", 1, 3), (9, "p2", 3, 5)],
        num_floors=6, timing=TimingConfig(1, 1, 2), expected_door_state=DoorState.CLOSING,
    )
    assert proj_reopen["p2"].board_tick == 12

    # Idle CLOSING (dir=IDLE) with request at another floor: finishes closing, then travels.
    proj_depart = _assert_rollout_matches_engine(
        [(0, "p1", 1, 3), (9, "p2", 5, 2)],
        num_floors=6, timing=TimingConfig(1, 1, 2), expected_door_state=DoorState.CLOSING,
    )
    assert proj_depart["p2"].board_tick == 14

    # REPOSITIONING preemption: idle car moving toward floor 8 is immediately redirected,
    # both when the request is at another floor AND when it is at the car's current floor (floor 4 at t=3).
    _assert_rollout_matches_engine(
        [(3, "p1", 2, 6)],
        num_floors=10, idle_policy=_TargetFloorIdlePolicy(8), expected_door_state=DoorState.REPOSITIONING,
    )
    proj_same_floor = _assert_rollout_matches_engine(
        [(3, "p1", 4, 2)],
        num_floors=10, idle_policy=_TargetFloorIdlePolicy(8), expected_door_state=DoorState.REPOSITIONING,
    )
    # Preempted at floor 4 on t=3 -> opens [3,4), boards [4,5) -> board_tick == 5 (no skipped floor!).
    assert proj_same_floor["p1"].board_tick == 5


def test_rollout_matches_engine_bypass_overflow_chasing_and_express() -> None:
    # Full-car bypass + multi-sweep capacity overflow (capacity=1).
    _assert_rollout_matches_engine(
        [(0, "p1", 1, 7), (0, "p2", 3, 6), (0, "p3", 5, 8), (1, "p4", 1, 4), (2, "p5", 2, 7)],
        num_floors=10, capacity=1,
    )
    # UP-chasing-DOWN and DOWN-chasing-UP reverse-direction pickup chasing.
    _assert_rollout_matches_engine(
        [(0, "p1", 4, 1), (0, "p2", 8, 2), (1, "p3", 6, 3)], num_floors=10, capacity=2, starting_floor=1
    )
    _assert_rollout_matches_engine(
        [(0, "p1", 6, 10), (0, "p2", 2, 9), (1, "p3", 4, 8)], num_floors=10, capacity=2, starting_floor=10
    )
    # Express served_floors subset.
    _assert_rollout_matches_engine(
        [(0, "p1", 1, 10), (1, "p2", 5, 1), (2, "p3", 7, 10)],
        num_floors=10, capacity=2, served_floors=frozenset({1, 5, 7, 10}),
    )


def test_rollout_matches_engine_randomized_fuzz() -> None:
    rng = random.Random(20260417)
    timings = [TimingConfig(1, 1, 1), TimingConfig(0, 0, 0), TimingConfig(2, 0, 2), TimingConfig(2, 1, 3)]
    for trial in range(40):
        num_floors = rng.randint(4, 15)
        reqs: list[tuple[int, str, int, int]] = []
        t = 0
        for i in range(rng.randint(2, 12)):
            t += rng.choice([0, 0, 1, 2, 3, 5])
            src = rng.randint(1, num_floors)
            dest = rng.randint(1, num_floors - 1)
            if dest >= src:
                dest += 1
            reqs.append((t, f"r{trial}_{i}", src, dest))
        policy: IdlePolicy = (
            _TargetFloorIdlePolicy(rng.randint(1, num_floors)) if trial % 4 == 0 else StayIdlePolicy()
        )
        _assert_rollout_matches_engine(
            reqs,
            num_floors=num_floors,
            capacity=rng.randint(1, 4),
            timing=timings[trial % len(timings)],
            starting_floor=rng.randint(1, num_floors),
            idle_policy=policy,
        )


def test_rollout_is_stop_jumping_and_handles_empty_car() -> None:
    assert rollout_car(_car(0, floor=3, num_floors=5), current_tick=5, timing=TimingConfig()) == {}

    car = _car(
        0, floor=1, served=frozenset({1, 500, 1000}),
        waiting=(PassengerSnapshot("p1", 0, 500, 1000),),
    )
    req = Request(0, "p2", 1000, 1)
    t0 = time.perf_counter()
    for _ in range(200):
        proj = rollout_car(car, current_tick=0, timing=TimingConfig(1, 1, 1), extra_request=req)
    assert time.perf_counter() - t0 < 0.5
    assert (proj["p1"].board_tick, proj["p1"].alight_tick) == (501, 1004)
    assert (proj["p2"].board_tick, proj["p2"].alight_tick) == (1005, 2007)
    assert (proj["p1"].wait_time, proj["p1"].travel_time, proj["p1"].total_time) == (501, 503, 1004)

    # Direct stop-jumping checks: full car jumps past intermediate waiter; chasing jumps to furthest.
    all10 = frozenset(range(1, 11))
    assert _next_stop_floor(
        floor=1,
        direction=Direction.UP,
        onboard=[_SimPassenger("ob", 0, 1, 8, Direction.UP, 0)],
        waiting=[_SimPassenger("w", 0, 3, 6, Direction.UP, None)],
        capacity=1,
        served_floors=all10,
    ) == 8
    assert _next_stop_floor(
        floor=1,
        direction=Direction.UP,
        onboard=[],
        waiting=[
            _SimPassenger("w1", 0, 4, 1, Direction.DOWN, None),
            _SimPassenger("w2", 0, 9, 2, Direction.DOWN, None),
        ],
        capacity=2,
        served_floors=all10,
    ) == 9


# ---------------------------------------------------------------------------
# 2. Registry, express eligibility, tie-breaking, determinism, reset, no-peeking
# ---------------------------------------------------------------------------


def test_dispatchers_registered_and_fair_cost_validation() -> None:
    assert "cost_based" in list_dispatchers()
    assert "fair_cost" in list_dispatchers()

    c1, c2 = create_dispatcher("cost_based"), create_dispatcher("cost_based")
    assert isinstance(c1, CostBasedDispatcher) and c1 is not c2 and c1.name == "cost_based"

    f1, f2 = create_dispatcher("fair_cost"), create_dispatcher("fair_cost")
    assert isinstance(f1, FairCostDispatcher) and f1 is not f2 and f1.name == "fair_cost"
    assert f1.fairness_weight == FairCostDispatcher.DEFAULT_FAIRNESS_WEIGHT
    assert f1.fairness_exponent == FairCostDispatcher.DEFAULT_FAIRNESS_EXPONENT

    d = FairCostDispatcher(fairness_weight=0, fairness_exponent=1)
    assert (d.fairness_weight, d.fairness_exponent) == (0.0, 1.0)

    for bad_w in (-0.1, float("nan"), float("inf"), float("-inf"), True, "1.0"):
        with pytest.raises(ValueError, match="fairness_weight"):
            FairCostDispatcher(fairness_weight=bad_w)  # type: ignore[arg-type]
    for bad_e in (0.0, 0.99, -2.0, float("nan"), float("inf"), False, "2.0"):
        with pytest.raises(ValueError, match="fairness_exponent"):
            FairCostDispatcher(fairness_exponent=bad_e)  # type: ignore[arg-type]


@pytest.mark.parametrize("dispatcher", [CostBasedDispatcher(), FairCostDispatcher(1.0)])
def test_tie_breaks_toward_lowest_elevator_id(dispatcher: Dispatcher) -> None:
    req = Request(0, "p1", 5, 9)
    snap = SystemSnapshot(
        tick=0, num_floors=10, timing=TimingConfig(),
        elevators=(_car(2, floor=5), _car(1, floor=5), _car(0, floor=5)),
        revealed_requests=(req,),
    )
    assert dispatcher.assign(req, snap) == 0


@pytest.mark.parametrize("disp_name", ["cost_based", "fair_cost"])
def test_express_served_floors_and_no_eligible_raises(disp_name: str) -> None:
    served = (frozenset({1, 2, 3, 4, 5}), frozenset({1, 6, 7, 8, 9, 10}))
    log = simulate(
        [(0, "low", 1, 5), (0, "high", 1, 9), (2, "high2", 10, 6)],
        num_floors=10, num_elevators=2, served_floors=served, dispatcher=disp_name,
    )
    assert_log_invariants(log)
    assert _assignments(log) == {"low": 0, "high": 1, "high2": 1}

    req = Request(0, "bad", 2, 9)
    snap = SystemSnapshot(
        tick=0, num_floors=10, timing=TimingConfig(),
        elevators=(_car(0, served=served[0]), _car(1, served=served[1])),
        revealed_requests=(req,),
    )
    with pytest.raises(ValueError, match="No elevator serves both 2 and 9"):
        create_dispatcher(disp_name).assign(req, snap)


@pytest.mark.parametrize("disp_name", ["cost_based", "fair_cost"])
def test_determinism_reset_and_no_peeking(disp_name: str) -> None:
    prefix = [(0, "p1", 1, 7), (1, "p2", 3, 8), (2, "p3", 9, 2), (4, "p4", 1, 5), (5, "p5", 6, 1)]
    future = [(20, "f1", 10, 1), (21, "f2", 2, 10), (22, "f3", 1, 9)]

    instance = create_dispatcher(disp_name)
    log1 = simulate(prefix, num_floors=10, num_elevators=2, capacity=3, dispatcher=instance)
    log2 = simulate(prefix, num_floors=10, num_elevators=2, capacity=3, dispatcher=instance)
    assert log1.to_json() == log2.to_json()

    if isinstance(instance, FairCostDispatcher):
        custom = FairCostDispatcher(fairness_weight=2.5, fairness_exponent=3.0)
        custom.reset(SimulationConfig(num_floors=10, num_elevators=2))
        assert (custom.fairness_weight, custom.fairness_exponent) == (2.5, 3.0)

    log_ext = simulate(prefix + future, num_floors=10, num_elevators=2, capacity=3, dispatcher=disp_name)
    assert_log_invariants(log_ext)
    a_ext = _assignments(log_ext)
    for pid, eid in _assignments(log1).items():
        assert a_ext[pid] == eid


# ---------------------------------------------------------------------------
# 3. Characteristic cost_based behaviours
# ---------------------------------------------------------------------------


def test_cost_based_co_destination_batching() -> None:
    req = Request(0, "p3", 1, 8)
    snap = SystemSnapshot(
        tick=0, num_floors=10, timing=TimingConfig(1, 1, 1),
        elevators=(
            _car(0, floor=1, waiting=(PassengerSnapshot("p1", 0, 1, 8),)),
            _car(1, floor=1, waiting=(PassengerSnapshot("p2", 0, 1, 4),)),
        ),
        revealed_requests=(req,),
    )
    assert CostBasedDispatcher().assign(req, snap) == 0

    # End-to-end Seam 1 batching: matching destinations group on the same car.
    log = simulate(
        [(0, "a1", 1, 9), (0, "b1", 1, 4), (0, "a2", 1, 9), (0, "b2", 1, 4)],
        num_floors=10, num_elevators=2, capacity=4, dispatcher="cost_based",
    )
    assert_log_invariants(log)
    assigned = _assignments(log)
    assert assigned["a1"] == assigned["a2"]
    assert assigned["b1"] == assigned["b2"]
    assert assigned["a1"] != assigned["b1"]


def test_cost_based_avoids_marginal_externality_and_overflow() -> None:
    # Loaded car at floor 4 heading UP with 4 onboard riders (1->10) vs empty Car 1 at floor 1.
    onboard_four = tuple(PassengerSnapshot(f"ob{i}", 0, 1, 10, board_tick=2 + i) for i in range(4))
    req = Request(10, "p_new", 5, 8)
    snap = SystemSnapshot(
        tick=10, num_floors=10, timing=TimingConfig(1, 1, 1),
        elevators=(
            _car(0, floor=4, direction=Direction.UP, door_state=DoorState.MOVING, capacity=8, onboard=onboard_four),
            _car(1, floor=1, capacity=8),
        ),
        revealed_requests=(req,),
    )
    assert CostBasedDispatcher().assign(req, snap) == 1

    # Seam 1 end-to-end externality avoidance: Car 0 carries 3 riders 1->10 and passes floor 4
    # at t=8 (1 floor from floor 5); Car 1 sits idle at floor 9 (4 floors away) and takes p_new.
    log = simulate(
        [(0, "ob1", 1, 10), (0, "ob2", 1, 10), (0, "ob3", 1, 10), (8, "p_new", 5, 8)],
        num_floors=10, num_elevators=2, capacity=8, starting_floors=(1, 9), dispatcher="cost_based",
    )
    assert_log_invariants(log)
    assigned = _assignments(log)
    assert {assigned["ob1"], assigned["ob2"], assigned["ob3"]} == {0}
    assert assigned["p_new"] == 1

    # Capacity-overflow avoidance: Car 0 is closer (floor 2) but FULL (cap=1) going to 10;
    # Car 1 is farther (floor 8) but empty -> cost_based prices exact bypass/return cost.
    req_cap = Request(5, "p_cap", 3, 5)
    snap_cap = SystemSnapshot(
        tick=5, num_floors=10, timing=TimingConfig(1, 1, 1),
        elevators=(
            _car(
                0, floor=2, direction=Direction.UP, door_state=DoorState.MOVING, capacity=1,
                onboard=(PassengerSnapshot("ob", 0, 1, 10, board_tick=2),),
            ),
            _car(1, floor=8, capacity=1),
        ),
        revealed_requests=(req_cap,),
    )
    assert CostBasedDispatcher().assign(req_cap, snap_cap) == 1


# ---------------------------------------------------------------------------
# 4. fair_cost equivalence at lambda=0, objective scaling, and fairness gains
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "timing,capacity",
    [(TimingConfig(1, 1, 1), 3), (TimingConfig(0, 0, 0), 2), (TimingConfig(2, 0, 2), 4)],
)
def test_fair_cost_zero_weight_matches_cost_based_identically(
    timing: TimingConfig, capacity: int
) -> None:
    reqs = generate_midday_interfloor(num_floors=12, num_requests=35, seed=7)
    cfg = SimulationConfig(
        num_floors=12, num_elevators=3, capacity=capacity, timing=timing, starting_floors=(1, 6, 12)
    )
    log_cost = run_simulation(reqs, config=cfg, dispatcher=CostBasedDispatcher(), idle_policy=StayIdlePolicy())
    log_fair0 = run_simulation(
        reqs, config=cfg, dispatcher=FairCostDispatcher(0.0, 2.0), idle_policy=StayIdlePolicy()
    )
    log_fair0_cubic = run_simulation(
        reqs, config=cfg, dispatcher=FairCostDispatcher(0.0, 3.0), idle_policy=StayIdlePolicy()
    )
    assert_log_invariants(log_cost)
    assert_log_invariants(log_fair0)
    assert (log_cost.dispatcher_name, log_fair0.dispatcher_name) == ("cost_based", "fair_cost")
    assert (log_fair0.ticks, log_fair0.events, log_fair0.rejected) == (
        log_cost.ticks, log_cost.events, log_cost.rejected
    )
    assert (log_fair0_cubic.ticks, log_fair0_cubic.events) == (log_cost.ticks, log_cost.events)


def test_fair_cost_formula_and_exponent_threshold() -> None:
    """Verify exact scale-normalized objective w_i^alpha / N^(alpha - 1) across alpha values."""
    timing = TimingConfig(door_open_ticks=1, transfer_ticks_per_passenger=0, door_close_ticks=1)
    p_old = PassengerSnapshot("p_old", request_tick=0, source=8, dest=1)
    req = Request(time=10, id="p_new", source=2, dest=3)
    snap = SystemSnapshot(
        tick=10, num_floors=10, timing=timing,
        elevators=(
            _car(0, floor=1, direction=Direction.UP, door_state=DoorState.MOVING, waiting=(p_old,)),
            _car(1, floor=9),
        ),
        revealed_requests=(req,),
    )
    b0 = rollout_car(snap.elevators[0], current_tick=10, timing=timing)
    a0 = rollout_car(snap.elevators[0], current_tick=10, timing=timing, extra_request=req)
    a1 = rollout_car(snap.elevators[1], current_tick=10, timing=timing, extra_request=req)
    assert (b0["p_old"].wait_time, a0["p_old"].wait_time) == (18, 22)
    assert (a0["p_new"].wait_time, a0["p_new"].total_time) == (2, 5)
    assert (a1["p_new"].wait_time, a1["p_new"].total_time) == (8, 11)

    # Car 0: delta_T = 9; alpha=2 penalty = (4 + 22^2 - 18^2) / 10 = 16.4
    # Car 1: delta_T = 11; alpha=2 penalty = 64 / 10 = 6.4 -> crossover at lambda = 0.2
    assert CostBasedDispatcher().assign(req, snap) == 0
    assert FairCostDispatcher(fairness_weight=0.19, fairness_exponent=2.0).assign(req, snap) == 0
    assert FairCostDispatcher(fairness_weight=0.21, fairness_exponent=2.0).assign(req, snap) == 1

    # alpha=1.0 (linear wait): Car 0 delta_w = 6 < Car 1 delta_w = 8 -> Car 0 wins for all lambda.
    assert FairCostDispatcher(fairness_weight=5.0, fairness_exponent=1.0).assign(req, snap) == 0
    # alpha=3.0 (cubic wait, scale=100): Car 0 = 48.24, Car 1 = 5.12 -> crossover at lambda ~ 0.0464.
    assert FairCostDispatcher(fairness_weight=0.04, fairness_exponent=3.0).assign(req, snap) == 0
    assert FairCostDispatcher(fairness_weight=0.05, fairness_exponent=3.0).assign(req, snap) == 1


def test_fair_cost_reduces_max_and_p95_wait_on_skewed_workload() -> None:
    """Seam 1: fair_cost strictly reduces max and p95 wait vs cost_based on skewed traffic."""
    reqs = [
        (0, "down1", 8, 1), (0, "down2", 8, 1), (0, "far1", 20, 1), (0, "far2", 19, 1),
        (2, "local1", 3, 5), (3, "local2", 4, 6), (5, "local3", 6, 8), (7, "local4", 7, 9),
        (9, "local5", 8, 10), (11, "local6", 9, 11), (13, "local7", 10, 12),
        (15, "local8", 11, 13), (17, "local9", 12, 14), (19, "local10", 13, 15),
    ]
    cfg = SimulationConfig(num_floors=20, num_elevators=2, capacity=4, starting_floors=(1, 8))
    log_cost = run_simulation(reqs, config=cfg, dispatcher=CostBasedDispatcher(), idle_policy=StayIdlePolicy())
    log_fair = run_simulation(
        reqs, config=cfg, dispatcher=FairCostDispatcher(1.0, 2.0), idle_policy=StayIdlePolicy()
    )
    assert_log_invariants(log_cost)
    assert_log_invariants(log_fair)
    sum_cost, sum_fair = compute_summary(log_cost), compute_summary(log_fair)
    assert sum_cost.wait_time is not None and sum_fair.wait_time is not None
    assert sum_fair.wait_time.max < sum_cost.wait_time.max
    assert sum_fair.wait_time.p95 < sum_cost.wait_time.p95


# ---------------------------------------------------------------------------
# 5. Universal invariants across all workload regimes & CLI wiring
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("disp_name", ["cost_based", "fair_cost"])
def test_universal_invariants_across_all_workloads(disp_name: str) -> None:
    workloads = [
        (generate_up_peak(num_floors=12, num_requests=30, seed=1), SimulationConfig(12, 3, 6)),
        (generate_down_peak(num_floors=12, num_requests=30, seed=2), SimulationConfig(12, 3, 6)),
        (generate_midday_interfloor(num_floors=15, num_requests=35, seed=3), SimulationConfig(15, 3, 4)),
        (generate_tall_building_stress(num_floors=40, num_requests=40, seed=4), SimulationConfig(40, 4, 6)),
    ]
    for reqs, cfg in workloads:
        log = simulate(reqs, config=cfg, dispatcher=disp_name)
        assert_log_invariants(log)
        assert log.dispatcher_name == disp_name
        assert compute_summary(log).total_passengers == len(reqs)


def test_cli_cost_based_and_fair_cost_options(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    help_text = build_parser().format_help()
    for token in ("cost_based", "fair_cost", "--fairness-weight", "--fairness-exponent"):
        assert token in help_text

    csv_path = tmp_path / "reqs.csv"
    csv_path.write_text("time,id,source,dest\n0,p1,1,9\n0,p2,1,4\n1,p3,1,9\n2,p4,8,2\n", encoding="utf-8")

    cost_log_p = tmp_path / "cost.json"
    fair0_log_p = tmp_path / "fair0.json"
    fair_custom_p = tmp_path / "fair_custom.json"

    assert cli_main([
        str(csv_path), "--floors", "10", "--elevators", "2", "--dispatcher", "cost_based",
        "--output-dir", str(tmp_path / "out_cost"), "--event-log-out", str(cost_log_p),
    ]) == 0
    assert "Dispatcher: cost_based" in capsys.readouterr().out

    assert cli_main([
        str(csv_path), "--floors", "10", "--elevators", "2", "--dispatcher", "fair_cost",
        "--fairness-weight", "0.0", "--output-dir", str(tmp_path / "out_f0"), "--event-log-out", str(fair0_log_p),
    ]) == 0
    assert "Dispatcher: fair_cost" in capsys.readouterr().out

    cost_log = EventLog.from_json(cost_log_p.read_text(encoding="utf-8"))
    fair0_log = EventLog.from_json(fair0_log_p.read_text(encoding="utf-8"))
    assert (cost_log.dispatcher_name, fair0_log.dispatcher_name) == ("cost_based", "fair_cost")
    assert (fair0_log.ticks, fair0_log.events) == (cost_log.ticks, cost_log.events)

    assert cli_main([
        str(csv_path), "--floors", "10", "--elevators", "2", "--dispatcher", "fair_cost",
        "--fairness-weight", "2.0", "--fairness-exponent", "3.0",
        "--output-dir", str(tmp_path / "out_fc"), "--event-log-out", str(fair_custom_p),
    ]) == 0
    assert "Dispatcher: fair_cost" in capsys.readouterr().out
    custom_log = EventLog.from_json(fair_custom_p.read_text(encoding="utf-8"))
    assert_log_invariants(custom_log)
    assert custom_log.dispatcher_name == "fair_cost"

    assert cli_main([
        str(csv_path), "--floors", "10", "--elevators", "2", "--dispatcher", "fair_cost",
        "--output-dir", str(tmp_path / "out_fd"),
    ]) == 0
    assert "Dispatcher: fair_cost" in capsys.readouterr().out

    # Verify --fairness-weight and --fairness-exponent actually govern CLI dispatch decisions.
    skewed_csv = tmp_path / "skewed.csv"
    skewed_csv.write_text(
        "time,id,source,dest\n"
        "0,down1,8,1\n0,down2,8,1\n0,far1,20,1\n0,far2,19,1\n"
        "2,l1,3,5\n3,l2,4,6\n5,l3,6,8\n7,l4,7,9\n9,l5,8,10\n"
        "11,l6,9,11\n13,l7,10,12\n15,l8,11,13\n17,l9,12,14\n19,l10,13,15\n",
        encoding="utf-8",
    )
    w0_path = tmp_path / "w0.json"
    w1_path = tmp_path / "w1.json"
    e1_path = tmp_path / "e1.json"
    for weight, exp, out_p in (
        ("0.0", "2.0", w0_path),
        ("1.0", "2.0", w1_path),
        ("1.0", "1.0", e1_path),
    ):
        assert cli_main([
            str(skewed_csv), "--floors", "20", "--elevators", "2", "--capacity", "4",
            "--starting-floors", "1,8", "--dispatcher", "fair_cost",
            "--fairness-weight", weight, "--fairness-exponent", exp,
            "--output-dir", str(tmp_path / f"out_{out_p.stem}"),
            "--event-log-out", str(out_p),
        ]) == 0
        capsys.readouterr()
    s_w0 = compute_summary(EventLog.from_json(w0_path.read_text(encoding="utf-8")))
    s_w1 = compute_summary(EventLog.from_json(w1_path.read_text(encoding="utf-8")))
    s_e1 = compute_summary(EventLog.from_json(e1_path.read_text(encoding="utf-8")))
    assert s_w0.wait_time is not None and s_w1.wait_time is not None and s_e1.wait_time is not None
    assert s_w1.wait_time.max < s_w0.wait_time.max
    assert s_w1.wait_time.max < s_e1.wait_time.max


def test_cli_fairness_flag_errors_have_no_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    csv_path = tmp_path / "reqs.csv"
    csv_path.write_text("time,id,source,dest\n0,p1,1,5\n", encoding="utf-8")

    for argv, expected in (
        ([str(csv_path), "--dispatcher", "cost_based", "--fairness-weight", "1.0"], "--dispatcher fair_cost"),
        ([str(csv_path), "--fairness-exponent", "2.5"], "--dispatcher fair_cost"),
        ([str(csv_path), "--dispatcher", "fair_cost", "--fairness-exponent", "0.5"], "fairness_exponent"),
    ):
        with pytest.raises(SystemExit) as exc_info:
            cli_main(argv)
        assert exc_info.value.code == 2
        err = capsys.readouterr().err
        assert expected in err and "Traceback" not in err

    proc = subprocess.run(
        [sys.executable, "-m", "elevator_bus", str(csv_path), "--dispatcher", "fair_cost",
         "--fairness-weight", "-0.5", "--output-dir", str(tmp_path / "out_bad")],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 2 and "Traceback" not in proc.stderr and "fairness_weight" in proc.stderr


# ---------------------------------------------------------------------------
# PR #21 review regressions (overflow-safe fairness exponent & weight scaling)
# ---------------------------------------------------------------------------


def test_fair_cost_large_exponent_does_not_overflow(tmp_path: Path) -> None:
    # Exact CLI repro: num_floors=100, fairness_exponent=200 must not raise OverflowError.
    csv_path = tmp_path / "single.csv"
    csv_path.write_text("time,id,source,dest\n0,p,2,3\n", encoding="utf-8")
    out_dir = tmp_path / "out_exp200"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "elevator_bus",
            str(csv_path),
            "--floors",
            "100",
            "--elevators",
            "1",
            "--dispatcher",
            "fair_cost",
            "--fairness-exponent",
            "200",
            "--output-dir",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr

    # Multi-car comparison where wait > num_floors and (w / N)**alpha would overflow float64:
    # Car 0 has wait=20 > N=10 (20/10 = 2.0, 2**2000 overflows float64!), Car 1 has wait=15.
    timing = TimingConfig(door_open_ticks=1, transfer_ticks_per_passenger=0, door_close_ticks=1)
    p_old = PassengerSnapshot("p_old", request_tick=0, source=8, dest=1)
    req = Request(time=10, id="p_new", source=2, dest=3)
    snap = SystemSnapshot(
        tick=10,
        num_floors=10,
        timing=timing,
        elevators=(
            _car(0, floor=1, direction=Direction.UP, door_state=DoorState.MOVING, waiting=(p_old,)),
            _car(1, floor=9),
        ),
        revealed_requests=(req,),
    )
    # Car 0 increases p_old's wait from 18 to 22 (max_wait=22 > N=10), Car 1 gives wait=8.
    # At alpha=2000, (22/10)^2000 would overflow float64, yet Car 1 has far lower penalty and wins.
    assert FairCostDispatcher(fairness_weight=1.0, fairness_exponent=2000.0).assign(req, snap) == 1

    # When max_wait < N and alpha=2000, penalty is astronomically tiny so marginal_total wins:
    # Same cars, but N=100 -> max_wait=22 < 100 -> Car 0 has lower marginal_total (9 vs 11) and wins.
    snap_tall = SystemSnapshot(
        tick=10,
        num_floors=100,
        timing=timing,
        elevators=(
            _car(0, floor=1, direction=Direction.UP, door_state=DoorState.MOVING, waiting=(p_old,)),
            _car(1, floor=9),
        ),
        revealed_requests=(req,),
    )
    assert FairCostDispatcher(fairness_weight=1.0, fairness_exponent=2000.0).assign(req, snap_tall) == 0


def test_fair_cost_extreme_weight_uses_overflow_safe_comparison() -> None:
    # Exact repro: FairCostDispatcher(1.5e308) must pick car 1 (boards at 4, alights at 8),
    # matching FairCostDispatcher(1e307), rather than overflowing both cars to inf == inf.
    cfg = SimulationConfig(10, 2, 4, starting_floors=(1, 3))
    log_huge = simulate([(0, "p", 5, 6)], config=cfg, dispatcher=FairCostDispatcher(1.5e308))
    log_ref = simulate([(0, "p", 5, 6)], config=cfg, dispatcher=FairCostDispatcher(1e307))
    assert_log_invariants(log_huge)
    assert _assignments(log_huge) == {"p": 1}
    assert _passenger_ticks(log_huge)["p"] == (4, 8)
    assert _passenger_ticks(log_huge) == _passenger_ticks(log_ref)

    # Opposite-sign trade-off (Car 0 has lower marginal_total, Car 1 has lower wait penalty)
    # across alpha=1, alpha=2, and alpha=3 with weight=1.5e308.
    timing = TimingConfig(door_open_ticks=1, transfer_ticks_per_passenger=0, door_close_ticks=1)
    p_old = PassengerSnapshot("p_old", request_tick=0, source=8, dest=1)
    req = Request(time=10, id="p_new", source=2, dest=3)
    snap = SystemSnapshot(
        tick=10,
        num_floors=10,
        timing=timing,
        elevators=(
            _car(0, floor=1, direction=Direction.UP, door_state=DoorState.MOVING, waiting=(p_old,)),
            _car(1, floor=9),
        ),
        revealed_requests=(req,),
    )
    # alpha=1: Car 0 has lower wait sum (6 vs 8) AND lower total (9 vs 11) -> Car 0 wins.
    assert FairCostDispatcher(1.5e308, 1.0).assign(req, snap) == 0
    # alpha=2 and alpha=3: Car 1 has strictly lower convex wait penalty -> Car 1 wins.
    assert FairCostDispatcher(1.5e308, 2.0).assign(req, snap) == 1
    assert FairCostDispatcher(1.5e308, 3.0).assign(req, snap) == 1

    # Exact wait-penalty tie under huge weight still breaks cleanly by marginal_total / lowest id.
    tie_req = Request(time=0, id="p_tie", source=5, dest=6)
    tie_snap = SystemSnapshot(
        tick=0,
        num_floors=10,
        timing=timing,
        elevators=(_car(1, floor=3), _car(0, floor=7)),  # equal distance 2 -> tie -> lowest id 0
        revealed_requests=(tie_req,),
    )
    assert FairCostDispatcher(1.5e308, 2.0).assign(tie_req, tie_snap) == 0
    assert FairCostDispatcher(1.5e308, 3.0).assign(tie_req, tie_snap) == 0


def test_fair_cost_exponent_1_crossover_uses_unit_scale_not_num_floors() -> None:
    # Construct an opposite-sign trade-off between marginal_total and wait sum:
    # Car 0 is moving UP from floor 1 with 3 onboard passengers going to floor 10.
    # Serving p_new (2->4) gives p_new wait=3, total=8, and delays 3 onboard pax by 6t each
    # -> marginal_total = 26, wait_counts = {3: 1}.
    # Car 1 is IDLE at floor 9: travels 9->2 (7t) + open(1) + board(1) -> wait=9,
    # closes(1) + 2->4(2) + open(1) + alight(1) -> marginal_total = 14, wait_counts = {9: 1}.
    # diff_total = 26 - 14 = +12 (favors Car 1); delta_wait(exp=1) = 3 - 9 = -6 (favors Car 0).
    # At alpha=1.0, scale=1 => exact crossover at fairness_weight = 12 / 6 = 2.0.
    # (Using scale=num_floors=10 would shift the crossover to 20.0 and pick Car 1 at weight=3.0.)
    # At alpha=2.0, scale=num_floors=10 => delta_pow = 9 - 81 = -72,
    # exact crossover at fairness_weight = (12 * 10) / 72 = 5/3 (~1.667).
    # (Using scale=1 would shift the crossover to 1/6 and pick Car 0 at weight=1.0.)
    timing = TimingConfig(door_open_ticks=1, transfer_ticks_per_passenger=1, door_close_ticks=1)
    onboard = tuple(
        PassengerSnapshot(f"o{i}", request_tick=0, source=1, dest=10, board_tick=0)
        for i in range(3)
    )
    req = Request(time=0, id="p_new", source=2, dest=4)
    snap = SystemSnapshot(
        tick=0,
        num_floors=10,
        timing=timing,
        elevators=(
            _car(0, floor=1, direction=Direction.UP, door_state=DoorState.MOVING, onboard=onboard),
            _car(1, floor=9),
        ),
        revealed_requests=(req,),
    )

    # alpha=1.0 crossover around 2.0 (proves scale == 1, not num_floors == 10)
    assert FairCostDispatcher(fairness_weight=1.5, fairness_exponent=1.0).assign(req, snap) == 1
    assert FairCostDispatcher(fairness_weight=2.0, fairness_exponent=1.0).assign(req, snap) == 0
    assert FairCostDispatcher(fairness_weight=3.0, fairness_exponent=1.0).assign(req, snap) == 0

    # alpha=2.0 crossover around 5/3 (proves scale == num_floors == 10, not 1)
    assert FairCostDispatcher(fairness_weight=1.0, fairness_exponent=2.0).assign(req, snap) == 1
    assert FairCostDispatcher(fairness_weight=2.0, fairness_exponent=2.0).assign(req, snap) == 0


def test_tune_fair_cost_dispatcher_preserves_registered_custom_exponent() -> None:
    register_dispatcher(
        "fair_cost",
        lambda: FairCostDispatcher(fairness_exponent=3.0),
        replace=True,
    )
    try:
        tuned = tune_fair_cost_dispatcher("fair_cost", fairness_weight=0.5)
        assert tuned.fairness_weight == 0.5
        assert tuned.fairness_exponent == 3.0

        res = run_comparison(
            [Request(0, "p1", 1, 5)],
            config=SimulationConfig(num_floors=6, num_elevators=2),
            dispatchers=("fair_cost",),
            fairness_weights=[0.5],
        )
        assert res.runs[0].fairness_weight == 0.5
        assert res.runs[0].fairness_exponent == 3.0
    finally:
        register_dispatcher("fair_cost", FairCostDispatcher, replace=True)
