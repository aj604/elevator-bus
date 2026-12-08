"""CSV request loading and pure EventLog -> output transformers."""

from __future__ import annotations

import csv
import io
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from elevator_bus.models import DoorState, EventLog, EventType, RejectedRow

REQUIRED_CSV_HEADERS: tuple[str, ...] = ("time", "id", "source", "dest")


def load_requests_csv(path: str | Path) -> list[dict[str, Any]]:
    """Read a CSV (`time,id,source,dest` with header) into raw row dicts for validation."""
    rows: list[dict[str, Any]] = []
    with Path(path).open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None:
            return rows
        headers = [h.strip() for h in reader.fieldnames if h is not None]
        for raw in reader:
            cleaned = {
                (k.strip() if k is not None else ""): (v.strip() if isinstance(v, str) else v)
                for k, v in raw.items()
            }
            if all(v in (None, "") for v in cleaned.values()):
                continue
            rows.append(cleaned)

    if not any(headers) and not rows:
        return rows

    missing = [col for col in REQUIRED_CSV_HEADERS if col not in headers]
    if missing:
        diagnostic: dict[str, Any] = {
            col: "" for col in REQUIRED_CSV_HEADERS if col in headers
        }
        diagnostic["_csv_header_error"] = (
            f"CSV missing required header(s): {', '.join(missing)} "
            f"(required: {', '.join(REQUIRED_CSV_HEADERS)}; found: {', '.join(headers)})"
        )
        diagnostic["_csv_headers"] = list(headers)
        return [diagnostic, *rows]
    return rows


def format_positions_csv(event_log: EventLog) -> str:
    """Render the positions CSV: one row per tick from 0, one floor column per elevator."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    for snap in event_log.ticks:
        writer.writerow([e.floor for e in snap.elevators])
    return buf.getvalue()


def write_text(path: str | Path, text: str) -> None:
    """Write UTF-8 `text` to `path`, creating parent directories as needed."""
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text, encoding="utf-8")


def write_positions_csv(event_log: EventLog, path: str | Path) -> None:
    """Write the elevator positions CSV to `path`."""
    write_text(path, format_positions_csv(event_log))


@dataclass(frozen=True, slots=True)
class DistributionStats:
    min: float
    max: float
    avg: float
    median: float
    p95: float


@dataclass(frozen=True, slots=True)
class ElevatorSummary:
    """Per-elevator summary metrics.

    `idle_ticks` and `idle_share` count both `IDLE` and `REPOSITIONING` ticks
    (i.e., every simulated tick in which the elevator is not serving real passengers).
    """

    id: int
    passengers_carried: int
    peak_load: int
    idle_share: float
    idle_ticks: int = 0


@dataclass(frozen=True, slots=True)
class SummaryStats:
    dispatcher_name: str
    idle_policy_name: str
    total_passengers: int
    rejected: tuple[RejectedRow, ...]
    total_ticks: int
    missed_pickups: int
    wait_time: DistributionStats | None
    total_time: DistributionStats | None
    elevators: tuple[ElevatorSummary, ...]
    travel_time: DistributionStats | None = None

    @property
    def rejected_count(self) -> int:
        return len(self.rejected)


def _percentile(sorted_vals: list[int], pct: float) -> float:
    """Linear-interpolation percentile (R-7 / numpy default) on a non-empty sorted list."""
    n = len(sorted_vals)
    if n == 1:
        return float(sorted_vals[0])
    pos = (n - 1) * (pct / 100.0)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo])


def _summarize_values(values: list[int]) -> DistributionStats | None:
    if not values:
        return None
    s = sorted(values)
    return DistributionStats(
        min=float(s[0]),
        max=float(s[-1]),
        avg=sum(s) / len(s),
        median=_percentile(s, 50.0),
        p95=_percentile(s, 95.0),
    )


def compute_summary(event_log: EventLog) -> SummaryStats:
    """Compute passenger and elevator summary statistics purely from an EventLog.

    An elevator's `idle_ticks` and `idle_share` count both `IDLE` and
    `REPOSITIONING` ticks (every tick in which the elevator is not serving
    real passengers).
    """
    req_tick: dict[str, int] = {}
    board_tick: dict[str, int] = {}
    alight_tick: dict[str, int] = {}
    carried_by: dict[int, int] = {i: 0 for i in range(event_log.config.num_elevators)}
    missed_pickups = 0

    for ev in event_log.events:
        if ev.event_type is EventType.REQUESTED:
            req_tick[ev.passenger_id] = ev.tick
        elif ev.event_type is EventType.BOARDED:
            board_tick[ev.passenger_id] = ev.tick
            if ev.elevator_id is not None:
                carried_by[ev.elevator_id] = carried_by.get(ev.elevator_id, 0) + 1
        elif ev.event_type is EventType.ALIGHTED:
            alight_tick[ev.passenger_id] = ev.tick
        elif ev.event_type is EventType.MISSED_PICKUP:
            missed_pickups += 1

    waits: list[int] = []
    travels: list[int] = []
    totals: list[int] = []
    for pid, rt in req_tick.items():
        if pid in board_tick and pid in alight_tick:
            bt = board_tick[pid]
            at = alight_tick[pid]
            waits.append(bt - rt)
            travels.append(at - bt)
            totals.append(at - rt)

    num_ticks = len(event_log.ticks)
    num_elevators = event_log.config.num_elevators
    peak_load = [0] * num_elevators
    idle_ticks = [0] * num_elevators

    for snap in event_log.ticks:
        for e in snap.elevators:
            if e.load > peak_load[e.id]:
                peak_load[e.id] = e.load
            if e.door_state in (DoorState.IDLE, DoorState.REPOSITIONING):
                idle_ticks[e.id] += 1

    denom = max(num_ticks, 1)
    elevator_summaries = tuple(
        ElevatorSummary(
            id=i,
            passengers_carried=carried_by[i],
            peak_load=peak_load[i],
            idle_ticks=idle_ticks[i],
            idle_share=idle_ticks[i] / denom,
        )
        for i in range(num_elevators)
    )

    normalized_rejected = tuple(
        RejectedRow(
            raw=r.raw.get("_csv_headers", r.raw),
            reason=str(r.raw["_csv_header_error"]),
            row_index=None,
        )
        if isinstance(r.raw, Mapping) and "_csv_header_error" in r.raw
        else r
        for r in event_log.rejected
    )

    return SummaryStats(
        dispatcher_name=event_log.dispatcher_name,
        idle_policy_name=event_log.idle_policy_name,
        total_passengers=len(totals),
        rejected=normalized_rejected,
        total_ticks=num_ticks,
        missed_pickups=missed_pickups,
        wait_time=_summarize_values(waits),
        travel_time=_summarize_values(travels),
        total_time=_summarize_values(totals),
        elevators=elevator_summaries,
    )


def format_summary(stats: SummaryStats) -> str:
    """Format SummaryStats as a readable multi-line report."""
    lines = [
        f"Dispatcher: {stats.dispatcher_name} | Idle Policy: {stats.idle_policy_name}",
        f"Passengers served: {stats.total_passengers} | Rejected rows: {stats.rejected_count} | "
        f"Ticks simulated: {stats.total_ticks} | Missed pickups: {stats.missed_pickups}",
    ]

    def _fmt_dist(label: str, d: DistributionStats | None) -> str:
        if d is None:
            return f"  {label:<12} n/a"
        return (
            f"  {label:<12} min={d.min:.1f}  avg={d.avg:.2f}  "
            f"median={d.median:.1f}  p95={d.p95:.1f}  max={d.max:.1f}"
        )

    lines.append(_fmt_dist("Wait time:", stats.wait_time))
    lines.append(_fmt_dist("Travel time:", stats.travel_time))
    lines.append(_fmt_dist("Total time:", stats.total_time))
    lines.append("Per-elevator stats:")
    for e in stats.elevators:
        lines.append(
            f"  Elevator {e.id}: carried={e.passengers_carried}  peak_load={e.peak_load}  "
            f"idle_ticks={e.idle_ticks}  idle_share={e.idle_share:.1%}"
        )
    if stats.rejected:
        lines.append("Rejected rows:")
        for row in stats.rejected:
            if row.row_index is not None:
                prefix = f"row {row.row_index}"
            elif row.reason.startswith("CSV missing required header"):
                prefix = "header"
            else:
                prefix = "row"
            lines.append(f"  [{prefix}] {row.reason}: {row.raw}")
    return "\n".join(lines) + "\n"


def write_summary(stats: SummaryStats, path: str | Path) -> None:
    """Write formatted summary statistics to `path`."""
    write_text(path, format_summary(stats))
