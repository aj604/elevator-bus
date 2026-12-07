"""Strategy interfaces, shared registries, and Phase 1 baseline strategies."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Generic, TypeVar

from elevator_bus.models import Request, SimulationConfig, SystemSnapshot

T = TypeVar("T")


class UnknownStrategyError(ValueError):
    """Raised when looking up a strategy name that is not registered."""


class _StrategyRegistry(Generic[T]):
    """Internal name-indexed registry of zero-argument strategy factories."""

    def __init__(self, kind: str, base_type: type[T]) -> None:
        self._kind = kind
        self._base_type = base_type
        self._factories: dict[str, Callable[[], T]] = {}

    def register(
        self,
        name: str,
        factory: Callable[[], T],
        *,
        replace: bool = False,
    ) -> Callable[[], T]:
        """Register `factory` under `name` and return `factory`."""
        if not isinstance(name, str) or not name.strip() or name != name.strip():
            raise ValueError(
                f"{self._kind.capitalize()} name must be a non-empty string without "
                f"leading/trailing whitespace, got {name!r}"
            )
        if not callable(factory):
            raise TypeError(
                f"{self._kind.capitalize()} factory for {name!r} must be callable, "
                f"got {type(factory).__name__}"
            )
        if name in self._factories and not replace:
            raise ValueError(
                f"{self._kind.capitalize()} {name!r} is already registered; "
                "pass replace=True to overwrite"
            )
        self._factories[name] = factory
        return factory

    def unregister(self, name: str) -> None:
        """Remove a registered strategy by `name`."""
        if name not in self._factories:
            raise self._unknown_error(name)
        del self._factories[name]

    def create(self, name: str) -> T:
        """Instantiate a fresh strategy registered under `name`."""
        try:
            factory = self._factories[name]
        except KeyError:
            raise self._unknown_error(name) from None
        instance = factory()
        if not isinstance(instance, self._base_type):
            raise TypeError(
                f"Factory for {self._kind} {name!r} returned {type(instance).__name__}, "
                f"expected {self._base_type.__name__}"
            )
        return instance

    def resolve(
        self,
        value: T | str | None,
        *,
        default_factory: Callable[[], T],
    ) -> T:
        """Resolve a strategy instance, registered name string, or None (default)."""
        if value is None:
            return default_factory()
        if isinstance(value, str):
            return self.create(value)
        if isinstance(value, self._base_type):
            return value
        raise TypeError(
            f"Expected {self._base_type.__name__} or registered name string, "
            f"got {type(value).__name__}"
        )

    def names(self) -> tuple[str, ...]:
        """Return registered strategy names in deterministic sorted order."""
        return tuple(sorted(self._factories))

    def _unknown_error(self, name: str) -> UnknownStrategyError:
        available = ", ".join(self.names()) or "(none)"
        return UnknownStrategyError(
            f"Unknown {self._kind} {name!r}; available: {available}"
        )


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
            if e.serves(request.source, request.dest)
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


_DISPATCHER_REGISTRY: _StrategyRegistry[Dispatcher] = _StrategyRegistry(
    "dispatcher", Dispatcher
)
_IDLE_POLICY_REGISTRY: _StrategyRegistry[IdlePolicy] = _StrategyRegistry(
    "idle policy", IdlePolicy
)


def _create_cost_based() -> Dispatcher:
    from elevator_bus.cost_dispatchers import CostBasedDispatcher

    return CostBasedDispatcher()


def _create_fair_cost() -> Dispatcher:
    from elevator_bus.cost_dispatchers import FairCostDispatcher

    return FairCostDispatcher()


def _create_return_to_lobby() -> IdlePolicy:
    from elevator_bus.idle_policies import ReturnToLobbyIdlePolicy

    return ReturnToLobbyIdlePolicy()


def _create_spread() -> IdlePolicy:
    from elevator_bus.idle_policies import SpreadIdlePolicy

    return SpreadIdlePolicy()


def _create_adaptive() -> IdlePolicy:
    from elevator_bus.idle_policies import AdaptiveIdlePolicy

    return AdaptiveIdlePolicy()


_DISPATCHER_REGISTRY.register(RoundRobinDispatcher.name, RoundRobinDispatcher)
_DISPATCHER_REGISTRY.register("cost_based", _create_cost_based)
_DISPATCHER_REGISTRY.register("fair_cost", _create_fair_cost)
_IDLE_POLICY_REGISTRY.register(StayIdlePolicy.name, StayIdlePolicy)
_IDLE_POLICY_REGISTRY.register("return_to_lobby", _create_return_to_lobby)
_IDLE_POLICY_REGISTRY.register("spread", _create_spread)
_IDLE_POLICY_REGISTRY.register("adaptive", _create_adaptive)


def register_dispatcher(
    name: str,
    factory: Callable[[], Dispatcher],
    *,
    replace: bool = False,
) -> Callable[[], Dispatcher]:
    """Register a dispatcher factory under `name` in the shared registry."""
    return _DISPATCHER_REGISTRY.register(name, factory, replace=replace)


def unregister_dispatcher(name: str) -> None:
    """Remove a dispatcher from the shared registry."""
    _DISPATCHER_REGISTRY.unregister(name)


def create_dispatcher(name: str) -> Dispatcher:
    """Instantiate a fresh registered dispatcher by `name`."""
    return _DISPATCHER_REGISTRY.create(name)


def list_dispatchers() -> tuple[str, ...]:
    """Return all registered dispatcher names in sorted order."""
    return _DISPATCHER_REGISTRY.names()


def resolve_dispatcher(value: Dispatcher | str | None) -> Dispatcher:
    """Resolve a dispatcher instance, registered name, or default `RoundRobinDispatcher`."""
    return _DISPATCHER_REGISTRY.resolve(value, default_factory=RoundRobinDispatcher)


def register_idle_policy(
    name: str,
    factory: Callable[[], IdlePolicy],
    *,
    replace: bool = False,
) -> Callable[[], IdlePolicy]:
    """Register an idle policy factory under `name` in the shared registry."""
    return _IDLE_POLICY_REGISTRY.register(name, factory, replace=replace)


def unregister_idle_policy(name: str) -> None:
    """Remove an idle policy from the shared registry."""
    _IDLE_POLICY_REGISTRY.unregister(name)


def create_idle_policy(name: str) -> IdlePolicy:
    """Instantiate a fresh registered idle policy by `name`."""
    return _IDLE_POLICY_REGISTRY.create(name)


def list_idle_policies() -> tuple[str, ...]:
    """Return all registered idle policy names in sorted order."""
    return _IDLE_POLICY_REGISTRY.names()


def resolve_idle_policy(value: IdlePolicy | str | None) -> IdlePolicy:
    """Resolve an idle policy instance, registered name, or default `StayIdlePolicy`."""
    return _IDLE_POLICY_REGISTRY.resolve(value, default_factory=StayIdlePolicy)


# Import built-in spatial strategies so list_dispatchers() always sees them.
from elevator_bus import spatial as _spatial  # noqa: E402, F401
