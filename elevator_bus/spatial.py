"""RTT-balanced express bands and classic spatial dispatchers (nearest_car, zone_based)."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from elevator_bus.look import LookState, resolve_direction
from elevator_bus.models import (
    Direction,
    DoorState,
    ElevatorSnapshot,
    PassengerSnapshot,
    Request,
    SimulationConfig,
    SystemSnapshot,
    TimingConfig,
)
from elevator_bus.strategies import Dispatcher, register_dispatcher


def _validate_positive_int(name: str, value: Any, *, minimum: int = 1) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}, got {value!r}")
    return value


def _validate_load_factor(value: Any) -> float:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
        or value <= 0.0
        or value > 1.0
    ):
        raise ValueError(f"car_load_factor must be a finite number in (0.0, 1.0], got {value!r}")
    return float(value)


def _validate_floor_weights(
    floor_weights: Mapping[int, float] | None,
    *,
    max_floor: int | None = None,
) -> dict[int, float] | None:
    if floor_weights is None:
        return None
    if not isinstance(floor_weights, Mapping):
        raise ValueError(
            f"floor_weights must be a mapping of floor -> weight, got {type(floor_weights).__name__}"
        )
    validated: dict[int, float] = {}
    for floor, weight in floor_weights.items():
        if (
            not isinstance(floor, int)
            or isinstance(floor, bool)
            or floor < 1
            or (max_floor is not None and floor > max_floor)
        ):
            bound = f"out of range 1..{max_floor}" if max_floor is not None else "must be an integer >= 1"
            raise ValueError(f"floor_weights floor {floor!r} {bound}")
        if (
            not isinstance(weight, (int, float))
            or isinstance(weight, bool)
            or not math.isfinite(weight)
            or weight < 0.0
        ):
            raise ValueError(
                f"floor_weights[{floor}]={weight!r} must be a finite non-negative number"
            )
        validated[floor] = float(weight)
    return validated


def _up_peak_rtt(
    lo: int,
    hi: int,
    weights: Sequence[float],
    *,
    demand: float,
    passengers_per_trip: float,
    timing: TimingConfig,
) -> float:
    """Standard up-peak round-trip time (ticks) for a bank serving Floor 1 and `lo..hi`.

    Uses generalized unequal-demand expected stops ``S`` and expected highest
    reversal floor ``H`` under the simulator's 1-floor/tick travel and
    ``TimingConfig`` variable dwell model:
      - ``S = sum(1 - (1 - p_f)^P)``
      - ``H = hi - sum_{f=lo}^{hi-1} (C_f)^P`` where ``C_f = sum_{j=lo}^{f} p_j``
      - ``RTT = 2 * (H - 1) + (S + 1) * (open + close) + 2 * P * transfer``
    """
    probs = [weights[f] / demand for f in range(lo, hi + 1)]

    expected_stops = sum(
        1.0 - max(0.0, 1.0 - p) ** passengers_per_trip for p in probs
    )

    cum = 0.0
    highest_sub = 0.0
    for p in probs[:-1]:
        cum = min(1.0, cum + p)
        highest_sub += cum ** passengers_per_trip
    expected_highest = hi - highest_sub

    door_cycle = timing.door_open_ticks + timing.door_close_ticks
    return (
        2.0 * (expected_highest - 1.0)
        + (expected_stops + 1.0) * door_cycle
        + 2.0 * passengers_per_trip * timing.transfer_ticks_per_passenger
    )


def _reconstruct_band_bounds(
    sq_dp: Sequence[Sequence[tuple[float, int]]],
    num_floors: int,
    num_banks: int,
) -> list[tuple[int, int]]:
    """Backtrack bank `(lo, hi)` floor bounds from Pass-2 DP table, rejecting invalid predecessors."""
    bounds: list[tuple[int, int]] = []
    cur = num_floors
    for k in range(num_banks, 0, -1):
        prev = sq_dp[k][cur][1]
        if (k == 1 and prev != 1) or (k > 1 and (prev < k or prev >= cur)):
            raise RuntimeError(
                f"Failed to reconstruct valid band partition at bank {k} (cur={cur}, prev={prev})"
            )
        bounds.append((prev + 1, cur))
        cur = prev
    bounds.reverse()
    return bounds


def compute_balanced_bands(
    num_floors: int,
    num_banks: int,
    *,
    cars_per_bank: Sequence[int] | None = None,
    floor_weights: Mapping[int, float] | None = None,
    capacity: int = 8,
    timing: TimingConfig | None = None,
    car_load_factor: float = 0.8,
) -> tuple[frozenset[int], ...]:
    """Partition non-lobby floors `2..num_floors` into `num_banks` RTT-balanced bands.

    Each returned band is a ``frozenset[int]`` containing Floor 1 (lobby) plus a
    contiguous range of non-lobby floors, ordered from lowest bank to highest.
    Band boundaries minimise the bottleneck per-car load
    ``demand(bank) * RTT(bank) / cars(bank)`` (breaking ties by sum of squared
    bank loads) using standard up-peak expected stops and highest-reversal-floor
    formulas. Under uniform floor weights and equal cars per bank, the
    unconstrained minimax optimum assigns monotonically non-increasing floor
    counts from lowest to highest bank — with strictly more floors in lower
    banks than upper banks overall — though integer-floor quantization can tie
    adjacent middle banks when a larger bank count leaves narrow margins (e.g.
    ``compute_balanced_bands(40, 6)`` yields sizes ``[11, 8, 6, 5, 5, 4]``).
    """
    num_floors = _validate_positive_int("num_floors", num_floors, minimum=2)
    max_banks = num_floors - 1
    num_banks = _validate_positive_int("num_banks", num_banks, minimum=1)
    if num_banks > max_banks:
        raise ValueError(
            f"num_banks ({num_banks}) cannot exceed non-lobby floor count ({max_banks})"
        )

    capacity = _validate_positive_int("capacity", capacity, minimum=1)
    load_factor = _validate_load_factor(car_load_factor)
    resolved_timing = TimingConfig() if timing is None else timing
    if not isinstance(resolved_timing, TimingConfig):
        raise TypeError(f"timing must be a TimingConfig, got {type(resolved_timing).__name__}")

    if cars_per_bank is None:
        cars = (1,) * num_banks
    else:
        cars_list = list(cars_per_bank)
        if len(cars_list) != num_banks:
            raise ValueError(
                f"cars_per_bank length ({len(cars_list)}) must equal num_banks ({num_banks})"
            )
        cars = tuple(
            _validate_positive_int(f"cars_per_bank[{idx}]", c, minimum=1)
            for idx, c in enumerate(cars_list)
        )

    validated_weights = _validate_floor_weights(floor_weights, max_floor=num_floors)
    weights = [0.0] + [1.0] * num_floors
    if validated_weights is not None:
        for fl, w in validated_weights.items():
            weights[fl] = w
    max_weight = max(weights[2:])
    if max_weight <= 0.0:
        raise ValueError("floor_weights must assign positive total weight to non-lobby floors")
    norm_weights = [0.0, 0.0] + [w / max_weight for w in weights[2:]]

    if num_banks == 1:
        return (frozenset(range(1, num_floors + 1)),)

    passengers_per_trip = max(1.0, capacity * load_factor)
    weighted_rtt_cache: dict[tuple[int, int], float] = {}

    def _bank_weighted_rtt(lo: int, hi: int) -> float:
        key = (lo, hi)
        cached = weighted_rtt_cache.get(key)
        if cached is not None:
            return cached
        demand = math.fsum(norm_weights[lo : hi + 1])
        if demand <= 0.0:
            val = 0.0
        else:
            val = demand * _up_peak_rtt(
                lo,
                hi,
                norm_weights,
                demand=demand,
                passengers_per_trip=passengers_per_trip,
                timing=resolved_timing,
            )
        weighted_rtt_cache[key] = val
        return val

    # Pass 1: exact minimax DP for optimal bottleneck per-car load.
    # peak_dp[k][hi] = minimum possible max bank load partitioning 2..hi into k banks.
    inf = float("inf")
    peak_dp: list[list[float]] = [
        [inf] * (num_floors + 1) for _ in range(num_banks + 1)
    ]

    for hi in range(2, num_floors - num_banks + 2):
        peak_dp[1][hi] = _bank_weighted_rtt(2, hi) / cars[0]

    for k in range(2, num_banks + 1):
        bank_cars = cars[k - 1]
        max_hi = num_floors - (num_banks - k)
        for hi in range(k + 1, max_hi + 1):
            best_peak = inf
            for prev in range(k, hi):
                prev_peak = peak_dp[k - 1][prev]
                load = _bank_weighted_rtt(prev + 1, hi) / bank_cars
                cand_peak = load if load > prev_peak else prev_peak
                if cand_peak < best_peak:
                    best_peak = cand_peak
            peak_dp[k][hi] = best_peak

    optimal_peak = peak_dp[num_banks][num_floors]
    if not math.isfinite(optimal_peak):
        raise ValueError("Unable to compute finite balanced band loads for given parameters")

    # Pass 2: minimize sum of squared normalized loads subject to load <= optimal_peak,
    # preserving valid tie-break prefixes that a later bottleneck would hide in a single pass.
    sq_dp: list[list[tuple[float, int]]] = [
        [(inf, -1)] * (num_floors + 1) for _ in range(num_banks + 1)
    ]

    for hi in range(2, num_floors - num_banks + 2):
        load = _bank_weighted_rtt(2, hi) / cars[0]
        if load <= optimal_peak:
            rel_load = load / optimal_peak
            sq_dp[1][hi] = (rel_load * rel_load, 1)

    for k in range(2, num_banks + 1):
        bank_cars = cars[k - 1]
        max_hi = num_floors - (num_banks - k)
        for hi in range(k + 1, max_hi + 1):
            best_sq = inf
            best_prev = -1
            for prev in range(k, hi):
                prev_sq, _ = sq_dp[k - 1][prev]
                if prev_sq == inf:
                    continue
                load = _bank_weighted_rtt(prev + 1, hi) / bank_cars
                if load > optimal_peak:
                    continue
                rel_load = load / optimal_peak
                cand_sq = prev_sq + rel_load * rel_load
                if cand_sq < best_sq:
                    best_sq = cand_sq
                    best_prev = prev
            sq_dp[k][hi] = (best_sq, best_prev)

    bounds = _reconstruct_band_bounds(sq_dp, num_floors, num_banks)
    return tuple(frozenset((1, *range(lo, hi + 1))) for lo, hi in bounds)


def _equal_bands(num_floors: int, num_zones: int) -> tuple[frozenset[int], ...]:
    """Partition non-lobby floors `2..num_floors` into `num_zones` equal contiguous bands."""
    non_lobby = num_floors - 1
    base, extra = divmod(non_lobby, num_zones)
    bands: list[frozenset[int]] = []
    lo = 2
    for z in range(num_zones):
        size = base + (1 if z < extra else 0)
        hi = lo + size - 1
        bands.append(frozenset((1, *range(lo, hi + 1))))
        lo = hi + 1
    return tuple(bands)


def _effective_direction(elevator: ElevatorSnapshot) -> Direction:
    """Return the LOOK-resolved direction (IDLE when onboard and waiting are empty)."""
    return resolve_direction(
        LookState(
            floor=elevator.floor,
            direction=elevator.direction,
            onboard=elevator.onboard,
            waiting=elevator.waiting,
        )
    )


def _at_source_departure_direction(
    elevator: ElevatorSnapshot,
    request: Request,
) -> Direction:
    """Return LOOK departure direction at `request.source` with `request` added."""
    candidate = PassengerSnapshot(
        id=request.id,
        request_tick=request.time,
        source=request.source,
        dest=request.dest,
    )
    remaining_onboard = tuple(p for p in elevator.onboard if p.dest != elevator.floor)
    return resolve_direction(
        LookState(
            floor=elevator.floor,
            direction=elevator.direction,
            onboard=remaining_onboard,
            waiting=(*elevator.waiting, candidate),
        )
    )


def _nearest_car_key(elevator: ElevatorSnapshot, request: Request) -> tuple[int, int, int]:
    """Ranking key ``(tier, distance, elevator_id)`` where smaller is better.

    Tiers:
      0 — idle-eligible (IDLE, REPOSITIONING, or finishing last drop-off), OR
          heading toward ``request.source`` in ``request.direction`` (and not
          already CLOSING at ``request.source``).
      1 — heading strictly toward ``request.source`` in the opposite direction.
      2 — moving away from ``request.source`` (or CLOSING at it with pending work).
    """
    distance = abs(elevator.floor - request.source)
    eff_dir = _effective_direction(elevator)
    req_dir = request.direction

    if eff_dir is Direction.IDLE:
        tier = 0
    else:
        at_source_can_board = (
            elevator.floor == request.source
            and elevator.door_state is not DoorState.CLOSING
        )
        strictly_towards = (
            (eff_dir is Direction.UP and elevator.floor < request.source)
            or (eff_dir is Direction.DOWN and elevator.floor > request.source)
        )
        if at_source_can_board and _at_source_departure_direction(elevator, request) is req_dir:
            tier = 0
        elif eff_dir is req_dir and strictly_towards:
            tier = 0
        elif strictly_towards:
            tier = 1
        else:
            tier = 2

    return (tier, distance, elevator.id)


def _zone_key_floor(request: Request) -> int:
    """Return the non-lobby keying floor: dest if source==1, source if dest==1, else dest."""
    if request.source == 1:
        return request.dest
    if request.dest == 1:
        return request.source
    return request.dest


class NearestCarDispatcher(Dispatcher):
    """Assigns each request to the closest eligible elevator, preferring cars
    already heading in the request's direction or idle, with lowest-ID tie-breaking."""

    name = "nearest_car"

    def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
        eligible = [
            e for e in snapshot.elevators if e.serves(request.source, request.dest)
        ]
        if not eligible:
            raise ValueError(
                f"No elevator serves both {request.source} and {request.dest}"
            )
        return min(eligible, key=lambda e: _nearest_car_key(e, request)).id


class ZoneBasedDispatcher(Dispatcher):
    """Assigns elevators across contiguous floor zones (equal or RTT-balanced),
    keying off the non-lobby floor and falling back to the nearest eligible car."""

    name = "zone_based"

    def __init__(
        self,
        *,
        mode: str = "equal",
        num_zones: int | None = None,
        zones: Sequence[Iterable[int]] | None = None,
        floor_weights: Mapping[int, float] | None = None,
        car_load_factor: float = 0.8,
    ) -> None:
        if mode not in ("equal", "balanced"):
            raise ValueError(f"mode must be 'equal' or 'balanced', got {mode!r}")
        if zones is not None and num_zones is not None:
            raise ValueError("Cannot specify both 'zones' and 'num_zones'")
        if num_zones is not None:
            num_zones = _validate_positive_int("num_zones", num_zones, minimum=1)

        validated_zones: tuple[frozenset[int], ...] | None = None
        if zones is not None:
            zone_list = list(zones)
            if not zone_list:
                raise ValueError("zones cannot be empty")
            parsed: list[frozenset[int]] = []
            for idx, raw_zone in enumerate(zone_list):
                floors: set[int] = set()
                for fl in raw_zone:
                    if not isinstance(fl, int) or isinstance(fl, bool) or fl < 1:
                        raise ValueError(f"zones[{idx}] contains invalid floor {fl!r}")
                    floors.add(fl)
                if not floors:
                    raise ValueError(f"zones[{idx}] cannot be empty")
                parsed.append(frozenset(floors))
            validated_zones = tuple(parsed)

        self._mode = mode
        self._num_zones = num_zones
        self._zones_spec = validated_zones
        self._floor_weights = _validate_floor_weights(floor_weights)
        self._car_load_factor = _validate_load_factor(car_load_factor)

        self._resolved_zones: tuple[frozenset[int], ...] = ()
        self._floor_to_cars: dict[int, tuple[int, ...]] | None = None

    @property
    def resolved_zones(self) -> tuple[frozenset[int], ...]:
        """Active floor zones resolved at the most recent ``reset(config)``."""
        return self._resolved_zones

    def _build_zones(
        self,
        *,
        num_floors: int,
        num_elevators: int,
        capacity: int,
        timing: TimingConfig,
    ) -> None:
        if self._zones_spec is not None:
            for idx, fs in enumerate(self._zones_spec):
                for fl in fs:
                    if fl > num_floors:
                        raise ValueError(
                            f"zones[{idx}] contains floor {fl} exceeding num_floors={num_floors}"
                        )
            num_z = len(self._zones_spec)
        elif self._num_zones is not None:
            num_z = min(self._num_zones, num_floors - 1)
        else:
            num_z = min(num_elevators, num_floors - 1)

        base_cars, extra_cars = divmod(num_elevators, num_z)
        zone_cars: list[tuple[int, ...]] = []
        car_idx = 0
        for z in range(num_z):
            count = base_cars + (1 if z < extra_cars else 0)
            zone_cars.append(tuple(range(car_idx, car_idx + count)))
            car_idx += count

        if self._zones_spec is not None:
            zones = self._zones_spec
        elif self._mode == "balanced":
            cars_per_bank = tuple(max(1, len(c)) for c in zone_cars)
            zones = compute_balanced_bands(
                num_floors,
                num_z,
                cars_per_bank=cars_per_bank,
                floor_weights=self._floor_weights,
                capacity=capacity,
                timing=timing,
                car_load_factor=self._car_load_factor,
            )
        else:
            zones = _equal_bands(num_floors, num_z)

        floor_map: dict[int, list[int]] = {}
        for z_floors, cars in zip(zones, zone_cars):
            for fl in z_floors:
                if fl == 1:
                    continue
                bucket = floor_map.setdefault(fl, [])
                for eid in cars:
                    if eid not in bucket:
                        bucket.append(eid)

        self._resolved_zones = zones
        self._floor_to_cars = {fl: tuple(eids) for fl, eids in floor_map.items()}

    def reset(self, config: SimulationConfig) -> None:
        self._build_zones(
            num_floors=config.num_floors,
            num_elevators=config.num_elevators,
            capacity=config.capacity,
            timing=config.timing,
        )

    def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
        eligible = [
            e for e in snapshot.elevators if e.serves(request.source, request.dest)
        ]
        if not eligible:
            raise ValueError(
                f"No elevator serves both {request.source} and {request.dest}"
            )

        if self._floor_to_cars is None:
            self._build_zones(
                num_floors=snapshot.num_floors,
                num_elevators=len(snapshot.elevators),
                capacity=snapshot.elevators[0].capacity,
                timing=snapshot.timing,
            )
        assert self._floor_to_cars is not None

        key_floor = _zone_key_floor(request)
        preferred_ids = self._floor_to_cars.get(key_floor, ())
        zone_eligible = [e for e in eligible if e.id in preferred_ids]
        candidates = zone_eligible if zone_eligible else eligible
        return min(candidates, key=lambda e: _nearest_car_key(e, request)).id


register_dispatcher(NearestCarDispatcher.name, NearestCarDispatcher)
register_dispatcher(ZoneBasedDispatcher.name, ZoneBasedDispatcher)
