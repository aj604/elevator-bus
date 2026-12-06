"""Strategy interfaces for dispatchers and idle policies, plus Phase 1 baselines."""

from __future__ import annotations

from abc import ABC, abstractmethod

from elevator_bus.models import Request, SimulationConfig, SystemSnapshot


class Dispatcher(ABC):
    """Assigns a single revealed request to an eligible elevator."""

    name: str = "dispatcher"

    def reset(self, config: SimulationConfig) -> None:
        """Called by the engine at tick 0 to clear any per-run internal state."""

    @abstractmethod
    def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
        """Return the elevator id assigned to serve `request`."""


class IdlePolicy(ABC):
    """Chooses staging target floors for idle / repositioning elevators."""

    name: str = "idle_policy"

    def reset(self, config: SimulationConfig) -> None:
        """Called by the engine at tick 0 to clear any per-run internal state."""

    @abstractmethod
    def choose_targets(self, snapshot: SystemSnapshot) -> dict[int, int | None]:
        """Return `{elevator_id: target_floor_or_None}` for idle-eligible elevators."""


class RoundRobinDispatcher(Dispatcher):
    """Cycles deterministically across eligible elevators serving both floors."""

    name = "round_robin"

    def __init__(self) -> None:
        self._cursor: int = 0

    def reset(self, config: SimulationConfig) -> None:
        self._cursor = 0

    def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
        eligible = [
            e.id
            for e in snapshot.elevators
            if request.source in e.served_floors and request.dest in e.served_floors
        ]
        if not eligible:
            raise ValueError(
                f"No elevator serves both {request.source} and {request.dest}"
            )
        chosen = eligible[self._cursor % len(eligible)]
        self._cursor += 1
        return chosen


class StayIdlePolicy(IdlePolicy):
    """Leaves idle elevators at the floor where their last trip ended."""

    name = "stay"

    def choose_targets(self, snapshot: SystemSnapshot) -> dict[int, int | None]:
        return {e.id: None for e in snapshot.elevators if e.is_idle_eligible}
