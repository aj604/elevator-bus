"""Public API for the elevator_bus discrete-time elevator simulator."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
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
from elevator_bus.strategies import (
    Dispatcher,
    IdlePolicy,
    RoundRobinDispatcher,
    StayIdlePolicy,
)


def simulate(
    requests: Iterable[Any],
    *,
    num_floors: int | None = None,
    num_elevators: int | None = None,
    capacity: int | None = None,
    door_open_ticks: int | None = None,
    transfer_ticks_per_passenger: int | None = None,
    door_close_ticks: int | None = None,
    starting_floors: Sequence[int] | None = None,
    served_floors: Sequence[Iterable[int]] | None = None,
    idle_prior_weights: Mapping[int, float] | None = None,
    dispatcher: Dispatcher | None = None,
    idle_policy: IdlePolicy | None = None,
    config: SimulationConfig | None = None,
) -> EventLog:
    """Run an elevator simulation on a plain list of requests with sensible defaults."""
    config_overrides = {
        "num_floors": num_floors,
        "num_elevators": num_elevators,
        "capacity": capacity,
        "door_open_ticks": door_open_ticks,
        "transfer_ticks_per_passenger": transfer_ticks_per_passenger,
        "door_close_ticks": door_close_ticks,
        "starting_floors": starting_floors,
        "served_floors": served_floors,
        "idle_prior_weights": idle_prior_weights,
    }
    provided_overrides = [k for k, v in config_overrides.items() if v is not None]

    if config is not None:
        if provided_overrides:
            joined = ", ".join(provided_overrides)
            raise ValueError(
                f"Cannot pass both 'config' and individual configuration parameters: {joined}"
            )
        resolved_config = config
    else:
        timing_kwargs: dict[str, int] = {}
        if door_open_ticks is not None:
            timing_kwargs["door_open_ticks"] = door_open_ticks
        if transfer_ticks_per_passenger is not None:
            timing_kwargs["transfer_ticks_per_passenger"] = transfer_ticks_per_passenger
        if door_close_ticks is not None:
            timing_kwargs["door_close_ticks"] = door_close_ticks

        cfg_kwargs: dict[str, Any] = {"timing": TimingConfig(**timing_kwargs)}
        if num_floors is not None:
            cfg_kwargs["num_floors"] = num_floors
        if num_elevators is not None:
            cfg_kwargs["num_elevators"] = num_elevators
        if capacity is not None:
            cfg_kwargs["capacity"] = capacity
        if starting_floors is not None:
            cfg_kwargs["starting_floors"] = tuple(starting_floors)
        if served_floors is not None:
            cfg_kwargs["served_floors"] = tuple(frozenset(fs) for fs in served_floors)
        if idle_prior_weights is not None:
            cfg_kwargs["idle_prior_weights"] = idle_prior_weights
        resolved_config = SimulationConfig(**cfg_kwargs)

    return run_simulation(
        requests,
        config=resolved_config,
        dispatcher=dispatcher if dispatcher is not None else RoundRobinDispatcher(),
        idle_policy=idle_policy if idle_policy is not None else StayIdlePolicy(),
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
    "EventType",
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
    "serves_trip",
    "simulate",
    "write_positions_csv",
    "write_summary",
]
