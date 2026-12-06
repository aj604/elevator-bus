"""Discrete-time destination-dispatch elevator simulation engine."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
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


def _normalize_id(raw_id: Any) -> str:
    return str(raw_id).strip() if raw_id is not None else ""


def _validate_requests(
    raw_requests: Iterable[Any],
    config: SimulationConfig,
) -> tuple[list[Request], list[RejectedRow]]:
    valid: list[Request] = []
    rejected: list[RejectedRow] = []
    seen_ids: set[str] = set()
    served_sets = config.resolved_served_floors()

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
                    seen_ids.add(pid)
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
        is_duplicate = bool(pid) and pid in seen_ids
        if pid:
            seen_ids.add(pid)

        time_val = _parse_int(raw_time)
        if time_val is None or time_val < 0:
            rejected.append(RejectedRow(row, f"invalid time {raw_time!r}", idx))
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


def run_simulation(
    requests: Iterable[Any],
    config: SimulationConfig,
    dispatcher: Dispatcher,
    idle_policy: IdlePolicy,
) -> EventLog:
    """Run a deterministic discrete-time elevator simulation and return the EventLog."""
    dispatcher.reset(config)
    idle_policy.reset(config)

    valid_requests, rejected_rows = _validate_requests(requests, config)
    requests_by_tick: dict[int, list[Request]] = defaultdict(list)
    for req in valid_requests:
        requests_by_tick[req.time].append(req)

    start_floors = config.resolved_starting_floors()
    served_sets = config.resolved_served_floors()
    cars = [
        _CarState(
            id=i,
            floor=start_floors[i],
            capacity=config.capacity,
            served_floors=served_sets[i],
        )
        for i in range(config.num_elevators)
    ]

    tick_snapshots: list[TickSnapshot] = []
    events: list[PassengerEvent] = []
    total_valid = len(valid_requests)
    completed_count = 0

    t = 0
    while True:
        _advance_cars(cars, config.num_floors, t)
        revealed = tuple(requests_by_tick.get(t, ()))
        _assign_revealed_requests(revealed, cars, dispatcher, config, t, events)
        completed_count += _process_stops(cars, config.timing, t, events)
        _resolve_movement_and_idle(cars, idle_policy, config, revealed, t)
        tick_snapshots.append(_snapshot_tick(cars, t))

        if total_valid == 0 or completed_count == total_valid:
            break
        t += 1

    return EventLog(
        config=config,
        dispatcher_name=dispatcher.name,
        idle_policy_name=idle_policy.name,
        ticks=tuple(tick_snapshots),
        events=tuple(events),
        rejected=tuple(rejected_rows),
    )
