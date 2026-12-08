"""Tests for compute_balanced_bands, nearest_car, and zone_based dispatchers."""

from __future__ import annotations

import math
import subprocess
import sys
from pathlib import Path

import pytest

from elevator_bus import (
    Direction,
    DoorState,
    ElevatorSnapshot,
    EventType,
    NearestCarDispatcher,
    PassengerSnapshot,
    Request,
    SimulationConfig,
    SystemSnapshot,
    TimingConfig,
    ZoneBasedDispatcher,
    compute_balanced_bands,
    create_dispatcher,
    generate_down_peak,
    generate_midday_interfloor,
    generate_tall_building_stress,
    generate_up_peak,
    list_dispatchers,
    simulate,
)
from elevator_bus.cli import build_parser, main as cli_main
from elevator_bus.spatial import _reconstruct_band_bounds, _up_peak_rtt
from tests.test_engine import assert_log_invariants


def _assigned_map(log) -> dict[str, int]:
    return {
        ev.passenger_id: ev.elevator_id
        for ev in log.events
        if ev.event_type is EventType.ASSIGNED and ev.elevator_id is not None
    }


def _make_elevator(
    eid: int,
    floor: int,
    *,
    direction: Direction = Direction.IDLE,
    door_state: DoorState = DoorState.IDLE,
    served_floors: frozenset[int] | None = None,
    num_floors: int = 10,
    capacity: int = 8,
    onboard: tuple[PassengerSnapshot, ...] = (),
    waiting: tuple[PassengerSnapshot, ...] = (),
    idle_target: int | None = None,
) -> ElevatorSnapshot:
    return ElevatorSnapshot(
        id=eid,
        floor=floor,
        direction=direction,
        door_state=door_state,
        phase_ticks_remaining=0,
        capacity=capacity,
        served_floors=served_floors or frozenset(range(1, num_floors + 1)),
        onboard=onboard,
        waiting=waiting,
        idle_target=idle_target,
        idle_since_tick=0 if not onboard and not waiting else None,
    )


def _make_snapshot(
    elevators: tuple[ElevatorSnapshot, ...],
    *,
    num_floors: int = 10,
    tick: int = 0,
    timing: TimingConfig | None = None,
) -> SystemSnapshot:
    return SystemSnapshot(
        tick=tick,
        num_floors=num_floors,
        timing=timing or TimingConfig(),
        elevators=elevators,
        revealed_requests=(),
    )


def _assert_valid_band_partition(
    bands: tuple[frozenset[int], ...],
    num_floors: int,
    num_banks: int,
) -> list[tuple[int, int]]:
    assert len(bands) == num_banks
    expected_next = 2
    ranges: list[tuple[int, int]] = []
    seen_non_lobby: set[int] = set()
    for band in bands:
        assert 1 in band
        non_lobby = sorted(band - {1})
        assert non_lobby, "Every bank must serve at least one non-lobby floor"
        lo, hi = non_lobby[0], non_lobby[-1]
        assert non_lobby == list(range(lo, hi + 1)), "Bank floors must be contiguous"
        assert lo == expected_next, f"Expected next bank to start at {expected_next}, got {lo}"
        expected_next = hi + 1
        assert seen_non_lobby.isdisjoint(non_lobby)
        seen_non_lobby.update(non_lobby)
        ranges.append((lo, hi))
    assert seen_non_lobby == set(range(2, num_floors + 1))
    return ranges


def _band_load(
    band: frozenset[int],
    cars: int,
    *,
    num_floors: int,
    floor_weights: dict[int, float] | None = None,
    capacity: int = 8,
    timing: TimingConfig | None = None,
    car_load_factor: float = 0.8,
) -> float:
    non_lobby = sorted(band - {1})
    lo, hi = non_lobby[0], non_lobby[-1]
    weights = [0.0] + [1.0] * num_floors
    if floor_weights:
        for fl, w in floor_weights.items():
            weights[fl] = w
    demand = sum(weights[f] for f in range(lo, hi + 1))
    if demand == 0.0:
        return 0.0
    rtt = _up_peak_rtt(
        lo,
        hi,
        weights,
        demand=demand,
        passengers_per_trip=max(1.0, capacity * car_load_factor),
        timing=timing or TimingConfig(),
    )
    return demand * rtt / cars


# ---------------------------------------------------------------------------
# compute_balanced_bands tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("num_floors", "num_banks"),
    [
        (2, 1),
        (3, 2),
        (4, 2),
        (4, 3),
        (5, 2),
        (10, 1),
        (10, 2),
        (10, 3),
        (40, 2),
        (40, 3),
        (40, 4),
        (60, 4),
        (100, 3),
        (100, 4),
        (100, 5),
    ],
)
def test_compute_balanced_bands_valid_contiguous_partition(
    num_floors: int,
    num_banks: int,
) -> None:
    bands = compute_balanced_bands(num_floors, num_banks)
    _assert_valid_band_partition(bands, num_floors, num_banks)


@pytest.mark.parametrize(
    ("num_floors", "num_banks"),
    [
        (40, 2),
        (40, 3),
        (40, 4),
        (60, 4),
        (80, 4),
        (100, 4),
        (100, 5),
    ],
)
def test_compute_balanced_bands_tall_buildings_strictly_more_floors_in_lower_banks(
    num_floors: int,
    num_banks: int,
) -> None:
    bands = compute_balanced_bands(num_floors, num_banks)
    sizes = [len(b) - 1 for b in bands]
    for lower_sz, upper_sz in zip(sizes, sizes[1:]):
        assert lower_sz > upper_sz, f"Expected strictly decreasing sizes, got {sizes}"

    # Verify load balance is strictly better (smaller max/min load ratio) than equal splits.
    balanced_loads = [
        _band_load(b, 1, num_floors=num_floors) for b in bands
    ]
    base, extra = divmod(num_floors - 1, num_banks)
    equal_bands = []
    lo = 2
    for z in range(num_banks):
        sz = base + (1 if z < extra else 0)
        equal_bands.append(frozenset((1, *range(lo, lo + sz))))
        lo += sz
    equal_loads = [_band_load(b, 1, num_floors=num_floors) for b in equal_bands]

    assert max(balanced_loads) < max(equal_loads)
    assert max(balanced_loads) / min(balanced_loads) < max(equal_loads) / min(equal_loads)
    assert max(balanced_loads) / min(balanced_loads) < 1.15


def test_compute_balanced_bands_tiny_buildings_monotonic() -> None:
    bands_3_2 = compute_balanced_bands(3, 2)
    assert bands_3_2 == (frozenset({1, 2}), frozenset({1, 3}))

    bands_4_2 = compute_balanced_bands(4, 2)
    assert [len(b) - 1 for b in bands_4_2] == [2, 1]

    bands_5_2 = compute_balanced_bands(5, 2)
    sizes_5_2 = [len(b) - 1 for b in bands_5_2]
    assert sizes_5_2[0] >= sizes_5_2[1]


def test_compute_balanced_bands_cars_per_bank_and_scaling() -> None:
    uniform_1 = compute_balanced_bands(40, 3, cars_per_bank=[1, 1, 1])
    uniform_4 = compute_balanced_bands(40, 3, cars_per_bank=[4, 4, 4])
    assert uniform_1 == uniform_4

    # Giving the upper bank 3x as many cars as the lower bank shifts floors upward.
    equal_cars = compute_balanced_bands(40, 2, cars_per_bank=[1, 1])
    heavy_upper_cars = compute_balanced_bands(40, 2, cars_per_bank=[1, 3])
    _assert_valid_band_partition(heavy_upper_cars, 40, 2)
    assert len(heavy_upper_cars[1]) > len(equal_cars[1])
    assert len(heavy_upper_cars[1]) > len(heavy_upper_cars[0])

    loads = [
        _band_load(b, c, num_floors=40)
        for b, c in zip(heavy_upper_cars, (1, 3))
    ]
    assert max(loads) / min(loads) < 1.05


def test_compute_balanced_bands_floor_weights() -> None:
    baseline = compute_balanced_bands(40, 3)

    # Heavy demand on lower floors shrinks the lower bank.
    heavy_lower = {fl: 5.0 for fl in range(2, 11)}
    bands_lower = compute_balanced_bands(40, 3, floor_weights=heavy_lower)
    _assert_valid_band_partition(bands_lower, 40, 3)
    assert len(bands_lower[0]) < len(baseline[0])

    # Huge weight on the top floor isolates it into a tiny upper bank.
    heavy_top = {40: 100.0}
    bands_top = compute_balanced_bands(40, 3, floor_weights=heavy_top)
    _assert_valid_band_partition(bands_top, 40, 3)
    assert bands_top[2] == frozenset({1, 40})
    assert len(bands_top[0]) > len(bands_top[1])

    # Huge weight on the bottom floor bottlenecks bank 0, while the DP tie-breaker
    # still balances the remaining upper banks (banks 1 and 2) against each other.
    heavy_bot = {2: 100.0}
    bands_bot = compute_balanced_bands(40, 3, floor_weights=heavy_bot)
    _assert_valid_band_partition(bands_bot, 40, 3)
    assert bands_bot[0] == frozenset({1, 2})
    assert len(bands_bot[1]) > len(bands_bot[2])
    upper_loads = [
        _band_load(bands_bot[i], 1, num_floors=40, floor_weights=heavy_bot)
        for i in (1, 2)
    ]
    assert max(upper_loads) / min(upper_loads) < 1.15

    # Lobby weight (floor 1) is accepted and ignored for non-lobby demand.
    with_lobby_weight = compute_balanced_bands(40, 3, floor_weights={1: 999.0})
    assert with_lobby_weight == baseline

    # Partial zero weights do not crash and still produce a valid partition.
    zero_top = {fl: 0.0 for fl in range(35, 41)}
    bands_zero = compute_balanced_bands(40, 3, floor_weights=zero_top)
    _assert_valid_band_partition(bands_zero, 40, 3)


def test_compute_balanced_bands_floating_point_and_extreme_weights() -> None:
    baseline = compute_balanced_bands(10, 3)

    # Uniform decimal / normalized weights must not trigger complex-number TypeError
    # from prefix-sum subtraction rounding and must match the unweighted baseline.
    for w in (0.1, 0.3, 1.0 / 9.0):
        bands = compute_balanced_bands(
            10, 3, floor_weights={fl: w for fl in range(2, 11)}
        )
        _assert_valid_band_partition(bands, 10, 3)
        assert bands == baseline

    # Hub + fractional baseline weights isolate the hub without complex-number crashes.
    hub_bands = compute_balanced_bands(
        5, 2, floor_weights={2: 5.0, 3: 0.1, 4: 0.1, 5: 0.1}
    )
    assert hub_bands == (frozenset({1, 2}), frozenset({1, 3, 4, 5}))

    # Extreme weight disparity must not cancel upper-bank demand to 0.0:
    # With 10**16 cars on bank 0 and 1 car on bank 1, keeping floor 3 in bank 0
    # reduces bank 1's load from 2*RTT(3..4) (~49.5) to RTT(4) (22.8).
    # Prefix-sum subtraction cancels demand(3..4) to 0.0 and wrongly returns ({1,2}, {1,3,4}).
    extreme_bands = compute_balanced_bands(
        4,
        2,
        cars_per_bank=[10**16, 1],
        floor_weights={2: 1e16, 3: 1.0, 4: 1.0},
    )
    assert extreme_bands == (frozenset({1, 2, 3}), frozenset({1, 4}))


def test_up_peak_rtt_clamps_floating_point_boundary_overshoot() -> None:
    # If demand is slightly below weights[f] due to IEEE-754 rounding (p > 1.0),
    # max(0.0, 1.0 - p) prevents a negative base raised to fractional passengers_per_trip
    # from returning a complex number.
    single_weights = [0.0, 0.0, 0.1]
    rtt_clamped = _up_peak_rtt(
        2,
        2,
        single_weights,
        demand=0.3 - 0.2,  # 0.09999999999999998 < 0.1
        passengers_per_trip=6.4,
        timing=TimingConfig(),
    )
    assert isinstance(rtt_clamped, float)
    assert math.isclose(rtt_clamped, 2.0 * (2.0 - 1.0) + 2.0 * 2.0 + 2.0 * 6.4 * 1.0)

    # When cumulative probabilities sum slightly above 1.0 with a trailing zero-weight
    # floor, clamping cum to 1.0 guarantees adding a zero-weight top floor cannot
    # strictly decrease expected highest reversal floor H (and therefore RTT).
    trailing_zero_weights = [0.0, 0.0] + [0.3] * 6 + [0.0]
    demand = math.fsum(trailing_zero_weights[2:9])
    rtt_without_zero = _up_peak_rtt(
        2,
        7,
        trailing_zero_weights,
        demand=demand,
        passengers_per_trip=6.4,
        timing=TimingConfig(0, 0, 0),
    )
    rtt_with_zero = _up_peak_rtt(
        2,
        8,
        trailing_zero_weights,
        demand=demand,
        passengers_per_trip=6.4,
        timing=TimingConfig(0, 0, 0),
    )
    assert rtt_with_zero == rtt_without_zero


def test_up_peak_rtt_matches_hand_calculated_textbook_formulas() -> None:
    # Single floor bank (lo=hi=10): S=1, H=10 -> RTT = 2*(10-1) + (1+1)*2 + 2*4*1 = 18 + 4 + 8 = 30.
    weights = [0.0] + [1.0] * 10
    rtt_single = _up_peak_rtt(
        10,
        10,
        weights,
        demand=1.0,
        passengers_per_trip=4.0,
        timing=TimingConfig(door_open_ticks=1, transfer_ticks_per_passenger=1, door_close_ticks=1),
    )
    assert math.isclose(rtt_single, 30.0)

    # Uniform 4-floor bank (lo=2, hi=5), P=4, zero dwell:
    # H = 5 - ((1/4)^4 + (2/4)^4 + (3/4)^4) = 5 - (1 + 16 + 81) / 256 = 5 - 98/256
    # RTT = 2 * (H - 1)
    expected_h = 5.0 - (1 + 16 + 81) / 256.0
    rtt_zero_dwell = _up_peak_rtt(
        2,
        5,
        weights,
        demand=4.0,
        passengers_per_trip=4.0,
        timing=TimingConfig(0, 0, 0),
    )
    assert math.isclose(rtt_zero_dwell, 2.0 * (expected_h - 1.0))

    # Zero-dwell tall building still produces strictly decreasing bank sizes.
    bands_zero = compute_balanced_bands(60, 4, timing=TimingConfig(0, 0, 0), capacity=1)
    sizes = [len(b) - 1 for b in bands_zero]
    assert sizes[0] > sizes[1] > sizes[2] > sizes[3]


def test_compute_balanced_bands_validation_errors() -> None:
    with pytest.raises(ValueError, match="num_floors"):
        compute_balanced_bands(1, 1)
    with pytest.raises(ValueError, match="num_floors"):
        compute_balanced_bands(True, 1)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="num_banks"):
        compute_balanced_bands(10, 0)
    with pytest.raises(ValueError, match="cannot exceed non-lobby"):
        compute_balanced_bands(5, 5)
    with pytest.raises(ValueError, match="capacity"):
        compute_balanced_bands(10, 2, capacity=0)
    with pytest.raises(ValueError, match="car_load_factor"):
        compute_balanced_bands(10, 2, car_load_factor=0.0)
    with pytest.raises(ValueError, match="car_load_factor"):
        compute_balanced_bands(10, 2, car_load_factor=1.5)
    with pytest.raises(ValueError, match="car_load_factor"):
        compute_balanced_bands(10, 2, car_load_factor=float("nan"))
    with pytest.raises(TypeError, match="TimingConfig"):
        compute_balanced_bands(10, 2, timing="fast")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="cars_per_bank length"):
        compute_balanced_bands(10, 2, cars_per_bank=[1, 1, 1])
    with pytest.raises(ValueError, match="cars_per_bank\\[1\\]"):
        compute_balanced_bands(10, 2, cars_per_bank=[1, 0])
    with pytest.raises(ValueError, match="floor_weights must be a mapping"):
        compute_balanced_bands(10, 2, floor_weights=[1.0, 2.0])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="out of range"):
        compute_balanced_bands(10, 2, floor_weights={11: 1.0})
    with pytest.raises(ValueError, match="finite non-negative"):
        compute_balanced_bands(10, 2, floor_weights={5: -1.0})
    with pytest.raises(ValueError, match="positive total weight"):
        compute_balanced_bands(4, 2, floor_weights={2: 0.0, 3: 0.0, 4: 0.0})


# ---------------------------------------------------------------------------
# Registry discovery tests
# ---------------------------------------------------------------------------


def test_spatial_dispatchers_registered_and_discoverable() -> None:
    names = list_dispatchers()
    assert "nearest_car" in names
    assert "zone_based" in names

    nc1 = create_dispatcher("nearest_car")
    nc2 = create_dispatcher("nearest_car")
    assert isinstance(nc1, NearestCarDispatcher)
    assert isinstance(nc2, NearestCarDispatcher)
    assert nc1 is not nc2

    zb1 = create_dispatcher("zone_based")
    zb2 = create_dispatcher("zone_based")
    assert isinstance(zb1, ZoneBasedDispatcher)
    assert isinstance(zb2, ZoneBasedDispatcher)
    assert zb1 is not zb2


# ---------------------------------------------------------------------------
# nearest_car characteristic tests
# ---------------------------------------------------------------------------


def test_nearest_car_prefers_closest_and_breaks_ties_to_lowest_id() -> None:
    # Car 0 at floor 1, Car 1 at floor 9, Car 2 at floor 6; request at floor 5 -> Car 2 (dist 1).
    log = simulate(
        [(0, "p1", 5, 8)],
        num_floors=10,
        num_elevators=3,
        starting_floors=(1, 9, 6),
        dispatcher="nearest_car",
    )
    assert_log_invariants(log)
    assert _assigned_map(log)["p1"] == 2

    # Tie at distance 2 (Car 1 at floor 3, Car 2 at floor 7) -> lowest ID Car 1.
    log_tie = simulate(
        [(0, "p1", 5, 8)],
        num_floors=10,
        num_elevators=3,
        starting_floors=(1, 3, 7),
        dispatcher="nearest_car",
    )
    assert_log_invariants(log_tie)
    assert _assigned_map(log_tie)["p1"] == 1


def test_nearest_car_prefers_right_direction_and_idle_over_wrong_way_or_passed() -> None:
    # Seam 1 scenario:
    # Tick 0: Car 0 starts at floor 1, gets p1 (1->10) so it travels UP.
    #         Car 1 starts at floor 10, gets p2 (10->1) so it travels DOWN.
    # Under 0-dwell:
    #   tick 0: p1 boards Car 0 (MOVING UP at 1), p2 boards Car 1 (MOVING DOWN at 10)
    #   tick 4: Car 0 is at floor 5 MOVING UP; Car 1 is at floor 6 MOVING DOWN.
    # Request p3 at tick 4: (4, "p3", 7, 9) [UP].
    #   Car 0 at floor 5 moving UP -> Tier 0, dist 2.
    #   Car 1 at floor 6 moving DOWN -> moving away from 7 -> Tier 2, dist 1 (closer, wrong way!).
    # Must choose Car 0!
    log = simulate(
        [
            (0, "p1", 1, 10),
            (0, "p2", 10, 1),
            (4, "p3", 7, 9),
        ],
        num_floors=10,
        num_elevators=2,
        starting_floors=(1, 10),
        door_open_ticks=0,
        transfer_ticks_per_passenger=0,
        door_close_ticks=0,
        dispatcher="nearest_car",
    )
    assert_log_invariants(log)
    assigned = _assigned_map(log)
    assert assigned["p1"] == 0
    assert assigned["p2"] == 1
    assert assigned["p3"] == 0

    # Symmetric DOWN preference: at tick 4, p4 (4->2) [DOWN].
    # Car 0 is at floor 5 moving UP (dist 1, moving away -> Tier 2).
    # Car 1 is at floor 6 moving DOWN (dist 2, heading toward in DOWN -> Tier 0).
    # Must choose Car 1!
    log_down = simulate(
        [
            (0, "p1", 1, 10),
            (0, "p2", 10, 1),
            (4, "p4", 4, 2),
        ],
        num_floors=10,
        num_elevators=2,
        starting_floors=(1, 10),
        door_open_ticks=0,
        transfer_ticks_per_passenger=0,
        door_close_ticks=0,
        dispatcher="nearest_car",
    )
    assert_log_invariants(log_down)
    assert _assigned_map(log_down)["p4"] == 1


def test_nearest_car_prefers_idle_over_passed_or_opposite_direction_car() -> None:
    disp = NearestCarDispatcher()

    # Request: floor 5 -> 9 (UP).
    req_up = Request(time=5, id="r1", source=5, dest=9)
    # Car 0 at floor 6 moving UP (already passed floor 5! dist 1, Tier 2).
    # Car 1 at floor 9 IDLE (dist 4, Tier 0).
    snap_passed = _make_snapshot(
        (
            _make_elevator(
                0,
                6,
                direction=Direction.UP,
                door_state=DoorState.MOVING,
                onboard=(PassengerSnapshot("x", 0, 1, 10, 0),),
            ),
            _make_elevator(1, 9, direction=Direction.IDLE, door_state=DoorState.IDLE),
        )
    )
    assert disp.assign(req_up, snap_passed) == 1

    # Car 0 at floor 4 moving UP (dist 1, towards floor 5) for a DOWN request 5->2 (Tier 1).
    # Car 1 at floor 8 REPOSITIONING UP (idle-eligible -> Tier 0, dist 3).
    req_down = Request(time=5, id="r2", source=5, dest=2)
    snap_opp_vs_repo = _make_snapshot(
        (
            _make_elevator(
                0,
                4,
                direction=Direction.UP,
                door_state=DoorState.MOVING,
                onboard=(PassengerSnapshot("x", 0, 1, 9, 0),),
            ),
            _make_elevator(
                1,
                8,
                direction=Direction.UP,
                door_state=DoorState.REPOSITIONING,
                idle_target=10,
            ),
        )
    )
    assert disp.assign(req_down, snap_opp_vs_repo) == 1

    # When NO Tier 0 car exists: Tier 1 (towards opposite) beats Tier 2 (moving away),
    # even if Tier 2 is closer.
    snap_t1_vs_t2 = _make_snapshot(
        (
            _make_elevator(
                0,
                6,
                direction=Direction.UP,
                door_state=DoorState.MOVING,
                onboard=(PassengerSnapshot("x", 0, 1, 10, 0),),
            ),
            _make_elevator(
                1,
                2,
                direction=Direction.UP,
                door_state=DoorState.MOVING,
                onboard=(PassengerSnapshot("y", 0, 1, 9, 0),),
            ),
        )
    )
    # Request 5->2 (DOWN): Car 0 at 6 moving UP is moving away (Tier 2, dist 1);
    # Car 1 at 2 moving UP is heading toward 5 in opposite dir (Tier 1, dist 3).
    assert disp.assign(req_down, snap_t1_vs_t2) == 1

    # CLOSING with pending work at request.source cannot board -> Tier 2;
    # BOARDING at request.source heading same direction -> Tier 0.
    snap_closing = _make_snapshot(
        (
            _make_elevator(
                0,
                5,
                direction=Direction.UP,
                door_state=DoorState.CLOSING,
                onboard=(PassengerSnapshot("x", 0, 1, 9, 0),),
            ),
            _make_elevator(
                1,
                5,
                direction=Direction.UP,
                door_state=DoorState.BOARDING,
                onboard=(PassengerSnapshot("y", 0, 1, 9, 0),),
            ),
        )
    )
    assert disp.assign(req_up, snap_closing) == 1


def test_nearest_car_never_assigns_ineligible_express_elevator() -> None:
    # Car 0 serves {1..5} and starts right at floor 1 (IDLE, dist 0).
    # Car 1 serves {1, 6..10} and starts at floor 10 (dist 9).
    # Request (1 -> 8) MUST go to Car 1.
    log = simulate(
        [(0, "p1", 1, 8), (1, "p2", 8, 1), (2, "p3", 1, 4)],
        num_floors=10,
        num_elevators=2,
        starting_floors=(1, 10),
        served_floors=(frozenset({1, 2, 3, 4, 5}), frozenset({1, 6, 7, 8, 9, 10})),
        dispatcher="nearest_car",
    )
    assert_log_invariants(log)
    assigned = _assigned_map(log)
    assert assigned == {"p1": 1, "p2": 1, "p3": 0}

    # Direct assign raises ValueError if no elevator serves the trip.
    disp = NearestCarDispatcher()
    snap = _make_snapshot((_make_elevator(0, 1, served_floors=frozenset({1, 2, 3})),))
    with pytest.raises(ValueError, match="No elevator serves"):
        disp.assign(Request(0, "bad", 1, 8), snap)


# ---------------------------------------------------------------------------
# zone_based characteristic tests
# ---------------------------------------------------------------------------


def test_zone_based_non_lobby_floor_keying() -> None:
    # 10 floors, 3 elevators, equal zones over 2..10:
    #   Zone 0 (Car 0): {1, 2, 3, 4}
    #   Zone 1 (Car 1): {1, 5, 6, 7}
    #   Zone 2 (Car 2): {1, 8, 9, 10}
    # Put all cars at different floors so pure nearest_car would pick differently!
    # Car 0 starts at floor 9, Car 1 at floor 1, Car 2 at floor 2.
    reqs = [
        (0, "from_lobby", 1, 9),   # source==1 -> key=dest=9 -> Zone 2 -> Car 2 (even though Car 1 is at floor 1!)
        (0, "to_lobby", 9, 1),     # dest==1   -> key=source=9 -> Zone 2 -> Car 2 (even though Car 0 is at floor 9!)
        (0, "inter_up", 3, 6),     # neither 1 -> key=dest=6 -> Zone 1 -> Car 1 (even though Car 2 is at floor 2!)
        (0, "inter_down", 9, 3),   # neither 1 -> key=dest=3 -> Zone 0 -> Car 0
    ]
    log = simulate(
        reqs,
        num_floors=10,
        num_elevators=3,
        starting_floors=(9, 1, 2),
        dispatcher="zone_based",
    )
    assert_log_invariants(log)
    assigned = _assigned_map(log)
    assert assigned == {
        "from_lobby": 2,
        "to_lobby": 2,
        "inter_up": 1,
        "inter_down": 0,
    }


def test_zone_based_equal_vs_balanced_modes() -> None:
    # 40 floors, 4 elevators:
    #   equal mode:    sizes [10, 10, 10, 9] -> Zone 0 is 2..11, Zone 1 is 12..21
    #   balanced mode: sizes [14, 10, 8, 7]  -> Zone 0 is 2..15, Zone 1 is 16..25
    # So floor 13 belongs to Zone 1 (Car 1) under equal mode, but Zone 0 (Car 0) under balanced mode!
    equal_disp = ZoneBasedDispatcher(mode="equal")
    balanced_disp = ZoneBasedDispatcher(mode="balanced")

    reqs = [(0, "p13", 1, 13), (0, "p35", 1, 35)]
    log_eq = simulate(reqs, num_floors=40, num_elevators=4, dispatcher=equal_disp)
    log_bal = simulate(reqs, num_floors=40, num_elevators=4, dispatcher=balanced_disp)

    assert_log_invariants(log_eq)
    assert_log_invariants(log_bal)
    assert [len(z) - 1 for z in equal_disp.resolved_zones] == [10, 10, 10, 9]
    assert [len(z) - 1 for z in balanced_disp.resolved_zones] == [14, 10, 8, 7]

    assert _assigned_map(log_eq)["p13"] == 1
    assert _assigned_map(log_bal)["p13"] == 0
    assert _assigned_map(log_eq)["p35"] == 3
    assert _assigned_map(log_bal)["p35"] == 3


def test_zone_based_balanced_mode_with_floating_point_floor_weights() -> None:
    reqs = [(0, "p1", 1, 4), (0, "p2", 1, 7), (0, "p3", 1, 10)]
    base_disp = ZoneBasedDispatcher(mode="balanced")
    norm_disp = ZoneBasedDispatcher(
        mode="balanced",
        floor_weights={fl: 0.1 for fl in range(2, 11)},
    )
    log_base = simulate(reqs, num_floors=10, num_elevators=3, dispatcher=base_disp)
    log_norm = simulate(reqs, num_floors=10, num_elevators=3, dispatcher=norm_disp)

    assert_log_invariants(log_norm)
    assert norm_disp.resolved_zones == base_disp.resolved_zones
    assert log_norm.to_json() == log_base.to_json()

    # Hub + fractional baseline weights reshape the balanced zones and route floor 3 to Car 1.
    hub_weights = {2: 5.0, 3: 0.1, 4: 0.1, 5: 0.1}
    hub_disp = ZoneBasedDispatcher(mode="balanced", floor_weights=hub_weights)
    unweighted_disp = ZoneBasedDispatcher(mode="balanced")
    hub_reqs = [(0, "p2", 1, 2), (0, "p3", 1, 3)]
    log_hub = simulate(hub_reqs, num_floors=5, num_elevators=2, dispatcher=hub_disp)
    log_unweighted = simulate(
        hub_reqs, num_floors=5, num_elevators=2, dispatcher=unweighted_disp
    )

    assert_log_invariants(log_hub)
    assert hub_disp.resolved_zones == (frozenset({1, 2}), frozenset({1, 3, 4, 5}))
    assert unweighted_disp.resolved_zones == (frozenset({1, 2, 3}), frozenset({1, 4, 5}))
    assert _assigned_map(log_hub) == {"p2": 0, "p3": 1}
    assert _assigned_map(log_unweighted) == {"p2": 0, "p3": 0}

    # Lazy zone construction via direct assign() without reset() also handles float weights.
    lazy_disp = ZoneBasedDispatcher(
        mode="balanced",
        floor_weights={fl: 0.3 for fl in range(2, 11)},
    )
    snap = _make_snapshot(
        (_make_elevator(0, 1), _make_elevator(1, 1), _make_elevator(2, 1)),
        num_floors=10,
    )
    assert lazy_disp.assign(Request(0, "p9", 1, 9), snap) == 2
    assert lazy_disp.resolved_zones == base_disp.resolved_zones


def test_zone_based_multi_car_zone_uses_nearest_car_within_zone() -> None:
    # 10 floors, 4 elevators, 2 zones -> Zone 0 has [Car 0, Car 1], Zone 1 has [Car 2, Car 3].
    # Put Car 1 right at floor 1 and Car 0 at floor 10; request 1->3 (Zone 0) must pick Car 1!
    disp = ZoneBasedDispatcher(mode="equal", num_zones=2)
    log = simulate(
        [(0, "p1", 1, 3), (0, "p2", 1, 9)],
        num_floors=10,
        num_elevators=4,
        starting_floors=(10, 1, 10, 2),
        dispatcher=disp,
    )
    assert_log_invariants(log)
    assigned = _assigned_map(log)
    assert assigned["p1"] == 1  # closer of Zone 0 cars (0, 1)
    assert assigned["p2"] == 3  # closer of Zone 1 cars (2, 3)


def test_zone_based_fallback_when_zone_car_ineligible_or_unstaffed() -> None:
    # Express banks misaligned with equal zones:
    # Equal zones for 10 floors, 2 cars: Zone 0 = {1, 2..6} -> Car 0, Zone 1 = {1, 7..10} -> Car 1.
    # Express served_floors: Car 0 serves {1..5}, Car 1 serves {1, 6..10}.
    # Request (1 -> 6) keys to floor 6 -> Zone 0 -> Car 0, which CANNOT serve floor 6!
    # Must fall back cleanly to nearest eligible car (Car 1).
    log = simulate(
        [(0, "p6", 1, 6), (1, "p4", 1, 4)],
        num_floors=10,
        num_elevators=2,
        served_floors=(frozenset({1, 2, 3, 4, 5}), frozenset({1, 6, 7, 8, 9, 10})),
        dispatcher="zone_based",
    )
    assert_log_invariants(log)
    assert _assigned_map(log) == {"p6": 1, "p4": 0}

    # Unstaffed zone (num_zones=3 on 2 cars -> Zone 2 has no assigned car) falls back
    # to the nearest eligible car (Car 1 at floor 9 beats Car 0 at floor 1).
    log_unstaffed = simulate(
        [(0, "p9", 9, 1)],
        num_floors=10,
        num_elevators=2,
        starting_floors=(1, 9),
        dispatcher=ZoneBasedDispatcher(mode="balanced", num_zones=3),
    )
    assert_log_invariants(log_unstaffed)
    assert _assigned_map(log_unstaffed)["p9"] == 1

    # Custom partial zones omitting floor 10 -> falls back to nearest eligible car.
    custom = ZoneBasedDispatcher(zones=[{1, 2, 3}, {1, 4, 5}])
    log_custom = simulate(
        [(0, "p10", 10, 1)],
        num_floors=10,
        num_elevators=2,
        starting_floors=(1, 9),
        dispatcher=custom,
    )
    assert_log_invariants(log_custom)
    assert _assigned_map(log_custom)["p10"] == 1


def test_zone_based_direct_assign_without_reset_and_validation() -> None:
    disp = ZoneBasedDispatcher()
    snap = _make_snapshot((_make_elevator(0, 1), _make_elevator(1, 1)))
    assert disp.assign(Request(0, "p1", 1, 9), snap) == 1

    snap_ineligible = _make_snapshot((_make_elevator(0, 1, served_floors=frozenset({1, 2})),))
    with pytest.raises(ValueError, match="No elevator serves"):
        disp.assign(Request(0, "bad", 1, 9), snap_ineligible)

    with pytest.raises(ValueError, match="mode must be"):
        ZoneBasedDispatcher(mode="invalid")
    with pytest.raises(ValueError, match="Cannot specify both"):
        ZoneBasedDispatcher(num_zones=2, zones=[{1, 2}, {1, 3}])
    with pytest.raises(ValueError, match="num_zones"):
        ZoneBasedDispatcher(num_zones=0)
    with pytest.raises(ValueError, match="zones cannot be empty"):
        ZoneBasedDispatcher(zones=[])
    with pytest.raises(ValueError, match="cannot be empty"):
        ZoneBasedDispatcher(zones=[set()])
    with pytest.raises(ValueError, match="invalid floor"):
        ZoneBasedDispatcher(zones=[{0, 1}])
    with pytest.raises(ValueError, match="exceeding num_floors"):
        ZoneBasedDispatcher(zones=[{1, 20}]).reset(SimulationConfig(num_floors=10, num_elevators=2))
    with pytest.raises(ValueError, match="floor_weights"):
        ZoneBasedDispatcher(floor_weights=[1.0])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="floor_weights floor"):
        ZoneBasedDispatcher(floor_weights={0: 1.0})
    with pytest.raises(ValueError, match="finite non-negative"):
        ZoneBasedDispatcher(floor_weights={2: -0.5})


# ---------------------------------------------------------------------------
# Seam 1 universal invariants, express banks, determinism, and CLI tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("dispatcher_name", ["nearest_car", "zone_based"])
def test_seam1_invariants_across_workloads_and_determinism(dispatcher_name: str) -> None:
    workloads = [
        generate_up_peak(num_floors=12, num_requests=35, duration=60, seed=1),
        generate_down_peak(num_floors=12, num_requests=35, duration=60, seed=2),
        generate_midday_interfloor(num_floors=12, num_requests=35, duration=60, seed=3),
    ]
    for reqs in workloads:
        log_a = simulate(
            reqs,
            num_floors=12,
            num_elevators=3,
            capacity=4,
            dispatcher=dispatcher_name,
        )
        log_b = simulate(
            reqs,
            num_floors=12,
            num_elevators=3,
            capacity=4,
            dispatcher=dispatcher_name,
        )
        assert_log_invariants(log_a)
        assert log_a.dispatcher_name == dispatcher_name
        assert log_a.to_json() == log_b.to_json()


@pytest.mark.parametrize(
    "dispatcher_factory",
    [
        lambda: "nearest_car",
        lambda: "zone_based",
        lambda: ZoneBasedDispatcher(mode="balanced"),
        lambda: ZoneBasedDispatcher(mode="balanced", num_zones=3),
    ],
)
def test_seam1_invariants_with_balanced_express_banks_on_tall_building(
    dispatcher_factory,
) -> None:
    bands = compute_balanced_bands(40, 3, cars_per_bank=[2, 2, 2])
    served = tuple(band for band in bands for _ in range(2))
    reqs = generate_tall_building_stress(
        num_floors=40,
        num_requests=60,
        duration=100,
        seed=7,
        served_floors=served,
    )
    disp = dispatcher_factory()
    log1 = simulate(
        reqs,
        num_floors=40,
        num_elevators=6,
        capacity=6,
        served_floors=served,
        dispatcher=disp,
    )
    log2 = simulate(
        reqs,
        num_floors=40,
        num_elevators=6,
        capacity=6,
        served_floors=served,
        dispatcher=disp,
    )
    assert_log_invariants(log1)
    assert log1.to_json() == log2.to_json()


@pytest.mark.parametrize("dispatcher_name", ["nearest_car", "zone_based"])
def test_cli_supports_spatial_dispatchers_deterministically(
    dispatcher_name: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = build_parser()
    assert dispatcher_name in parser.format_help()

    csv_path = tmp_path / "reqs.csv"
    csv_path.write_text(
        "time,id,source,dest\n0,p1,1,8\n1,p2,9,1\n2,p3,3,7\n4,p4,6,2\n",
        encoding="utf-8",
    )
    out1 = tmp_path / "run1"
    out2 = tmp_path / "run2"

    for out_dir in (out1, out2):
        rc = cli_main(
            [
                str(csv_path),
                "--floors",
                "10",
                "--elevators",
                "3",
                "--dispatcher",
                dispatcher_name,
                "--output-dir",
                str(out_dir),
            ]
        )
        assert rc == 0
        stdout = capsys.readouterr().out
        assert f"Dispatcher: {dispatcher_name} | Idle Policy: stay" in stdout

    assert (out1 / "positions.csv").read_text(encoding="utf-8") == (
        out2 / "positions.csv"
    ).read_text(encoding="utf-8")
    assert (out1 / "summary.txt").read_text(encoding="utf-8") == (
        out2 / "summary.txt"
    ).read_text(encoding="utf-8")

    # End-to-end subprocess check via `python -m elevator_bus`.
    sub_out = tmp_path / "sub"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "elevator_bus",
            str(csv_path),
            "--floors",
            "10",
            "--elevators",
            "3",
            "--dispatcher",
            dispatcher_name,
            "--output-dir",
            str(sub_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert f"Dispatcher: {dispatcher_name} | Idle Policy: stay" in proc.stdout
    assert (sub_out / "positions.csv").read_text(encoding="utf-8") == (
        out1 / "positions.csv"
    ).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# PR #21 review regressions (DP tie-break, overflow, (40, 6) reconciliation,
# nearest_car turnaround check)
# ---------------------------------------------------------------------------


def test_compute_balanced_bands_two_pass_dp_preserves_sum_of_squares_tie_break() -> None:
    # Later bottleneck at floor 6 (weight 3 -> load 80.4) hides a higher prefix peak;
    # cuts (3, 5) achieve the same peak 80.4 with strictly lower sum of squares than (4, 5).
    weights = {5: 2.0, 6: 3.0}
    bands = compute_balanced_bands(6, 3, floor_weights=weights)
    _assert_valid_band_partition(bands, 6, 3)
    assert bands == (frozenset({1, 2, 3}), frozenset({1, 4, 5}), frozenset({1, 6}))

    # Cross-check against brute-force enumeration of all contiguous 3-bank partitions of 2..6.
    best_obj: tuple[float, float] | None = None
    best_partition: tuple[frozenset[int], ...] | None = None
    for c1 in range(2, 5):
        for c2 in range(c1 + 1, 6):
            cand = (
                frozenset((1, *range(2, c1 + 1))),
                frozenset((1, *range(c1 + 1, c2 + 1))),
                frozenset((1, *range(c2 + 1, 7))),
            )
            loads = [_band_load(b, 1, num_floors=6, floor_weights=weights) for b in cand]
            obj = (max(loads), sum(x * x for x in loads))
            if best_obj is None or obj < best_obj:
                best_obj = obj
                best_partition = cand
    assert bands == best_partition

    # Pass 2 must enforce the optimal_peak cap: for (11, 2), pure sum-of-squares favors [5, 5]
    # (peak ~209.2, sum_sq ~69113), while minimax peak favors [6, 4] (peak ~205.6, sum_sq ~69416).
    bands_11_2 = compute_balanced_bands(11, 2)
    assert [len(b) - 1 for b in bands_11_2] == [6, 4]


def test_compute_balanced_bands_normalizes_extreme_weights_and_guards_backtrack() -> None:
    # Single huge finite weight must not overflow squared loads or produce floor 0 / empty banks.
    huge_single = compute_balanced_bands(4, 2, floor_weights={2: 1e308})
    _assert_valid_band_partition(huge_single, 4, 2)
    assert huge_single == (frozenset({1, 2}), frozenset({1, 3, 4}))

    # Multiple huge finite weights must not overflow math.fsum and must match unweighted baseline.
    baseline = compute_balanced_bands(4, 2)
    huge_all = compute_balanced_bands(4, 2, floor_weights={2: 1e308, 3: 1e308, 4: 1e308})
    assert huge_all == baseline

    # Subnormal tiny positive weights normalize cleanly without underflow.
    tiny_all = compute_balanced_bands(4, 2, floor_weights={2: 1e-320, 3: 1e-320, 4: 1e-320})
    assert tiny_all == baseline

    # Huge finite timing (~1e200 load) would overflow raw load*load without Pass-2 peak normalization.
    huge_timing = compute_balanced_bands(4, 2, timing=TimingConfig(door_open_ticks=10**200))
    _assert_valid_band_partition(huge_timing, 4, 2)

    # Non-finite bank loads (e.g., extreme timing overflow) raise ValueError cleanly.
    with pytest.raises(ValueError, match="finite balanced band loads"):
        compute_balanced_bands(4, 2, timing=TimingConfig(door_open_ticks=10**308))

    # Backtrack guard rejects corrupted -1 or out-of-range predecessors instead of returning invalid bands.
    inf = float("inf")
    corrupt_dp = [[(inf, -1)] * 5 for _ in range(3)]
    with pytest.raises(RuntimeError, match="Failed to reconstruct valid band partition"):
        _reconstruct_band_bounds(corrupt_dp, num_floors=4, num_banks=2)

    corrupt_first = [[(inf, -1)] * 5 for _ in range(3)]
    corrupt_first[2][4] = (1.0, 2)
    corrupt_first[1][2] = (1.0, 0)  # k=1 must terminate at prev=1
    with pytest.raises(RuntimeError, match="Failed to reconstruct valid band partition"):
        _reconstruct_band_bounds(corrupt_first, num_floors=4, num_banks=2)

    # k > 1 guard rejects prev == cur (self-loop / empty band) and prev > cur (inverted band).
    corrupt_eq = [[(inf, -1)] * 5 for _ in range(3)]
    corrupt_eq[2][4] = (1.0, 4)  # prev == cur (4 >= 4), while prev >= k (4 >= 2)
    corrupt_eq[1][4] = (1.0, 1)  # valid k=1 entry so only prev >= cur can catch this
    with pytest.raises(RuntimeError, match="Failed to reconstruct valid band partition"):
        _reconstruct_band_bounds(corrupt_eq, num_floors=4, num_banks=2)

    corrupt_gt = [[(inf, -1)] * 6 for _ in range(4)]
    corrupt_gt[3][5] = (1.0, 4)
    corrupt_gt[2][4] = (1.0, 5)  # prev > cur (5 > 4), while prev >= k (5 >= 2)
    corrupt_gt[1][5] = (1.0, 1)
    with pytest.raises(RuntimeError, match="Failed to reconstruct valid band partition"):
        _reconstruct_band_bounds(corrupt_gt, num_floors=5, num_banks=3)


def test_compute_balanced_bands_40_floors_6_banks_unconstrained_optimum() -> None:
    # Unconstrained RTT minimax optimum for (40, 6) yields [11, 8, 6, 5, 5, 4]:
    # monotonically non-increasing with lower bank > upper bank and strictly better peak
    # than forcing strict decrease [9, 8, 7, 6, 5, 4].
    bands = compute_balanced_bands(40, 6)
    _assert_valid_band_partition(bands, 40, 6)
    sizes = [len(b) - 1 for b in bands]
    assert sizes == [11, 8, 6, 5, 5, 4]
    assert all(a >= b for a, b in zip(sizes, sizes[1:]))
    assert sizes[0] > sizes[-1]

    unconstrained_peak = max(_band_load(b, 1, num_floors=40) for b in bands)
    strict_sizes = [9, 8, 7, 6, 5, 4]
    strict_bands = []
    lo = 2
    for sz in strict_sizes:
        strict_bands.append(frozenset((1, *range(lo, lo + sz))))
        lo += sz
    strict_peak = max(_band_load(b, 1, num_floors=40) for b in strict_bands)
    assert unconstrained_peak < strict_peak


def test_nearest_car_turnaround_at_source_considers_candidate_request() -> None:
    # Exact turnaround scenario: at t=7, car 0 arrives at floor 5 (MOVING UP) with p1 alighting
    # at 5 and p2 waiting at 3->1; p3 (5->9) keeps car 0 continuing UP and boards at tick 10.
    cfg = SimulationConfig(
        num_floors=10,
        num_elevators=2,
        starting_floors=(1, 8),
        served_floors=(frozenset({1, 3, 5, 9}), frozenset({5, 8, 9})),
    )
    log = simulate(
        [(0, "p1", 1, 5), (3, "p2", 3, 1), (7, "p3", 5, 9)],
        config=cfg,
        dispatcher="nearest_car",
    )
    assert_log_invariants(log)
    assert _assigned_map(log)["p3"] == 0
    board_tick = next(
        ev.tick
        for ev in log.events
        if ev.event_type is EventType.BOARDED and ev.passenger_id == "p3"
    )
    assert board_tick == 10

    # Same turnaround when the request arrives mid-OPENING or mid-ALIGHTING at floor 5.
    disp = NearestCarDispatcher()
    req_up = Request(time=8, id="p3", source=5, dest=9)
    for door_state in (DoorState.MOVING, DoorState.OPENING, DoorState.ALIGHTING):
        snap = _make_snapshot(
            (
                _make_elevator(
                    0,
                    5,
                    direction=Direction.UP,
                    door_state=door_state,
                    served_floors=frozenset({1, 3, 5, 9}),
                    onboard=(PassengerSnapshot("p1", 0, 1, 5, board_tick=2),),
                    waiting=(PassengerSnapshot("p2", 3, 3, 1),),
                ),
                _make_elevator(
                    1,
                    8,
                    direction=Direction.IDLE,
                    door_state=DoorState.IDLE,
                    served_floors=frozenset({5, 8, 9}),
                ),
            )
        )
        assert disp.assign(req_up, snap) == 0

    # If car 0 still has an onward UP rider (dest=9) at floor 5, a DOWN request (5->1)
    # cannot board during this stop, so idle car 1 wins.
    req_down = Request(time=8, id="p_down", source=5, dest=1)
    snap_non_reversing = _make_snapshot(
        (
            _make_elevator(
                0,
                5,
                direction=Direction.UP,
                door_state=DoorState.MOVING,
                onboard=(
                    PassengerSnapshot("p1", 0, 1, 5, board_tick=2),
                    PassengerSnapshot("p_onward", 0, 1, 9, board_tick=3),
                ),
            ),
            _make_elevator(1, 8, direction=Direction.IDLE, door_state=DoorState.IDLE),
        )
    )
    assert disp.assign(req_down, snap_non_reversing) == 1

    # An IDLE-direction car finishing an alighting drop-off at floor 5 ignores that
    # alighting passenger when resolving departure direction for a DOWN candidate (5->1).
    snap_idle_alighting = _make_snapshot(
        (
            _make_elevator(
                0,
                5,
                direction=Direction.IDLE,
                door_state=DoorState.ALIGHTING,
                onboard=(PassengerSnapshot("p1", 0, 1, 5, board_tick=2),),
            ),
            _make_elevator(1, 8, direction=Direction.IDLE, door_state=DoorState.IDLE),
        )
    )
    assert disp.assign(req_down, snap_idle_alighting) == 0
