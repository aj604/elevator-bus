"""Public API for the elevator_bus discrete-time elevator simulator."""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from elevator_bus.comparison import (
    BANKING_MODES,
    ComparisonArtifacts,
    ComparisonResult,
    ComparisonRun,
    aggregate_idle_share,
    build_banking_served_floors,
    format_comparison_table,
    run_comparison,
    write_comparison_outputs,
)
from elevator_bus.cost_dispatchers import (
    CostBasedDispatcher,
    FairCostDispatcher,
    PassengerProjection,
    rollout_car,
)
from elevator_bus.engine import (
    InvalidAssignmentError,
    SimulationSession,
    TickStepResult,
    infer_num_floors,
    run_simulation,
)
from elevator_bus.idle_policies import (
    AdaptiveIdlePolicy,
    ReturnToLobbyIdlePolicy,
    SpreadIdlePolicy,
)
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
from elevator_bus.spatial import (
    NearestCarDispatcher,
    ZoneBasedDispatcher,
    compute_balanced_bands,
)
from elevator_bus.strategies import (
    Dispatcher,
    IdlePolicy,
    RoundRobinDispatcher,
    StayIdlePolicy,
    UnknownStrategyError,
    create_dispatcher,
    create_idle_policy,
    list_dispatchers,
    list_idle_policies,
    register_dispatcher,
    register_idle_policy,
    resolve_dispatcher,
    resolve_idle_policy,
    unregister_dispatcher,
    unregister_idle_policy,
)
from elevator_bus.viewer import (
    BankLayout,
    BoundingBox3D,
    BuildingLayout,
    DualShaftPosition,
    ShaftCoord,
    ShaftLayout,
    ShaftPosition,
    build_comparison_viewer_payload,
    build_multi_comparison_viewer_payload,
    build_viewer_payload,
    compute_building_layout,
    compute_shaft_layout,
    render_comparison_viewer_html,
    render_multi_comparison_viewer_html,
    render_viewer_html,
    write_comparison_viewer_html,
    write_multi_comparison_viewer_html,
    write_viewer_html,
)
from elevator_bus.workloads import (
    LIVE_FEED_MODES,
    WORKLOAD_GENERATORS,
    LiveFeedGenerator,
    generate_down_peak,
    generate_midday_interfloor,
    generate_tall_building_stress,
    generate_up_peak,
    generate_workload,
    list_workload_regimes,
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
    """Run an elevator simulation on a plain list of requests with sensible defaults.

    When neither `num_floors` nor `config` is given, the building is sized to the
    highest floor the requests reference (at least the default floor count).
    """
    if num_floors is None and config is None:
        # Buffer the rows to size the building before the run. Mutable rows are
        # copied as they are consumed, so an iterator that reuses one row object
        # still yields distinct requests.
        requests = [
            copy.copy(row) if isinstance(row, (Mapping, list)) else row for row in requests
        ]
        num_floors = infer_num_floors(requests, minimum=SimulationConfig().num_floors)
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

    log = run_simulation(
        requests,
        config=config,
        dispatcher=resolve_dispatcher(dispatcher),
        idle_policy=resolve_idle_policy(idle_policy),
    )
    if isinstance(dispatcher, str) or isinstance(idle_policy, str):
        log = replace(
            log,
            dispatcher_name=dispatcher if isinstance(dispatcher, str) else log.dispatcher_name,
            idle_policy_name=idle_policy if isinstance(idle_policy, str) else log.idle_policy_name,
        )
    return log


__all__ = [
    "AdaptiveIdlePolicy",
    "BANKING_MODES",
    "BankLayout",
    "BoundingBox3D",
    "BuildingLayout",
    "ComparisonArtifacts",
    "ComparisonResult",
    "ComparisonRun",
    "CostBasedDispatcher",
    "Direction",
    "Dispatcher",
    "DistributionStats",
    "DoorState",
    "DualShaftPosition",
    "ElevatorSnapshot",
    "ElevatorSummary",
    "ElevatorTickState",
    "EventLog",
    "EventType",
    "FairCostDispatcher",
    "IdlePolicy",
    "InvalidAssignmentError",
    "LIVE_FEED_MODES",
    "LiveFeedGenerator",
    "NearestCarDispatcher",
    "PassengerEvent",
    "PassengerProjection",
    "PassengerSnapshot",
    "RejectedRow",
    "Request",
    "ReturnToLobbyIdlePolicy",
    "RoundRobinDispatcher",
    "ShaftCoord",
    "ShaftLayout",
    "ShaftPosition",
    "SimulationConfig",
    "SimulationSession",
    "SpreadIdlePolicy",
    "StayIdlePolicy",
    "SummaryStats",
    "SystemSnapshot",
    "TickSnapshot",
    "TickStepResult",
    "TimingConfig",
    "UnknownStrategyError",
    "WORKLOAD_GENERATORS",
    "ZoneBasedDispatcher",
    "aggregate_idle_share",
    "build_banking_served_floors",
    "build_comparison_viewer_payload",
    "build_multi_comparison_viewer_payload",
    "build_viewer_payload",
    "compute_balanced_bands",
    "compute_building_layout",
    "compute_shaft_layout",
    "compute_summary",
    "create_dispatcher",
    "create_idle_policy",
    "format_comparison_table",
    "format_positions_csv",
    "format_summary",
    "generate_down_peak",
    "generate_midday_interfloor",
    "generate_tall_building_stress",
    "generate_up_peak",
    "generate_workload",
    "list_dispatchers",
    "list_idle_policies",
    "list_workload_regimes",
    "load_requests_csv",
    "register_dispatcher",
    "register_idle_policy",
    "render_comparison_viewer_html",
    "render_multi_comparison_viewer_html",
    "render_viewer_html",
    "rollout_car",
    "run_comparison",
    "run_simulation",
    "serves_trip",
    "simulate",
    "unregister_dispatcher",
    "unregister_idle_policy",
    "write_comparison_outputs",
    "write_comparison_viewer_html",
    "write_multi_comparison_viewer_html",
    "write_positions_csv",
    "write_summary",
    "write_viewer_html",
]
