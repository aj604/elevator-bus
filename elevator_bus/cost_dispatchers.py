"""Stop-jumping single-car LOOK rollout and cost/fairness dispatchers."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from elevator_bus.look import LookState, resolve_direction
from elevator_bus.models import (
    Direction,
    DoorState,
    ElevatorSnapshot,
    PassengerSnapshot,
    Request,
    SystemSnapshot,
    TimingConfig,
)
from elevator_bus.strategies import Dispatcher, resolve_dispatcher


@dataclass(frozen=True, slots=True)
class PassengerProjection:
    """Projected boarding and alighting ticks for one passenger in a car rollout."""

    passenger_id: str
    request_tick: int
    board_tick: int
    alight_tick: int

    @property
    def wait_time(self) -> int:
        return self.board_tick - self.request_tick

    @property
    def travel_time(self) -> int:
        return self.alight_tick - self.board_tick

    @property
    def total_time(self) -> int:
        return self.alight_tick - self.request_tick


@dataclass(slots=True)
class _SimPassenger:
    id: str
    request_tick: int
    source: int
    dest: int
    direction: Direction
    board_tick: int | None

    @classmethod
    def from_snapshot(cls, p: PassengerSnapshot, *, board_tick: int | None) -> _SimPassenger:
        return cls(p.id, p.request_tick, p.source, p.dest, p.direction, board_tick)


def _find_lifo_alight_index(onboard: Sequence[_SimPassenger], floor: int) -> int | None:
    for idx in range(len(onboard) - 1, -1, -1):
        if onboard[idx].dest == floor:
            return idx
    return None


def _first_fifo_eligible(
    waiting: Sequence[_SimPassenger], floor: int, direction: Direction
) -> _SimPassenger | None:
    for p in waiting:
        if p.source == floor and p.direction is direction:
            return p
    return None


def _maybe_open_at_floor(
    floor: int,
    direction: Direction,
    door_state: DoorState,
    rem: int,
    onboard: Sequence[_SimPassenger],
    waiting: Sequence[_SimPassenger],
    capacity: int,
    served_floors: frozenset[int],
    timing: TimingConfig,
) -> tuple[Direction, DoorState, int]:
    """Mirror engine._maybe_begin_stop without event logging."""
    if door_state not in (DoorState.IDLE, DoorState.MOVING) or floor not in served_floors:
        return direction, door_state, rem

    if any(p.dest == floor for p in onboard):
        return direction, DoorState.OPENING, timing.door_open_ticks

    dep_dir = resolve_direction(LookState(floor, direction, onboard, waiting))
    has_eligible = any(p.source == floor and p.direction is dep_dir for p in waiting)
    if has_eligible and len(onboard) < capacity:
        return dep_dir, DoorState.OPENING, timing.door_open_ticks

    return direction, door_state, rem


def _start_next_alight_or_board(
    floor: int,
    direction: Direction,
    onboard: Sequence[_SimPassenger],
    waiting: Sequence[_SimPassenger],
    timing: TimingConfig,
) -> tuple[DoorState, Direction, _SimPassenger | None, int]:
    """Mirror engine._start_next_alight_or_board."""
    alight_idx = _find_lifo_alight_index(onboard, floor)
    if alight_idx is not None:
        return (
            DoorState.ALIGHTING,
            direction,
            onboard[alight_idx],
            timing.transfer_ticks_per_passenger,
        )
    next_dir = resolve_direction(LookState(floor, direction, onboard, waiting))
    return DoorState.BOARDING, next_dir, None, 0


def _next_stop_floor(
    floor: int,
    direction: Direction,
    onboard: Sequence[_SimPassenger],
    waiting: Sequence[_SimPassenger],
    capacity: int,
    served_floors: frozenset[int],
) -> int:
    """Return the next floor strictly ahead in `direction` where the car will stop."""
    step = direction.value
    if step == 0:
        raise RuntimeError(f"No reachable next stop from floor {floor} in direction IDLE")

    has_room = len(onboard) < capacity
    best_dist: int | None = None
    best_floor: int | None = None

    for p in onboard:
        dist = (p.dest - floor) * step
        if dist > 0 and p.dest in served_floors and (best_dist is None or dist < best_dist):
            best_dist, best_floor = dist, p.dest

    if has_room:
        for p in waiting:
            dist = (p.source - floor) * step
            if (
                dist > 0
                and p.direction is direction
                and p.source in served_floors
                and (best_dist is None or dist < best_dist)
            ):
                best_dist, best_floor = dist, p.source

    if best_floor is not None:
        return best_floor

    if has_room:
        furthest_dist = 0
        furthest_floor: int | None = None
        for p in waiting:
            dist = (p.source - floor) * step
            if dist > furthest_dist and p.source in served_floors:
                furthest_dist, furthest_floor = dist, p.source
        if furthest_floor is not None:
            return furthest_floor

    raise RuntimeError(
        f"No reachable next stop from floor {floor} in direction {direction.name}"
    )


def rollout_car(
    elevator: ElevatorSnapshot,
    *,
    current_tick: int,
    timing: TimingConfig,
    extra_request: Request | None = None,
) -> dict[str, PassengerProjection]:
    """Run an exact, stop-jumping O(stops) LOOK rollout for a single elevator.

    Starts at Step 3 of `current_tick` (after `_advance_cars` and assignment) and
    returns projected board/alight ticks for all onboard and waiting passengers.
    """
    onboard = [_SimPassenger.from_snapshot(p, board_tick=p.board_tick) for p in elevator.onboard]
    waiting = [_SimPassenger.from_snapshot(p, board_tick=None) for p in elevator.waiting]

    floor = elevator.floor
    direction = elevator.direction
    door_state = elevator.door_state
    rem = elevator.phase_ticks_remaining
    capacity = elevator.capacity
    served_floors = elevator.served_floors

    # Reconstruct in-flight transfer passenger before appending extra_request.
    active_passenger: _SimPassenger | None = None
    if door_state is DoorState.ALIGHTING:
        alight_idx = _find_lifo_alight_index(onboard, floor)
        if alight_idx is not None:
            active_passenger = onboard[alight_idx]
    elif door_state is DoorState.BOARDING:
        active_passenger = _first_fifo_eligible(waiting, floor, direction)

    if extra_request is not None:
        waiting.append(
            _SimPassenger(
                extra_request.id,
                extra_request.time,
                extra_request.source,
                extra_request.dest,
                extra_request.direction,
                None,
            )
        )
        if door_state is DoorState.REPOSITIONING:
            door_state = DoorState.IDLE
            direction = Direction.IDLE

    if not onboard and not waiting:
        return {}

    projections: dict[str, PassengerProjection] = {}
    tick = current_tick

    while onboard or waiting:
        direction, door_state, rem = _maybe_open_at_floor(
            floor, direction, door_state, rem, onboard, waiting, capacity, served_floors, timing
        )

        while door_state.is_door_phase:
            if rem > 0:
                tick += rem
                rem = 0

            if door_state is DoorState.OPENING:
                door_state, direction, active_passenger, rem = _start_next_alight_or_board(
                    floor, direction, onboard, waiting, timing
                )

            elif door_state is DoorState.ALIGHTING:
                if active_passenger is not None:
                    p = active_passenger
                    onboard.remove(p)
                    active_passenger = None
                    if p.board_tick is None:
                        raise RuntimeError(f"Onboard passenger {p.id!r} missing board_tick")
                    projections[p.id] = PassengerProjection(p.id, p.request_tick, p.board_tick, tick)
                    if not onboard and not waiting:
                        return projections
                door_state, direction, active_passenger, rem = _start_next_alight_or_board(
                    floor, direction, onboard, waiting, timing
                )

            elif door_state is DoorState.BOARDING:
                if active_passenger is not None:
                    p = active_passenger
                    waiting.remove(p)
                    p.board_tick = tick
                    onboard.append(p)
                    active_passenger = None

                next_waiter = _first_fifo_eligible(waiting, floor, direction)
                if next_waiter is not None and len(onboard) < capacity:
                    active_passenger = next_waiter
                    rem = timing.transfer_ticks_per_passenger
                else:
                    door_state = DoorState.CLOSING
                    rem = timing.door_close_ticks

            elif door_state is DoorState.CLOSING:
                door_state = DoorState.IDLE
                active_passenger = None
                if direction is not Direction.IDLE:
                    break
                direction, door_state, rem = _maybe_open_at_floor(
                    floor, direction, door_state, rem, onboard, waiting, capacity, served_floors, timing
                )

        if not onboard and not waiting:
            break

        direction = resolve_direction(LookState(floor, direction, onboard, waiting))
        door_state = DoorState.MOVING

        next_floor = _next_stop_floor(floor, direction, onboard, waiting, capacity, served_floors)
        tick += abs(next_floor - floor)
        floor = next_floor

    return projections


@dataclass(frozen=True, slots=True)
class _CandidateMetrics:
    """Marginal total-time delta and net wait-time change counts for one elevator."""

    elevator_id: int
    marginal_total: int
    wait_counts: dict[int, int]


def _candidate_metrics(
    elevator: ElevatorSnapshot,
    request: Request,
    snapshot: SystemSnapshot,
    *,
    include_waits: bool,
) -> _CandidateMetrics:
    """Compute exact marginal total-time delta and wait-time change counts for `elevator`."""
    base = rollout_car(elevator, current_tick=snapshot.tick, timing=snapshot.timing)
    after = rollout_car(
        elevator, current_tick=snapshot.tick, timing=snapshot.timing, extra_request=request
    )

    new_proj = after[request.id]
    marginal_total = new_proj.total_time
    for pid, base_proj in base.items():
        marginal_total += after[pid].alight_tick - base_proj.alight_tick

    wait_counts: dict[int, int] = {}
    if include_waits:
        if new_proj.wait_time > 0:
            wait_counts[new_proj.wait_time] = 1
        for pid, base_proj in base.items():
            w_after, w_base = after[pid].wait_time, base_proj.wait_time
            if w_after != w_base:
                if w_after > 0:
                    wait_counts[w_after] = wait_counts.get(w_after, 0) + 1
                if w_base > 0:
                    wait_counts[w_base] = wait_counts.get(w_base, 0) - 1
        wait_counts = {w: c for w, c in wait_counts.items() if c != 0}

    return _CandidateMetrics(elevator.id, marginal_total, wait_counts)


def _sign(value: int) -> int:
    return -1 if value < 0 else (1 if value > 0 else 0)


def _compare_candidates(
    a: _CandidateMetrics,
    b: _CandidateMetrics,
    *,
    num_floors: int,
    fairness_weight: float,
    fairness_exponent: float,
) -> int:
    """Compare candidate objectives J(a) vs J(b) without float overflow.

    Returns -1 if J(a) < J(b), +1 if J(a) > J(b), and 0 on a tie.
    """
    diff_total = a.marginal_total - b.marginal_total
    if fairness_weight == 0.0:
        return _sign(diff_total)

    diff_counts: dict[int, int] = dict(a.wait_counts)
    for w, count in b.wait_counts.items():
        updated = diff_counts.get(w, 0) - count
        if updated:
            diff_counts[w] = updated
        else:
            diff_counts.pop(w, None)

    if not diff_counts:
        return _sign(diff_total)

    if fairness_exponent == 1.0 or fairness_exponent == 2.0:
        exp_int = int(fairness_exponent)
        delta_pow = sum(count * (w**exp_int) for w, count in diff_counts.items())
        if delta_pow == 0:
            return _sign(diff_total)
        pen_sign = 1 if delta_pow > 0 else -1
        if diff_total == 0 or (diff_total > 0) == (pen_sign > 0):
            return pen_sign
        scale = 1 if exp_int == 1 else num_floors
        ratio = (abs(diff_total) * scale) / abs(delta_pow)
        if ratio < fairness_weight:
            return pen_sign
        if ratio > fairness_weight:
            return -pen_sign
        return 0

    max_wait = max(diff_counts)
    scaled_diff = math.fsum(
        count * (1.0 if w == max_wait else (w / max_wait) ** fairness_exponent)
        for w, count in diff_counts.items()
    )
    if scaled_diff == 0.0:
        return _sign(diff_total)

    pen_sign = 1 if scaled_diff > 0.0 else -1
    if diff_total == 0 or (diff_total > 0) == (pen_sign > 0):
        return pen_sign

    log_total = math.log(abs(diff_total))
    log_penalty = (
        math.log(fairness_weight)
        + math.log(num_floors)
        + fairness_exponent * math.log(max_wait / num_floors)
        + math.log(abs(scaled_diff))
    )
    if log_total < log_penalty:
        return pen_sign
    if log_total > log_penalty:
        return -pen_sign
    return 0


def _select_best_elevator(
    request: Request,
    snapshot: SystemSnapshot,
    *,
    fairness_weight: float,
    fairness_exponent: float,
) -> int:
    best: _CandidateMetrics | None = None
    include_waits = fairness_weight > 0.0

    for elevator in snapshot.elevators:
        if not elevator.serves(request.source, request.dest):
            continue
        cand = _candidate_metrics(
            elevator,
            request,
            snapshot,
            include_waits=include_waits,
        )
        if best is None:
            best = cand
            continue
        cmp = _compare_candidates(
            cand,
            best,
            num_floors=snapshot.num_floors,
            fairness_weight=fairness_weight,
            fairness_exponent=fairness_exponent,
        )
        if cmp < 0 or (cmp == 0 and cand.elevator_id < best.elevator_id):
            best = cand

    if best is None:
        raise ValueError(f"No elevator serves both {request.source} and {request.dest}")
    return best.elevator_id


def _validate_fairness_param(name: str, value: float, *, minimum: float) -> float:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
        or value < minimum
    ):
        raise ValueError(f"{name} must be a finite number >= {minimum}, got {value!r}")
    return float(value)


class CostBasedDispatcher(Dispatcher):
    """Minimises marginal system-wide total time via exact stop-jumping LOOK rollout."""

    name = "cost_based"

    def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
        return _select_best_elevator(
            request, snapshot, fairness_weight=0.0, fairness_exponent=2.0
        )


class FairCostDispatcher(Dispatcher):
    """Minimises marginal total time plus scale-normalized convex wait-time penalty."""

    name = "fair_cost"
    DEFAULT_FAIRNESS_WEIGHT: float = 1.0
    DEFAULT_FAIRNESS_EXPONENT: float = 2.0

    def __init__(
        self,
        fairness_weight: float = DEFAULT_FAIRNESS_WEIGHT,
        fairness_exponent: float = DEFAULT_FAIRNESS_EXPONENT,
    ) -> None:
        self._fairness_weight = _validate_fairness_param(
            "fairness_weight", fairness_weight, minimum=0.0
        )
        self._fairness_exponent = _validate_fairness_param(
            "fairness_exponent", fairness_exponent, minimum=1.0
        )

    @property
    def fairness_weight(self) -> float:
        return self._fairness_weight

    @property
    def fairness_exponent(self) -> float:
        return self._fairness_exponent

    def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
        return _select_best_elevator(
            request,
            snapshot,
            fairness_weight=self._fairness_weight,
            fairness_exponent=self._fairness_exponent,
        )


def tune_fair_cost_dispatcher(
    entry: Dispatcher | str,
    *,
    fairness_weight: float | None = None,
    fairness_exponent: float | None = None,
) -> FairCostDispatcher:
    """Resolve `entry` and return a tuned built-in FairCostDispatcher, or raise ValueError."""
    resolved = resolve_dispatcher(entry)
    if type(resolved) is not FairCostDispatcher:
        label = repr(entry) if isinstance(entry, str) else type(resolved).__name__
        raise ValueError(
            f"Fairness tuning options require the built-in FairCostDispatcher, "
            f"but {label} resolved to {type(resolved).__name__}"
        )
    return FairCostDispatcher(
        fairness_weight=(
            resolved.fairness_weight if fairness_weight is None else fairness_weight
        ),
        fairness_exponent=(
            resolved.fairness_exponent if fairness_exponent is None else fairness_exponent
        ),
    )
