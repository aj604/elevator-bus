"""Public API for the elevator_bus discrete-time elevator simulator."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from elevator_bus.engine import InvalidAssignmentError, run_simulation
from elevator_bus.io import (
    DistributionStats,
    ElevatorSummary,
    SummaryStats,
    compute_summary,
    format_positions_csv,
    format_summary,
    load_requests_csv,
    write_positions_csv,
    write_summary,
)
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
    TimingConfig,
)
from elevator_bus.strategies import (
    Dispatcher,
    IdlePolicy,
    RoundRobinDispatcher,
    StayIdlePolicy,
)


def simulate(
    requests: Iterable[Any],
    *,
    num_floors: int = 10,
    num_elevators: int = 2,
    capacity: int = 8,
    door_open_ticks: int = 1,
    transfer_ticks_per_passenger: int = 1,
    door_close_ticks: int = 1,
    starting_floors: Sequence[int] | None = None,
    served_floors: Sequence[Iterable[int]] | None = None,
    dispatcher: Dispatcher | None = None,
    idle_policy: IdlePolicy | None = None,
    config: SimulationConfig | None = None,
) -> EventLog:
    """Run an elevator simulation on a plain list of requests with sensible defaults."""
    if config is None:
        config = SimulationConfig(
            num_floors=num_floors,
            num_elevators=num_elevators,
            capacity=capacity,
            timing=TimingConfig(
                door_open_ticks=door_open_ticks,
                transfer_ticks_per_passenger=transfer_ticks_per_passenger,
                door_close_ticks=door_close_ticks,
            ),
            starting_floors=tuple(starting_floors) if starting_floors is not None else None,
            served_floors=(
                tuple(frozenset(fs) for fs in served_floors)
                if served_floors is not None
                else None
            ),
        )
    return run_simulation(
        requests,
        config=config,
        dispatcher=dispatcher,
        idle_policy=idle_policy,
    )


__all__ = [
    "Direction",
    "Dispatcher",
    "DistributionStats",
    "DoorState",
    "ElevatorSnapshot",
    "ElevatorSummary",
    "ElevatorTickState",
    "EventLog",
    "IdlePolicy",
    "InvalidAssignmentError",
    "PassengerEvent",
    "PassengerSnapshot",
    "RejectedRow",
    "Request",
    "RoundRobinDispatcher",
    "SimulationConfig",
    "StayIdlePolicy",
    "SummaryStats",
    "SystemSnapshot",
    "TickSnapshot",
    "TimingConfig",
    "compute_summary",
    "format_positions_csv",
    "format_summary",
    "load_requests_csv",
    "run_simulation",
    "simulate",
    "write_positions_csv",
    "write_summary",
]
