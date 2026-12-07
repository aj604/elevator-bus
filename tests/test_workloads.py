"""Seam 1 tests for deterministic seeded workload generators."""

from __future__ import annotations

import math
import random
from collections import Counter
from collections.abc import Iterable, Sequence

import pytest

from elevator_bus import (
    WORKLOAD_GENERATORS,
    Direction,
    Request,
    compute_summary,
    generate_down_peak,
    generate_midday_interfloor,
    generate_tall_building_stress,
    generate_up_peak,
    generate_workload,
    list_workload_regimes,
    serves_trip,
    simulate,
)
from tests.test_engine import assert_log_invariants


def _assert_valid_request_list(
    requests: list[Request],
    *,
    expected_count: int,
    num_floors: int,
    duration: int,
    served_floors: Sequence[Iterable[int]] | None = None,
) -> None:
    assert len(requests) == expected_count
    seen_ids: set[str] = set()
    prev_time = 0
    served_sets = (
        tuple(frozenset(fs) for fs in served_floors) if served_floors is not None else None
    )

    for req in requests:
        assert isinstance(req, Request)
        assert isinstance(req.time, int) and not isinstance(req.time, bool)
        assert 0 <= req.time <= duration
        assert req.time >= prev_time
        prev_time = req.time

        assert isinstance(req.id, str) and req.id.strip() != ""
        assert req.id not in seen_ids
        seen_ids.add(req.id)

        assert isinstance(req.source, int) and 1 <= req.source <= num_floors
        assert isinstance(req.dest, int) and 1 <= req.dest <= num_floors
        assert req.source != req.dest

        if served_sets is not None:
            assert any(serves_trip(fs, req.source, req.dest) for fs in served_sets)


def test_registry_lists_all_four_regimes() -> None:
    regimes = list_workload_regimes()
    assert set(regimes) == {
        "up_peak",
        "down_peak",
        "midday_interfloor",
        "tall_building_stress",
    }
    assert tuple(WORKLOAD_GENERATORS) == regimes
    with pytest.raises(ValueError, match="Unknown workload regime"):
        generate_workload("nonexistent_regime")


@pytest.mark.parametrize(
    "regime",
    ["up_peak", "down_peak", "midday_interfloor", "tall_building_stress"],
)
def test_determinism_and_seed_independence(regime: str) -> None:
    num_floors = 40 if regime == "tall_building_stress" else 12
    # Mutate global RNG between calls to prove generators use isolated Random instances.
    random.seed(999)
    run_a = generate_workload(
        regime,
        num_floors=num_floors,
        num_requests=60,
        duration=200,
        seed=42,
    )
    random.seed(12345)
    _ = random.random()
    run_b = generate_workload(
        regime,
        num_floors=num_floors,
        num_requests=60,
        duration=200,
        seed=42,
    )
    run_other_seed = generate_workload(
        regime,
        num_floors=num_floors,
        num_requests=60,
        duration=200,
        seed=43,
    )

    assert run_a == run_b
    assert run_a != run_other_seed
    _assert_valid_request_list(run_a, expected_count=60, num_floors=num_floors, duration=200)
    _assert_valid_request_list(
        run_other_seed, expected_count=60, num_floors=num_floors, duration=200
    )


def test_up_peak_regime_characteristics_and_floor_weights() -> None:
    requests = generate_up_peak(num_floors=15, num_requests=500, duration=300, seed=7)
    _assert_valid_request_list(requests, expected_count=500, num_floors=15, duration=300)

    lobby_origins = sum(1 for r in requests if r.source == 1)
    assert lobby_origins / len(requests) >= 0.78
    up_trips = sum(1 for r in requests if r.direction is Direction.UP)
    assert up_trips / len(requests) >= 0.78

    pure = generate_up_peak(
        num_floors=10,
        num_requests=200,
        duration=100,
        seed=11,
        lobby_share=1.0,
        floor_weights={10: 8.0, 2: 0.0},
    )
    assert all(r.source == 1 for r in pure)
    assert all(r.dest != 2 for r in pure)
    dest_counts = Counter(r.dest for r in pure)
    avg_other = sum(dest_counts[f] for f in range(3, 10)) / 7.0
    assert dest_counts[10] > avg_other * 3.0


def test_down_peak_regime_characteristics_and_floor_weights() -> None:
    requests = generate_down_peak(num_floors=15, num_requests=500, duration=300, seed=9)
    _assert_valid_request_list(requests, expected_count=500, num_floors=15, duration=300)

    lobby_dests = sum(1 for r in requests if r.dest == 1)
    assert lobby_dests / len(requests) >= 0.78
    down_trips = sum(1 for r in requests if r.direction is Direction.DOWN)
    assert down_trips / len(requests) >= 0.78

    pure = generate_down_peak(
        num_floors=10,
        num_requests=200,
        duration=100,
        seed=13,
        lobby_share=1.0,
        floor_weights={9: 8.0, 3: 0.0},
    )
    assert all(r.dest == 1 for r in pure)
    assert all(r.source != 3 for r in pure)
    src_counts = Counter(r.source for r in pure)
    avg_other = sum(src_counts[f] for f in range(2, 11) if f not in (3, 9)) / 7.0
    assert src_counts[9] > avg_other * 3.0


def test_midday_interfloor_hub_weights_and_mixed_directions() -> None:
    # Default hub (floor 6 on a 12-floor building) gets clearly elevated traffic.
    default_reqs = generate_midday_interfloor(
        num_floors=12, num_requests=600, duration=400, seed=5
    )
    _assert_valid_request_list(default_reqs, expected_count=600, num_floors=12, duration=400)

    up_count = sum(1 for r in default_reqs if r.direction is Direction.UP)
    down_count = sum(1 for r in default_reqs if r.direction is Direction.DOWN)
    assert 0.35 <= up_count / len(default_reqs) <= 0.65
    assert 0.35 <= down_count / len(default_reqs) <= 0.65

    interfloor_count = sum(1 for r in default_reqs if r.source != 1 and r.dest != 1)
    assert interfloor_count / len(default_reqs) >= 0.60

    touches = Counter()
    for r in default_reqs:
        touches[r.source] += 1
        touches[r.dest] += 1
    avg_non_hub = sum(touches[f] for f in range(2, 13) if f != 6) / 10.0
    assert touches[6] > avg_non_hub * 2.5

    # Custom weighted hubs: cafeteria on floor 4 (3x) and conference floor 9 (1x).
    weighted_reqs = generate_midday_interfloor(
        num_floors=12,
        num_requests=800,
        duration=400,
        seed=21,
        hub_weights={4: 3.0, 9: 1.0},
        hub_share=0.60,
        lobby_share=0.15,
    )
    hub_4_trips = sum(1 for r in weighted_reqs if 4 in (r.source, r.dest))
    hub_9_trips = sum(1 for r in weighted_reqs if 9 in (r.source, r.dest))
    ordinary_avg = (
        sum(
            sum(1 for r in weighted_reqs if f in (r.source, r.dest))
            for f in range(2, 13)
            if f not in (4, 9)
        )
        / 9.0
    )
    assert hub_4_trips > hub_9_trips * 1.8
    assert hub_9_trips > ordinary_avg * 1.5

    # Empty hub_weights disables hub concentration cleanly.
    no_hub_reqs = generate_midday_interfloor(
        num_floors=10,
        num_requests=200,
        duration=200,
        seed=3,
        hub_weights={},
    )
    _assert_valid_request_list(no_hub_reqs, expected_count=200, num_floors=10, duration=200)


def test_tall_building_stress_compatible_across_equal_balanced_and_unbanded_banks() -> None:
    # 60-floor stress workload generated WITHOUT specifying served_floors must run
    # with zero rejected rows under equal bands, RTT-balanced-style bands, and unbanded.
    num_floors = 60
    requests = generate_tall_building_stress(
        num_floors=num_floors,
        num_requests=120,
        duration=300,
        seed=17,
    )
    _assert_valid_request_list(requests, expected_count=120, num_floors=num_floors, duration=300)
    assert all(r.source == 1 or r.dest == 1 for r in requests)
    assert sum(1 for r in requests if r.source == 1) / len(requests) >= 0.72
    # Spans lower, middle, and upper floors.
    upper_floors = {r.dest if r.source == 1 else r.source for r in requests}
    assert any(f <= 15 for f in upper_floors)
    assert any(20 <= f <= 40 for f in upper_floors)
    assert any(f >= 45 for f in upper_floors)

    equal_banks = [
        frozenset({1, *range(2, 17)}),
        frozenset({1, *range(17, 32)}),
        frozenset({1, *range(32, 47)}),
        frozenset({1, *range(47, 61)}),
    ]
    balanced_style_banks = [
        frozenset({1, *range(2, 23)}),
        frozenset({1, *range(23, 39)}),
        frozenset({1, *range(39, 51)}),
        frozenset({1, *range(51, 61)}),
    ]

    for served_floors in (equal_banks, balanced_style_banks, None):
        log = simulate(
            requests,
            num_floors=num_floors,
            num_elevators=4,
            capacity=10,
            served_floors=served_floors,
        )
        assert log.rejected == ()
        assert_log_invariants(log)
        summary = compute_summary(log)
        assert summary.total_passengers == len(requests)


def test_tall_building_stress_100_floors_and_interfloor_with_express_banks() -> None:
    banks_100 = [
        frozenset({1, *range(2, 41)}),
        frozenset({1, *range(41, 73)}),
        frozenset({1, *range(73, 101)}),
    ]
    requests = generate_tall_building_stress(
        num_floors=100,
        num_requests=90,
        duration=250,
        seed=101,
        interfloor_share=0.25,
        served_floors=banks_100,
    )
    _assert_valid_request_list(
        requests,
        expected_count=90,
        num_floors=100,
        duration=250,
        served_floors=banks_100,
    )
    assert any(r.source != 1 and r.dest != 1 for r in requests)

    log = simulate(
        requests,
        num_floors=100,
        num_elevators=3,
        capacity=12,
        served_floors=banks_100,
    )
    assert log.rejected == ()
    assert_log_invariants(log)


@pytest.mark.parametrize(
    "regime",
    ["up_peak", "down_peak", "midday_interfloor", "tall_building_stress"],
)
def test_seam1_invariants_across_all_regimes_and_express_served_floors(regime: str) -> None:
    served_floors = [
        frozenset({1, 2, 3, 4, 5, 6}),
        frozenset({1, 7, 8, 9, 10, 11, 12}),
        frozenset(range(1, 13)),
    ]
    requests = generate_workload(
        regime,
        num_floors=12,
        num_requests=60,
        duration=150,
        seed=31,
        served_floors=served_floors[:2],  # strict disjoint express banks (except lobby)
    )
    _assert_valid_request_list(
        requests,
        expected_count=60,
        num_floors=12,
        duration=150,
        served_floors=served_floors[:2],
    )

    # Verify with strict express banks under default 2t+n*t dwell.
    log_express = simulate(
        requests,
        num_floors=12,
        num_elevators=2,
        capacity=6,
        served_floors=served_floors[:2],
    )
    assert log_express.rejected == ()
    assert_log_invariants(log_express)

    # Verify with 0-dwell model on unbanded building.
    unbanded_reqs = generate_workload(
        regime,
        num_floors=12,
        num_requests=45,
        duration=120,
        seed=32,
    )
    log_zero_dwell = simulate(
        unbanded_reqs,
        num_floors=12,
        num_elevators=3,
        capacity=6,
        door_open_ticks=0,
        transfer_ticks_per_passenger=0,
        door_close_ticks=0,
    )
    assert log_zero_dwell.rejected == ()
    assert_log_invariants(log_zero_dwell)


@pytest.mark.parametrize(
    "regime",
    ["up_peak", "down_peak", "midday_interfloor", "tall_building_stress"],
)
def test_boundary_cases_zero_requests_zero_duration_two_floors(regime: str) -> None:
    assert generate_workload(regime, num_requests=0, seed=0) == []

    instant = generate_workload(regime, num_floors=6, num_requests=15, duration=0, seed=4)
    _assert_valid_request_list(instant, expected_count=15, num_floors=6, duration=0)
    assert all(r.time == 0 for r in instant)

    two_floor = generate_workload(regime, num_floors=2, num_requests=20, duration=30, seed=8)
    _assert_valid_request_list(two_floor, expected_count=20, num_floors=2, duration=30)
    log = simulate(two_floor, num_floors=2, num_elevators=1, capacity=4)
    assert log.rejected == ()
    assert_log_invariants(log)


def test_midday_non_lobby_shuttle_and_two_floor_express_banks() -> None:
    shuttle = [frozenset({5, 6, 7, 8})]
    reqs = generate_midday_interfloor(
        num_floors=10,
        num_requests=40,
        duration=80,
        seed=12,
        served_floors=shuttle,
    )
    _assert_valid_request_list(
        reqs, expected_count=40, num_floors=10, duration=80, served_floors=shuttle
    )
    log = simulate(reqs, num_floors=10, num_elevators=1, capacity=6, served_floors=shuttle)
    assert log.rejected == ()
    assert_log_invariants(log)

    # Express banks with only one upper floor each (no non-lobby inter-floor pairs).
    narrow_banks = [frozenset({1, 2}), frozenset({1, 3})]
    reqs_narrow = generate_midday_interfloor(
        num_floors=3,
        num_requests=30,
        duration=50,
        seed=19,
        served_floors=narrow_banks,
    )
    _assert_valid_request_list(
        reqs_narrow, expected_count=30, num_floors=3, duration=50, served_floors=narrow_banks
    )


def test_validation_errors_fail_fast() -> None:
    with pytest.raises(ValueError, match="num_floors"):
        generate_up_peak(num_floors=1)
    with pytest.raises(ValueError, match="num_requests"):
        generate_up_peak(num_requests=-1)
    with pytest.raises(ValueError, match="duration"):
        generate_down_peak(duration=-5)
    with pytest.raises(ValueError, match="seed"):
        generate_up_peak(seed=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="lobby_share"):
        generate_up_peak(lobby_share=1.5)
    with pytest.raises(ValueError, match="lobby_share"):
        generate_down_peak(lobby_share=math.nan)
    with pytest.raises(ValueError, match="id_prefix"):
        generate_up_peak(id_prefix="   ")
    with pytest.raises(ValueError, match="hub_share"):
        generate_midday_interfloor(hub_share=0.7, lobby_share=0.4)
    with pytest.raises(ValueError, match="burst_waves"):
        generate_tall_building_stress(burst_waves=0)
    with pytest.raises(ValueError, match="out of range"):
        generate_up_peak(num_floors=5, floor_weights={6: 1.0})
    with pytest.raises(ValueError, match="non-negative"):
        generate_midday_interfloor(num_floors=5, hub_weights={3: -1.0})
    with pytest.raises(ValueError, match="served_floors"):
        generate_up_peak(num_floors=5, served_floors=[])
    with pytest.raises(ValueError, match="fewer than 2 floors"):
        generate_up_peak(num_floors=5, served_floors=[{1}, {2}])
    with pytest.raises(ValueError, match="Lobby floor 1"):
        generate_up_peak(num_floors=5, served_floors=[{2, 3, 4}])
    with pytest.raises(ValueError, match="lobby floor 1"):
        generate_down_peak(num_floors=5, served_floors=[{2, 3, 4}])
    with pytest.raises(ValueError, match="hub_weights"):
        generate_midday_interfloor(
            num_floors=6, hub_weights={5: 2.0}, served_floors=[{1, 2, 3}]
        )
    with pytest.raises(ValueError, match="interfloor_share"):
        generate_tall_building_stress(
            num_floors=2, interfloor_share=0.2, num_requests=0
        )


@pytest.mark.parametrize(
    "regime",
    ["up_peak", "down_peak", "midday_interfloor", "tall_building_stress"],
)
def test_negative_and_positive_seeds_produce_distinct_workloads(regime: str) -> None:
    pos = generate_workload(regime, num_floors=12, num_requests=100, duration=300, seed=17)
    neg = generate_workload(regime, num_floors=12, num_requests=100, duration=300, seed=-17)
    neg_repeat = generate_workload(
        regime, num_floors=12, num_requests=100, duration=300, seed=-17
    )
    zero = generate_workload(regime, num_floors=12, num_requests=100, duration=300, seed=0)
    minus_one = generate_workload(regime, num_floors=12, num_requests=100, duration=300, seed=-1)
    plus_one = generate_workload(regime, num_floors=12, num_requests=100, duration=300, seed=1)

    assert neg == neg_repeat
    assert pos != neg
    assert len({tuple(pos), tuple(neg), tuple(zero), tuple(minus_one), tuple(plus_one)}) == 5


def test_midday_interfloor_hub_branch_preserves_lobby_share() -> None:
    # Unbanded 4-floor building with hub_share=1, lobby_share=0 must not touch Floor 1.
    zero_lobby = generate_midday_interfloor(
        num_floors=4,
        num_requests=2000,
        duration=400,
        seed=17,
        hub_weights={2: 1.0},
        hub_share=1.0,
        lobby_share=0.0,
    )
    assert all(r.source != 1 and r.dest != 1 for r in zero_lobby)
    assert all(2 in (r.source, r.dest) for r in zero_lobby)

    # Non-zero lobby_share should closely match the configured proportion without hub inflation.
    mixed = generate_midday_interfloor(
        num_floors=6,
        num_requests=2000,
        duration=400,
        seed=23,
        hub_weights={3: 1.0},
        hub_share=0.60,
        lobby_share=0.20,
    )
    lobby_touches = sum(1 for r in mixed if 1 in (r.source, r.dest))
    assert 0.16 <= lobby_touches / len(mixed) <= 0.24


def test_weight_normalization_handles_extreme_scales() -> None:
    # Extreme large weights (1e308) must not overflow in any regime, even with partial floor_weights.
    for regime, weight_kwarg in (
        ("up_peak", "floor_weights"),
        ("down_peak", "floor_weights"),
        ("midday_interfloor", "hub_weights"),
        ("tall_building_stress", "floor_weights"),
    ):
        partial_huge = generate_workload(
            regime,
            num_floors=3,
            num_requests=200,
            duration=100,
            seed=7,
            **{weight_kwarg: {2: 1e308, 3: 1e308}},
        )
        _assert_valid_request_list(partial_huge, expected_count=200, num_floors=3, duration=100)

        # Scaling all specified weights identically must be completely scale-invariant.
        floors = (2, 3) if weight_kwarg == "hub_weights" else (1, 2, 3)
        reqs_unit = generate_workload(
            regime,
            num_floors=3,
            num_requests=200,
            duration=100,
            seed=7,
            **{weight_kwarg: {f: 1.0 for f in floors}},
        )
        reqs_huge = generate_workload(
            regime,
            num_floors=3,
            num_requests=200,
            duration=100,
            seed=7,
            **{weight_kwarg: {f: 1e308 for f in floors}},
        )
        reqs_tiny = generate_workload(
            regime,
            num_floors=3,
            num_requests=200,
            duration=100,
            seed=7,
            **{weight_kwarg: {f: 5e-324 for f in floors}},
        )
        assert reqs_huge == reqs_unit
        assert reqs_tiny == reqs_unit

    # Subnormal equal weights must remain unbiased (~50/50, not ~25/75).
    sample = generate_up_peak(
        num_floors=3,
        num_requests=2000,
        duration=100,
        seed=19,
        lobby_share=1.0,
        floor_weights={2: 5e-324, 3: 5e-324},
    )
    floor_2_share = sum(1 for r in sample if r.dest == 2) / len(sample)
    assert 0.45 <= floor_2_share <= 0.55
