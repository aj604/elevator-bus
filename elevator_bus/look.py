"""Pure LOOK direction and stop-selection helpers shared by engine and dispatchers."""

from __future__ import annotations

from collections.abc import Sequence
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


def has_work_in_direction(
    floor: int,
    direction: Direction,
    onboard: Sequence[_HasTrip],
    waiting: Sequence[_HasTrip],
) -> bool:
    """Return True if any onboard drop-off or waiting pickup lies in `direction`
    (including same-direction waiters at the current `floor`)."""
    if direction is Direction.UP:
        if any(p.dest > floor for p in onboard):
            return True
        return any(
            p.source > floor or (p.source == floor and p.dest > floor)
            for p in waiting
        )
    if direction is Direction.DOWN:
        if any(p.dest < floor for p in onboard):
            return True
        return any(
            p.source < floor or (p.source == floor and p.dest < floor)
            for p in waiting
        )
    return False


def has_stops_strictly_ahead(
    floor: int,
    direction: Direction,
    onboard: Sequence[_HasTrip],
    waiting: Sequence[_HasTrip],
) -> bool:
    """Return True if any onboard drop-off or waiting pickup lies strictly ahead."""
    if direction is Direction.UP:
        return any(p.dest > floor for p in onboard) or any(
            p.source > floor for p in waiting
        )
    if direction is Direction.DOWN:
        return any(p.dest < floor for p in onboard) or any(
            p.source < floor for p in waiting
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


def resolve_direction(
    floor: int,
    current_dir: Direction,
    onboard: Sequence[_HasTrip],
    waiting: Sequence[_HasTrip],
) -> Direction:
    """Compute the LOOK sweep direction for an elevator at `floor`."""
    if not onboard and not waiting:
        return Direction.IDLE

    if current_dir is Direction.IDLE:
        if onboard:
            has_up = any(p.dest > floor for p in onboard)
            has_down = any(p.dest < floor for p in onboard)
            if has_up and not has_down:
                return Direction.UP
            if has_down and not has_up:
                return Direction.DOWN
            return Direction.UP
        return choose_idle_direction(floor, waiting)

    if has_work_in_direction(floor, current_dir, onboard, waiting):
        return current_dir

    opp = current_dir.opposite()
    if has_work_in_direction(floor, opp, onboard, waiting):
        return opp

    return Direction.IDLE
