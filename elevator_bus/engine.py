"""Discrete-time destination-dispatch elevator simulation engine."""

from __future__ import annotations

import bisect
import math
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from elevator_bus.look import LookState, resolve_direction
from elevator_bus.models import (
    Direction,
    DoorState,
    ElevatorSnapshot,
    ElevatorTickState,
    EventLog,
    EventType,
    PassengerEvent,
    PassengerSnapshot,
    RejectedRow,
    Request,
    SimulationConfig,
    SystemSnapshot,
    TickSnapshot,
    TimingConfig,
    serves_trip,
)
from elevator_bus.strategies import Dispatcher, IdlePolicy


class InvalidAssignmentError(ValueError):
    """Raised when a dispatcher assigns a request to an invalid or ineligible elevator."""


@dataclass(slots=True)
class _Passenger:
    id: str
    request_tick: int
    source: int
    dest: int
    board_tick: int | None = None

    @property
    def direction(self) -> Direction:
        return Direction.from_floors(self.source, self.dest)

    def to_snapshot(self) -> PassengerSnapshot:
        return PassengerSnapshot(
            id=self.id,
            request_tick=self.request_tick,
            source=self.source,
            dest=self.dest,
            board_tick=self.board_tick,
        )


@dataclass(slots=True)
class _CarState:
    id: int
    floor: int
    capacity: int
    served_floors: frozenset[int]
    direction: Direction = Direction.IDLE
    door_state: DoorState = DoorState.IDLE
    phase_ticks_remaining: int = 0
    onboard: list[_Passenger] = field(default_factory=list)
    waiting: list[_Passenger] = field(default_factory=list)
    active_passenger: _Passenger | None = None
    idle_target: int | None = None
    idle_since_tick: int | None = 0

    @property
    def accepts_idle_target(self) -> bool:
        """No pending passengers and not mid-stop (unlike the snapshot's is_idle_eligible)."""
        return (
            not self.onboard
            and not self.waiting
            and self.door_state in (DoorState.IDLE, DoorState.REPOSITIONING)
        )

    def serves(self, source: int, dest: int) -> bool:
        return serves_trip(self.served_floors, source, dest)

    def set_idle(self) -> None:
        self.idle_target = None
        self.door_state = DoorState.IDLE
        self.direction = Direction.IDLE

    def look_state(self, onboard: Sequence[_Passenger] | None = None) -> LookState:
        return LookState(
            floor=self.floor,
            direction=self.direction,
            onboard=self.onboard if onboard is None else onboard,
            waiting=self.waiting,
        )

    def to_snapshot(self) -> ElevatorSnapshot:
        return ElevatorSnapshot(
            id=self.id,
            floor=self.floor,
            direction=self.direction,
            door_state=self.door_state,
            phase_ticks_remaining=self.phase_ticks_remaining,
            capacity=self.capacity,
            served_floors=self.served_floors,
            onboard=tuple(p.to_snapshot() for p in self.onboard),
            waiting=tuple(p.to_snapshot() for p in self.waiting),
            idle_target=self.idle_target,
            idle_since_tick=self.idle_since_tick,
        )


def _parse_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            return int(s)
        except ValueError:
            return None
    return None


# Ceiling on an inferred floor count, so one typo'd floor cannot silently build
# (and simulate) an absurdly tall tower. Pass num_floors explicitly to exceed it.
MAX_INFERRED_FLOORS = 200


def infer_num_floors(requests: Iterable[Any], *, minimum: int) -> int:
    """Highest floor any plausible request references, never below `minimum`.

    Used only when the caller gives no floor count. A row sizes the building only
    if both endpoints are distinct floors in `1..MAX_INFERRED_FLOORS`; any other
    row is certain to be rejected, so it must not reshape the building (and its
    banking) for the valid rows.
    """
    highest = minimum
    for row in requests:
        if isinstance(row, Request):
            raw_src, raw_dest = row.source, row.dest
        elif isinstance(row, Mapping):
            raw_src, raw_dest = row.get("source"), row.get("dest")
        elif isinstance(row, (tuple, list)) and len(row) == 4:
            raw_src, raw_dest = row[2], row[3]
        else:
            continue
        src, dest = _parse_int(raw_src), _parse_int(raw_dest)
        if src is None or dest is None or src == dest:
            continue
        if 1 <= src <= MAX_INFERRED_FLOORS and 1 <= dest <= MAX_INFERRED_FLOORS:
            highest = max(highest, src, dest)
    return highest


def _normalize_id(raw_id: Any) -> str:
    return str(raw_id).strip() if raw_id is not None else ""


def _percentile(sorted_vals: Sequence[int], pct: float) -> float:
    """Linear-interpolation percentile (R-7) on a non-empty sorted sequence."""
    n = len(sorted_vals)
    if n == 1:
        return float(sorted_vals[0])
    pos = (n - 1) * (pct / 100.0)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo])


def _validate_request_batch(
    raw_requests: Iterable[Any],
    config: SimulationConfig,
    served_sets: tuple[frozenset[int], ...],
    *,
    is_id_seen: Callable[[str], bool],
    mark_id_seen: Callable[[str], None],
    expected_tick: int | None = None,
) -> tuple[list[Request], list[RejectedRow]]:
    valid: list[Request] = []
    rejected: list[RejectedRow] = []

    for idx, row in enumerate(raw_requests):
        if isinstance(row, Request):
            raw_time, raw_id, raw_src, raw_dest = row.time, row.id, row.source, row.dest
        elif isinstance(row, Mapping):
            try:
                raw_time = row["time"]
                raw_id = row["id"]
                raw_src = row["source"]
                raw_dest = row["dest"]
            except KeyError as exc:
                # A structurally rejected row still claims its id (SPEC "Validation").
                pid = _normalize_id(row.get("id"))
                if pid:
                    mark_id_seen(pid)
                rejected.append(RejectedRow(row, f"missing field {exc}", idx))
                continue
        elif isinstance(row, (tuple, list)):
            if len(row) != 4:
                rejected.append(
                    RejectedRow(row, f"expected 4 fields (time, id, source, dest), got {len(row)}", idx)
                )
                continue
            raw_time, raw_id, raw_src, raw_dest = row
        else:
            rejected.append(RejectedRow(row, f"unsupported request type {type(row).__name__}", idx))
            continue

        pid = _normalize_id(raw_id)
        is_duplicate = bool(pid) and is_id_seen(pid)
        if pid:
            mark_id_seen(pid)

        time_val = _parse_int(raw_time)
        if time_val is None or time_val < 0:
            rejected.append(RejectedRow(row, f"invalid time {raw_time!r}", idx))
            continue
        if expected_tick is not None and time_val != expected_tick:
            rejected.append(
                RejectedRow(
                    row,
                    f"request time {time_val} does not match current tick {expected_tick}",
                    idx,
                )
            )
            continue

        if not pid:
            rejected.append(RejectedRow(row, "empty passenger id", idx))
            continue
        if is_duplicate:
            rejected.append(RejectedRow(row, f"duplicate passenger id {pid!r}", idx))
            continue

        src_val = _parse_int(raw_src)
        dest_val = _parse_int(raw_dest)
        if src_val is None or dest_val is None:
            rejected.append(
                RejectedRow(row, f"non-integer floor source={raw_src!r}, dest={raw_dest!r}", idx)
            )
            continue

        if src_val < 1 or src_val > config.num_floors:
            rejected.append(
                RejectedRow(row, f"source floor {src_val} out of range 1..{config.num_floors}", idx)
            )
            continue
        if dest_val < 1 or dest_val > config.num_floors:
            rejected.append(
                RejectedRow(row, f"dest floor {dest_val} out of range 1..{config.num_floors}", idx)
            )
            continue
        if src_val == dest_val:
            rejected.append(RejectedRow(row, f"source equals dest ({src_val})", idx))
            continue

        if not any(serves_trip(fs, src_val, dest_val) for fs in served_sets):
            rejected.append(
                RejectedRow(row, f"no elevator serves both floor {src_val} and floor {dest_val}", idx)
            )
            continue

        valid.append(Request(time=time_val, id=pid, source=src_val, dest=dest_val))

    return valid, rejected


def _validate_requests(
    raw_requests: Iterable[Any],
    config: SimulationConfig,
) -> tuple[list[Request], list[RejectedRow]]:
    seen_ids: set[str] = set()
    valid, rejected = _validate_request_batch(
        raw_requests,
        config,
        config.resolved_served_floors(),
        is_id_seen=seen_ids.__contains__,
        mark_id_seen=seen_ids.add,
    )
    # Stable sort by time, preserving original file order within each tick.
    valid.sort(key=lambda r: r.time)
    return valid, rejected


def _find_lifo_alight_index(onboard: list[_Passenger], floor: int) -> int | None:
    for idx in range(len(onboard) - 1, -1, -1):
        if onboard[idx].dest == floor:
            return idx
    return None


def _record_missed_pickups(
    events: list[PassengerEvent],
    tick: int,
    car: _CarState,
    waiters: Sequence[_Passenger],
) -> None:
    for wp in waiters:
        events.append(
            PassengerEvent(
                tick=tick,
                event_type=EventType.MISSED_PICKUP,
                passenger_id=wp.id,
                elevator_id=car.id,
                floor=car.floor,
            )
        )


def _system_snapshot(
    cars: Sequence[_CarState],
    config: SimulationConfig,
    revealed: tuple[Request, ...],
    tick: int,
) -> SystemSnapshot:
    return SystemSnapshot(
        tick=tick,
        num_floors=config.num_floors,
        timing=config.timing,
        elevators=tuple(c.to_snapshot() for c in cars),
        revealed_requests=revealed,
    )


def _advance_cars(cars: Sequence[_CarState], num_floors: int, tick: int) -> None:
    """Step 1: Advance MOVING / REPOSITIONING elevators and in-progress door timers."""
    for car in cars:
        if car.door_state is DoorState.MOVING:
            if car.direction is Direction.UP:
                car.floor += 1
            elif car.direction is Direction.DOWN:
                car.floor -= 1
            if not (1 <= car.floor <= num_floors):
                raise RuntimeError(
                    f"Elevator {car.id} moved out of bounds to floor {car.floor} at tick {tick}"
                )
        elif car.door_state is DoorState.REPOSITIONING:
            # REPOSITIONING always carries an idle_target != floor; set_idle clears both.
            assert car.idle_target is not None
            car.floor += 1 if car.idle_target > car.floor else -1
            if car.floor == car.idle_target:
                car.set_idle()
        elif car.door_state.is_door_phase and car.phase_ticks_remaining > 0:
            car.phase_ticks_remaining -= 1


def _assign_revealed_requests(
    revealed: tuple[Request, ...],
    cars: Sequence[_CarState],
    dispatcher: Dispatcher,
    config: SimulationConfig,
    tick: int,
    events: list[PassengerEvent],
) -> None:
    """Step 2: Reveal valid requests at time == tick and assign via dispatcher."""
    for req in revealed:
        events.append(
            PassengerEvent(
                tick=tick,
                event_type=EventType.REQUESTED,
                passenger_id=req.id,
                floor=req.source,
                source=req.source,
                dest=req.dest,
            )
        )
        eid = dispatcher.assign(req, _system_snapshot(cars, config, revealed, tick))
        if (
            not isinstance(eid, int)
            or isinstance(eid, bool)
            or not (0 <= eid < config.num_elevators)
        ):
            raise InvalidAssignmentError(
                f"Dispatcher {dispatcher.name!r} returned invalid elevator id {eid!r} "
                f"for request {req.id!r}"
            )
        target_car = cars[eid]
        if not target_car.serves(req.source, req.dest):
            raise InvalidAssignmentError(
                f"Dispatcher {dispatcher.name!r} assigned request {req.id!r} "
                f"({req.source}->{req.dest}) to elevator {eid} which only serves "
                f"{sorted(target_car.served_floors)}"
            )

        target_car.waiting.append(
            _Passenger(
                id=req.id,
                request_tick=req.time,
                source=req.source,
                dest=req.dest,
            )
        )
        events.append(
            PassengerEvent(
                tick=tick,
                event_type=EventType.ASSIGNED,
                passenger_id=req.id,
                elevator_id=eid,
                floor=req.source,
                source=req.source,
                dest=req.dest,
            )
        )

        # Immediately preempt any idle repositioning move.
        target_car.idle_since_tick = None
        if target_car.door_state is DoorState.REPOSITIONING:
            target_car.set_idle()


def _maybe_begin_stop(
    car: _CarState,
    timing: TimingConfig,
    tick: int,
    events: list[PassengerEvent],
) -> None:
    if car.door_state not in (DoorState.IDLE, DoorState.MOVING):
        return
    if car.floor not in car.served_floors:
        return

    has_alighting = any(p.dest == car.floor for p in car.onboard)
    remaining_onboard = [p for p in car.onboard if p.dest != car.floor]
    dep_dir = resolve_direction(car.look_state(onboard=remaining_onboard))
    eligible_waiters = [
        p for p in car.waiting if p.source == car.floor and p.direction is dep_dir
    ]

    if has_alighting:
        car.door_state = DoorState.OPENING
        car.phase_ticks_remaining = timing.door_open_ticks
    elif eligible_waiters:
        if len(car.onboard) >= car.capacity:
            # Full-car bypass: do not open doors; log missed pickups.
            _record_missed_pickups(events, tick, car, eligible_waiters)
        else:
            car.direction = dep_dir
            car.door_state = DoorState.OPENING
            car.phase_ticks_remaining = timing.door_open_ticks


def _start_next_alight_or_board(car: _CarState, timing: TimingConfig) -> None:
    alight_idx = _find_lifo_alight_index(car.onboard, car.floor)
    if alight_idx is not None:
        car.door_state = DoorState.ALIGHTING
        car.active_passenger = car.onboard[alight_idx]
        car.phase_ticks_remaining = timing.transfer_ticks_per_passenger
    else:
        car.direction = resolve_direction(car.look_state())
        car.door_state = DoorState.BOARDING
        car.active_passenger = None
        car.phase_ticks_remaining = 0


def _advance_door_phases(
    car: _CarState,
    timing: TimingConfig,
    tick: int,
    events: list[PassengerEvent],
) -> int:
    completed = 0
    while car.door_state.is_door_phase and car.phase_ticks_remaining == 0:
        if car.door_state is DoorState.OPENING:
            _start_next_alight_or_board(car, timing)

        elif car.door_state is DoorState.ALIGHTING:
            if car.active_passenger is not None:
                p = car.active_passenger
                car.onboard.remove(p)
                car.active_passenger = None
                completed += 1
                events.append(
                    PassengerEvent(
                        tick=tick,
                        event_type=EventType.ALIGHTED,
                        passenger_id=p.id,
                        elevator_id=car.id,
                        floor=car.floor,
                    )
                )
            _start_next_alight_or_board(car, timing)

        elif car.door_state is DoorState.BOARDING:
            if car.active_passenger is not None:
                p = car.active_passenger
                car.waiting.remove(p)
                p.board_tick = tick
                car.onboard.append(p)
                car.active_passenger = None
                events.append(
                    PassengerEvent(
                        tick=tick,
                        event_type=EventType.BOARDED,
                        passenger_id=p.id,
                        elevator_id=car.id,
                        floor=car.floor,
                    )
                )
            eligible = [
                p
                for p in car.waiting
                if p.source == car.floor and p.direction is car.direction
            ]
            if eligible and len(car.onboard) < car.capacity:
                car.active_passenger = eligible[0]  # FIFO
                car.phase_ticks_remaining = timing.transfer_ticks_per_passenger
            else:
                if eligible and len(car.onboard) >= car.capacity:
                    _record_missed_pickups(events, tick, car, eligible)
                car.door_state = DoorState.CLOSING
                car.phase_ticks_remaining = timing.door_close_ticks

        elif car.door_state is DoorState.CLOSING:
            car.door_state = DoorState.IDLE
            car.active_passenger = None
            if car.direction is not Direction.IDLE:
                # Mid-sweep: the car departs, and anyone who arrived during
                # CLOSING waits for the next sweep.
                break
            # The car closed with nothing pending, so it is idle: a passenger
            # assigned at its floor while it closed opens the doors this tick.
            _maybe_begin_stop(car, timing, tick, events)

    return completed


def _process_stops(
    cars: Sequence[_CarState],
    timing: TimingConfig,
    tick: int,
    events: list[PassengerEvent],
) -> int:
    """Step 3: Begin stops and advance door phases with zero-delay chaining."""
    completed = 0
    for car in cars:
        _maybe_begin_stop(car, timing, tick, events)
        completed += _advance_door_phases(car, timing, tick, events)
    return completed


def _resolve_movement_and_idle(
    cars: Sequence[_CarState],
    idle_policy: IdlePolicy,
    config: SimulationConfig,
    revealed: tuple[Request, ...],
    tick: int,
) -> None:
    """Step 4: Resolve LOOK direction / MOVING vs IDLE, then consult idle policy."""
    for car in cars:
        if car.door_state not in (DoorState.IDLE, DoorState.MOVING):
            continue
        if car.onboard or car.waiting:
            # Step 3 already opened for any work at this floor, so what is left
            # lies strictly ahead in the resolved direction.
            car.direction = resolve_direction(car.look_state())
            car.door_state = DoorState.MOVING
        else:
            car.set_idle()
            if car.idle_since_tick is None:
                car.idle_since_tick = tick

    idle_targets = idle_policy.choose_targets(_system_snapshot(cars, config, revealed, tick))
    for eid, target in idle_targets.items():
        if not (0 <= eid < config.num_elevators):
            raise ValueError(
                f"IdlePolicy {idle_policy.name!r} returned invalid elevator id {eid!r}"
            )
        car = cars[eid]
        if not car.accepts_idle_target:
            continue
        if target is None or target == car.floor:
            car.set_idle()
        else:
            if target not in car.served_floors:
                raise ValueError(
                    f"IdlePolicy {idle_policy.name!r} targeted unserved floor {target} "
                    f"for elevator {eid}"
                )
            car.idle_target = target
            car.door_state = DoorState.REPOSITIONING
            car.direction = Direction.UP if target > car.floor else Direction.DOWN


def _snapshot_tick(cars: Sequence[_CarState], tick: int) -> TickSnapshot:
    """Step 5: Snapshot every elevator's state for `tick`."""
    return TickSnapshot(
        tick=tick,
        elevators=tuple(
            ElevatorTickState(
                id=c.id,
                floor=c.floor,
                direction=c.direction,
                door_state=c.door_state,
                load=len(c.onboard),
            )
            for c in cars
        ),
    )


@dataclass(frozen=True, slots=True)
class TickStepResult:
    """Snapshot, events, rejected inputs, and rolling metrics for a single tick."""

    snapshot: TickSnapshot
    events: tuple[PassengerEvent, ...]
    rejected: tuple[RejectedRow, ...]
    total_requested: int
    total_delivered: int
    active_waiting: int
    active_riding: int
    missed_pickups: int
    avg_wait: float | None
    p95_wait: float | None
    max_wait: float | None
    avg_total: float | None
    idle_share: float
    throughput_per_100_ticks: float

    @property
    def tick(self) -> int:
        return self.snapshot.tick

    def to_dict(self) -> dict[str, Any]:
        return {
            "tick": self.snapshot.tick,
            "snapshot": self.snapshot.to_dict(),
            "events": [e.to_dict() for e in self.events],
            "rejected": [r.to_dict() for r in self.rejected],
            "metrics": {
                "total_requested": self.total_requested,
                "total_delivered": self.total_delivered,
                "active_waiting": self.active_waiting,
                "active_riding": self.active_riding,
                "missed_pickups": self.missed_pickups,
                "avg_wait": self.avg_wait,
                "p95_wait": self.p95_wait,
                "max_wait": self.max_wait,
                "avg_total": self.avg_total,
                "idle_share": self.idle_share,
                "throughput_per_100_ticks": self.throughput_per_100_ticks,
            },
        }


class SimulationSession:
    """Stateful tick-by-tick elevator simulation sharing the canonical 5-step pipeline."""

    def __init__(
        self,
        config: SimulationConfig,
        dispatcher: Dispatcher,
        idle_policy: IdlePolicy,
        *,
        max_history_ticks: int | None = None,
        rolling_window: int | None = None,
        compute_metrics: bool = True,
    ) -> None:
        if max_history_ticks is not None and (
            not isinstance(max_history_ticks, int)
            or isinstance(max_history_ticks, bool)
            or max_history_ticks < 1
        ):
            raise ValueError(
                f"max_history_ticks must be an integer >= 1 or None, got {max_history_ticks!r}"
            )
        if rolling_window is not None and (
            not isinstance(rolling_window, int)
            or isinstance(rolling_window, bool)
            or rolling_window < 1
        ):
            raise ValueError(
                f"rolling_window must be an integer >= 1 or None, got {rolling_window!r}"
            )
        if not isinstance(compute_metrics, bool):
            raise ValueError(f"compute_metrics must be a bool, got {compute_metrics!r}")

        self._config = config
        self._dispatcher = dispatcher
        self._idle_policy = idle_policy
        self._max_history_ticks = max_history_ticks
        self._compute_metrics = compute_metrics

        dispatcher.reset(config)
        idle_policy.reset(config)

        self._served_sets = config.resolved_served_floors()
        start_floors = config.resolved_starting_floors()
        self._cars = [
            _CarState(
                id=i,
                floor=start_floors[i],
                capacity=config.capacity,
                served_floors=self._served_sets[i],
            )
            for i in range(config.num_elevators)
        ]

        self._tick = 0
        self._tick_snapshots: deque[TickSnapshot] = deque(maxlen=max_history_ticks)
        self._events_by_tick: deque[tuple[PassengerEvent, ...]] = deque(
            maxlen=max_history_ticks
        )
        self._rejected_by_tick: deque[tuple[RejectedRow, ...]] = deque(
            maxlen=max_history_ticks
        )

        # Passenger ID tracking: unbounded set when history is unbounded;
        # O(max_history_ticks + active) refcounted sliding window when bounded.
        self._seen_ids: set[str] | None = set() if max_history_ticks is None else None
        self._recent_ids_by_tick: deque[tuple[str, ...]] = deque()
        self._recent_id_counts: dict[str, int] = {}
        self._active_request_ticks: dict[str, int] = {}

        # Cumulative counters and rolling latency windows.
        self._total_requested = 0
        self._total_delivered = 0
        self._missed_pickups = 0
        self._cumulative_idle_car_ticks = 0

        if rolling_window is not None:
            metrics_maxlen: int | None = rolling_window
        elif max_history_ticks is not None:
            metrics_maxlen = max(200, max_history_ticks)
        else:
            metrics_maxlen = None
        self._metrics_maxlen = metrics_maxlen
        self._wait_samples: deque[int] = deque(maxlen=metrics_maxlen)
        self._sorted_waits: list[int] = []
        self._total_samples: deque[int] = deque(maxlen=metrics_maxlen)
        self._wait_sum = 0
        self._total_sum = 0
        self._wait_stats_dirty = False
        self._cached_avg_wait: float | None = None
        self._cached_p95_wait: float | None = None
        self._cached_max_wait: float | None = None

    @property
    def config(self) -> SimulationConfig:
        return self._config

    @property
    def dispatcher(self) -> Dispatcher:
        return self._dispatcher

    @property
    def idle_policy(self) -> IdlePolicy:
        return self._idle_policy

    @property
    def tick(self) -> int:
        return self._tick

    @property
    def max_history_ticks(self) -> int | None:
        return self._max_history_ticks

    @property
    def total_requested(self) -> int:
        return self._total_requested

    @property
    def total_delivered(self) -> int:
        return self._total_delivered

    @property
    def missed_pickups(self) -> int:
        return self._missed_pickups

    @property
    def active_waiting(self) -> int:
        return sum(len(c.waiting) for c in self._cars)

    @property
    def active_riding(self) -> int:
        return sum(len(c.onboard) for c in self._cars)

    def _record_wait(self, wait_ticks: int) -> None:
        if self._metrics_maxlen is not None and len(self._wait_samples) == self._metrics_maxlen:
            evicted = self._wait_samples[0]
            self._wait_sum -= evicted
            idx = bisect.bisect_left(self._sorted_waits, evicted)
            del self._sorted_waits[idx]
        self._wait_samples.append(wait_ticks)
        bisect.insort(self._sorted_waits, wait_ticks)
        self._wait_sum += wait_ticks
        self._wait_stats_dirty = True

    def _record_total(self, total_ticks: int) -> None:
        if self._metrics_maxlen is not None and len(self._total_samples) == self._metrics_maxlen:
            self._total_sum -= self._total_samples[0]
        self._total_samples.append(total_ticks)
        self._total_sum += total_ticks

    def _commit_bounded_ids(self, claimed_ids: tuple[str, ...]) -> None:
        assert self._max_history_ticks is not None
        if len(self._recent_ids_by_tick) == self._max_history_ticks:
            evicted = self._recent_ids_by_tick.popleft()
            for old_pid in evicted:
                remaining = self._recent_id_counts[old_pid] - 1
                if remaining <= 0:
                    del self._recent_id_counts[old_pid]
                else:
                    self._recent_id_counts[old_pid] = remaining
        self._recent_ids_by_tick.append(claimed_ids)
        for pid in claimed_ids:
            self._recent_id_counts[pid] = self._recent_id_counts.get(pid, 0) + 1

    def step(self, new_requests: Sequence[Request] | Iterable[Any] = ()) -> TickStepResult:
        """Advance the simulation by one tick with optional requests arriving at `self.tick`."""
        tick = self._tick
        claimed_this_tick: list[str] = []
        claimed_set: set[str] = set()

        def _is_seen(pid: str) -> bool:
            if pid in claimed_set:
                return True
            if self._seen_ids is not None:
                return pid in self._seen_ids
            return pid in self._active_request_ticks or pid in self._recent_id_counts

        def _mark_seen(pid: str) -> None:
            if pid not in claimed_set:
                claimed_set.add(pid)
                claimed_this_tick.append(pid)

        valid_requests, rejected_rows = _validate_request_batch(
            new_requests,
            self._config,
            self._served_sets,
            is_id_seen=_is_seen,
            mark_id_seen=_mark_seen,
            expected_tick=tick,
        )

        tick_events: list[PassengerEvent] = []
        revealed = tuple(valid_requests)

        _advance_cars(self._cars, self._config.num_floors, tick)
        _assign_revealed_requests(
            revealed, self._cars, self._dispatcher, self._config, tick, tick_events
        )
        _process_stops(self._cars, self._config.timing, tick, tick_events)
        _resolve_movement_and_idle(
            self._cars, self._idle_policy, self._config, revealed, tick
        )
        snapshot = _snapshot_tick(self._cars, tick)

        for ev in tick_events:
            if ev.event_type is EventType.REQUESTED:
                if self._compute_metrics or self._seen_ids is None:
                    self._active_request_ticks[ev.passenger_id] = ev.tick
                self._total_requested += 1
            elif ev.event_type is EventType.BOARDED:
                if self._compute_metrics:
                    rt = self._active_request_ticks[ev.passenger_id]
                    self._record_wait(ev.tick - rt)
            elif ev.event_type is EventType.ALIGHTED:
                if self._compute_metrics:
                    rt = self._active_request_ticks.pop(ev.passenger_id)
                    self._record_total(ev.tick - rt)
                elif self._seen_ids is None:
                    self._active_request_ticks.pop(ev.passenger_id, None)
                self._total_delivered += 1
                if self._seen_ids is None:
                    _mark_seen(ev.passenger_id)
            elif ev.event_type is EventType.MISSED_PICKUP:
                self._missed_pickups += 1

        if self._seen_ids is not None:
            self._seen_ids.update(claimed_this_tick)
        else:
            self._commit_bounded_ids(tuple(claimed_this_tick))

        events_tuple = tuple(tick_events)
        rejected_tuple = tuple(rejected_rows)
        self._tick_snapshots.append(snapshot)
        self._events_by_tick.append(events_tuple)
        self._rejected_by_tick.append(rejected_tuple)

        self._tick += 1
        ticks_elapsed = self._tick

        if self._compute_metrics:
            self._cumulative_idle_car_ticks += sum(
                1
                for c in self._cars
                if c.door_state in (DoorState.IDLE, DoorState.REPOSITIONING)
            )
            idle_share = self._cumulative_idle_car_ticks / (
                ticks_elapsed * self._config.num_elevators
            )
            throughput_per_100_ticks = (self._total_delivered / ticks_elapsed) * 100.0

            if self._wait_stats_dirty:
                self._cached_avg_wait = self._wait_sum / len(self._sorted_waits)
                self._cached_p95_wait = _percentile(self._sorted_waits, 95.0)
                self._cached_max_wait = float(self._sorted_waits[-1])
                self._wait_stats_dirty = False

            avg_total = (
                self._total_sum / len(self._total_samples)
                if self._total_samples
                else None
            )
        else:
            idle_share = 0.0
            throughput_per_100_ticks = 0.0
            avg_total = None

        return TickStepResult(
            snapshot=snapshot,
            events=events_tuple,
            rejected=rejected_tuple,
            total_requested=self._total_requested,
            total_delivered=self._total_delivered,
            active_waiting=self.active_waiting,
            active_riding=self.active_riding,
            missed_pickups=self._missed_pickups,
            avg_wait=self._cached_avg_wait,
            p95_wait=self._cached_p95_wait,
            max_wait=self._cached_max_wait,
            avg_total=avg_total,
            idle_share=idle_share,
            throughput_per_100_ticks=throughput_per_100_ticks,
        )

    def to_event_log(self) -> EventLog:
        """Snapshot the retained history into a valid, serializable EventLog.

        When bounded history (`max_history_ticks`) has evicted earlier ticks,
        retained tick snapshots and events are rebased to start at ``0`` and
        orphaned events for passengers requested before the retained window are
        excluded so offline summaries and HTML playback stay consistent.
        """
        if self._tick_snapshots:
            base_tick = self._tick_snapshots[0].tick
            if base_tick > 0:
                ticks = tuple(
                    TickSnapshot(tick=snap.tick - base_tick, elevators=snap.elevators)
                    for snap in self._tick_snapshots
                )
                raw_events = tuple(
                    ev for bucket in self._events_by_tick for ev in bucket
                )
                window_pids = {
                    ev.passenger_id
                    for ev in raw_events
                    if ev.event_type is EventType.REQUESTED
                }
                events = tuple(
                    PassengerEvent(
                        tick=ev.tick - base_tick,
                        event_type=ev.event_type,
                        passenger_id=ev.passenger_id,
                        elevator_id=ev.elevator_id,
                        floor=ev.floor,
                        source=ev.source,
                        dest=ev.dest,
                    )
                    for ev in raw_events
                    if ev.passenger_id in window_pids
                )
            else:
                ticks = tuple(self._tick_snapshots)
                events = tuple(ev for bucket in self._events_by_tick for ev in bucket)
        else:
            ticks = (_snapshot_tick(self._cars, 0),)
            events = ()
        rejected = tuple(row for bucket in self._rejected_by_tick for row in bucket)
        return EventLog(
            config=self._config,
            dispatcher_name=self._dispatcher.name,
            idle_policy_name=self._idle_policy.name,
            ticks=ticks,
            events=events,
            rejected=rejected,
        )


def run_simulation(
    requests: Iterable[Any],
    config: SimulationConfig,
    dispatcher: Dispatcher,
    idle_policy: IdlePolicy,
) -> EventLog:
    """Run a deterministic discrete-time elevator simulation and return the EventLog."""
    session = SimulationSession(config, dispatcher, idle_policy, compute_metrics=False)
    valid_requests, rejected_rows = _validate_requests(requests, config)
    requests_by_tick: dict[int, list[Request]] = defaultdict(list)
    for req in valid_requests:
        requests_by_tick[req.time].append(req)
    total_valid = len(valid_requests)

    while True:
        result = session.step(requests_by_tick.get(session.tick, ()))
        if total_valid == 0 or result.total_delivered == total_valid:
            break

    log = session.to_event_log()
    if rejected_rows:
        return EventLog(
            config=log.config,
            dispatcher_name=log.dispatcher_name,
            idle_policy_name=log.idle_policy_name,
            ticks=log.ticks,
            events=log.events,
            rejected=tuple(rejected_rows),
        )
    return log
