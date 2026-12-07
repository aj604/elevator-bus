"""Idle staging policies: return_to_lobby, spread, and adaptive."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

from elevator_bus.models import (
    DoorState,
    ElevatorSnapshot,
    SimulationConfig,
    SystemSnapshot,
)
from elevator_bus.strategies import IdlePolicy

DEFAULT_ADAPTIVE_DECAY: float = 0.98
DEFAULT_ADAPTIVE_COOLDOWN_TICKS: int = 3
DEFAULT_ADAPTIVE_DEADBAND_FLOORS: int = 1
DEFAULT_ADAPTIVE_PRIOR_TOTAL: float = 2.0
DEFAULT_ADAPTIVE_LOBBY_SHARE: float = 0.6


def _accepts_idle_target(car: ElevatorSnapshot) -> bool:
    """Return True when the engine will apply an idle target to `car`."""
    return car.is_idle_eligible and car.door_state in (
        DoorState.IDLE,
        DoorState.REPOSITIONING,
    )


def _group_by_served_floors(
    cars: Sequence[ElevatorSnapshot],
) -> list[tuple[tuple[int, ...], list[ElevatorSnapshot]]]:
    """Group cars with identical `served_floors` in deterministic order."""
    groups: dict[frozenset[int], list[ElevatorSnapshot]] = {}
    for car in cars:
        groups.setdefault(car.served_floors, []).append(car)
    return [(tuple(sorted(fs)), bank_cars) for fs, bank_cars in groups.items()]


def _weighted_quantiles(
    floors: Sequence[int],
    weights: Sequence[float],
    count: int,
) -> list[int]:
    """Return `count` floor targets at the `(i - 0.5) / count` weighted quantiles."""
    total = sum(weights)
    if total <= 0.0:
        eff_weights: Sequence[float] = [1.0] * len(floors)
        total = float(len(floors))
    else:
        eff_weights = weights

    targets: list[int] = []
    eps = 1e-12 * total
    idx = 0
    cum = eff_weights[0]
    last_idx = len(floors) - 1
    for i in range(1, count + 1):
        threshold = ((i - 0.5) / count) * total
        while idx < last_idx and cum + eps < threshold:
            idx += 1
            cum += eff_weights[idx]
        targets.append(floors[idx])
    return targets


def _match_cars_to_targets(
    cars: Sequence[ElevatorSnapshot],
    targets: Sequence[int],
) -> list[tuple[ElevatorSnapshot, int]]:
    """Optimal 1D minimum-distance assignment between `cars` and `targets`."""
    ordered_cars = sorted(cars, key=lambda c: (c.floor, c.id))
    ordered_targets = sorted(targets)
    return list(zip(ordered_cars, ordered_targets, strict=True))


class ReturnToLobbyIdlePolicy(IdlePolicy):
    """Stages idle elevators at Floor 1, or their lowest served floor for express cars."""

    name = "return_to_lobby"

    def choose_targets(self, snapshot: SystemSnapshot) -> dict[int, int | None]:
        return {
            e.id: (1 if 1 in e.served_floors else min(e.served_floors))
            for e in snapshot.elevators
            if _accepts_idle_target(e)
        }


class SpreadIdlePolicy(IdlePolicy):
    """Distributes idle elevators evenly across their respective served floors."""

    name = "spread"

    def choose_targets(self, snapshot: SystemSnapshot) -> dict[int, int | None]:
        idle_cars = [e for e in snapshot.elevators if _accepts_idle_target(e)]
        if not idle_cars:
            return {}

        targets: dict[int, int | None] = {}
        for served, bank_cars in _group_by_served_floors(idle_cars):
            uniform_weights = [1.0] * len(served)
            bank_targets = _weighted_quantiles(served, uniform_weights, len(bank_cars))
            for car, target in _match_cars_to_targets(bank_cars, bank_targets):
                targets[car.id] = target
        return targets


class AdaptiveIdlePolicy(IdlePolicy):
    """Stages idle cars at weighted demand quantiles combining a prior and decayed origins.

    Maintains per-floor weights ``w(f) = w_prior(f) + decayed_origins(f)``,
    updating ``decayed_origins`` strictly from ``snapshot.revealed_requests``
    (zero peeking), matching cars to the ``(i - 0.5) / k`` quantiles via sorted
    1D min-distance assignment, and guarding against thrashing with an idle
    cooldown and floor deadband.
    """

    name = "adaptive"

    def __init__(
        self,
        *,
        decay: float = DEFAULT_ADAPTIVE_DECAY,
        idle_cooldown_ticks: int = DEFAULT_ADAPTIVE_COOLDOWN_TICKS,
        deadband_floors: int = DEFAULT_ADAPTIVE_DEADBAND_FLOORS,
        prior_weights: Mapping[int, float] | None = None,
        default_prior_total: float = DEFAULT_ADAPTIVE_PRIOR_TOTAL,
        default_lobby_share: float = DEFAULT_ADAPTIVE_LOBBY_SHARE,
    ) -> None:
        if (
            not isinstance(decay, (int, float))
            or isinstance(decay, bool)
            or not math.isfinite(decay)
            or decay < 0.0
            or decay > 1.0
        ):
            raise ValueError(f"decay must be a finite number in [0.0, 1.0], got {decay!r}")
        if (
            not isinstance(idle_cooldown_ticks, int)
            or isinstance(idle_cooldown_ticks, bool)
            or idle_cooldown_ticks < 0
        ):
            raise ValueError(
                f"idle_cooldown_ticks must be a non-negative integer, got {idle_cooldown_ticks!r}"
            )
        if (
            not isinstance(deadband_floors, int)
            or isinstance(deadband_floors, bool)
            or deadband_floors < 0
        ):
            raise ValueError(
                f"deadband_floors must be a non-negative integer, got {deadband_floors!r}"
            )
        if (
            not isinstance(default_prior_total, (int, float))
            or isinstance(default_prior_total, bool)
            or not math.isfinite(default_prior_total)
            or default_prior_total < 0.0
        ):
            raise ValueError(
                f"default_prior_total must be a finite non-negative number, got {default_prior_total!r}"
            )
        if (
            not isinstance(default_lobby_share, (int, float))
            or isinstance(default_lobby_share, bool)
            or not math.isfinite(default_lobby_share)
            or default_lobby_share < 0.0
            or default_lobby_share > 1.0
        ):
            raise ValueError(
                f"default_lobby_share must be a finite number in [0.0, 1.0], got {default_lobby_share!r}"
            )

        validated_prior: dict[int, float] | None = None
        if prior_weights is not None:
            validated_prior = {}
            for fl, weight in prior_weights.items():
                if not isinstance(fl, int) or isinstance(fl, bool) or fl < 1:
                    raise ValueError(f"prior_weights floor must be an integer >= 1, got {fl!r}")
                if (
                    not isinstance(weight, (int, float))
                    or isinstance(weight, bool)
                    or not math.isfinite(weight)
                    or weight < 0.0
                ):
                    raise ValueError(
                        f"prior_weights[{fl}]={weight!r} must be a finite non-negative number"
                    )
                validated_prior[fl] = float(weight)

        self._decay = float(decay)
        self._idle_cooldown_ticks = idle_cooldown_ticks
        self._deadband_floors = deadband_floors
        self._init_prior_weights = validated_prior
        self._default_prior_total = float(default_prior_total)
        self._default_lobby_share = float(default_lobby_share)

        self._config_prior_weights: dict[int, float] | None = None
        self._decayed_origins: dict[int, float] = {}
        self._last_tick: int | None = None
        self._last_retarget_tick: dict[int, int] = {}

    def reset(self, config: SimulationConfig) -> None:
        self._decayed_origins.clear()
        self._last_tick = None
        self._last_retarget_tick.clear()
        self._config_prior_weights = (
            dict(config.idle_prior_weights)
            if config.idle_prior_weights is not None
            else None
        )

    def _prior_weight(self, floor: int, num_floors: int) -> float:
        explicit = (
            self._config_prior_weights
            if self._config_prior_weights is not None
            else self._init_prior_weights
        )
        if explicit is not None:
            return explicit.get(floor, 0.0)
        if floor == 1:
            return self._default_prior_total * self._default_lobby_share
        return (
            self._default_prior_total
            * (1.0 - self._default_lobby_share)
            / (num_floors - 1)
        )

    def _observe_tick(self, snapshot: SystemSnapshot) -> None:
        tick = snapshot.tick
        if self._last_tick is not None:
            if tick <= self._last_tick:
                return
            factor = self._decay ** (tick - self._last_tick)
            for fl in list(self._decayed_origins):
                decayed = self._decayed_origins[fl] * factor
                if decayed > 1e-15:
                    self._decayed_origins[fl] = decayed
                else:
                    del self._decayed_origins[fl]
        self._last_tick = tick
        for req in snapshot.revealed_requests:
            self._decayed_origins[req.source] = (
                self._decayed_origins.get(req.source, 0.0) + 1.0
            )

    def choose_targets(self, snapshot: SystemSnapshot) -> dict[int, int | None]:
        self._observe_tick(snapshot)

        idle_cars: list[ElevatorSnapshot] = []
        for car in snapshot.elevators:
            if _accepts_idle_target(car):
                idle_cars.append(car)
            else:
                self._last_retarget_tick.pop(car.id, None)

        if not idle_cars:
            return {}

        tick = snapshot.tick
        targets: dict[int, int | None] = {}
        for served, bank_cars in _group_by_served_floors(idle_cars):
            weights = [
                self._prior_weight(fl, snapshot.num_floors)
                + self._decayed_origins.get(fl, 0.0)
                for fl in served
            ]
            bank_targets = _weighted_quantiles(served, weights, len(bank_cars))
            for car, desired in _match_cars_to_targets(bank_cars, bank_targets):
                last_retarget = self._last_retarget_tick.get(car.id)
                if (
                    last_retarget is not None
                    and car.idle_since_tick is not None
                    and last_retarget < car.idle_since_tick
                ):
                    self._last_retarget_tick.pop(car.id, None)
                    last_retarget = None

                in_retarget_cooldown = (
                    last_retarget is not None
                    and (tick - last_retarget) < self._idle_cooldown_ticks
                )

                if car.door_state is DoorState.REPOSITIONING:
                    if (
                        desired == car.idle_target
                        or in_retarget_cooldown
                        or (
                            car.idle_target is not None
                            and abs(desired - car.idle_target) <= self._deadband_floors
                        )
                    ):
                        # Omit car.id so the engine preserves the in-flight REPOSITIONING move.
                        continue
                    self._last_retarget_tick[car.id] = tick
                    if abs(desired - car.floor) <= self._deadband_floors:
                        targets[car.id] = None
                    else:
                        targets[car.id] = desired
                else:
                    in_idle_cooldown = self._idle_cooldown_ticks > 0 and (
                        car.idle_since_tick is None
                        or (tick - car.idle_since_tick) < self._idle_cooldown_ticks
                    )
                    if (
                        in_idle_cooldown
                        or in_retarget_cooldown
                        or abs(desired - car.floor) <= self._deadband_floors
                    ):
                        targets[car.id] = None
                    else:
                        self._last_retarget_tick[car.id] = tick
                        targets[car.id] = desired
        return targets
