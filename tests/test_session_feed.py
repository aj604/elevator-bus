"""Tests for incremental SimulationSession and endless LiveFeedGenerator."""

from __future__ import annotations

import json
import random
from collections import Counter, defaultdict

import pytest

from elevator_bus import (
    LIVE_FEED_MODES,
    AdaptiveIdlePolicy,
    CostBasedDispatcher,
    DoorState,
    EventLog,
    EventType,
    FairCostDispatcher,
    LiveFeedGenerator,
    NearestCarDispatcher,
    PassengerEvent,
    Request,
    ReturnToLobbyIdlePolicy,
    RoundRobinDispatcher,
    SimulationConfig,
    SimulationSession,
    SpreadIdlePolicy,
    StayIdlePolicy,
    SystemSnapshot,
    TickStepResult,
    TimingConfig,
    ZoneBasedDispatcher,
    aggregate_idle_share,
    build_banking_served_floors,
    build_viewer_payload,
    compute_summary,
    generate_midday_interfloor,
    generate_up_peak,
    render_viewer_html,
    run_simulation,
    serves_trip,
)
from elevator_bus.strategies import Dispatcher, IdlePolicy
from tests.test_engine import assert_log_invariants


def _drive_session_to_completion(
    requests: list[Request],
    config: SimulationConfig,
    dispatcher: Dispatcher,
    idle_policy: IdlePolicy,
) -> tuple[SimulationSession, TickStepResult]:
    by_tick: dict[int, list[Request]] = defaultdict(list)
    for req in requests:
        by_tick[req.time].append(req)
    session = SimulationSession(config, dispatcher, idle_policy)
    total = len(requests)
    while True:
        result = session.step(by_tick.get(session.tick, ()))
        if total == 0 or result.total_delivered == total:
            return session, result


def _assert_session_step_invariants(
    config: SimulationConfig,
    results: list[TickStepResult],
) -> None:
    """Assert core elevator invariants across a sequence of TickStepResults."""
    served = config.resolved_served_floors()
    assigned: dict[str, int] = {}
    boarded: dict[str, tuple[int, int, int]] = {}
    alighted: dict[str, tuple[int, int, int]] = {}
    requested: dict[str, tuple[int, int, int]] = {}

    for idx, res in enumerate(results):
        snap = res.snapshot
        assert snap.tick == idx
        assert len(snap.elevators) == config.num_elevators
        for e in snap.elevators:
            assert 1 <= e.floor <= config.num_floors
            assert 0 <= e.load <= config.capacity
            if e.door_state.is_door_phase:
                assert e.floor in served[e.id]

        assert res.total_requested == (
            res.total_delivered + res.active_waiting + res.active_riding
        )

        if idx > 0:
            prev = results[idx - 1].snapshot
            for pe, ce in zip(prev.elevators, snap.elevators):
                delta = abs(ce.floor - pe.floor)
                assert delta <= 1
                if pe.door_state.is_door_phase or pe.door_state is DoorState.IDLE:
                    assert delta == 0

        for ev in res.events:
            assert ev.tick == idx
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

    for pid, (at, a_eid, a_fl) in alighted.items():
        rt, src, dest = requested[pid]
        bt, b_eid, b_fl = boarded[pid]
        assert b_eid == assigned[pid] == a_eid
        assert b_fl == src and a_fl == dest
        assert rt <= bt <= at
        want_up = dest > src
        for t in range(bt, at):
            f_now = results[t].snapshot.elevators[b_eid].floor
            f_next = results[t + 1].snapshot.elevators[b_eid].floor
            assert (f_next >= f_now) if want_up else (f_next <= f_now)


@pytest.mark.parametrize(
    "dispatcher_factory,idle_factory",
    [
        (RoundRobinDispatcher, StayIdlePolicy),
        (NearestCarDispatcher, ReturnToLobbyIdlePolicy),
        (ZoneBasedDispatcher, SpreadIdlePolicy),
        (CostBasedDispatcher, AdaptiveIdlePolicy),
        (lambda: FairCostDispatcher(fairness_weight=0.5), AdaptiveIdlePolicy),
    ],
)
def test_batch_vs_session_equivalence_across_strategies(
    dispatcher_factory, idle_factory
) -> None:
    config = SimulationConfig(
        num_floors=12,
        num_elevators=3,
        capacity=6,
        timing=TimingConfig(door_open_ticks=1, transfer_ticks_per_passenger=1, door_close_ticks=1),
    )
    requests = generate_midday_interfloor(num_floors=12, num_requests=60, duration=150, seed=17)

    batch_log = run_simulation(requests, config, dispatcher_factory(), idle_factory())
    session, last_result = _drive_session_to_completion(
        requests, config, dispatcher_factory(), idle_factory()
    )
    session_log = session.to_event_log()

    assert session_log == batch_log
    assert session_log.to_json() == batch_log.to_json()
    assert_log_invariants(session_log)

    summary = compute_summary(batch_log)
    assert last_result.total_requested == len(requests)
    assert last_result.total_delivered == summary.total_passengers
    assert last_result.active_waiting == 0
    assert last_result.active_riding == 0
    assert last_result.missed_pickups == summary.missed_pickups
    assert summary.wait_time is not None and summary.total_time is not None
    assert last_result.avg_wait == pytest.approx(summary.wait_time.avg)
    assert last_result.p95_wait == pytest.approx(summary.wait_time.p95)
    assert last_result.max_wait == pytest.approx(summary.wait_time.max)
    assert last_result.avg_total == pytest.approx(summary.total_time.avg)
    assert last_result.idle_share == pytest.approx(aggregate_idle_share(summary))
    assert last_result.throughput_per_100_ticks == pytest.approx(
        (summary.total_passengers / summary.total_ticks) * 100.0
    )


def test_batch_vs_session_equivalence_express_and_zero_timing() -> None:
    served = (frozenset({1, 2, 3, 4, 5}), frozenset({1, 5, 6, 7, 8}))
    config = SimulationConfig(
        num_floors=8,
        num_elevators=2,
        capacity=4,
        timing=TimingConfig(0, 0, 0),
        starting_floors=(1, 5),
        served_floors=served,
    )
    requests = generate_up_peak(
        num_floors=8, num_requests=35, duration=80, seed=9, served_floors=served
    )

    batch_log = run_simulation(requests, config, CostBasedDispatcher(), StayIdlePolicy())
    session, _ = _drive_session_to_completion(
        requests, config, CostBasedDispatcher(), StayIdlePolicy()
    )
    assert session.to_event_log() == batch_log


def test_session_to_event_log_before_first_step_is_valid() -> None:
    config = SimulationConfig(num_floors=6, num_elevators=2, starting_floors=(1, 4))
    session = SimulationSession(config, RoundRobinDispatcher(), StayIdlePolicy())
    assert session.tick == 0
    assert session.total_requested == 0
    assert session.total_delivered == 0

    log = session.to_event_log()
    assert len(log.ticks) == 1
    assert log.ticks[0].tick == 0
    assert [e.floor for e in log.ticks[0].elevators] == [1, 4]
    reloaded = EventLog.from_json(log.to_json())
    assert reloaded.to_json() == log.to_json()
    assert reloaded.ticks == log.ticks
    assert reloaded.events == log.events
    assert reloaded.rejected == log.rejected


def test_session_validation_no_peeking_and_serialization() -> None:
    seen_revealed: list[tuple[int, tuple[Request, ...]]] = []

    class _SpyDispatcher(Dispatcher):
        name = "spy"

        def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
            seen_revealed.append((snapshot.tick, snapshot.revealed_requests))
            return 0

    class _SpyIdle(IdlePolicy):
        name = "spy_idle"

        def choose_targets(self, snapshot: SystemSnapshot) -> dict[int, int | None]:
            assert all(r.time == snapshot.tick for r in snapshot.revealed_requests)
            return {}

    config = SimulationConfig(
        num_floors=6,
        num_elevators=2,
        served_floors=(frozenset({1, 2, 3}), frozenset({1, 4, 5, 6})),
    )
    session = SimulationSession(config, _SpyDispatcher(), _SpyIdle())

    res0 = session.step(
        [
            Request(time=0, id="ok-0", source=1, dest=3),
            Request(time=1, id="future-1", source=1, dest=2),  # future -> no-peeking reject
            Request(time=0, id="same-fl", source=2, dest=2),  # source == dest
            Request(time=0, id="oob-src", source=0, dest=2),  # out of range
            Request(time=0, id="oob-dst", source=1, dest=9),  # out of range
            Request(time=0, id="unreach", source=2, dest=5),  # no single car serves 2->5
            Request(time=0, id="ok-0", source=1, dest=2),  # duplicate in same tick
            Request(time=0, id="   ", source=1, dest=2),  # empty id
            {"time": 0, "id": "missing-dest", "source": 1},  # missing field (still claims id)
            (0, "short-tuple", 1),  # wrong tuple length
            12345,  # unsupported type
        ]
    )

    assert session.tick == 1
    assert res0.tick == 0
    assert res0.total_requested == 1
    assert len(res0.rejected) == 10
    reasons = [r.reason for r in res0.rejected]
    assert any("does not match current tick 0" in r for r in reasons)
    assert any("source equals dest" in r for r in reasons)
    assert any("source floor 0 out of range" in r for r in reasons)
    assert any("dest floor 9 out of range" in r for r in reasons)
    assert any("no elevator serves" in r for r in reasons)
    assert any("duplicate passenger id 'ok-0'" in r for r in reasons)
    assert any("empty passenger id" in r for r in reasons)
    assert any("missing field" in r for r in reasons)
    assert any("expected 4 fields" in r for r in reasons)
    assert any("unsupported request type" in r for r in reasons)

    # Dispatcher only saw the single valid request for tick 0.
    assert len(seen_revealed) == 1
    assert seen_revealed[0] == (0, (Request(time=0, id="ok-0", source=1, dest=3),))

    # Next tick: past timestamp and cross-tick duplicate IDs (including structurally rejected id).
    res1 = session.step(
        [
            Request(time=0, id="past-0", source=1, dest=2),
            Request(time=1, id="ok-0", source=1, dest=2),
            Request(time=1, id="missing-dest", source=1, dest=2),
        ]
    )
    assert len(res1.rejected) == 3
    assert "does not match current tick 1" in res1.rejected[0].reason
    assert "duplicate passenger id 'ok-0'" in res1.rejected[1].reason
    assert "duplicate passenger id 'missing-dest'" in res1.rejected[2].reason

    # TickStepResult is frozen and JSON-serializable with all expected keys.
    with pytest.raises(AttributeError):
        res0.total_requested = 999  # type: ignore[misc]

    payload = json.loads(json.dumps(res0.to_dict()))
    assert payload["tick"] == 0
    assert payload["snapshot"]["tick"] == 0
    assert len(payload["events"]) >= 2
    assert len(payload["rejected"]) == 10
    expected_metric_keys = {
        "total_requested",
        "total_delivered",
        "active_waiting",
        "active_riding",
        "missed_pickups",
        "avg_wait",
        "p95_wait",
        "max_wait",
        "avg_total",
        "idle_share",
        "throughput_per_100_ticks",
    }
    assert set(payload["metrics"]) == expected_metric_keys
    assert payload["metrics"]["avg_wait"] is None
    assert payload["metrics"]["p95_wait"] is None
    assert payload["metrics"]["max_wait"] is None
    assert payload["metrics"]["avg_total"] is None


def test_session_fifo_boarding_lifo_alighting_and_capacity_missed_pickups() -> None:
    config = SimulationConfig(
        num_floors=5,
        num_elevators=1,
        capacity=2,
        timing=TimingConfig(1, 1, 1),
    )
    session = SimulationSession(config, RoundRobinDispatcher(), StayIdlePolicy())

    # 3 passengers at floor 1 -> floor 4 with capacity=2: p1, p2 board FIFO, p3 misses pickup.
    # At floor 4, p2 alights before p1 (LIFO).
    results: list[TickStepResult] = []
    results.append(
        session.step(
            [
                Request(time=0, id="p1", source=1, dest=4),
                Request(time=0, id="p2", source=1, dest=4),
                Request(time=0, id="p3", source=1, dest=4),
            ]
        )
    )
    while results[-1].total_delivered < 3:
        results.append(session.step())

    _assert_session_step_invariants(config, results)
    all_events = [ev for r in results for ev in r.events]
    boarded_ids = [ev.passenger_id for ev in all_events if ev.event_type is EventType.BOARDED]
    alighted_ids = [ev.passenger_id for ev in all_events if ev.event_type is EventType.ALIGHTED]
    missed_ids = [ev.passenger_id for ev in all_events if ev.event_type is EventType.MISSED_PICKUP]

    assert boarded_ids == ["p1", "p2", "p3"]
    assert alighted_ids[:2] == ["p2", "p1"]  # LIFO exit for shared destination
    assert alighted_ids[2] == "p3"
    assert missed_ids == ["p3"]
    assert results[-1].missed_pickups == 1


def test_session_invalid_constructor_args() -> None:
    config = SimulationConfig()
    for bad in (0, -5, True, 1.5):
        with pytest.raises(ValueError, match="max_history_ticks"):
            SimulationSession(
                config, RoundRobinDispatcher(), StayIdlePolicy(), max_history_ticks=bad  # type: ignore[arg-type]
            )
        with pytest.raises(ValueError, match="rolling_window"):
            SimulationSession(
                config, RoundRobinDispatcher(), StayIdlePolicy(), rolling_window=bad  # type: ignore[arg-type]
            )


@pytest.mark.parametrize("mode", LIVE_FEED_MODES)
def test_live_feed_modes_and_determinism(mode: str) -> None:
    random.seed(111)
    gen_a = LiveFeedGenerator(num_floors=10, mode=mode, arrival_rate=1.2, seed=42)
    random.seed(999)
    _ = random.random()
    gen_b = LiveFeedGenerator(num_floors=10, mode=mode, arrival_rate=1.2, seed=42)
    gen_neg = LiveFeedGenerator(num_floors=10, mode=mode, arrival_rate=1.2, seed=-42)

    stream_a = [gen_a.next_tick(t) for t in range(400)]
    stream_b = [gen_b.next_tick(t) for t in range(400)]
    stream_neg = [gen_neg.next_tick(t) for t in range(400)]

    assert stream_a == stream_b
    assert stream_a != stream_neg

    flat = [req for batch in stream_a for req in batch]
    assert len(flat) == gen_a.generated_count
    assert 350 <= len(flat) <= 620  # Poisson(1.2) * 400 -> mean 480
    seen_ids: set[str] = set()
    for t, batch in enumerate(stream_a):
        for req in batch:
            assert req.time == t
            assert req.id not in seen_ids
            seen_ids.add(req.id)
            assert 1 <= req.source <= 10
            assert 1 <= req.dest <= 10
            assert req.source != req.dest

    if mode == "random":
        src_counts = Counter(r.source for r in flat)
        dst_counts = Counter(r.dest for r in flat)
        assert set(src_counts) == set(range(1, 11))
        assert set(dst_counts) == set(range(1, 11))
        # No floor should dominate like lobby in up/down peak.
        assert src_counts[1] / len(flat) < 0.25
        assert dst_counts[1] / len(flat) < 0.25
    elif mode == "up_peak":
        lobby_orig = sum(1 for r in flat if r.source == 1)
        assert lobby_orig / len(flat) > 0.75
    elif mode == "down_peak":
        lobby_dest = sum(1 for r in flat if r.dest == 1)
        assert lobby_dest / len(flat) > 0.75
    elif mode == "midday_interfloor":
        hub_trips = sum(1 for r in flat if 5 in (r.source, r.dest))
        assert hub_trips / len(flat) > 0.30


def test_live_feed_rate_and_mode_updates_mid_stream() -> None:
    gen = LiveFeedGenerator(num_floors=10, mode="random", arrival_rate=0.0, seed=7)
    assert gen.mode == "random"
    assert gen.arrival_rate == 0.0
    assert gen.seed == 7
    assert gen.num_floors == 10

    # Zero arrival rate yields zero requests.
    for t in range(50):
        assert gen.next_tick(t) == ()
    assert gen.generated_count == 0

    # Ramp up arrival_rate and switch to up_peak mid-stream.
    gen.set_arrival_rate(1.5)
    gen.set_mode("up_peak")
    assert gen.arrival_rate == 1.5
    assert gen.mode == "up_peak"
    up_reqs = [r for t in range(50, 250) for r in gen.next_tick(t)]
    assert len(up_reqs) > 200
    assert sum(1 for r in up_reqs if r.source == 1) / len(up_reqs) > 0.70

    # Switch to down_peak mid-stream without resetting ID counter.
    count_before = gen.generated_count
    gen.set_mode("down_peak")
    down_reqs = [r for t in range(250, 450) for r in gen.next_tick(t)]
    assert len(down_reqs) > 200
    assert sum(1 for r in down_reqs if r.dest == 1) / len(down_reqs) > 0.70
    assert down_reqs[0].id == f"live-{count_before + 1}"

    # Large arrival_rate (> 709) exercises step-scaled Poisson without math.exp overflow.
    gen.set_arrival_rate(800.0)
    big_batch = gen.next_tick(450)
    assert 650 <= len(big_batch) <= 950

    # Invalid updates raise ValueError and preserve existing state.
    with pytest.raises(ValueError, match="arrival_rate"):
        gen.set_arrival_rate(-0.1)
    with pytest.raises(ValueError, match="arrival_rate"):
        gen.set_arrival_rate(float("inf"))
    with pytest.raises(ValueError, match="Unknown live feed mode"):
        gen.set_mode("invalid_mode")
    assert gen.mode == "down_peak"
    assert gen.arrival_rate == 800.0

    with pytest.raises(ValueError, match="tick"):
        gen.next_tick(-1)


def test_live_feed_served_floors_and_intersected_reachability() -> None:
    served_a = build_banking_served_floors("equal_bands", num_floors=15, num_elevators=4, num_banks=2)
    served_b = build_banking_served_floors(
        "balanced_bands", num_floors=15, num_elevators=4, num_banks=2
    )
    assert served_a is not None and served_b is not None

    cfg_a = SimulationConfig(num_floors=15, num_elevators=4, served_floors=served_a)
    cfg_b = SimulationConfig(num_floors=15, num_elevators=4, served_floors=served_b)

    for mode in LIVE_FEED_MODES:
        gen = LiveFeedGenerator.from_configs(cfg_a, cfg_b, mode=mode, arrival_rate=1.0, seed=13)
        reqs = [r for t in range(150) for r in gen.next_tick(t)]
        assert len(reqs) > 80
        for req in reqs:
            assert any(serves_trip(fs, req.source, req.dest) for fs in served_a)
            assert any(serves_trip(fs, req.source, req.dest) for fs in served_b)

    # Disjoint express configs cannot share any trip.
    disjoint_a = SimulationConfig(num_floors=6, num_elevators=1, served_floors=(frozenset({1, 2, 3}),))
    disjoint_b = SimulationConfig(num_floors=6, num_elevators=1, served_floors=(frozenset({4, 5, 6}),))
    with pytest.raises(ValueError, match="Intersected served_floors"):
        LiveFeedGenerator.from_configs(disjoint_a, disjoint_b)

    # Mismatched num_floors or empty configs raise ValueError.
    with pytest.raises(ValueError, match="at least one"):
        LiveFeedGenerator.from_configs()
    with pytest.raises(ValueError, match="same num_floors"):
        LiveFeedGenerator.from_configs(SimulationConfig(num_floors=6), SimulationConfig(num_floors=8))


def test_synchronized_dual_session_perpetual_feed() -> None:
    served_a = build_banking_served_floors("equal_bands", num_floors=14, num_elevators=4, num_banks=2)
    served_b = build_banking_served_floors(
        "balanced_bands", num_floors=14, num_elevators=4, num_banks=2
    )
    cfg_a = SimulationConfig(num_floors=14, num_elevators=4, capacity=8, served_floors=served_a)
    cfg_b = SimulationConfig(num_floors=14, num_elevators=4, capacity=8, served_floors=served_b)

    feed = LiveFeedGenerator.from_configs(
        cfg_a, cfg_b, mode="up_peak", arrival_rate=0.45, seed=21
    )
    session_a = SimulationSession(
        cfg_a, RoundRobinDispatcher(), StayIdlePolicy(), max_history_ticks=250
    )
    session_b = SimulationSession(
        cfg_b, CostBasedDispatcher(), AdaptiveIdlePolicy(), max_history_ticks=250
    )

    arrivals_a: list[tuple[int, str, int, int]] = []
    arrivals_b: list[tuple[int, str, int, int]] = []
    results_a: list[TickStepResult] = []
    results_b: list[TickStepResult] = []
    floor_diffs = 0

    for t in range(400):
        if t == 200:
            feed.set_mode("midday_interfloor")
        batch = feed.next_tick(t)
        res_a = session_a.step(batch)
        res_b = session_b.step(batch)
        results_a.append(res_a)
        results_b.append(res_b)

        assert res_a.rejected == ()
        assert res_b.rejected == ()
        assert res_a.total_requested == res_b.total_requested == feed.generated_count

        arrivals_a.extend(
            (ev.tick, ev.passenger_id, ev.source or 0, ev.dest or 0)
            for ev in res_a.events
            if ev.event_type is EventType.REQUESTED
        )
        arrivals_b.extend(
            (ev.tick, ev.passenger_id, ev.source or 0, ev.dest or 0)
            for ev in res_b.events
            if ev.event_type is EventType.REQUESTED
        )
        if [e.floor for e in res_a.snapshot.elevators] != [e.floor for e in res_b.snapshot.elevators]:
            floor_diffs += 1

    _assert_session_step_invariants(cfg_a, results_a)
    _assert_session_step_invariants(cfg_b, results_b)
    assert arrivals_a == arrivals_b
    assert len(arrivals_a) > 100
    assert floor_diffs > 0  # independent dispatchers/policies diverged
    assert session_a.total_delivered > 80
    assert session_b.total_delivered > 80


def test_endless_2000_tick_bounded_session_no_starvation_or_unbounded_memory() -> None:
    config = SimulationConfig(num_floors=12, num_elevators=3, capacity=8)
    feed = LiveFeedGenerator(num_floors=12, mode="random", arrival_rate=0.35, seed=101)

    bounded = SimulationSession(
        config,
        CostBasedDispatcher(),
        AdaptiveIdlePolicy(),
        max_history_ticks=200,
    )
    unbounded = SimulationSession(
        config,
        CostBasedDispatcher(),
        AdaptiveIdlePolicy(),
    )

    all_results: list[TickStepResult] = []
    mid_recent_id_count = 0

    for t in range(2000):
        if t == 500:
            feed.set_mode("up_peak")
            feed.set_arrival_rate(0.45)
        elif t == 1000:
            feed.set_mode("down_peak")
            feed.set_arrival_rate(0.40)
        elif t == 1500:
            feed.set_mode("midday_interfloor")
            feed.set_arrival_rate(0.35)

        batch = feed.next_tick(t)
        res_b = bounded.step(batch)
        res_u = unbounded.step(batch)
        all_results.append(res_b)

        # Bounded and unbounded sessions stay in lockstep on simulation state & cumulative counters.
        assert res_b.snapshot == res_u.snapshot
        assert res_b.events == res_u.events
        assert res_b.total_requested == res_u.total_requested
        assert res_b.total_delivered == res_u.total_delivered
        assert res_b.missed_pickups == res_u.missed_pickups
        assert res_b.idle_share == pytest.approx(res_u.idle_share)
        assert res_b.throughput_per_100_ticks == pytest.approx(res_u.throughput_per_100_ticks)

        if t == 205:
            # Verify early eviction regime (0 < base_tick=6 < max_history_ticks=200).
            early_log = bounded.to_event_log()
            assert [snap.tick for snap in early_log.ticks] == list(range(200))
            early_req_pids = {
                ev.passenger_id
                for ev in early_log.events
                if ev.event_type is EventType.REQUESTED
            }
            assert early_req_pids
            assert {ev.passenger_id for ev in early_log.events} == early_req_pids
            assert all(0 <= ev.tick < 200 for ev in early_log.events)

        if t == 600:
            mid_recent_id_count = len(bounded._recent_id_counts)

    # Full invariants hold over the entire 2,000-tick continuous stream.
    _assert_session_step_invariants(config, all_results)

    # Bounded memory: internal history and rolling buffers stayed strictly capped.
    assert bounded.tick == 2000
    assert len(bounded._tick_snapshots) == 200
    assert len(bounded._events_by_tick) == 200
    assert len(bounded._rejected_by_tick) == 200
    assert len(bounded._recent_ids_by_tick) == 200
    assert len(bounded._wait_samples) <= 200
    assert len(bounded._total_samples) <= 200
    assert len(bounded._active_request_ticks) == bounded.active_waiting + bounded.active_riding
    # Evicted old IDs did not accumulate linearly across the 2,000 ticks.
    assert len(bounded._recent_id_counts) < bounded.total_requested // 2
    assert mid_recent_id_count > 0

    # Rolling wait stats are finite and well-ordered.
    last = all_results[-1]
    assert last.avg_wait is not None and last.p95_wait is not None
    assert last.max_wait is not None and last.avg_total is not None
    assert 0.0 <= last.avg_wait <= last.max_wait
    assert 0.0 <= last.p95_wait <= last.max_wait
    assert last.avg_total >= last.avg_wait
    assert 0.0 <= last.idle_share <= 1.0
    assert last.throughput_per_100_ticks > 20.0

    # to_event_log() produces a valid, serializable EventLog rebased to 0..199 without orphans.
    bounded_log = bounded.to_event_log()
    assert len(bounded_log.ticks) == 200
    assert [snap.tick for snap in bounded_log.ticks] == list(range(200))
    for i, snap in enumerate(bounded_log.ticks):
        assert snap.elevators == all_results[1800 + i].snapshot.elevators

    raw_window_events = [ev for res in all_results[1800:] for ev in res.events]
    window_req_pids = {
        ev.passenger_id
        for ev in raw_window_events
        if ev.event_type is EventType.REQUESTED
    }
    raw_all_pids = {ev.passenger_id for ev in raw_window_events}
    # Confirm pre-window orphan events existed in the raw slice and were filtered out.
    assert raw_all_pids - window_req_pids

    expected_rebased_events = tuple(
        PassengerEvent(
            tick=ev.tick - 1800,
            event_type=ev.event_type,
            passenger_id=ev.passenger_id,
            elevator_id=ev.elevator_id,
            floor=ev.floor,
            source=ev.source,
            dest=ev.dest,
        )
        for ev in raw_window_events
        if ev.passenger_id in window_req_pids
    )
    assert bounded_log.events == expected_rebased_events
    assert all(0 <= ev.tick < 200 for ev in bounded_log.events)
    assert {ev.passenger_id for ev in bounded_log.events} == window_req_pids

    reloaded = EventLog.from_json(bounded_log.to_json())
    assert reloaded.to_json() == bounded_log.to_json()
    assert reloaded.ticks == bounded_log.ticks
    assert reloaded.events == bounded_log.events

    summary = compute_summary(bounded_log)
    assert summary.total_ticks == 200
    assert summary.total_passengers > 0
    in_window_boarded = sum(
        1 for ev in bounded_log.events if ev.event_type is EventType.BOARDED
    )
    carried_sum = sum(e.passengers_carried for e in summary.elevators)
    assert carried_sum == in_window_boarded
    assert carried_sum >= summary.total_passengers
    assert summary.wait_time is not None and summary.total_time is not None
    assert summary.wait_time.min >= 0.0
    assert summary.total_time.min >= 0.0

    payload = build_viewer_payload(bounded_log)
    assert payload["event_log"]["ticks"][0]["tick"] == 0
    assert payload["event_log"]["ticks"][-1]["tick"] == 199
    viewer_html = render_viewer_html(bounded_log)
    assert '<script id="elevator-bus-data" type="application/json">' in viewer_html

    # No starvation: high delivery ratio at tick 2,000 and full drain completes promptly.
    assert bounded.total_requested > 600
    assert bounded.total_delivered / bounded.total_requested > 0.95
    drain_ticks = 0
    while bounded.total_delivered < bounded.total_requested:
        bounded.step()
        drain_ticks += 1
        assert drain_ticks < 200
    assert bounded.active_waiting == 0
    assert bounded.active_riding == 0


def test_bounded_session_rejects_duplicate_of_active_and_recent_ids() -> None:
    config = SimulationConfig(num_floors=10, num_elevators=1, timing=TimingConfig(2, 2, 2))
    session = SimulationSession(
        config, RoundRobinDispatcher(), StayIdlePolicy(), max_history_ticks=5
    )

    # Passenger "slow" goes 1 -> 10, taking > 5 ticks so its request tick ages out while active.
    # Include a same-tick duplicate ID to verify intra-tick deduplication on bounded sessions.
    res0 = session.step(
        [
            Request(time=0, id="slow", source=1, dest=10),
            Request(time=0, id="slow", source=1, dest=2),
        ]
    )
    assert len(res0.rejected) == 1
    assert "duplicate passenger id 'slow'" in res0.rejected[0].reason
    for _ in range(7):
        session.step()
    assert "slow" in session._active_request_ticks

    # Even though max_history_ticks=5 has rolled past tick 0, active ID is still rejected.
    dup_active = session.step([Request(time=session.tick, id="slow", source=1, dest=2)])
    assert len(dup_active.rejected) == 1
    assert "duplicate passenger id 'slow'" in dup_active.rejected[0].reason

    # Drain until "slow" alights, then check it is still rejected while its ALIGHTED event
    # remains in the 5-tick window.
    while session.total_delivered < 1:
        session.step()
    dup_recent = session.step([Request(time=session.tick, id="slow", source=1, dest=2)])
    assert len(dup_recent.rejected) == 1
    assert "duplicate passenger id 'slow'" in dup_recent.rejected[0].reason

    # Advance past the 5-tick window so "slow" is evicted from bounded ID tracking.
    for _ in range(5):
        session.step()
    assert "slow" not in session._recent_id_counts


def test_rolling_window_eviction_accuracy() -> None:
    config = SimulationConfig(num_floors=6, num_elevators=1, timing=TimingConfig(0, 0, 0))
    session = SimulationSession(
        config, RoundRobinDispatcher(), StayIdlePolicy(), max_history_ticks=50, rolling_window=2
    )
    # First passenger starts far from elevator (floor 6 -> 5): wait = 5 ticks, total = 6 ticks.
    session.step([Request(time=0, id="far", source=6, dest=5)])
    while session.total_delivered < 1:
        session.step()
    res_after_far = session.step()
    assert res_after_far.avg_wait == pytest.approx(5.0)
    assert res_after_far.max_wait == pytest.approx(5.0)
    assert res_after_far.avg_total == pytest.approx(6.0)

    # Next two passengers start right at elevator's current floor (5 -> 4, then 4 -> 5):
    # each has wait = 0, total = 1. With rolling_window=2, "far" is evicted cleanly.
    session.step([Request(time=session.tick, id="near1", source=5, dest=4)])
    while session.total_delivered < 2:
        session.step()
    session.step([Request(time=session.tick, id="near2", source=4, dest=5)])
    res_final = session.step()
    while res_final.total_delivered < 3:
        res_final = session.step()

    assert res_final.avg_wait == pytest.approx(0.0)
    assert res_final.p95_wait == pytest.approx(0.0)
    assert res_final.max_wait == pytest.approx(0.0)
    assert res_final.avg_total == pytest.approx(1.0)


def test_live_feed_weights_intersect_kwarg_and_error_guards() -> None:
    # Direct intersect_served_floors kwarg and floor_weights exclusion.
    gen = LiveFeedGenerator(
        num_floors=6,
        mode="random",
        arrival_rate=2.0,
        seed=5,
        served_floors=(frozenset({1, 2, 3, 4}), frozenset({1, 4, 5, 6})),
        intersect_served_floors=(frozenset({1, 2, 3}), frozenset({1, 5, 6})),
        floor_weights={3: 0.0},
    )
    assert 4 not in gen.reachable_floors[1]
    reqs = [r for t in range(80) for r in gen.next_tick(t)]
    assert len(reqs) > 80
    for r in reqs:
        assert r.source != 3 and r.dest != 3
        assert r.source != 4 and r.dest != 4

    # No-lobby served_floors allows random mode, rejects switching to up_peak, and preserves mode.
    no_lobby = LiveFeedGenerator(
        num_floors=5,
        mode="random",
        served_floors=(frozenset({2, 3, 4}),),
    )
    with pytest.raises(ValueError, match="Lobby floor 1"):
        no_lobby.set_mode("up_peak")
    assert no_lobby.mode == "random"

    # Invalid midday shares and non-SimulationConfig in from_configs raise cleanly.
    with pytest.raises(ValueError, match="must be <= 1.0"):
        LiveFeedGenerator(num_floors=6, midday_hub_share=0.7, midday_lobby_share=0.5)
    with pytest.raises(TypeError, match="SimulationConfig"):
        LiveFeedGenerator.from_configs("not-a-config")  # type: ignore[arg-type]


def test_session_resets_reused_dispatcher_and_idle_policy() -> None:
    config = SimulationConfig(num_floors=8, num_elevators=2)
    dispatcher = RoundRobinDispatcher()
    idle_policy = AdaptiveIdlePolicy(idle_cooldown_ticks=0, deadband_floors=0)
    # Requests spaced with an idle gap so AdaptiveIdlePolicy repositions based on learned demand.
    requests = [
        Request(time=0, id="r1", source=8, dest=1),
        Request(time=25, id="r2", source=8, dest=1),
        Request(time=50, id="r3", source=8, dest=1),
    ]

    sess1, _ = _drive_session_to_completion(requests, config, dispatcher, idle_policy)
    for _ in range(5):
        sess1.step()
    sess2, _ = _drive_session_to_completion(requests, config, dispatcher, idle_policy)
    for _ in range(5):
        sess2.step()
    assert sess1.to_event_log() == sess2.to_event_log()


def test_incremental_wait_stats_and_batch_compute_metrics_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Batch run_simulation disables per-tick wait sorting; live session maintains sorted waits incrementally."""
    from collections import deque
    import elevator_bus.engine as engine_mod
    from elevator_bus.workloads import generate_workload

    config = SimulationConfig(num_floors=12, num_elevators=3, capacity=4)
    reqs = generate_workload("up_peak", num_floors=12, num_requests=60, duration=40, seed=11)

    # 1. Batch run_simulation must not call built-in sorted() OR _record_wait() per tick.
    sort_calls = 0
    record_wait_calls = 0
    real_sorted = sorted
    real_record_wait = SimulationSession._record_wait

    def _counting_sorted(*args: Any, **kwargs: Any) -> Any:
        nonlocal sort_calls
        sort_calls += 1
        return real_sorted(*args, **kwargs)

    def _counting_record_wait(self: SimulationSession, wait_ticks: int) -> None:
        nonlocal record_wait_calls
        record_wait_calls += 1
        real_record_wait(self, wait_ticks)

    monkeypatch.setattr(engine_mod, "sorted", _counting_sorted, raising=False)
    monkeypatch.setattr(SimulationSession, "_record_wait", _counting_record_wait)
    batch_log = run_simulation(reqs, config, RoundRobinDispatcher(), StayIdlePolicy())
    assert sort_calls == 0
    assert record_wait_calls == 0

    # 2. Live SimulationSession with compute_metrics=True avoids calling sorted() per tick
    #    while maintaining exact incremental _sorted_waits across evictions.
    session = SimulationSession(
        config,
        RoundRobinDispatcher(),
        StayIdlePolicy(),
        max_history_ticks=40,
        rolling_window=8,
        compute_metrics=True,
    )
    reqs_by_tick: dict[int, list[Request]] = {}
    for r in reqs:
        reqs_by_tick.setdefault(r.time, []).append(r)

    last_res = None
    while session.total_delivered < len(reqs):
        last_res = session.step(reqs_by_tick.get(session.tick, ()))
        assert session._sorted_waits == real_sorted(session._wait_samples)
        if session._wait_samples:
            assert last_res.max_wait == pytest.approx(float(max(session._wait_samples)))
            assert last_res.avg_wait == pytest.approx(
                sum(session._wait_samples) / len(session._wait_samples)
            )
    assert sort_calls == 0
    assert last_res is not None and last_res.p95_wait is not None

    # 3. compute_metrics=False skips wait/total tracking and yields identical EventLog.
    sess_no_metrics = SimulationSession(
        config, RoundRobinDispatcher(), StayIdlePolicy(), compute_metrics=False
    )
    while sess_no_metrics.total_delivered < len(reqs):
        res = sess_no_metrics.step(reqs_by_tick.get(sess_no_metrics.tick, ()))
        assert res.avg_wait is None and res.p95_wait is None and res.max_wait is None
    assert sess_no_metrics._wait_samples == deque()
    assert sess_no_metrics._sorted_waits == []
    assert sess_no_metrics.to_event_log().to_dict() == batch_log.to_dict()

    with pytest.raises(ValueError, match="compute_metrics"):
        SimulationSession(
            config, RoundRobinDispatcher(), StayIdlePolicy(), compute_metrics="no"  # type: ignore[arg-type]
        )


def test_live_feed_arrival_rate_upper_bound() -> None:
    """Absurd arrival_rate values raise ValueError immediately instead of hanging in Poisson sampling."""
    import random
    from elevator_bus.workloads import MAX_LIVE_ARRIVAL_RATE, _sample_poisson

    with pytest.raises(ValueError, match="arrival_rate"):
        LiveFeedGenerator(num_floors=10, arrival_rate=1e20)

    with pytest.raises(ValueError, match="arrival_rate"):
        LiveFeedGenerator(num_floors=10, arrival_rate=MAX_LIVE_ARRIVAL_RATE + 0.1)

    gen = LiveFeedGenerator(num_floors=10, arrival_rate=10.0, seed=3)
    with pytest.raises(ValueError, match="arrival_rate"):
        gen.set_arrival_rate(1e20)
    assert gen.arrival_rate == 10.0

    # Boundary value at MAX_LIVE_ARRIVAL_RATE succeeds cleanly without hanging.
    gen.set_arrival_rate(MAX_LIVE_ARRIVAL_RATE)
    assert gen.arrival_rate == MAX_LIVE_ARRIVAL_RATE
    batch = gen.next_tick(0)
    assert len(batch) > 0

    with pytest.raises(ValueError, match="lam"):
        _sample_poisson(random.Random(0), 1e20)


