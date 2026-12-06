"""Discrete-time destination-dispatch elevator simulation engine."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from elevator_bus.look import has_stops_strictly_ahead, resolve_direction
from elevator_bus.models import (
    Direction,
    DoorState,
    ElevatorSnapshot,
    ElevatorTickState,
    EventLog,
    PassengerEvent,
    PassengerSnapshot,
    RejectedRow,
    Request,
    SimulationConfig,
    SystemSnapshot,
    TickSnapshot,
)
from elevator_bus.strategies import (
    Dispatcher,
    IdlePolicy,
    RoundRobinDispatcher,
    StayIdlePolicy,
)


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
        if self.dest > self.source:
            return Direction.UP
        if self.dest < self.source:
            return Direction.DOWN
        return Direction.IDLE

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
    def is_idle_eligible(self) -> bool:
        return (
            not self.onboard
            and not self.waiting
            and self.door_state in (DoorState.IDLE, DoorState.REPOSITIONING)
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

        time_val = _parse_int(raw_time)
        if time_val is None or time_val < 0:
            rejected.append(RejectedRow(row, f"invalid time {raw_time!r}", idx))
            continue

        pid = str(raw_id).strip() if raw_id is not None else ""
        if not pid:
            rejected.append(RejectedRow(row, "empty passenger id", idx))
            continue
        if pid in seen_ids:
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

        if not any(src_val in fs and dest_val in fs for fs in served_sets):
            rejected.append(
                RejectedRow(row, f"no elevator serves both floor {src_val} and floor {dest_val}", idx)
            )
            continue

        seen_ids.add(pid)
        valid.append(Request(time=time_val, id=pid, source=src_val, dest=dest_val))

    # Stable sort by time, preserving original file order within each tick.
    valid.sort(key=lambda r: r.time)
    return valid, rejected


def _build_snapshot(
    tick: int,
    config: SimulationConfig,
    cars: Sequence[_CarState],
    revealed: tuple[Request, ...],
) -> SystemSnapshot:
    return SystemSnapshot(
        tick=tick,
        num_floors=config.num_floors,
        timing=config.timing,
        elevators=tuple(c.to_snapshot() for c in cars),
        revealed_requests=revealed,
    )


def run_simulation(
    requests: Iterable[Any],
    config: SimulationConfig | None = None,
    dispatcher: Dispatcher | None = None,
    idle_policy: IdlePolicy | None = None,
) -> EventLog:
    """Run a deterministic discrete-time elevator simulation and return the EventLog."""
    cfg = config or SimulationConfig()
    disp = dispatcher or RoundRobinDispatcher()
    idle = idle_policy or StayIdlePolicy()

    disp.reset(cfg)
    idle.reset(cfg)

    valid_requests, rejected_rows = _validate_requests(requests, cfg)
    requests_by_tick: dict[int, list[Request]] = defaultdict(list)
    for req in valid_requests:
        requests_by_tick[req.time].append(req)

    start_floors = cfg.resolved_starting_floors()
    served_sets = cfg.resolved_served_floors()
    cars = [
        _CarState(
            id=i,
            floor=start_floors[i],
            capacity=cfg.capacity,
            served_floors=served_sets[i],
        )
        for i in range(cfg.num_elevators)
    ]

    timing = cfg.timing
    tick_snapshots: list[TickSnapshot] = []
    events: list[PassengerEvent] = []
    total_valid = len(valid_requests)
    completed_count = 0

    t = 0
    while True:
        # Step 1: Advance MOVING / REPOSITIONING elevators and in-progress door timers.
        for car in cars:
            if car.door_state is DoorState.MOVING:
                if car.direction is Direction.UP:
                    car.floor += 1
                elif car.direction is Direction.DOWN:
                    car.floor -= 1
                if not (1 <= car.floor <= cfg.num_floors):
                    raise RuntimeError(
                        f"Elevator {car.id} moved out of bounds to floor {car.floor} at tick {t}"
                    )
            elif car.door_state is DoorState.REPOSITIONING:
                if car.idle_target is None or car.idle_target == car.floor:
                    car.idle_target = None
                    car.door_state = DoorState.IDLE
                    car.direction = Direction.IDLE
                else:
                    car.floor += 1 if car.idle_target > car.floor else -1
                    if car.floor == car.idle_target:
                        car.idle_target = None
                        car.door_state = DoorState.IDLE
                        car.direction = Direction.IDLE
            elif car.door_state in (
                DoorState.OPENING,
                DoorState.ALIGHTING,
                DoorState.BOARDING,
                DoorState.CLOSING,
            ):
                if car.phase_ticks_remaining > 0:
                    car.phase_ticks_remaining -= 1

        # Step 2: Reveal valid requests at time == t and assign via dispatcher (no peeking).
        revealed = tuple(requests_by_tick.get(t, ()))
        for req in revealed:
            events.append(
                PassengerEvent(
                    tick=t,
                    event_type="requested",
                    passenger_id=req.id,
                    floor=req.source,
                    source=req.source,
                    dest=req.dest,
                )
            )
            snapshot = _build_snapshot(t, cfg, cars, revealed)
            eid = disp.assign(req, snapshot)
            if (
                not isinstance(eid, int)
                or isinstance(eid, bool)
                or not (0 <= eid < cfg.num_elevators)
            ):
                raise InvalidAssignmentError(
                    f"Dispatcher {disp.name!r} returned invalid elevator id {eid!r} "
                    f"for request {req.id!r}"
                )
            target_car = cars[eid]
            if req.source not in target_car.served_floors or req.dest not in target_car.served_floors:
                raise InvalidAssignmentError(
                    f"Dispatcher {disp.name!r} assigned request {req.id!r} "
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
                    tick=t,
                    event_type="assigned",
                    passenger_id=req.id,
                    elevator_id=eid,
                    floor=req.source,
                    source=req.source,
                    dest=req.dest,
                )
            )

            # Immediately preempt any idle repositioning move.
            target_car.idle_since_tick = None
            if target_car.idle_target is not None or target_car.door_state is DoorState.REPOSITIONING:
                target_car.idle_target = None
                if target_car.door_state is DoorState.REPOSITIONING:
                    target_car.door_state = DoorState.IDLE
                    target_car.direction = Direction.IDLE

        # Step 3: Process stop actions at current floor with zero-delay phase chaining.
        for car in cars:
            if car.door_state in (DoorState.IDLE, DoorState.MOVING):
                if car.floor in car.served_floors:
                    has_alighting = any(p.dest == car.floor for p in car.onboard)
                    remaining_onboard = [p for p in car.onboard if p.dest != car.floor]
                    dep_dir = resolve_direction(
                        car.floor, car.direction, remaining_onboard, car.waiting
                    )
                    eligible_waiters = [
                        p
                        for p in car.waiting
                        if p.source == car.floor and p.direction is dep_dir
                    ]

                    if has_alighting:
                        car.door_state = DoorState.OPENING
                        car.phase_ticks_remaining = timing.door_open_ticks
                    elif eligible_waiters:
                        if len(car.onboard) >= car.capacity:
                            # Full-car bypass: do not open doors; log missed pickups.
                            for wp in eligible_waiters:
                                events.append(
                                    PassengerEvent(
                                        tick=t,
                                        event_type="missed_pickup",
                                        passenger_id=wp.id,
                                        elevator_id=car.id,
                                        floor=car.floor,
                                    )
                                )
                        else:
                            car.direction = dep_dir
                            car.door_state = DoorState.OPENING
                            car.phase_ticks_remaining = timing.door_open_ticks

            while (
                car.door_state
                in (
                    DoorState.OPENING,
                    DoorState.ALIGHTING,
                    DoorState.BOARDING,
                    DoorState.CLOSING,
                )
                and car.phase_ticks_remaining == 0
            ):
                if car.door_state is DoorState.OPENING:
                    alight_idx = _find_lifo_alight_index(car.onboard, car.floor)
                    if alight_idx is not None:
                        car.door_state = DoorState.ALIGHTING
                        car.active_passenger = car.onboard[alight_idx]
                        car.phase_ticks_remaining = timing.transfer_ticks_per_passenger
                    else:
                        car.direction = resolve_direction(
                            car.floor, car.direction, car.onboard, car.waiting
                        )
                        car.door_state = DoorState.BOARDING
                        car.active_passenger = None
                        car.phase_ticks_remaining = 0

                elif car.door_state is DoorState.ALIGHTING:
                    if car.active_passenger is not None:
                        p = car.active_passenger
                        car.onboard.remove(p)
                        car.active_passenger = None
                        completed_count += 1
                        events.append(
                            PassengerEvent(
                                tick=t,
                                event_type="alighted",
                                passenger_id=p.id,
                                elevator_id=car.id,
                                floor=car.floor,
                            )
                        )
                    alight_idx = _find_lifo_alight_index(car.onboard, car.floor)
                    if alight_idx is not None:
                        car.active_passenger = car.onboard[alight_idx]
                        car.phase_ticks_remaining = timing.transfer_ticks_per_passenger
                    else:
                        car.direction = resolve_direction(
                            car.floor, car.direction, car.onboard, car.waiting
                        )
                        car.door_state = DoorState.BOARDING
                        car.active_passenger = None
                        car.phase_ticks_remaining = 0

                elif car.door_state is DoorState.BOARDING:
                    if car.active_passenger is not None:
                        p = car.active_passenger
                        car.waiting.remove(p)
                        p.board_tick = t
                        car.onboard.append(p)
                        car.active_passenger = None
                        events.append(
                            PassengerEvent(
                                tick=t,
                                event_type="boarded",
                                passenger_id=p.id,
                                elevator_id=car.id,
                                floor=car.floor,
                            )
                        )
                    if car.direction is Direction.IDLE and car.waiting:
                        car.direction = resolve_direction(
                            car.floor, car.direction, car.onboard, car.waiting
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
                            for wp in eligible:
                                events.append(
                                    PassengerEvent(
                                        tick=t,
                                        event_type="missed_pickup",
                                        passenger_id=wp.id,
                                        elevator_id=car.id,
                                        floor=car.floor,
                                    )
                                )
                        car.door_state = DoorState.CLOSING
                        car.phase_ticks_remaining = timing.door_close_ticks

                elif car.door_state is DoorState.CLOSING:
                    car.door_state = DoorState.IDLE
                    car.active_passenger = None
                    break

        # Step 4: Resolve LOOK direction / MOVING vs IDLE, then consult idle policy.
        for car in cars:
            if car.door_state in (DoorState.IDLE, DoorState.MOVING):
                if car.onboard or car.waiting:
                    car.direction = resolve_direction(
                        car.floor, car.direction, car.onboard, car.waiting
                    )
                    if has_stops_strictly_ahead(
                        car.floor, car.direction, car.onboard, car.waiting
                    ):
                        car.door_state = DoorState.MOVING
                    else:
                        # Edge case: car just finished CLOSING with a waiter at its
                        # current floor and no stops elsewhere; keep IDLE so it
                        # opens on the next tick.
                        car.door_state = DoorState.IDLE
                else:
                    car.door_state = DoorState.IDLE
                    car.direction = Direction.IDLE
                    if car.idle_since_tick is None:
                        car.idle_since_tick = t

        idle_snapshot = _build_snapshot(t, cfg, cars, revealed)
        idle_targets = idle.choose_targets(idle_snapshot)
        for eid, target in idle_targets.items():
            if not (0 <= eid < cfg.num_elevators):
                raise ValueError(f"IdlePolicy {idle.name!r} returned invalid elevator id {eid!r}")
            car = cars[eid]
            if not car.is_idle_eligible:
                continue
            if target is None or target == car.floor:
                car.idle_target = None
                car.door_state = DoorState.IDLE
                car.direction = Direction.IDLE
            else:
                if target not in car.served_floors:
                    raise ValueError(
                        f"IdlePolicy {idle.name!r} targeted unserved floor {target} "
                        f"for elevator {eid}"
                    )
                car.idle_target = target
                car.door_state = DoorState.REPOSITIONING
                car.direction = Direction.UP if target > car.floor else Direction.DOWN

        # Step 5: Snapshot every elevator for tick t.
        tick_snapshots.append(
            TickSnapshot(
                tick=t,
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
        )

        if total_valid == 0 or completed_count == total_valid:
            break

        t += 1

    return EventLog(
        config=cfg,
        dispatcher_name=disp.name,
        idle_policy_name=idle.name,
        ticks=tuple(tick_snapshots),
        events=tuple(events),
        rejected=tuple(rejected_rows),
    )


def _find_lifo_alight_index(onboard: list[_Passenger], floor: int) -> int | None:
    for idx in range(len(onboard) - 1, -1, -1):
        if onboard[idx].dest == floor:
            return idx
    return None
