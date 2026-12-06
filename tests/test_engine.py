"""Phase 1 Seam 1 (simulation engine) and Seam 2 (outputs) tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from elevator_bus import (
    Direction,
    Dispatcher,
    DoorState,
    EventLog,
    IdlePolicy,
    InvalidAssignmentError,
    Request,
    RoundRobinDispatcher,
    SimulationConfig,
    SystemSnapshot,
    TimingConfig,
    compute_summary,
    format_positions_csv,
    format_summary,
    load_requests_csv,
    simulate,
)


def assert_log_invariants(tc: unittest.TestCase, log: EventLog) -> None:
    """Assert universal engine invariants on any EventLog."""
    cfg = log.config
    served = cfg.resolved_served_floors()

    # 1. Consecutive ticks starting at 0.
    tc.assertGreaterEqual(len(log.ticks), 1)
    for expected_t, snap in enumerate(log.ticks):
        tc.assertEqual(snap.tick, expected_t)
        tc.assertEqual(len(snap.elevators), cfg.num_elevators)
        for e in snap.elevators:
            tc.assertGreaterEqual(e.floor, 1)
            tc.assertLessEqual(e.floor, cfg.num_floors)
            tc.assertGreaterEqual(e.load, 0)
            tc.assertLessEqual(e.load, cfg.capacity)
            if e.door_state in (
                DoorState.OPENING,
                DoorState.ALIGHTING,
                DoorState.BOARDING,
                DoorState.CLOSING,
            ):
                tc.assertIn(e.floor, served[e.id])

    # 2. Movement <= 1 floor per tick, and 0 during door phases.
    for prev, curr in zip(log.ticks, log.ticks[1:]):
        for pe, ce in zip(prev.elevators, curr.elevators):
            delta = abs(ce.floor - pe.floor)
            tc.assertLessEqual(delta, 1)
            if pe.door_state in (
                DoorState.OPENING,
                DoorState.ALIGHTING,
                DoorState.BOARDING,
                DoorState.CLOSING,
                DoorState.IDLE,
            ):
                tc.assertEqual(delta, 0)

    # 3. Every requested passenger is assigned, boarded, and alighted on the same car.
    requested: dict[str, tuple[int, int, int]] = {}
    assigned: dict[str, int] = {}
    boarded: dict[str, tuple[int, int, int]] = {}
    alighted: dict[str, tuple[int, int, int]] = {}

    for ev in log.events:
        if ev.event_type == "requested":
            tc.assertNotIn(ev.passenger_id, requested)
            requested[ev.passenger_id] = (ev.tick, ev.source, ev.dest)
        elif ev.event_type == "assigned":
            tc.assertNotIn(ev.passenger_id, assigned)
            assigned[ev.passenger_id] = ev.elevator_id
        elif ev.event_type == "boarded":
            tc.assertNotIn(ev.passenger_id, boarded)
            boarded[ev.passenger_id] = (ev.tick, ev.elevator_id, ev.floor)
        elif ev.event_type == "alighted":
            tc.assertNotIn(ev.passenger_id, alighted)
            alighted[ev.passenger_id] = (ev.tick, ev.elevator_id, ev.floor)

    tc.assertEqual(set(requested.keys()), set(assigned.keys()))
    tc.assertEqual(set(requested.keys()), set(boarded.keys()))
    tc.assertEqual(set(requested.keys()), set(alighted.keys()))

    for pid, (rt, src, dest) in requested.items():
        bt, b_eid, b_fl = boarded[pid]
        at, a_eid, a_fl = alighted[pid]
        tc.assertEqual(b_eid, assigned[pid])
        tc.assertEqual(a_eid, assigned[pid])
        tc.assertEqual(b_fl, src)
        tc.assertEqual(a_fl, dest)
        tc.assertLessEqual(rt, bt)
        tc.assertLessEqual(bt, at)

        # 4. Never carried in the wrong direction while onboard.
        want_up = dest > src
        for t in range(bt, at):
            f_now = log.ticks[t].elevators[b_eid].floor
            f_next = log.ticks[t + 1].elevators[b_eid].floor
            if want_up:
                tc.assertGreaterEqual(f_next, f_now)
            else:
                tc.assertLessEqual(f_next, f_now)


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


class TestSimulationEngine(unittest.TestCase):
    def test_single_passenger_default_dwell_exact_trace(self) -> None:
        log = simulate(
            [(0, "p1", 1, 3)],
            num_floors=5,
            num_elevators=1,
            door_open_ticks=1,
            transfer_ticks_per_passenger=1,
            door_close_ticks=1,
        )
        assert_log_invariants(self, log)

        floors = [s.elevators[0].floor for s in log.ticks]
        states = [s.elevators[0].door_state for s in log.ticks]
        self.assertEqual(floors, [1, 1, 1, 1, 2, 3, 3, 3])
        self.assertEqual(
            states[:7],
            [
                DoorState.OPENING,
                DoorState.BOARDING,
                DoorState.CLOSING,
                DoorState.MOVING,
                DoorState.MOVING,
                DoorState.OPENING,
                DoorState.ALIGHTING,
            ],
        )

        ev_by_type = {e.event_type: e.tick for e in log.events}
        self.assertEqual(ev_by_type["requested"], 0)
        self.assertEqual(ev_by_type["boarded"], 2)
        self.assertEqual(ev_by_type["alighted"], 7)

        summary = compute_summary(log)
        self.assertEqual(summary.wait_time.avg, 2.0)
        self.assertEqual(summary.travel_time.avg, 5.0)
        self.assertEqual(summary.total_time.avg, 7.0)

    def test_single_passenger_zero_dwell_exact_trace(self) -> None:
        log = simulate(
            [(0, "p1", 1, 3)],
            num_floors=5,
            num_elevators=1,
            door_open_ticks=0,
            transfer_ticks_per_passenger=0,
            door_close_ticks=0,
        )
        assert_log_invariants(self, log)

        floors = [s.elevators[0].floor for s in log.ticks]
        self.assertEqual(floors, [1, 2, 3])

        ev_by_type = {e.event_type: e.tick for e in log.events}
        self.assertEqual(ev_by_type["boarded"], 0)
        self.assertEqual(ev_by_type["alighted"], 2)

        summary = compute_summary(log)
        self.assertEqual(summary.wait_time.avg, 0.0)
        self.assertEqual(summary.travel_time.avg, 2.0)
        self.assertEqual(summary.total_time.avg, 2.0)

    def test_late_arrival_during_boarding_vs_closing(self) -> None:
        # p1 arrives at t=0: OPENING [0,1), BOARDING [1,2), CLOSING [2,3)...
        # p2 arrives at t=1 (during BOARDING) -> boards on same stop at t=3, extending dwell +1t!
        log_same = simulate(
            [(0, "p1", 1, 4), (1, "p2", 1, 4)],
            num_floors=5,
            num_elevators=1,
        )
        assert_log_invariants(self, log_same)
        boards = {e.passenger_id: e.tick for e in log_same.events if e.event_type == "boarded"}
        self.assertEqual(boards["p1"], 2)
        self.assertEqual(boards["p2"], 3)

        # Now test door_close_ticks=2: CLOSING is [2,4). p3 arrives at t=3 during CLOSING
        # and must wait for the car to go to floor 4 and return to floor 1.
        log_miss = simulate(
            [(0, "p1", 1, 4), (3, "p3", 1, 4)],
            num_floors=5,
            num_elevators=1,
            door_open_ticks=1,
            transfer_ticks_per_passenger=1,
            door_close_ticks=2,
        )
        assert_log_invariants(self, log_miss)
        boards_miss = {e.passenger_id: e.tick for e in log_miss.events if e.event_type == "boarded"}
        self.assertEqual(boards_miss["p1"], 2)
        self.assertGreater(boards_miss["p3"], 10)

    def test_fifo_hall_boarding_and_missed_pickup_preserves_queue(self) -> None:
        # Capacity=1: p1 and p2 request at t=0 (1->3). p1 boards, p2 gets missed_pickup.
        # p3 requests at t=2 (1->3). When car returns to 1, p2 must board before p3!
        log = simulate(
            [(0, "p1", 1, 3), (0, "p2", 1, 3), (2, "p3", 1, 3)],
            num_floors=5,
            num_elevators=1,
            capacity=1,
        )
        assert_log_invariants(self, log)
        board_order = [e.passenger_id for e in log.events if e.event_type == "boarded"]
        self.assertEqual(board_order, ["p1", "p2", "p3"])
        missed = [e for e in log.events if e.event_type == "missed_pickup"]
        self.assertGreaterEqual(len(missed), 1)
        self.assertEqual(missed[0].passenger_id, "p2")

    def test_full_car_bypasses_without_opening_doors(self) -> None:
        # Capacity=1: p1 (1->5) fills car. p2 (3->5) waits at floor 3.
        # Car passes floor 3 without entering OPENING, logs missed_pickup, drops p1 at 5, returns for p2.
        log = simulate(
            [(0, "p1", 1, 5), (0, "p2", 3, 5)],
            num_floors=5,
            num_elevators=1,
            capacity=1,
        )
        assert_log_invariants(self, log)
        missed = [e for e in log.events if e.event_type == "missed_pickup"]
        self.assertEqual(len(missed), 1)
        self.assertEqual(missed[0].passenger_id, "p2")
        self.assertEqual(missed[0].floor, 3)
        # On the tick of missed_pickup, the car must still be MOVING (not OPENING).
        self.assertEqual(log.ticks[missed[0].tick].elevators[0].door_state, DoorState.MOVING)

    def test_lifo_car_alighting(self) -> None:
        # p1 boards at floor 1 (1->4), p2 boards at floor 2 (2->4).
        # At floor 4, p2 (last boarded) must alight before p1.
        log = simulate(
            [(0, "p1", 1, 4), (0, "p2", 2, 4)],
            num_floors=5,
            num_elevators=1,
            capacity=4,
        )
        assert_log_invariants(self, log)
        alights = [(e.passenger_id, e.tick) for e in log.events if e.event_type == "alighted"]
        self.assertEqual([pid for pid, _ in alights], ["p2", "p1"])
        self.assertEqual(alights[1][1] - alights[0][1], 1)

    def test_reverse_direction_pickup_chasing(self) -> None:
        # Car starts at floor 1, passenger at floor 5 wants to go DOWN to floor 2.
        log = simulate(
            [(0, "p1", 5, 2)],
            num_floors=6,
            num_elevators=1,
            starting_floors=[1],
        )
        assert_log_invariants(self, log)
        ev = {e.event_type: (e.tick, e.floor) for e in log.events}
        self.assertEqual(ev["boarded"][1], 5)
        self.assertEqual(ev["alighted"][1], 2)

    def test_idle_initial_direction_shorter_excursion_on_tie(self) -> None:
        # Idle car at floor 5 gets two requests at t=0: far (5->10, dist 5) and near (5->3, dist 2).
        # Should pick DOWN (shorter excursion) first, so "near" boards before "far".
        log = simulate(
            [(0, "far", 5, 10), (0, "near", 5, 3)],
            num_floors=10,
            num_elevators=1,
            starting_floors=[5],
        )
        assert_log_invariants(self, log)
        board_order = [e.passenger_id for e in log.events if e.event_type == "boarded"]
        self.assertEqual(board_order, ["near", "far"])

    def test_empty_gaps_never_terminate_early(self) -> None:
        log = simulate(
            [(0, "p1", 1, 2), (25, "p2", 2, 1)],
            num_floors=5,
            num_elevators=1,
        )
        assert_log_invariants(self, log)
        self.assertGreaterEqual(len(log.ticks), 26)

    def test_no_peeking_enforced(self) -> None:
        rec = _RecordingDispatcher()
        log = simulate(
            [(0, "p1", 1, 3), (5, "p2", 2, 4), (5, "p3", 3, 1), (12, "p4", 4, 2)],
            num_floors=5,
            num_elevators=1,
            dispatcher=rec,
        )
        assert_log_invariants(self, log)
        self.assertEqual(len(rec.seen), 4)
        for snap_tick, _pid, revealed_times in rec.seen:
            self.assertTrue(all(rt == snap_tick for rt in revealed_times))

    def test_idle_repositioning_and_preemption(self) -> None:
        # Idle policy sends car from floor 1 toward floor 10.
        # At t=3, passenger requests 1->2 -> car immediately cancels REPOSITIONING and returns to 1.
        log = simulate(
            [(3, "p1", 1, 2)],
            num_floors=10,
            num_elevators=1,
            starting_floors=[1],
            idle_policy=_AlwaysTargetIdlePolicy(10),
        )
        assert_log_invariants(self, log)
        # During ticks 0, 1, 2 the car is REPOSITIONING upward.
        self.assertEqual(log.ticks[0].elevators[0].door_state, DoorState.REPOSITIONING)
        self.assertGreater(log.ticks[3].elevators[0].floor, 1)
        # On tick 3 it preempts REPOSITIONING and switches to MOVING DOWN toward floor 1.
        self.assertEqual(log.ticks[3].elevators[0].door_state, DoorState.MOVING)
        self.assertEqual(log.ticks[3].elevators[0].direction, Direction.DOWN)

    def test_express_elevators_and_validation(self) -> None:
        log = simulate(
            [
                (0, "ok_low", 1, 4),
                (0, "ok_high", 1, 9),
                (0, "unservable", 3, 8),
                (-1, "neg_time", 1, 2),
                (0, "same_floor", 1, 1),
                (0, "oob", 1, 11),
                (1, "ok_low", 1, 3),  # duplicate id
            ],
            num_floors=10,
            num_elevators=2,
            served_floors=[{1, 2, 3, 4, 5}, {1, 6, 7, 8, 9, 10}],
        )
        assert_log_invariants(self, log)
        self.assertEqual(len(log.rejected), 5)
        reasons = [r.reason for r in log.rejected]
        self.assertTrue(any("no elevator serves" in r for r in reasons))
        self.assertTrue(any("invalid time" in r for r in reasons))
        self.assertTrue(any("source equals dest" in r for r in reasons))
        self.assertTrue(any("out of range" in r for r in reasons))
        self.assertTrue(any("duplicate" in r for r in reasons))

    def test_invalid_dispatcher_assignment_raises(self) -> None:
        with self.assertRaises(InvalidAssignmentError):
            simulate(
                [(0, "p1", 1, 3)],
                num_floors=5,
                num_elevators=1,
                dispatcher=_FixedDispatcher(99),
            )
        with self.assertRaises(InvalidAssignmentError):
            simulate(
                [(0, "p1", 1, 8)],
                num_floors=10,
                num_elevators=2,
                served_floors=[{1, 2, 3, 4, 5}, {1, 6, 7, 8, 9, 10}],
                dispatcher=_FixedDispatcher(0),
            )

    def test_determinism_and_stateful_reset(self) -> None:
        reqs = [(2, "b", 3, 1), (0, "a", 1, 5), (0, "c", 1, 4), (4, "d", 5, 2)]
        rr = RoundRobinDispatcher()
        log1 = simulate(reqs, num_floors=6, num_elevators=2, dispatcher=rr)
        log2 = simulate(reqs, num_floors=6, num_elevators=2, dispatcher=rr)
        self.assertEqual(log1.to_json(), log2.to_json())

    def test_zero_valid_requests(self) -> None:
        log = simulate([], num_floors=5, num_elevators=2)
        assert_log_invariants(self, log)
        self.assertEqual(len(log.ticks), 1)
        summary = compute_summary(log)
        self.assertEqual(summary.total_passengers, 0)
        self.assertIsNone(summary.wait_time)


class TestOutputsAndCSV(unittest.TestCase):
    def test_positions_csv_and_summary_seam(self) -> None:
        log = simulate(
            [(0, "p1", 1, 3)],
            num_floors=5,
            num_elevators=2,
            door_open_ticks=0,
            transfer_ticks_per_passenger=0,
            door_close_ticks=0,
        )
        csv_text = format_positions_csv(log)
        lines = csv_text.strip().splitlines()
        self.assertEqual(lines[0], "tick,elevator_0,elevator_1")
        self.assertEqual(lines[1], "0,1,1")
        self.assertEqual(lines[2], "1,2,1")
        self.assertEqual(lines[3], "2,3,1")

        summary = compute_summary(log)
        self.assertEqual(summary.total_passengers, 1)
        self.assertEqual(summary.elevators[0].passengers_carried, 1)
        self.assertEqual(summary.elevators[1].passengers_carried, 0)
        self.assertAlmostEqual(summary.elevators[1].idle_share, 1.0)
        text = format_summary(summary)
        self.assertIn("Wait time:", text)
        self.assertIn("Total time:", text)

    def test_load_requests_csv_pdf_example(self) -> None:
        sample = (
            "time,id,source,dest\n"
            "0,passenger1,1,51\n"
            "0,passenger2,1,37\n"
            "10,passenger3,20,1\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "reqs.csv"
            p.write_text(sample, encoding="utf-8")
            rows = load_requests_csv(p)

        self.assertEqual(len(rows), 3)
        log = simulate(rows, num_floors=60, num_elevators=2)
        assert_log_invariants(self, log)
        summary = compute_summary(log)
        self.assertEqual(summary.total_passengers, 3)
        self.assertEqual(summary.rejected_count, 0)


if __name__ == "__main__":
    unittest.main()
