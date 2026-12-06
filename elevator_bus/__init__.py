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
    DISPATCHER_REGISTRY,
    IDLE_POLICY_REGISTRY,
    Dispatcher,
    IdlePolicy,
    RoundRobinDispatcher,
    StayIdlePolicy,
    StrategyRegistry,
    UnknownStrategyError,
    get_dispatcher,
    get_idle_policy,
    list_dispatchers,
    list_idle_policies,
    register_dispatcher,
    register_idle_policy,
    unregister_dispatcher,
    unregister_idle_policy,
)


def _given(**kwargs: Any) -> dict[str, Any]:
    return {k: v for k, v in kwargs.items() if v is not None}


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
    dispatcher: Dispatcher | str | None = None,
    idle_policy: IdlePolicy | str | None = None,
    config: SimulationConfig | None = None,
) -> EventLog:
    """Run an elevator simulation on a plain list of requests with sensible defaults."""
    # Unset (None) parameters are dropped so the dataclass defaults apply.
    timing_kwargs = _given(
        door_open_ticks=door_open_ticks,
        transfer_ticks_per_passenger=transfer_ticks_per_passenger,
        door_close_ticks=door_close_ticks,
    )
    config_kwargs = _given(
        num_floors=num_floors,
        num_elevators=num_elevators,
        capacity=capacity,
        starting_floors=None if starting_floors is None else tuple(starting_floors),
        served_floors=(
            None if served_floors is None else tuple(frozenset(fs) for fs in served_floors)
        ),
        idle_prior_weights=idle_prior_weights,
    )

    if config is not None:
        if timing_kwargs or config_kwargs:
            joined = ", ".join([*config_kwargs, *timing_kwargs])
            raise ValueError(
                f"Cannot pass both 'config' and individual configuration parameters: {joined}"
            )
    else:
        config = SimulationConfig(timing=TimingConfig(**timing_kwargs), **config_kwargs)

    resolved_dispatcher = DISPATCHER_REGISTRY.resolve(
        dispatcher, default=RoundRobinDispatcher.name
    )
    resolved_idle_policy = IDLE_POLICY_REGISTRY.resolve(
        idle_policy, default=StayIdlePolicy.name
    )

    return run_simulation(
        requests,
        config=config,
        dispatcher=resolved_dispatcher,
        idle_policy=resolved_idle_policy,
    )


__all__ = [
    "DISPATCHER_REGISTRY",
    "IDLE_POLICY_REGISTRY",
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
    "StrategyRegistry",
    "SummaryStats",
    "SystemSnapshot",
    "TickSnapshot",
    "TimingConfig",
    "UnknownStrategyError",
    "compute_summary",
    "format_positions_csv",
    "format_summary",
    "get_dispatcher",
    "get_idle_policy",
    "list_dispatchers",
    "list_idle_policies",
    "load_requests_csv",
    "register_dispatcher",
    "register_idle_policy",
    "run_simulation",
    "serves_trip",
    "simulate",
    "unregister_dispatcher",
    "unregister_idle_policy",
    "write_positions_csv",
    "write_summary",
]
