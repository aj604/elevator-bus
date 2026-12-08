"""Deterministic cross-product invariant fuzz suite across all built-in strategies."""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace

import pytest

from elevator_bus import (
    BANKING_MODES,
    Direction,
    Dispatcher,
    DoorState,
    EventLog,
    EventType,
    IdlePolicy,
    Request,
    SimulationConfig,
    SystemSnapshot,
    TimingConfig,
    build_banking_served_floors,
    create_dispatcher,
    create_idle_policy,
    list_dispatchers,
    list_idle_policies,
    run_simulation,
    serves_trip,
)

BUILTIN_DISPATCHERS: tuple[str, ...] = (
    "round_robin",
    "nearest_car",
    "zone_based",
    "cost_based",
    "fair_cost",
)
BUILTIN_IDLE_POLICIES: tuple[str, ...] = (
    "stay",
    "return_to_lobby",
    "spread",
    "adaptive",
)
DWELL_CONFIGS: tuple[tuple[str, TimingConfig], ...] = (
    ("zero_dwell", TimingConfig(0, 0, 0)),
    ("default_dwell", TimingConfig(1, 1, 1)),
)
TIGHT_CAPACITIES: tuple[int, ...] = (1, 2, 4)


class _NoPeekingDispatcher(Dispatcher):
    """Spy wrapper asserting no future request leaks into dispatcher snapshots."""

    def __init__(self, inner: Dispatcher) -> None:
        self._inner = inner
        self.name = inner.name

    def reset(self, config: SimulationConfig) -> None:
        self._inner.reset(config)

    def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
        assert request.time == snapshot.tick
        for rev in snapshot.revealed_requests:
            assert rev.time == snapshot.tick
        for elev in snapshot.elevators:
            for p in elev.onboard:
                assert p.request_tick <= snapshot.tick
            for p in elev.waiting:
                assert p.request_tick <= snapshot.tick
        return self._inner.assign(request, snapshot)


class _NoPeekingIdlePolicy(IdlePolicy):
    """Spy wrapper asserting no future request leaks into idle-policy snapshots."""

    def __init__(self, inner: IdlePolicy) -> None:
        self._inner = inner
        self.name = inner.name

    def reset(self, config: SimulationConfig) -> None:
        self._inner.reset(config)

    def choose_targets(self, snapshot: SystemSnapshot) -> dict[int, int | None]:
        for rev in snapshot.revealed_requests:
            assert rev.time == snapshot.tick
        for elev in snapshot.elevators:
            for p in elev.onboard:
                assert p.request_tick <= snapshot.tick
            for p in elev.waiting:
                assert p.request_tick <= snapshot.tick
        return self._inner.choose_targets(snapshot)


def _generate_fuzz_workload(
    served_floors: tuple[frozenset[int], ...],
    *,
    seed: int,
    num_requests: int = 12,
    duration: int = 14,
) -> list[Request]:
    """Build a deterministic servable workload with burst arrivals to stress FIFO/LIFO/capacity."""
    rng = random.Random(seed)
    bank_lists = [sorted(fs) for fs in served_floors]
    requests: list[Request] = []

    # First 4 requests form two same-(tick, source, dest) pairs to exercise FIFO, LIFO, and tight capacity.
    for pair_idx in range(2):
        bank = bank_lists[pair_idx % len(bank_lists)]
        src, dest = rng.sample(bank, 2)
        t = rng.randint(0, min(4, duration))
        for k in range(2):
            requests.append(Request(time=t, id=f"burst_{pair_idx}_{k}", source=src, dest=dest))

    # Remaining requests sample random servable trips across the horizon.
    for idx in range(num_requests - len(requests)):
        bank = rng.choice(bank_lists)
        src, dest = rng.sample(bank, 2)
        t = rng.randint(0, duration)
        requests.append(Request(time=t, id=f"pax_{idx}", source=src, dest=dest))

    requests.sort(key=lambda r: r.time)
    return requests


def _assert_universal_invariants(
    log: EventLog,
    expected_requests: Sequence[Request],
) -> tuple[int, int, int]:
    """Verify every engine invariant on `log`; return (fifo_pairs, lifo_pairs, missed_pickups)."""
    cfg = log.config
    served = cfg.resolved_served_floors()

    # 1. Consecutive ticks from 0, valid floor bounds, capacity bounds, served-floor stops.
    assert len(log.ticks) >= 1
    for expected_tick, snap in enumerate(log.ticks):
        assert snap.tick == expected_tick
        assert len(snap.elevators) == cfg.num_elevators
        for idx, e in enumerate(snap.elevators):
            assert e.id == idx
            assert 1 <= e.floor <= cfg.num_floors
            assert 0 <= e.load <= cfg.capacity
            if e.door_state.is_door_phase:
                assert e.floor in served[e.id]

    # 2. Max 1 floor/tick movement, 0 movement during door phases or IDLE, consistent MOVING delta.
    for prev, curr in zip(log.ticks, log.ticks[1:]):
        for pe, ce in zip(prev.elevators, curr.elevators):
            delta = ce.floor - pe.floor
            assert abs(delta) <= 1
            if pe.door_state.is_door_phase or pe.door_state is DoorState.IDLE:
                assert delta == 0
            elif pe.door_state is DoorState.MOVING:
                if pe.direction is Direction.UP:
                    assert delta == 1
                elif pe.direction is Direction.DOWN:
                    assert delta == -1

    # 3. Complete lifecycle: every valid passenger requested, assigned, boarded, alighted on same car.
    expected_by_id = {r.id: r for r in expected_requests}
    requested: dict[str, tuple[int, int, int]] = {}
    assigned: dict[str, tuple[int, int, int]] = {}  # pid -> (event_idx, tick, eid)
    boarded: dict[str, tuple[int, int, int, int]] = {}  # pid -> (event_idx, tick, eid, floor)
    alighted: dict[str, tuple[int, int, int, int]] = {}  # pid -> (event_idx, tick, eid, floor)
    events_by_tick: dict[int, list[tuple[EventType, int | None, str]]] = defaultdict(list)

    for ev_idx, ev in enumerate(log.events):
        events_by_tick[ev.tick].append((ev.event_type, ev.elevator_id, ev.passenger_id))
        if ev.event_type is EventType.REQUESTED:
            assert ev.passenger_id not in requested
            assert ev.source is not None and ev.dest is not None
            requested[ev.passenger_id] = (ev.tick, ev.source, ev.dest)
        elif ev.event_type is EventType.ASSIGNED:
            assert ev.passenger_id not in assigned
            assert ev.elevator_id is not None
            assigned[ev.passenger_id] = (ev_idx, ev.tick, ev.elevator_id)
        elif ev.event_type is EventType.BOARDED:
            assert ev.passenger_id not in boarded
            assert ev.elevator_id is not None and ev.floor is not None
            boarded[ev.passenger_id] = (ev_idx, ev.tick, ev.elevator_id, ev.floor)
        elif ev.event_type is EventType.ALIGHTED:
            assert ev.passenger_id not in alighted
            assert ev.elevator_id is not None and ev.floor is not None
            alighted[ev.passenger_id] = (ev_idx, ev.tick, ev.elevator_id, ev.floor)

    assert set(requested) == set(expected_by_id)
    assert set(requested) == set(assigned) == set(boarded) == set(alighted)
    assert log.rejected == ()

    # Reconstruct per-tick car load from BOARDED/ALIGHTED events and match tick snapshots.
    live_load = [0] * cfg.num_elevators
    for snap in log.ticks:
        for ev_type, eid, _ in events_by_tick.get(snap.tick, ()):
            if ev_type is EventType.BOARDED:
                assert eid is not None
                live_load[eid] += 1
            elif ev_type is EventType.ALIGHTED:
                assert eid is not None
                live_load[eid] -= 1
        for e in snap.elevators:
            assert 0 <= live_load[e.id] <= cfg.capacity
            assert e.load == live_load[e.id]

    # 4. Per-passenger checks: served trip, timing monotonicity, no wrong-direction boarding, no mid-trip reversal.
    fifo_groups: dict[tuple[int, int, Direction], list[tuple[int, int]]] = defaultdict(list)
    lifo_groups: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)

    for pid, req in expected_by_id.items():
        rt, src, dest = requested[pid]
        assert (rt, src, dest) == (req.time, req.source, req.dest)
        a_idx, a_tick, a_eid = assigned[pid]
        b_idx, b_tick, b_eid, b_fl = boarded[pid]
        d_idx, d_tick, d_eid, d_fl = alighted[pid]

        assert a_tick == rt
        assert serves_trip(served[a_eid], src, dest)
        assert b_eid == a_eid and d_eid == a_eid
        assert b_fl == src and d_fl == dest
        assert rt <= b_tick < d_tick
        assert a_idx < b_idx < d_idx

        pax_dir = Direction.from_floors(src, dest)
        # No wrong-direction boarding: car's direction at boarding tick matches passenger travel direction.
        assert log.ticks[b_tick].elevators[b_eid].direction is pax_dir

        # No mid-trip reversal while passenger is onboard.
        opp_dir = pax_dir.opposite()
        for t in range(b_tick, d_tick):
            e_now = log.ticks[t].elevators[b_eid]
            e_next = log.ticks[t + 1].elevators[b_eid]
            assert e_now.direction is not opp_dir
            if pax_dir is Direction.UP:
                assert e_next.floor >= e_now.floor
            else:
                assert e_next.floor <= e_now.floor

        fifo_groups[(a_eid, src, pax_dir)].append((a_idx, b_idx))
        lifo_groups[(a_eid, dest)].append((b_idx, d_idx))

    # 5. FIFO boarding within each (elevator, source floor, travel direction) queue.
    fifo_pairs = 0
    for group in fifo_groups.values():
        group.sort(key=lambda pair: pair[0])
        board_indices = [b_idx for _, b_idx in group]
        assert board_indices == sorted(board_indices)
        if len(group) >= 2:
            fifo_pairs += len(group) - 1

    # 6. LIFO alighting among passengers simultaneously onboard the same car for the same destination.
    lifo_pairs = 0
    for group in lifo_groups.values():
        group.sort(key=lambda pair: pair[0])
        for i, (b1, d1) in enumerate(group):
            for b2, d2 in group[i + 1 :]:
                if b2 < d1:  # p1 was still onboard when p2 boarded
                    assert d2 < d1
                    lifo_pairs += 1

    missed_pickups = sum(
        1 for ev in log.events if ev.event_type is EventType.MISSED_PICKUP
    )
    return fifo_pairs, lifo_pairs, missed_pickups


def test_builtin_strategy_lists_match_fuzz_matrix() -> None:
    assert set(BUILTIN_DISPATCHERS).issubset(set(list_dispatchers()))
    assert set(BUILTIN_IDLE_POLICIES).issubset(set(list_idle_policies()))


def test_full_cross_product_invariant_fuzz_matrix() -> None:
    """Sweep 5 dispatchers x 4 idle policies x 2 dwell x 3 banking x 3 tight capacities (360 runs)."""
    num_floors = 10
    num_elevators = 4
    num_banks = 2

    # Precompute configs and deterministic workloads per (dwell, banking, capacity) slice.
    slices: list[tuple[SimulationConfig, list[Request]]] = []
    seed = 100
    for _, timing in DWELL_CONFIGS:
        for banking_mode in BANKING_MODES:
            for capacity in TIGHT_CAPACITIES:
                served_floors = build_banking_served_floors(
                    banking_mode,
                    num_floors=num_floors,
                    num_elevators=num_elevators,
                    num_banks=num_banks,
                    capacity=capacity,
                    timing=timing,
                )
                config = SimulationConfig(
                    num_floors=num_floors,
                    num_elevators=num_elevators,
                    capacity=capacity,
                    timing=timing,
                    served_floors=served_floors,
                    idle_prior_weights={1: 3.0, 6: 2.0},
                )
                workload = _generate_fuzz_workload(
                    config.resolved_served_floors(),
                    seed=seed,
                )
                seed += 1
                slices.append((config, workload))

    runs_checked = 0
    total_fifo_pairs = 0
    total_lifo_pairs = 0
    total_missed_pickups = 0
    for dispatcher_name in BUILTIN_DISPATCHERS:
        for idle_name in BUILTIN_IDLE_POLICIES:
            for config, workload in slices:
                log = run_simulation(
                    workload,
                    config=config,
                    dispatcher=_NoPeekingDispatcher(create_dispatcher(dispatcher_name)),
                    idle_policy=_NoPeekingIdlePolicy(create_idle_policy(idle_name)),
                )
                fifo_pairs, lifo_pairs, missed = _assert_universal_invariants(log, workload)
                total_fifo_pairs += fifo_pairs
                total_lifo_pairs += lifo_pairs
                total_missed_pickups += missed

                # JSON round-trip equality on every single matrix cell.
                # Note: SimulationConfig.to_dict() serializes resolved starting_floors/served_floors,
                # so unresolved None fields materialize on the first round-trip and stay exact thereafter.
                reloaded = EventLog.from_json(log.to_json())
                normalized_log = replace(
                    log,
                    config=replace(
                        log.config,
                        starting_floors=log.config.resolved_starting_floors(),
                        served_floors=log.config.resolved_served_floors(),
                    ),
                )
                assert reloaded == normalized_log
                assert EventLog.from_json(reloaded.to_json()) == reloaded
                assert reloaded.to_json() == log.to_json()

                # Determinism check: second independent run matches identically.
                log_repeat = run_simulation(
                    workload,
                    config=config,
                    dispatcher=create_dispatcher(dispatcher_name),
                    idle_policy=create_idle_policy(idle_name),
                )
                assert log_repeat == log
                runs_checked += 1

    expected_cells = (
        len(BUILTIN_DISPATCHERS)
        * len(BUILTIN_IDLE_POLICIES)
        * len(DWELL_CONFIGS)
        * len(BANKING_MODES)
        * len(TIGHT_CAPACITIES)
    )
    assert runs_checked == expected_cells == 360
    assert total_fifo_pairs > 0
    assert total_lifo_pairs > 0
    assert total_missed_pickups > 0


@pytest.mark.parametrize("dispatcher_name", BUILTIN_DISPATCHERS)
@pytest.mark.parametrize("idle_name", BUILTIN_IDLE_POLICIES)
def test_causal_no_peeking_prefix_invariance(
    dispatcher_name: str,
    idle_name: str,
) -> None:
    """Appending requests strictly after tick T must never alter ticks or events at <= T."""
    cutoff = 8
    config = SimulationConfig(
        num_floors=12,
        num_elevators=3,
        capacity=2,
        timing=TimingConfig(1, 1, 1),
        idle_prior_weights={1: 4.0, 7: 2.0},
    )
    prefix_reqs = [
        Request(0, "p1", 1, 9),
        Request(0, "p2", 1, 5),
        Request(2, "p3", 8, 2),
        Request(4, "p4", 4, 11),
        Request(7, "p5", 10, 1),
    ]
    future_reqs = [
        Request(cutoff + 1, "f1", 1, 12),
        Request(cutoff + 1, "f2", 12, 1),
        Request(cutoff + 3, "f3", 6, 11),
        Request(cutoff + 5, "f4", 2, 10),
    ]

    log_prefix = run_simulation(
        prefix_reqs,
        config=config,
        dispatcher=create_dispatcher(dispatcher_name),
        idle_policy=create_idle_policy(idle_name),
    )
    log_extended = run_simulation(
        [*prefix_reqs, *future_reqs],
        config=config,
        dispatcher=create_dispatcher(dispatcher_name),
        idle_policy=create_idle_policy(idle_name),
    )

    assert len(log_prefix.ticks) > cutoff
    assert len(log_extended.ticks) > cutoff
    assert log_prefix.ticks[: cutoff + 1] == log_extended.ticks[: cutoff + 1]
    assert [ev for ev in log_prefix.events if ev.tick <= cutoff] == [
        ev for ev in log_extended.events if ev.tick <= cutoff
    ]
