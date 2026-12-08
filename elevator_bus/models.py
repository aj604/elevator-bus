"""Core domain models, configuration, snapshots, and event log types."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any


class Direction(Enum):
    UP = 1
    DOWN = -1
    IDLE = 0

    def opposite(self) -> Direction:
        if self is Direction.UP:
            return Direction.DOWN
        if self is Direction.DOWN:
            return Direction.UP
        return Direction.IDLE

    @staticmethod
    def from_floors(source: int, dest: int) -> Direction:
        if dest > source:
            return Direction.UP
        if dest < source:
            return Direction.DOWN
        return Direction.IDLE


class DoorState(Enum):
    IDLE = "IDLE"
    REPOSITIONING = "REPOSITIONING"
    MOVING = "MOVING"
    OPENING = "OPENING"
    ALIGHTING = "ALIGHTING"
    BOARDING = "BOARDING"
    CLOSING = "CLOSING"

    @property
    def is_door_phase(self) -> bool:
        return self in _ACTIVE_DOOR_STATES


_ACTIVE_DOOR_STATES = frozenset(
    {
        DoorState.OPENING,
        DoorState.ALIGHTING,
        DoorState.BOARDING,
        DoorState.CLOSING,
    }
)


class EventType(Enum):
    REQUESTED = "requested"
    ASSIGNED = "assigned"
    BOARDED = "boarded"
    ALIGHTED = "alighted"
    MISSED_PICKUP = "missed_pickup"


def serves_trip(served_floors: frozenset[int], source: int, dest: int) -> bool:
    """Return True if `served_floors` includes both `source` and `dest`."""
    return source in served_floors and dest in served_floors


def _require_mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a JSON object, got {type(value).__name__}")
    return value


def _require_sequence(value: Any, label: str) -> list[Any]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{label} must be a JSON array, got {type(value).__name__}")
    return list(value)


@dataclass(frozen=True, slots=True)
class TimingConfig:
    door_open_ticks: int = 1
    transfer_ticks_per_passenger: int = 1
    door_close_ticks: int = 1

    def __post_init__(self) -> None:
        for name in (
            "door_open_ticks",
            "transfer_ticks_per_passenger",
            "door_close_ticks",
        ):
            val = getattr(self, name)
            if not isinstance(val, int) or isinstance(val, bool) or val < 0:
                raise ValueError(f"{name} must be a non-negative integer, got {val!r}")


@dataclass(frozen=True, slots=True)
class Request:
    time: int
    id: str
    source: int
    dest: int

    @property
    def direction(self) -> Direction:
        return Direction.from_floors(self.source, self.dest)


@dataclass(frozen=True, slots=True)
class SimulationConfig:
    num_floors: int = 10
    num_elevators: int = 2
    capacity: int = 8
    timing: TimingConfig = field(default_factory=TimingConfig)
    starting_floors: tuple[int, ...] | None = None
    served_floors: tuple[frozenset[int], ...] | None = None
    idle_prior_weights: Mapping[int, float] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.num_floors, int) or isinstance(self.num_floors, bool) or self.num_floors < 2:
            raise ValueError(f"num_floors must be >= 2, got {self.num_floors!r}")
        if not isinstance(self.num_elevators, int) or isinstance(self.num_elevators, bool) or self.num_elevators < 1:
            raise ValueError(f"num_elevators must be >= 1, got {self.num_elevators!r}")
        if not isinstance(self.capacity, int) or isinstance(self.capacity, bool) or self.capacity < 1:
            raise ValueError(f"capacity must be >= 1, got {self.capacity!r}")

        if self.starting_floors is not None:
            if len(self.starting_floors) != self.num_elevators:
                raise ValueError(
                    f"starting_floors length ({len(self.starting_floors)}) "
                    f"must equal num_elevators ({self.num_elevators})"
                )
            for idx, fl in enumerate(self.starting_floors):
                if not isinstance(fl, int) or isinstance(fl, bool) or fl < 1 or fl > self.num_floors:
                    raise ValueError(
                        f"starting_floors[{idx}]={fl!r} out of range 1..{self.num_floors}"
                    )

        if self.served_floors is not None:
            if len(self.served_floors) != self.num_elevators:
                raise ValueError(
                    f"served_floors length ({len(self.served_floors)}) "
                    f"must equal num_elevators ({self.num_elevators})"
                )
            for idx, floors in enumerate(self.served_floors):
                if not floors:
                    raise ValueError(f"served_floors[{idx}] cannot be empty")
                for fl in floors:
                    if not isinstance(fl, int) or isinstance(fl, bool) or fl < 1 or fl > self.num_floors:
                        raise ValueError(
                            f"served_floors[{idx}] contains out-of-range floor {fl!r}"
                        )

        if self.idle_prior_weights is not None:
            validated_weights: dict[int, float] = {}
            for fl, weight in self.idle_prior_weights.items():
                if not isinstance(fl, int) or isinstance(fl, bool) or fl < 1 or fl > self.num_floors:
                    raise ValueError(
                        f"idle_prior_weights floor {fl!r} out of range 1..{self.num_floors}"
                    )
                if (
                    not isinstance(weight, (int, float))
                    or isinstance(weight, bool)
                    or not math.isfinite(weight)
                    or weight < 0
                ):
                    raise ValueError(
                        f"idle_prior_weights[{fl}]={weight!r} must be a finite non-negative number"
                    )
                validated_weights[fl] = float(weight)
            object.__setattr__(self, "idle_prior_weights", MappingProxyType(validated_weights))

    def resolved_starting_floors(self) -> tuple[int, ...]:
        if self.starting_floors is not None:
            return self.starting_floors
        return tuple(1 for _ in range(self.num_elevators))

    def resolved_served_floors(self) -> tuple[frozenset[int], ...]:
        if self.served_floors is not None:
            return self.served_floors
        all_floors = frozenset(range(1, self.num_floors + 1))
        return tuple(all_floors for _ in range(self.num_elevators))

    def to_dict(self) -> dict[str, Any]:
        return {
            "num_floors": self.num_floors,
            "num_elevators": self.num_elevators,
            "capacity": self.capacity,
            "door_open_ticks": self.timing.door_open_ticks,
            "transfer_ticks_per_passenger": self.timing.transfer_ticks_per_passenger,
            "door_close_ticks": self.timing.door_close_ticks,
            "starting_floors": list(self.resolved_starting_floors()),
            "served_floors": [sorted(fs) for fs in self.resolved_served_floors()],
            "idle_prior_weights": (
                {fl: w for fl, w in sorted(self.idle_prior_weights.items())}
                if self.idle_prior_weights is not None
                else None
            ),
        }

    @classmethod
    def from_dict(cls, data: Any) -> SimulationConfig:
        obj = _require_mapping(data, "config")
        raw_weights = obj.get("idle_prior_weights")
        idle_weights: dict[int, float] | None = None
        if raw_weights is not None:
            weights_map = _require_mapping(raw_weights, "config.idle_prior_weights")
            idle_weights = {int(k): float(v) for k, v in weights_map.items()}
        raw_starting = obj.get("starting_floors")
        raw_served = obj.get("served_floors")
        return cls(
            num_floors=obj["num_floors"],
            num_elevators=obj["num_elevators"],
            capacity=obj["capacity"],
            timing=TimingConfig(
                door_open_ticks=obj["door_open_ticks"],
                transfer_ticks_per_passenger=obj["transfer_ticks_per_passenger"],
                door_close_ticks=obj["door_close_ticks"],
            ),
            starting_floors=(
                tuple(_require_sequence(raw_starting, "config.starting_floors"))
                if raw_starting is not None
                else None
            ),
            served_floors=(
                tuple(
                    frozenset(_require_sequence(fs, f"config.served_floors[{i}]"))
                    for i, fs in enumerate(_require_sequence(raw_served, "config.served_floors"))
                )
                if raw_served is not None
                else None
            ),
            idle_prior_weights=idle_weights,
        )


@dataclass(frozen=True, slots=True)
class PassengerSnapshot:
    id: str
    request_tick: int
    source: int
    dest: int
    board_tick: int | None = None

    @property
    def direction(self) -> Direction:
        return Direction.from_floors(self.source, self.dest)


@dataclass(frozen=True, slots=True)
class ElevatorSnapshot:
    id: int
    floor: int
    direction: Direction
    door_state: DoorState
    phase_ticks_remaining: int
    capacity: int
    served_floors: frozenset[int]
    onboard: tuple[PassengerSnapshot, ...]
    waiting: tuple[PassengerSnapshot, ...]
    idle_target: int | None
    idle_since_tick: int | None

    @property
    def load(self) -> int:
        return len(self.onboard)

    @property
    def is_idle_eligible(self) -> bool:
        """No onboard or waiting passengers. Ignores door state: the engine only
        applies an idle target to a car that is IDLE or REPOSITIONING."""
        return not self.onboard and not self.waiting

    def serves(self, source: int, dest: int) -> bool:
        return serves_trip(self.served_floors, source, dest)


@dataclass(frozen=True, slots=True)
class SystemSnapshot:
    tick: int
    num_floors: int
    timing: TimingConfig
    elevators: tuple[ElevatorSnapshot, ...]
    revealed_requests: tuple[Request, ...]


@dataclass(frozen=True, slots=True)
class ElevatorTickState:
    id: int
    floor: int
    direction: Direction
    door_state: DoorState
    load: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "floor": self.floor,
            "direction": self.direction.name,
            "door_state": self.door_state.value,
            "load": self.load,
        }

    @classmethod
    def from_dict(cls, data: Any) -> ElevatorTickState:
        obj = _require_mapping(data, "elevator_tick_state")
        return cls(
            id=int(obj["id"]),
            floor=int(obj["floor"]),
            direction=Direction[str(obj["direction"])],
            door_state=DoorState(str(obj["door_state"])),
            load=int(obj["load"]),
        )


@dataclass(frozen=True, slots=True)
class TickSnapshot:
    tick: int
    elevators: tuple[ElevatorTickState, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "tick": self.tick,
            "elevators": [e.to_dict() for e in self.elevators],
        }

    @classmethod
    def from_dict(cls, data: Any) -> TickSnapshot:
        obj = _require_mapping(data, "tick_snapshot")
        return cls(
            tick=int(obj["tick"]),
            elevators=tuple(
                ElevatorTickState.from_dict(e)
                for e in _require_sequence(obj["elevators"], "tick_snapshot.elevators")
            ),
        )


@dataclass(frozen=True, slots=True)
class PassengerEvent:
    tick: int
    event_type: EventType
    passenger_id: str
    elevator_id: int | None = None
    floor: int | None = None
    source: int | None = None
    dest: int | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "tick": self.tick,
            "event_type": self.event_type.value,
            "passenger_id": self.passenger_id,
        }
        if self.elevator_id is not None:
            d["elevator_id"] = self.elevator_id
        if self.floor is not None:
            d["floor"] = self.floor
        if self.source is not None:
            d["source"] = self.source
        if self.dest is not None:
            d["dest"] = self.dest
        return d

    @classmethod
    def from_dict(cls, data: Any) -> PassengerEvent:
        obj = _require_mapping(data, "event")
        return cls(
            tick=int(obj["tick"]),
            event_type=EventType(str(obj["event_type"])),
            passenger_id=str(obj["passenger_id"]),
            elevator_id=int(obj["elevator_id"]) if obj.get("elevator_id") is not None else None,
            floor=int(obj["floor"]) if obj.get("floor") is not None else None,
            source=int(obj["source"]) if obj.get("source") is not None else None,
            dest=int(obj["dest"]) if obj.get("dest") is not None else None,
        )


class _CsvHeaderDiagnostic(dict[str, Any]):
    """Internal sentinel row for CSVs missing required headers.

    Subclasses `dict` with no keys so `engine._validate_requests` takes the
    `Mapping` branch, hits `KeyError('time')` without claiming any passenger
    `id`, and builds a `RejectedRow` that `__post_init__` normalizes.
    """

    __slots__ = ("headers", "reason")

    def __init__(self, headers: tuple[str, ...] | list[str], reason: str) -> None:
        super().__init__()
        self.headers = tuple(headers)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class RejectedRow:
    raw: Any
    reason: str
    row_index: int | None = None

    def __post_init__(self) -> None:
        if isinstance(self.raw, _CsvHeaderDiagnostic):
            diag = self.raw
            object.__setattr__(self, "raw", list(diag.headers))
            object.__setattr__(self, "reason", diag.reason)
            object.__setattr__(self, "row_index", None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw": str(self.raw),
            "reason": self.reason,
            "row_index": self.row_index,
        }

    @classmethod
    def from_dict(cls, data: Any) -> RejectedRow:
        obj = _require_mapping(data, "rejected_row")
        raw_idx = obj.get("row_index")
        return cls(
            raw=obj["raw"],
            reason=str(obj["reason"]),
            row_index=int(raw_idx) if raw_idx is not None else None,
        )


@dataclass(frozen=True, slots=True)
class EventLog:
    config: SimulationConfig
    dispatcher_name: str
    idle_policy_name: str
    ticks: tuple[TickSnapshot, ...]
    events: tuple[PassengerEvent, ...]
    rejected: tuple[RejectedRow, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "config": self.config.to_dict(),
            "dispatcher": self.dispatcher_name,
            "idle_policy": self.idle_policy_name,
            "ticks": [t.to_dict() for t in self.ticks],
            "events": [e.to_dict() for e in self.events],
            "rejected": [r.to_dict() for r in self.rejected],
        }

    def to_json(self, indent: int | None = None) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    @classmethod
    def from_dict(cls, data: Any) -> EventLog:
        obj = _require_mapping(data, "event_log")
        config = SimulationConfig.from_dict(obj["config"])
        raw_ticks = _require_sequence(obj["ticks"], "event_log.ticks")
        if not raw_ticks:
            raise ValueError("event_log.ticks must contain at least one tick snapshot")
        ticks = tuple(TickSnapshot.from_dict(t) for t in raw_ticks)
        for snap in ticks:
            if len(snap.elevators) != config.num_elevators:
                raise ValueError(
                    f"tick {snap.tick} has {len(snap.elevators)} elevators, "
                    f"expected {config.num_elevators}"
                )
        raw_events = _require_sequence(obj["events"], "event_log.events")
        raw_rejected = _require_sequence(obj.get("rejected", ()), "event_log.rejected")
        return cls(
            config=config,
            dispatcher_name=str(obj["dispatcher"]),
            idle_policy_name=str(obj["idle_policy"]),
            ticks=ticks,
            events=tuple(PassengerEvent.from_dict(e) for e in raw_events),
            rejected=tuple(RejectedRow.from_dict(r) for r in raw_rejected),
        )

    @classmethod
    def from_json(cls, raw: str) -> EventLog:
        return cls.from_dict(json.loads(raw))
