"""Pure LOOK direction and stop-selection helpers shared by engine and dispatchers."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from elevator_bus.models import Direction


class _HasTrip(Protocol):
    @property
    def request_tick(self) -> int: ...

    @property
    def source(self) -> int: ...

    @property
    def dest(self) -> int: ...

    @property
    def direction(self) -> Direction: ...


@dataclass(frozen=True, slots=True)
class LookState:
    """Minimal immutable view of a car's floor, direction, and pending trips for LOOK."""

    floor: int
    direction: Direction
    onboard: Sequence[_HasTrip]
    waiting: Sequence[_HasTrip]


def has_work_in_direction(state: LookState, direction: Direction | None = None) -> bool:
    """Return True if any onboard drop-off or waiting pickup lies in `direction`
    (including same-direction waiters at `state.floor`)."""
    d = state.direction if direction is None else direction
    floor = state.floor
    if d is Direction.UP:
        if any(p.dest > floor for p in state.onboard):
            return True
        return any(
            p.source > floor or (p.source == floor and p.dest > floor)
            for p in state.waiting
        )
    if d is Direction.DOWN:
        if any(p.dest < floor for p in state.onboard):
            return True
        return any(
            p.source < floor or (p.source == floor and p.dest < floor)
            for p in state.waiting
        )
    return False


def has_stops_strictly_ahead(state: LookState) -> bool:
    """Return True if any onboard drop-off or waiting pickup lies strictly ahead."""
    floor = state.floor
    if state.direction is Direction.UP:
        return any(p.dest > floor for p in state.onboard) or any(
            p.source > floor for p in state.waiting
        )
    if state.direction is Direction.DOWN:
        return any(p.dest < floor for p in state.onboard) or any(
            p.source < floor for p in state.waiting
        )
    return False


def choose_idle_direction(floor: int, waiting: Sequence[_HasTrip]) -> Direction:
    """Choose initial sweep direction for an IDLE elevator with waiting passengers.

    Rule:
      1. If work exists in only one direction, pick it.
      2. If work exists in both directions, pick the direction with the earliest
         `request_tick`.
      3. If tied on earliest `request_tick`, pick the shorter excursion
         (smaller furthest distance in that direction), tie-breaking toward UP.
    """
    up_work = [
        p for p in waiting if p.source > floor or (p.source == floor and p.dest > floor)
    ]
    down_work = [
        p for p in waiting if p.source < floor or (p.source == floor and p.dest < floor)
    ]
    if not up_work and not down_work:
        return Direction.IDLE
    if up_work and not down_work:
        return Direction.UP
    if down_work and not up_work:
        return Direction.DOWN

    min_up_tick = min(p.request_tick for p in up_work)
    min_down_tick = min(p.request_tick for p in down_work)
    if min_up_tick != min_down_tick:
        return Direction.UP if min_up_tick < min_down_tick else Direction.DOWN

    up_excursion = max(max(p.source, p.dest) - floor for p in up_work)
    down_excursion = max(floor - min(p.source, p.dest) for p in down_work)
    if up_excursion != down_excursion:
        return Direction.UP if up_excursion < down_excursion else Direction.DOWN

    return Direction.UP


def resolve_direction(state: LookState) -> Direction:
    """Compute the LOOK sweep direction for an elevator described by `state`."""
    if not state.onboard and not state.waiting:
        return Direction.IDLE

    if state.direction is Direction.IDLE:
        if state.onboard:
            has_up = any(p.dest > state.floor for p in state.onboard)
            has_down = any(p.dest < state.floor for p in state.onboard)
            if has_up and not has_down:
                return Direction.UP
            if has_down and not has_up:
                return Direction.DOWN
            return Direction.UP
        return choose_idle_direction(state.floor, state.waiting)

    if has_work_in_direction(state, state.direction):
        return state.direction

    opp = state.direction.opposite()
    if has_work_in_direction(state, opp):
        return opp

    return Direction.IDLE
