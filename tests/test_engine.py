"""Phase 1 Seam 1 (simulation engine), Seam 2 (outputs), and CLI tests."""

from __future__ import annotations

import random
import subprocess
import sys
from pathlib import Path

import pytest

from elevator_bus import (
    Direction,
    Dispatcher,
    DoorState,
    ElevatorSummary,
    ElevatorTickState,
    EventLog,
    EventType,
    IdlePolicy,
    InvalidAssignmentError,
    PassengerEvent,
    RejectedRow,
    Request,
    RoundRobinDispatcher,
    SimulationConfig,
    StayIdlePolicy,
    SummaryStats,
    SystemSnapshot,
    TickSnapshot,
    TimingConfig,
    compute_summary,
    format_positions_csv,
    format_summary,
    load_requests_csv,
    run_simulation,
    simulate,
)
from elevator_bus.cli import main as cli_main


def assert_log_invariants(log: EventLog) -> None:
    """Assert universal engine invariants on any EventLog."""
    cfg = log.config
    served = cfg.resolved_served_floors()

    # 1. Consecutive ticks starting at 0.
    assert len(log.ticks) >= 1
    for expected_t, snap in enumerate(log.ticks):
        assert snap.tick == expected_t
        assert len(snap.elevators) == cfg.num_elevators
        for e in snap.elevators:
            assert 1 <= e.floor <= cfg.num_floors
            assert 0 <= e.load <= cfg.capacity
            if e.door_state.is_door_phase:
                assert e.floor in served[e.id]

    # 2. Movement <= 1 floor per tick, and 0 during door phases or IDLE.
    for prev, curr in zip(log.ticks, log.ticks[1:]):
        for pe, ce in zip(prev.elevators, curr.elevators):
            delta = abs(ce.floor - pe.floor)
            assert delta <= 1
            if pe.door_state.is_door_phase or pe.door_state is DoorState.IDLE:
                assert delta == 0

    # 3. Every requested passenger is assigned, boarded, and alighted on the same car.
    requested: dict[str, tuple[int, int, int]] = {}
    assigned: dict[str, int] = {}
    boarded: dict[str, tuple[int, int, int]] = {}
    alighted: dict[str, tuple[int, int, int]] = {}

    for ev in log.events:
        if ev.event_type is EventType.REQUESTED:
            assert ev.passenger_id not in requested
            assert ev.source is not None and ev.dest is not None
            requested[ev.passenger_id] = (ev.tick, ev.source, ev.dest)
        elif ev.event_type is EventType.ASSIGNED:
            assert ev.passenger_id not in assigned
            assert ev.elevator_id is not None
            assigned[ev.passenger_id] = ev.elevator_id
        elif ev.event_type is EventType.BOARDED:
            assert ev.passenger_id not in boarded
            assert ev.elevator_id is not None and ev.floor is not None
            boarded[ev.passenger_id] = (ev.tick, ev.elevator_id, ev.floor)
        elif ev.event_type is EventType.ALIGHTED:
            assert ev.passenger_id not in alighted
            assert ev.elevator_id is not None and ev.floor is not None
            alighted[ev.passenger_id] = (ev.tick, ev.elevator_id, ev.floor)

    assert set(requested) == set(assigned) == set(boarded) == set(alighted)

    for pid, (rt, src, dest) in requested.items():
        bt, b_eid, b_fl = boarded[pid]
        at, a_eid, a_fl = alighted[pid]
        assert b_eid == assigned[pid]
        assert a_eid == assigned[pid]
        assert b_fl == src
        assert a_fl == dest
        assert rt <= bt <= at

        # 4. Never carried in the wrong direction while onboard.
        want_up = dest > src
        for t in range(bt, at):
            f_now = log.ticks[t].elevators[b_eid].floor
            f_next = log.ticks[t + 1].elevators[b_eid].floor
            if want_up:
                assert f_next >= f_now
            else:
                assert f_next <= f_now


class _FixedDispatcher(Dispatcher):
    name = "fixed"

    def __init__(self, target_eid: int) -> None:
        self._target = target_eid

    def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
        return self._target


class _RecordingDispatcher(Dispatcher):
    name = "recording"

    def __init__(self) -> None:
        self.seen: list[tuple[int, str, tuple[int, ...]]] = []

    def reset(self, config: SimulationConfig) -> None:
        self.seen.clear()

    def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
        self.seen.append(
            (snapshot.tick, request.id, tuple(r.time for r in snapshot.revealed_requests))
        )
        return 0


class _AlwaysTargetIdlePolicy(IdlePolicy):
    name = "always_target"

    def __init__(self, target_floor: int) -> None:
        self._target = target_floor

    def choose_targets(self, snapshot: SystemSnapshot) -> dict[int, int | None]:
        return {e.id: self._target for e in snapshot.elevators if e.is_idle_eligible}


# ---------------------------------------------------------------------------
# Seam 1: simulation run tests
# ---------------------------------------------------------------------------


def test_single_passenger_default_dwell_exact_trace() -> None:
    log = simulate(
        [(0, "p1", 1, 3)],
        num_floors=5,
        num_elevators=1,
        door_open_ticks=1,
        transfer_ticks_per_passenger=1,
        door_close_ticks=1,
    )
    assert_log_invariants(log)

    floors = [s.elevators[0].floor for s in log.ticks]
    states = [s.elevators[0].door_state for s in log.ticks]
    assert floors == [1, 1, 1, 1, 2, 3, 3, 3]
    assert states[:7] == [
        DoorState.OPENING,
        DoorState.BOARDING,
        DoorState.CLOSING,
        DoorState.MOVING,
        DoorState.MOVING,
        DoorState.OPENING,
        DoorState.ALIGHTING,
    ]

    ev_by_type = {e.event_type: e.tick for e in log.events}
    assert ev_by_type[EventType.REQUESTED] == 0
    assert ev_by_type[EventType.BOARDED] == 2
    assert ev_by_type[EventType.ALIGHTED] == 7

    summary = compute_summary(log)
    assert summary.wait_time is not None and summary.wait_time.avg == 2.0
    assert summary.travel_time is not None and summary.travel_time.avg == 5.0
    assert summary.total_time is not None and summary.total_time.avg == 7.0


def test_single_passenger_zero_dwell_exact_trace() -> None:
    log = simulate(
        [(0, "p1", 1, 3)],
        num_floors=5,
        num_elevators=1,
        door_open_ticks=0,
        transfer_ticks_per_passenger=0,
        door_close_ticks=0,
    )
    assert_log_invariants(log)

    floors = [s.elevators[0].floor for s in log.ticks]
    assert floors == [1, 2, 3]

    ev_by_type = {e.event_type: e.tick for e in log.events}
    assert ev_by_type[EventType.BOARDED] == 0
    assert ev_by_type[EventType.ALIGHTED] == 2

    summary = compute_summary(log)
    assert summary.wait_time is not None and summary.wait_time.avg == 0.0
    assert summary.travel_time is not None and summary.travel_time.avg == 2.0
    assert summary.total_time is not None and summary.total_time.avg == 2.0


def test_late_arrival_during_opening() -> None:
    # door_open_ticks=2: p1 starts OPENING on [0, 2); p2 arrives at t=1 while still OPENING.
    # Both must board during the same stop (p1 at t=3, p2 at t=4), extending dwell by +1t.
    log = simulate(
        [(0, "p1", 1, 4), (1, "p2", 1, 4)],
        num_floors=5,
        num_elevators=1,
        door_open_ticks=2,
        transfer_ticks_per_passenger=1,
        door_close_ticks=1,
    )
    assert_log_invariants(log)
    assert log.ticks[0].elevators[0].door_state is DoorState.OPENING
    assert log.ticks[1].elevators[0].door_state is DoorState.OPENING
    boards = {e.passenger_id: e.tick for e in log.events if e.event_type is EventType.BOARDED}
    assert boards == {"p1": 3, "p2": 4}
    # Car closes on [4, 5) and departs on t=5.
    assert log.ticks[4].elevators[0].door_state is DoorState.CLOSING
    assert log.ticks[5].elevators[0].door_state is DoorState.MOVING


def test_late_arrival_during_alighting() -> None:
    # p1 & p2 ride 1->3 and alight sequentially at floor 3 (ALIGHTING at t=7 and t=8).
    # p3 requests 3->5 at t=8 while the car is actively ALIGHTING; p3 must board on the same stop.
    log = simulate(
        [(0, "p1", 1, 3), (0, "p2", 1, 3), (8, "p3", 3, 5)],
        num_floors=5,
        num_elevators=1,
        capacity=4,
    )
    assert_log_invariants(log)
    assert log.ticks[7].elevators[0].door_state is DoorState.ALIGHTING
    assert log.ticks[8].elevators[0].door_state is DoorState.ALIGHTING
    boards = {e.passenger_id: e.tick for e in log.events if e.event_type is EventType.BOARDED}
    assert boards["p3"] == 10
    # Doors must not have closed between t=7 and p3 boarding at t=10.
    for t in (7, 8, 9):
        assert log.ticks[t].elevators[0].door_state is not DoorState.CLOSING


def test_late_arrival_during_boarding_vs_closing() -> None:
    # p1 arrives at t=0: OPENING [0,1), BOARDING [1,2), CLOSING [2,3)...
    # p2 arrives at t=1 (during BOARDING) -> boards on same stop at t=3, extending dwell +1t.
    log_same = simulate(
        [(0, "p1", 1, 4), (1, "p2", 1, 4)],
        num_floors=5,
        num_elevators=1,
    )
    assert_log_invariants(log_same)
    boards = {e.passenger_id: e.tick for e in log_same.events if e.event_type is EventType.BOARDED}
    assert boards == {"p1": 2, "p2": 3}

    # With door_close_ticks=2: CLOSING is [2,4). p3 arrives at t=3 during CLOSING
    # and must wait for the car to go to floor 4 and return to floor 1.
    log_miss = simulate(
        [(0, "p1", 1, 4), (3, "p3", 1, 4)],
        num_floors=5,
        num_elevators=1,
        door_open_ticks=1,
        transfer_ticks_per_passenger=1,
        door_close_ticks=2,
    )
    assert_log_invariants(log_miss)
    boards_miss = {
        e.passenger_id: e.tick for e in log_miss.events if e.event_type is EventType.BOARDED
    }
    assert boards_miss == {"p1": 2, "p3": 16}


def test_idle_car_reopens_for_request_on_the_tick_closing_finishes() -> None:
    """A car that closes with nothing pending is idle: it serves a passenger
    assigned at its floor on that tick, never later than one requested after."""

    def ticks(requests: list[tuple[int, str, int, int]], **timing: int) -> dict[str, tuple[int, int]]:
        log = simulate(requests, num_floors=5, num_elevators=1, **timing)
        assert_log_invariants(log)
        boarded = {e.passenger_id: e.tick for e in log.events if e.event_type is EventType.BOARDED}
        alighted = {e.passenger_id: e.tick for e in log.events if e.event_type is EventType.ALIGHTED}
        return {pid: (boarded[pid], alighted[pid]) for pid in boarded}

    # "a" alights at floor 2 on tick 6 and CLOSING runs [6,7).
    # "b" requests at floor 2 on tick 7: OPENING [7,8), BOARDING [8,9).
    assert ticks([(0, "a", 1, 2), (7, "b", 2, 3)]) == {"a": (2, 6), "b": (9, 13)}
    # One tick later the car is already IDLE and everything shifts by one.
    assert ticks([(0, "a", 1, 2), (8, "b", 2, 3)]) == {"a": (2, 6), "b": (10, 14)}

    # Work elsewhere revealed on the same tick must not pull the car away from "b".
    assert ticks([(0, "a", 1, 2), (7, "b", 2, 3), (7, "c", 4, 5)]) == {
        "a": (2, 6),
        "b": (9, 13),
        "c": (17, 21),
    }

    # door_close_ticks=2: CLOSING runs [7,9) and "b" arrives mid-CLOSING at tick 8.
    # The car reopens on tick 9: OPENING [9,10), BOARDING [10,11).
    assert ticks([(0, "a", 1, 2), (8, "b", 2, 3)], door_close_ticks=2) == {
        "a": (2, 7),
        "b": (11, 16),
    }


def test_fifo_hall_boarding_and_missed_pickup_preserves_queue() -> None:
    # Capacity=1: p1 and p2 request at t=0 (1->3). p1 boards, p2 gets missed_pickup.
    # p3 requests at t=2 (1->3). When car returns to 1, p2 must board before p3.
    # Trace (1/1/1 dwell): OPENING [0,1), BOARDING p1 [1,2). p3 is assigned in Step 2
    # of t=2, before p1's boarding completes in Step 3, so at t=2 p1 boards and the
    # full car misses p2 and p3. Car: 2@4, 3@5 (alight p1 @7), back 2@9, 1@10,
    # OPENING [10,11), BOARDING p2 [11,12): p2 boards @12, car full again -> p3 missed @12.
    # p2 alights @17, car back at 1 @20, p3 boards @22.
    log = simulate(
        [(0, "p1", 1, 3), (0, "p2", 1, 3), (2, "p3", 1, 3)],
        num_floors=5,
        num_elevators=1,
        capacity=1,
    )
    assert_log_invariants(log)
    boards = [(e.passenger_id, e.tick) for e in log.events if e.event_type is EventType.BOARDED]
    assert boards == [("p1", 2), ("p2", 12), ("p3", 22)]
    missed = [
        (e.tick, e.passenger_id, e.elevator_id, e.floor)
        for e in log.events
        if e.event_type is EventType.MISSED_PICKUP
    ]
    assert missed == [(2, "p2", 0, 1), (2, "p3", 0, 1), (12, "p3", 0, 1)]


def test_full_car_bypasses_without_opening_doors() -> None:
    # Capacity=1: p1 (1->5) fills car. p2 (3->5) waits at floor 3.
    # Car passes floor 3 without entering OPENING, logs missed_pickup, drops p1 at 5, returns for p2.
    log = simulate(
        [(0, "p1", 1, 5), (0, "p2", 3, 5)],
        num_floors=5,
        num_elevators=1,
        capacity=1,
    )
    assert_log_invariants(log)
    missed = [e for e in log.events if e.event_type is EventType.MISSED_PICKUP]
    assert len(missed) == 1
    assert missed[0].passenger_id == "p2"
    assert missed[0].floor == 3
    assert log.ticks[missed[0].tick].elevators[0].door_state is DoorState.MOVING


def test_lifo_car_alighting() -> None:
    # p1 boards at floor 1 (1->4), p2 boards at floor 2 (2->4).
    # At floor 4, p2 (last boarded) must alight before p1.
    log = simulate(
        [(0, "p1", 1, 4), (0, "p2", 2, 4)],
        num_floors=5,
        num_elevators=1,
        capacity=4,
    )
    assert_log_invariants(log)
    alights = [(e.passenger_id, e.tick) for e in log.events if e.event_type is EventType.ALIGHTED]
    assert [pid for pid, _ in alights] == ["p2", "p1"]
    assert alights[1][1] - alights[0][1] == 1


def test_reverse_direction_pickup_chasing() -> None:
    # Car starts at floor 1, passenger at floor 5 wants to go DOWN to floor 2.
    log = simulate(
        [(0, "p1", 5, 2)],
        num_floors=6,
        num_elevators=1,
        starting_floors=[1],
    )
    assert_log_invariants(log)
    ev = {e.event_type: (e.tick, e.floor) for e in log.events}
    assert ev[EventType.BOARDED][1] == 5
    assert ev[EventType.ALIGHTED][1] == 2


def test_idle_initial_direction_earliest_request_tick_beats_shorter_excursion() -> None:
    # Car starts at floor 4, delivers p0 (4->5) and enters CLOSING (3 ticks: t=8..10)
    # with empty onboard/waiting (direction=IDLE).
    # During CLOSING:
    #   - t=9: p_early requests 2->1 (DOWN, excursion 4)
    #   - t=10: p_late requests 6->7 (UP, excursion 2)
    # Earliest request_tick (9 < 10) must beat shorter excursion (2 < 4), so p_early boards first.
    log_down_first = simulate(
        [(0, "p0", 4, 5), (9, "p_early", 2, 1), (10, "p_late", 6, 7)],
        num_floors=10,
        num_elevators=1,
        starting_floors=[4],
        door_open_ticks=1,
        transfer_ticks_per_passenger=1,
        door_close_ticks=3,
    )
    assert_log_invariants(log_down_first)
    assert log_down_first.ticks[8].elevators[0].door_state is DoorState.CLOSING
    assert log_down_first.ticks[10].elevators[0].door_state is DoorState.CLOSING
    board_order = [
        e.passenger_id for e in log_down_first.events if e.event_type is EventType.BOARDED
    ]
    assert board_order == ["p0", "p_early", "p_late"]

    # Flip request ticks so UP is earlier -> UP boards first.
    log_up_first = simulate(
        [(0, "p0", 4, 5), (9, "p_up", 6, 7), (10, "p_down", 2, 1)],
        num_floors=10,
        num_elevators=1,
        starting_floors=[4],
        door_open_ticks=1,
        transfer_ticks_per_passenger=1,
        door_close_ticks=3,
    )
    assert_log_invariants(log_up_first)
    board_order_up = [
        e.passenger_id for e in log_up_first.events if e.event_type is EventType.BOARDED
    ]
    assert board_order_up == ["p0", "p_up", "p_down"]


def test_idle_initial_direction_shorter_excursion_on_tie() -> None:
    # Idle car at floor 5 gets two requests at t=0: far (5->10, dist 5) and near (5->3, dist 2).
    # Should pick DOWN (shorter excursion) first, so "near" boards before "far".
    log = simulate(
        [(0, "far", 5, 10), (0, "near", 5, 3)],
        num_floors=10,
        num_elevators=1,
        starting_floors=[5],
    )
    assert_log_invariants(log)
    board_order = [e.passenger_id for e in log.events if e.event_type is EventType.BOARDED]
    assert board_order == ["near", "far"]


def test_idle_initial_direction_full_tie_goes_up() -> None:
    # Idle car at floor 5, both requests at t=0 (DOWN listed first, so input order
    # cannot explain the result). Excursions: up 8-5=3, down 5-min(5,2)=3 -> tie -> UP.
    # Trace (1/1/1 dwell): OPENING [0,1), BOARDING [1,2) -> "up" boards @2; CLOSING [2,3);
    # 6@4, 7@5, 8@6, alight "up" @8; reverse, 7@10, 6@11, 5@12, "down" boards @14;
    # 4@16, 3@17, 2@18, alight "down" @20.
    log = simulate(
        [(0, "down", 5, 2), (0, "up", 5, 8)],
        num_floors=10,
        num_elevators=1,
        starting_floors=[5],
    )
    assert_log_invariants(log)
    assert log.ticks[0].elevators[0].direction is Direction.UP
    assert _board_alight_ticks(log) == {"up": (2, 8), "down": (14, 20)}


def _board_alight_ticks(log: EventLog) -> dict[str, tuple[int, int]]:
    boarded = {e.passenger_id: e.tick for e in log.events if e.event_type is EventType.BOARDED}
    alighted = {e.passenger_id: e.tick for e in log.events if e.event_type is EventType.ALIGHTED}
    return {pid: (boarded[pid], alighted[pid]) for pid in boarded}


def _zero_dwell(requests: list[tuple[int, str, int, int]], **kwargs: object) -> EventLog:
    log = simulate(
        requests,
        num_floors=5,
        num_elevators=1,
        door_open_ticks=0,
        transfer_ticks_per_passenger=0,
        door_close_ticks=0,
        **kwargs,  # type: ignore[arg-type]
    )
    assert_log_invariants(log)
    return log


def test_zero_dwell_request_while_car_stopped_at_floor() -> None:
    # p1 boards @0, car 2@1, 3@2. p2 requests 3->5 @2: Step 2 assigns p2 before
    # Step 3 processes the stop, so p1 alights and p2 boards on the same tick 2.
    # Car 4@3, 5@4 -> p2 alights @4 (wait 0, travel 2).
    log = _zero_dwell([(0, "p1", 1, 3), (2, "p2", 3, 5)])
    assert _board_alight_ticks(log) == {"p1": (0, 2), "p2": (2, 4)}


def test_zero_dwell_request_at_floor_vs_after_car_passes() -> None:
    # p1 1->4 boards @0. Car reaches floor 2 @1.
    # p2 requests 2->4 @1: car stops at 2 on that tick, p2 boards @1; both alight @3.
    log_same = _zero_dwell([(0, "p1", 1, 4), (1, "p2", 2, 4)])
    assert _board_alight_ticks(log_same) == {"p1": (0, 3), "p2": (1, 3)}

    # p2 requests @2, the car is already at 3: it finishes the UP sweep (p1 alights 4@3),
    # reverses, 3@4, 2@5 (reverses to UP, p2 boards @5), 3@6, 4@7 -> p2 alights @7.
    log_late = _zero_dwell([(0, "p1", 1, 4), (2, "p2", 2, 4)])
    assert _board_alight_ticks(log_late) == {"p1": (0, 3), "p2": (5, 7)}


def test_zero_dwell_idle_car_assigned_at_its_floor() -> None:
    # Car idles at 3 on ticks 0-1. p requests 3->1 @2: boards @2, 2@3, 1@4 -> alights @4.
    log = _zero_dwell([(2, "p", 3, 1)], starting_floors=[3])
    assert [s.elevators[0].floor for s in log.ticks] == [3, 3, 3, 2, 1]
    assert _board_alight_ticks(log) == {"p": (2, 4)}


def test_structurally_rejected_row_still_claims_its_id() -> None:
    # Row 0 lacks "dest" (rejected), so row 1 reuses id "x" and is rejected as a duplicate.
    log = simulate(
        [{"time": 0, "id": "x", "source": 1}, (1, "x", 1, 2), (0, "y", 1, 2)],
        num_floors=5,
        num_elevators=1,
    )
    assert_log_invariants(log)
    assert [(r.row_index, r.reason) for r in log.rejected] == [
        (0, "missing field 'dest'"),
        (1, "duplicate passenger id 'x'"),
    ]
    requested = [e.passenger_id for e in log.events if e.event_type is EventType.REQUESTED]
    assert requested == ["y"]


def test_empty_gaps_never_terminate_early() -> None:
    log = simulate(
        [(0, "p1", 1, 2), (25, "p2", 2, 1)],
        num_floors=5,
        num_elevators=1,
    )
    assert_log_invariants(log)
    assert len(log.ticks) >= 26


def test_no_peeking_enforced() -> None:
    rec = _RecordingDispatcher()
    log = simulate(
        [(0, "p1", 1, 3), (5, "p2", 2, 4), (5, "p3", 3, 1), (12, "p4", 4, 2)],
        num_floors=5,
        num_elevators=1,
        dispatcher=rec,
    )
    assert_log_invariants(log)
    assert len(rec.seen) == 4
    for snap_tick, _pid, revealed_times in rec.seen:
        assert all(rt == snap_tick for rt in revealed_times)


def test_idle_repositioning_and_preemption() -> None:
    # Idle policy sends car from floor 1 toward floor 10.
    # At t=3, passenger requests 1->2 -> car immediately cancels REPOSITIONING and returns to 1.
    log = simulate(
        [(3, "p1", 1, 2)],
        num_floors=10,
        num_elevators=1,
        starting_floors=[1],
        idle_policy=_AlwaysTargetIdlePolicy(10),
    )
    assert_log_invariants(log)
    assert log.ticks[0].elevators[0].door_state is DoorState.REPOSITIONING
    assert log.ticks[3].elevators[0].floor > 1
    assert log.ticks[3].elevators[0].door_state is DoorState.MOVING
    assert log.ticks[3].elevators[0].direction is Direction.DOWN


def test_express_elevators_and_validation() -> None:
    log = simulate(
        [
            (0, "ok_low", 1, 4),
            (0, "ok_high", 1, 9),
            (0, "unservable", 3, 8),
            (-1, "neg_time", 1, 2),
            (0, "same_floor", 1, 1),
            (0, "oob", 1, 11),
            (1, "ok_low", 1, 3),  # duplicate of accepted row
            (1, "same_floor", 1, 3),  # duplicate of earlier rejected row
        ],
        num_floors=10,
        num_elevators=2,
        served_floors=[{1, 2, 3, 4, 5}, {1, 6, 7, 8, 9, 10}],
    )
    assert_log_invariants(log)
    assert len(log.rejected) == 6
    reasons = [r.reason for r in log.rejected]
    assert any("no elevator serves" in r for r in reasons)
    assert any("invalid time" in r for r in reasons)
    assert any("source equals dest" in r for r in reasons)
    assert any("out of range" in r for r in reasons)
    assert sum("duplicate" in r for r in reasons) == 2


def test_invalid_dispatcher_assignment_raises() -> None:
    with pytest.raises(InvalidAssignmentError):
        simulate(
            [(0, "p1", 1, 3)],
            num_floors=5,
            num_elevators=1,
            dispatcher=_FixedDispatcher(99),
        )
    with pytest.raises(InvalidAssignmentError):
        simulate(
            [(0, "p1", 1, 8)],
            num_floors=10,
            num_elevators=2,
            served_floors=[{1, 2, 3, 4, 5}, {1, 6, 7, 8, 9, 10}],
            dispatcher=_FixedDispatcher(0),
        )


def test_simulate_rejects_conflicting_config_and_kwargs() -> None:
    cfg = SimulationConfig(num_floors=8, num_elevators=2)
    with pytest.raises(ValueError, match="Cannot pass both 'config'"):
        simulate([(0, "p1", 1, 3)], config=cfg, num_floors=12)
    with pytest.raises(ValueError, match="Cannot pass both 'config'"):
        simulate([(0, "p1", 1, 3)], config=cfg, idle_prior_weights={1: 5.0})


def test_idle_prior_weights_validation_and_event_log_serialization() -> None:
    log = simulate(
        [(0, "p1", 1, 4)],
        num_floors=10,
        num_elevators=1,
        idle_prior_weights={5: 2.5, 1: 10},
    )
    assert log.config.idle_prior_weights is not None
    assert dict(log.config.idle_prior_weights) == {1: 10.0, 5: 2.5}
    assert log.to_dict()["config"]["idle_prior_weights"] == {1: 10.0, 5: 2.5}

    with pytest.raises(TypeError):
        log.config.idle_prior_weights[1] = 99.0  # type: ignore[index]

    with pytest.raises(ValueError, match="out of range"):
        SimulationConfig(num_floors=5, idle_prior_weights={6: 1.0})
    with pytest.raises(ValueError, match="finite non-negative"):
        SimulationConfig(num_floors=5, idle_prior_weights={1: -0.5})
    with pytest.raises(ValueError, match="finite non-negative"):
        SimulationConfig(num_floors=5, idle_prior_weights={1: float("nan")})


def test_run_simulation_uses_injected_strategies_only() -> None:
    cfg = SimulationConfig(num_floors=5, num_elevators=1)
    log = run_simulation(
        [(0, "p1", 1, 4)],
        config=cfg,
        dispatcher=_FixedDispatcher(0),
        idle_policy=StayIdlePolicy(),
    )
    assert_log_invariants(log)
    assert log.dispatcher_name == "fixed"
    assert log.idle_policy_name == "stay"


def test_determinism_and_stateful_reset() -> None:
    reqs = [(2, "b", 3, 1), (0, "a", 1, 5), (0, "c", 1, 4), (4, "d", 5, 2)]
    rr = RoundRobinDispatcher()
    log1 = simulate(reqs, num_floors=6, num_elevators=2, dispatcher=rr)
    log2 = simulate(reqs, num_floors=6, num_elevators=2, dispatcher=rr)
    assert log1.to_json() == log2.to_json()


def test_zero_valid_requests() -> None:
    log = simulate([], num_floors=5, num_elevators=2)
    assert_log_invariants(log)
    assert len(log.ticks) == 1
    summary = compute_summary(log)
    assert summary.total_passengers == 0
    assert summary.wait_time is None
    assert summary.travel_time is None
    assert summary.total_time is None
    assert [e.idle_ticks for e in summary.elevators] == [1, 1]
    assert [e.idle_share for e in summary.elevators] == [1.0, 1.0]
    rendered = format_summary(summary)
    assert "Travel time: n/a" in rendered


def test_random_workloads_preserve_all_invariants() -> None:
    for seed in range(50):
        rng = random.Random(seed)
        num_floors = rng.randint(4, 15)
        num_elevators = rng.randint(1, 3)
        capacity = rng.randint(1, 4)
        dwell = rng.choice([(1, 1, 1), (0, 0, 0), (2, 1, 0), (0, 2, 1)])
        start = [rng.randint(1, num_floors) for _ in range(num_elevators)]
        reqs = []
        for i in range(rng.randint(5, 20)):
            src = rng.randint(1, num_floors)
            dst = rng.randint(1, num_floors)
            if src == dst:
                dst = 1 if src != 1 else 2
            reqs.append((rng.randint(0, 20), f"p{i}", src, dst))
        log = simulate(
            reqs,
            num_floors=num_floors,
            num_elevators=num_elevators,
            capacity=capacity,
            door_open_ticks=dwell[0],
            transfer_ticks_per_passenger=dwell[1],
            door_close_ticks=dwell[2],
            starting_floors=start,
        )
        assert_log_invariants(log)


# ---------------------------------------------------------------------------
# Seam 2: fixed, hand-built EventLog -> outputs tests
# ---------------------------------------------------------------------------


def _build_fixed_event_log() -> EventLog:
    """Construct a fixed EventLog directly (no engine call) for Seam 2 verification."""
    cfg = SimulationConfig(
        num_floors=10,
        num_elevators=2,
        capacity=4,
        timing=TimingConfig(1, 1, 1),
    )
    # 10 ticks (0..9) for 2 elevators:
    #   Elevator 0: peak_load=2, 2 IDLE + 1 REPOSITIONING => idle_share = 3/10 = 0.3
    #   Elevator 1: peak_load=1, 5 IDLE + 2 REPOSITIONING => idle_share = 7/10 = 0.7
    e0_specs = [
        (1, Direction.UP, DoorState.OPENING, 0),
        (1, Direction.UP, DoorState.BOARDING, 1),
        (2, Direction.UP, DoorState.MOVING, 2),
        (3, Direction.UP, DoorState.MOVING, 2),
        (4, Direction.UP, DoorState.ALIGHTING, 1),
        (5, Direction.UP, DoorState.CLOSING, 0),
        (5, Direction.DOWN, DoorState.REPOSITIONING, 0),
        (4, Direction.IDLE, DoorState.IDLE, 0),
        (4, Direction.IDLE, DoorState.IDLE, 0),
        (4, Direction.UP, DoorState.MOVING, 1),
    ]
    e1_specs = [
        (1, Direction.IDLE, DoorState.IDLE, 0),
        (1, Direction.UP, DoorState.REPOSITIONING, 0),
        (2, Direction.UP, DoorState.REPOSITIONING, 0),
        (3, Direction.UP, DoorState.OPENING, 0),
        (3, Direction.UP, DoorState.BOARDING, 1),
        (4, Direction.UP, DoorState.MOVING, 1),
        (5, Direction.IDLE, DoorState.IDLE, 0),
        (5, Direction.IDLE, DoorState.IDLE, 0),
        (5, Direction.IDLE, DoorState.IDLE, 0),
        (5, Direction.IDLE, DoorState.IDLE, 0),
    ]
    ticks = tuple(
        TickSnapshot(
            tick=t,
            elevators=(
                ElevatorTickState(id=0, floor=f0, direction=d0, door_state=s0, load=l0),
                ElevatorTickState(id=1, floor=f1, direction=d1, door_state=s1, load=l1),
            ),
        )
        for t, ((f0, d0, s0, l0), (f1, d1, s1, l1)) in enumerate(zip(e0_specs, e1_specs))
    )

    # 5 passengers:
    #   p1: req=0, board=0, alight=3  -> wait=0,  total=3  (elevator 0)
    #   p2: req=1, board=3, alight=8  -> wait=2,  total=7  (elevator 0)
    #   p3: req=2, board=6, alight=12 -> wait=4,  total=10 (elevator 0)
    #   p4: req=3, board=9, alight=18 -> wait=6,  total=15 (elevator 1)
    #   p5: req=4, board=14, alight=29 -> wait=10, total=25 (elevator 1)
    # Plus 2 missed pickups.
    events = (
        PassengerEvent(0, EventType.REQUESTED, "p1", floor=1, source=1, dest=4),
        PassengerEvent(0, EventType.BOARDED, "p1", elevator_id=0, floor=1),
        PassengerEvent(3, EventType.ALIGHTED, "p1", elevator_id=0, floor=4),
        PassengerEvent(1, EventType.REQUESTED, "p2", floor=1, source=1, dest=5),
        PassengerEvent(2, EventType.MISSED_PICKUP, "p2", elevator_id=0, floor=1),
        PassengerEvent(3, EventType.BOARDED, "p2", elevator_id=0, floor=1),
        PassengerEvent(8, EventType.ALIGHTED, "p2", elevator_id=0, floor=5),
        PassengerEvent(2, EventType.REQUESTED, "p3", floor=2, source=2, dest=6),
        PassengerEvent(4, EventType.MISSED_PICKUP, "p3", elevator_id=0, floor=2),
        PassengerEvent(6, EventType.BOARDED, "p3", elevator_id=0, floor=2),
        PassengerEvent(12, EventType.ALIGHTED, "p3", elevator_id=0, floor=6),
        PassengerEvent(3, EventType.REQUESTED, "p4", floor=3, source=3, dest=7),
        PassengerEvent(9, EventType.BOARDED, "p4", elevator_id=1, floor=3),
        PassengerEvent(18, EventType.ALIGHTED, "p4", elevator_id=1, floor=7),
        PassengerEvent(4, EventType.REQUESTED, "p5", floor=3, source=3, dest=10),
        PassengerEvent(14, EventType.BOARDED, "p5", elevator_id=1, floor=3),
        PassengerEvent(29, EventType.ALIGHTED, "p5", elevator_id=1, floor=10),
    )

    rejected = (
        RejectedRow(raw=(-1, "bad1", 1, 2), reason="invalid time -1", row_index=5),
        RejectedRow(raw=(0, "bad2", 3, 3), reason="source equals dest (3)", row_index=6),
    )

    return EventLog(
        config=cfg,
        dispatcher_name="hand_built",
        idle_policy_name="none",
        ticks=ticks,
        events=events,
        rejected=rejected,
    )


def test_seam2_positions_csv_from_fixed_event_log() -> None:
    log = _build_fixed_event_log()
    lines = format_positions_csv(log).strip().splitlines()
    assert lines == [
        "1,1",
        "1,1",
        "2,2",
        "3,3",
        "4,3",
        "5,4",
        "5,5",
        "4,5",
        "4,5",
        "4,5",
    ]


def test_seam2_summary_stats_from_fixed_event_log() -> None:
    log = _build_fixed_event_log()
    summary = compute_summary(log)

    assert summary.total_passengers == 5
    assert summary.total_ticks == 10
    assert summary.missed_pickups == 2
    assert summary.rejected_count == 2
    assert len(summary.rejected) == 2

    # Wait times: [0, 2, 4, 6, 10] -> min=0, max=10, avg=4.4, median=4.0, p95=9.2
    assert summary.wait_time is not None
    assert summary.wait_time.min == 0.0
    assert summary.wait_time.max == 10.0
    assert summary.wait_time.avg == pytest.approx(4.4)
    assert summary.wait_time.median == 4.0
    assert summary.wait_time.p95 == pytest.approx(9.2)

    # Travel times: [3, 5, 6, 9, 15] -> min=3, max=15, avg=7.6, median=6.0, p95=13.8
    assert summary.travel_time is not None
    assert summary.travel_time.min == 3.0
    assert summary.travel_time.max == 15.0
    assert summary.travel_time.avg == pytest.approx(7.6)
    assert summary.travel_time.median == 6.0
    assert summary.travel_time.p95 == pytest.approx(13.8)

    # Total times: [3, 7, 10, 15, 25] -> min=3, max=25, avg=12.0, median=10.0, p95=23.0
    assert summary.total_time is not None
    assert summary.total_time.min == 3.0
    assert summary.total_time.max == 25.0
    assert summary.total_time.avg == pytest.approx(12.0)
    assert summary.total_time.median == 10.0
    assert summary.total_time.p95 == pytest.approx(23.0)

    # Per-elevator metrics (idle_ticks & idle_share include IDLE + REPOSITIONING ticks).
    e0, e1 = summary.elevators
    assert e0.passengers_carried == 3
    assert e0.peak_load == 2
    assert e0.idle_ticks == 3
    assert e0.idle_share == pytest.approx(0.3)
    assert e1.passengers_carried == 2
    assert e1.peak_load == 1
    assert e1.idle_ticks == 7
    assert e1.idle_share == pytest.approx(0.7)

    rendered = format_summary(summary)
    assert "Wait time:" in rendered
    assert "Travel time: min=3.0  avg=7.60  median=6.0  p95=13.8  max=15.0" in rendered
    assert "Total time:" in rendered
    assert "idle_ticks=3  idle_share=30.0%" in rendered
    assert "idle_ticks=7  idle_share=70.0%" in rendered
    assert "Missed pickups: 2" in rendered
    assert "Rejected rows:" in rendered
    assert "invalid time -1" in rendered
    assert "source equals dest (3)" in rendered


def test_summary_dataclasses_backward_compatible_construction() -> None:
    pos_elev = ElevatorSummary(0, 3, 2, 0.3)
    kw_elev = ElevatorSummary(id=0, passengers_carried=3, peak_load=2, idle_share=0.3)
    assert pos_elev == kw_elev
    assert pos_elev.idle_ticks == 0

    pos_stats = SummaryStats("round_robin", "stay", 0, (), 10, 0, None, None, (pos_elev,))
    kw_stats = SummaryStats(
        dispatcher_name="round_robin",
        idle_policy_name="stay",
        total_passengers=0,
        rejected=(),
        total_ticks=10,
        missed_pickups=0,
        wait_time=None,
        total_time=None,
        elevators=(kw_elev,),
    )
    assert pos_stats == kw_stats
    assert pos_stats.travel_time is None
    assert "Travel time: n/a" in format_summary(pos_stats)


def test_load_requests_csv_pdf_example(tmp_path: Path) -> None:
    sample = (
        "time,id,source,dest\n"
        "0,passenger1,1,51\n"
        "0,passenger2,1,37\n"
        "10,passenger3,20,1\n"
    )
    csv_path = tmp_path / "reqs.csv"
    csv_path.write_text(sample, encoding="utf-8")
    rows = load_requests_csv(csv_path)

    assert len(rows) == 3
    log = simulate(rows, num_floors=60, num_elevators=2)
    assert_log_invariants(log)
    summary = compute_summary(log)
    assert summary.total_passengers == 3
    assert summary.rejected_count == 0


# ---------------------------------------------------------------------------
# Command-line interface tests
# ---------------------------------------------------------------------------


def test_cli_prints_summary_and_writes_outputs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    csv_path = tmp_path / "requests.csv"
    csv_path.write_text(
        "time,id,source,dest\n"
        "0,p1,1,4\n"
        "0,bad,2,2\n"
        "2,p2,4,1\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    rc = cli_main(
        [
            str(csv_path),
            "--floors",
            "5",
            "--elevators",
            "2",
            "--output-dir",
            str(out_dir),
        ]
    )
    assert rc == 0

    captured = capsys.readouterr().out
    assert "Passengers served: 2" in captured
    assert "Rejected rows: 1" in captured
    assert "source equals dest (2)" in captured

    summary_file = out_dir / "summary.txt"
    positions_file = out_dir / "positions.csv"
    assert summary_file.read_text(encoding="utf-8") == captured
    pos_lines = positions_file.read_text(encoding="utf-8").strip().splitlines()
    assert pos_lines[0] == "1,1"


def test_cli_module_invocation_subprocess(tmp_path: Path) -> None:
    csv_path = tmp_path / "requests.csv"
    csv_path.write_text("time,id,source,dest\n0,p1,1,3\n", encoding="utf-8")
    out_dir = tmp_path / "out"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "elevator_bus",
            str(csv_path),
            "--floors",
            "5",
            "--elevators",
            "1",
            "--output-dir",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Passengers served: 1" in proc.stdout
    assert (out_dir / "positions.csv").exists()
    assert (out_dir / "summary.txt").exists()
