"""Comparison runner, sweep builders, pure table formatter, and output writer."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from elevator_bus.cost_dispatchers import FairCostDispatcher, tune_fair_cost_dispatcher
from elevator_bus.engine import run_simulation
from elevator_bus.io import DistributionStats, SummaryStats, compute_summary, write_text
from elevator_bus.models import EventLog, SimulationConfig, TimingConfig
from elevator_bus.spatial import compute_balanced_bands
from elevator_bus.strategies import (
    Dispatcher,
    IdlePolicy,
    StayIdlePolicy,
    list_dispatchers,
    resolve_dispatcher,
    resolve_idle_policy,
)

BANKING_MODES: tuple[str, ...] = ("unbanded", "equal_bands", "balanced_bands")
_SLUG_INVALID_RE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True, slots=True)
class ComparisonRun:
    """Result of one simulation run inside a comparison sweep."""

    label: str
    dispatcher_name: str
    idle_policy_name: str
    event_log: EventLog
    summary: SummaryStats
    banking_mode: str | None = None
    fairness_weight: float | None = None
    fairness_exponent: float | None = None


@dataclass(frozen=True, slots=True)
class ComparisonResult:
    """Ordered collection of comparison runs executed against one workload."""

    config: SimulationConfig
    runs: tuple[ComparisonRun, ...]


@dataclass(frozen=True, slots=True)
class ComparisonArtifacts:
    """Filesystem paths written for a comparison run."""

    summary_path: Path
    event_log_paths: dict[str, Path]


@dataclass(frozen=True, slots=True)
class _DispatcherSpec:
    target: Dispatcher | str
    base_label: str
    fairness_weight: float | None = None
    fairness_exponent: float | None = None


def aggregate_idle_share(stats: SummaryStats) -> float:
    """Compute the mean idle share across all elevators in `stats`."""
    if not stats.elevators:
        return 0.0
    return sum(e.idle_share for e in stats.elevators) / len(stats.elevators)


def _validate_positive_int(name: str, value: Any, *, minimum: int = 1) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}, got {value!r}")
    return value


def _resolve_num_banks(num_floors: int, num_elevators: int, num_banks: int | None) -> int:
    max_banks = min(num_elevators, num_floors - 1)
    if num_banks is None:
        if num_elevators <= 3:
            return max_banks
        return min(max(2, num_elevators // 2), max_banks)

    resolved = _validate_positive_int("num_banks", num_banks, minimum=1)
    if resolved > num_elevators:
        raise ValueError(
            f"num_banks ({resolved}) cannot exceed num_elevators ({num_elevators})"
        )
    if resolved > num_floors - 1:
        raise ValueError(
            f"num_banks ({resolved}) cannot exceed non-lobby floor count ({num_floors - 1})"
        )
    return resolved


def _distribute_cars_across_banks(num_elevators: int, num_banks: int) -> tuple[int, ...]:
    base, extra = divmod(num_elevators, num_banks)
    return tuple(base + (1 if idx < extra else 0) for idx in range(num_banks))


def _equal_bank_bands(num_floors: int, num_banks: int) -> tuple[frozenset[int], ...]:
    non_lobby = num_floors - 1
    base, extra = divmod(non_lobby, num_banks)
    bands: list[frozenset[int]] = []
    lo = 2
    for idx in range(num_banks):
        size = base + (1 if idx < extra else 0)
        hi = lo + size - 1
        bands.append(frozenset((1, *range(lo, hi + 1))))
        lo = hi + 1
    return tuple(bands)


def build_banking_served_floors(
    mode: str,
    *,
    num_floors: int,
    num_elevators: int,
    num_banks: int | None = None,
    floor_weights: Mapping[int, float] | None = None,
    capacity: int = 8,
    timing: TimingConfig | None = None,
    car_load_factor: float = 0.8,
) -> tuple[frozenset[int], ...] | None:
    """Build per-elevator `served_floors` for an express banking mode.

    Supported modes:
    - ``"unbanded"``: returns ``None`` (every elevator serves all floors ``1..num_floors``).
    - ``"equal_bands"``: partitions non-lobby floors into equal contiguous banks (each
      including Floor 1) and expands each bank across its assigned elevators.
    - ``"balanced_bands"``: computes RTT-balanced banks via ``compute_balanced_bands``
      accounting for each bank's elevator count and expands each bank across its cars.
    """
    if mode not in BANKING_MODES:
        valid = ", ".join(BANKING_MODES)
        raise ValueError(f"Unknown banking mode {mode!r}; expected one of: {valid}")

    num_floors = _validate_positive_int("num_floors", num_floors, minimum=2)
    num_elevators = _validate_positive_int("num_elevators", num_elevators, minimum=1)
    resolved_banks = _resolve_num_banks(num_floors, num_elevators, num_banks)

    if mode == "unbanded":
        return None

    cars_per_bank = _distribute_cars_across_banks(num_elevators, resolved_banks)
    if mode == "equal_bands":
        bank_bands = _equal_bank_bands(num_floors, resolved_banks)
    else:
        bank_bands = compute_balanced_bands(
            num_floors,
            resolved_banks,
            cars_per_bank=cars_per_bank,
            floor_weights=floor_weights,
            capacity=capacity,
            timing=timing,
            car_load_factor=car_load_factor,
        )

    return tuple(
        band
        for band, car_count in zip(bank_bands, cars_per_bank, strict=True)
        for _ in range(car_count)
    )


def _format_fairness_label(weight: float, exponent: float) -> str:
    if exponent == FairCostDispatcher.DEFAULT_FAIRNESS_EXPONENT:
        return f"{FairCostDispatcher.name}(w={weight:g})"
    return f"{FairCostDispatcher.name}(w={weight:g},a={exponent:g})"


def _is_fair_cost_entry(entry: Dispatcher | str) -> bool:
    if isinstance(entry, str):
        return entry == FairCostDispatcher.name
    return isinstance(entry, FairCostDispatcher)


def _spec_for_plain_entry(entry: Dispatcher | str) -> _DispatcherSpec:
    resolved = resolve_dispatcher(entry)
    base_label = entry if isinstance(entry, str) else resolved.name
    return _DispatcherSpec(target=entry, base_label=base_label)


def _spec_for_tuned_fair(
    entry: Dispatcher | str,
    *,
    fairness_weight: float | None = None,
    fairness_exponent: float | None = None,
) -> _DispatcherSpec:
    inst = tune_fair_cost_dispatcher(
        entry,
        fairness_weight=fairness_weight,
        fairness_exponent=fairness_exponent,
    )
    return _DispatcherSpec(
        target=inst,
        base_label=_format_fairness_label(inst.fairness_weight, inst.fairness_exponent),
        fairness_weight=inst.fairness_weight,
        fairness_exponent=inst.fairness_exponent,
    )


def _build_dispatcher_specs(
    dispatchers: Sequence[Dispatcher | str] | None,
    *,
    fairness_weights: Sequence[float] | None,
    fairness_exponent: float | None,
) -> list[_DispatcherSpec]:
    if dispatchers is None:
        raw_entries: list[Dispatcher | str] = list(list_dispatchers())
    else:
        raw_entries = list(dispatchers)
        if not raw_entries:
            raise ValueError("dispatchers cannot be empty")
        seen_names: set[str] = set()
        for entry in raw_entries:
            if isinstance(entry, str):
                if entry in seen_names:
                    raise ValueError(f"duplicate dispatcher: {entry!r}")
                seen_names.add(entry)

    has_fair = any(_is_fair_cost_entry(entry) for entry in raw_entries)

    if fairness_weights is not None:
        weights_list = list(fairness_weights)
        if not weights_list:
            raise ValueError("fairness_weights cannot be empty")
        if not has_fair:
            raise ValueError(
                f"fairness_weights requires {FairCostDispatcher.name!r} in dispatchers"
            )

        specs: list[_DispatcherSpec] = []
        expanded = False
        for entry in raw_entries:
            if _is_fair_cost_entry(entry):
                sweep_specs: list[_DispatcherSpec] = []
                seen_weights: set[float] = set()
                for raw_w in weights_list:
                    spec = _spec_for_tuned_fair(
                        entry,
                        fairness_weight=raw_w,
                        fairness_exponent=fairness_exponent,
                    )
                    assert spec.fairness_weight is not None
                    if spec.fairness_weight in seen_weights:
                        raise ValueError(f"duplicate fairness_weight: {spec.fairness_weight:g}")
                    seen_weights.add(spec.fairness_weight)
                    sweep_specs.append(spec)
                if not expanded:
                    specs.extend(sweep_specs)
                    expanded = True
            else:
                specs.append(_spec_for_plain_entry(entry))
        return specs

    if fairness_exponent is not None:
        if not has_fair:
            raise ValueError(
                f"fairness_exponent requires {FairCostDispatcher.name!r} in dispatchers"
            )
        return [
            _spec_for_tuned_fair(entry, fairness_exponent=fairness_exponent)
            if _is_fair_cost_entry(entry)
            else _spec_for_plain_entry(entry)
            for entry in raw_entries
        ]

    return [_spec_for_plain_entry(entry) for entry in raw_entries]


def _build_idle_policy_specs(
    idle_policy: IdlePolicy | str | None,
    idle_policies: Sequence[IdlePolicy | str] | None,
) -> list[tuple[IdlePolicy | str, str]]:
    if idle_policy is not None and idle_policies is not None:
        raise ValueError("Cannot pass both 'idle_policy' and 'idle_policies'")
    if idle_policies is not None:
        raw = list(idle_policies)
        if not raw:
            raise ValueError("idle_policies cannot be empty")
    elif idle_policy is not None:
        raw = [idle_policy]
    else:
        raw = [StayIdlePolicy()]

    specs: list[tuple[IdlePolicy | str, str]] = []
    seen_names: set[str] = set()
    for entry in raw:
        resolved = resolve_idle_policy(entry)
        name = entry if isinstance(entry, str) else resolved.name
        if isinstance(entry, str):
            if name in seen_names:
                raise ValueError(f"duplicate idle policy: {name!r}")
            seen_names.add(name)
        specs.append((entry, name))
    return specs


def _build_banking_specs(
    config: SimulationConfig,
    *,
    banking_modes: Sequence[str] | None,
    num_banks: int | None,
    floor_weights: Mapping[int, float] | None,
    car_load_factor: float,
) -> list[tuple[str | None, SimulationConfig]]:
    if banking_modes is None:
        if num_banks is not None:
            raise ValueError("num_banks requires banking_modes to be specified")
        return [(None, config)]

    modes_list = list(banking_modes)
    if not modes_list:
        raise ValueError("banking_modes cannot be empty")

    specs: list[tuple[str | None, SimulationConfig]] = []
    seen_modes: set[str] = set()
    for mode in modes_list:
        if mode in seen_modes:
            raise ValueError(f"duplicate banking mode: {mode!r}")
        served = build_banking_served_floors(
            mode,
            num_floors=config.num_floors,
            num_elevators=config.num_elevators,
            num_banks=num_banks,
            floor_weights=floor_weights,
            capacity=config.capacity,
            timing=config.timing,
            car_load_factor=car_load_factor,
        )
        seen_modes.add(mode)
        specs.append((mode, replace(config, served_floors=served)))
    return specs


def _unique_label(base: str, used: set[str]) -> str:
    if base not in used:
        used.add(base)
        return base
    idx = 2
    while f"{base} #{idx}" in used:
        idx += 1
    candidate = f"{base} #{idx}"
    used.add(candidate)
    return candidate


def _run_one(
    requests: list[Any],
    *,
    config: SimulationConfig,
    dispatcher_target: Dispatcher | str,
    idle_policy_target: IdlePolicy | str,
) -> EventLog:
    dispatcher = resolve_dispatcher(dispatcher_target)
    idle_policy = resolve_idle_policy(idle_policy_target)
    log = run_simulation(
        requests,
        config=config,
        dispatcher=dispatcher,
        idle_policy=idle_policy,
    )
    if isinstance(dispatcher_target, str) or isinstance(idle_policy_target, str):
        log = replace(
            log,
            dispatcher_name=(
                dispatcher_target if isinstance(dispatcher_target, str) else log.dispatcher_name
            ),
            idle_policy_name=(
                idle_policy_target if isinstance(idle_policy_target, str) else log.idle_policy_name
            ),
        )
    return log


def run_comparison(
    requests: Iterable[Any],
    *,
    config: SimulationConfig | None = None,
    dispatchers: Sequence[Dispatcher | str] | None = None,
    idle_policy: IdlePolicy | str | None = None,
    idle_policies: Sequence[IdlePolicy | str] | None = None,
    fairness_weights: Sequence[float] | None = None,
    fairness_exponent: float | None = None,
    banking_modes: Sequence[str] | None = None,
    num_banks: int | None = None,
    floor_weights: Mapping[int, float] | None = None,
    car_load_factor: float = 0.8,
) -> ComparisonResult:
    """Execute one workload across registered dispatchers and optional sweep axes.

    When ``dispatchers`` is ``None``, every dispatcher currently registered in the
    shared registry (via ``list_dispatchers()``) is executed automatically.
    Optional sweeps are supported over ``idle_policies``, ``fairness_weights``
    (expanding ``fair_cost`` for Fairness vs. Efficiency Pareto analysis), and
    ``banking_modes`` (``"unbanded"``, ``"equal_bands"``, ``"balanced_bands"``).
    """
    base_config = SimulationConfig() if config is None else config
    if not isinstance(base_config, SimulationConfig):
        raise TypeError(f"config must be a SimulationConfig, got {type(base_config).__name__}")

    request_list = list(requests)
    dispatcher_specs = _build_dispatcher_specs(
        dispatchers,
        fairness_weights=fairness_weights,
        fairness_exponent=fairness_exponent,
    )
    policy_specs = _build_idle_policy_specs(idle_policy, idle_policies)
    banking_specs = _build_banking_specs(
        base_config,
        banking_modes=banking_modes,
        num_banks=num_banks,
        floor_weights=floor_weights,
        car_load_factor=car_load_factor,
    )

    include_idle_in_label = len(policy_specs) > 1
    include_banking_in_label = banking_modes is not None

    used_labels: set[str] = set()
    runs: list[ComparisonRun] = []

    for mode, run_config in banking_specs:
        for policy_target, policy_name in policy_specs:
            for disp_spec in dispatcher_specs:
                log = _run_one(
                    request_list,
                    config=run_config,
                    dispatcher_target=disp_spec.target,
                    idle_policy_target=policy_target,
                )
                summary = compute_summary(log)

                label_parts = [disp_spec.base_label]
                if include_idle_in_label:
                    label_parts.append(policy_name)
                if include_banking_in_label and mode is not None:
                    label_parts.append(mode)
                label = _unique_label(" / ".join(label_parts), used_labels)

                runs.append(
                    ComparisonRun(
                        label=label,
                        dispatcher_name=log.dispatcher_name,
                        idle_policy_name=log.idle_policy_name,
                        event_log=log,
                        summary=summary,
                        banking_mode=mode,
                        fairness_weight=disp_spec.fairness_weight,
                        fairness_exponent=disp_spec.fairness_exponent,
                    )
                )

    return ComparisonResult(config=base_config, runs=tuple(runs))


def _fmt_metric(dist: DistributionStats | None, attr: str, fmt: str) -> str:
    if dist is None:
        return "n/a"
    return format(getattr(dist, attr), fmt)


def format_comparison_table(results: ComparisonResult | Sequence[ComparisonRun]) -> str:
    """Format comparison runs into a readable aligned comparison table (pure function)."""
    runs: Sequence[ComparisonRun] = results.runs if isinstance(results, ComparisonResult) else results
    if not runs:
        return "(no comparison runs)\n"

    show_banking = any(r.banking_mode is not None for r in runs)
    show_rejected = any(r.summary.rejected_count > 0 for r in runs)

    headers: list[str] = ["Run", "Idle"]
    align_right: list[bool] = [False, False]
    if show_banking:
        headers.append("Banking")
        align_right.append(False)

    headers.extend(
        [
            "Mean Total",
            "Mean Wait",
            "P95 Wait",
            "Max Wait",
            "Mean Travel",
            "Missed",
            "Idle Share",
        ]
    )
    align_right.extend([True, True, True, True, True, True, True])
    if show_rejected:
        headers.append("Rejected")
        align_right.append(True)

    rows: list[list[str]] = []
    for run in runs:
        stats = run.summary
        row: list[str] = [run.label, run.idle_policy_name]
        if show_banking:
            row.append(run.banking_mode or "-")
        row.extend(
            [
                _fmt_metric(stats.total_time, "avg", ".2f"),
                _fmt_metric(stats.wait_time, "avg", ".2f"),
                _fmt_metric(stats.wait_time, "p95", ".1f"),
                _fmt_metric(stats.wait_time, "max", ".1f"),
                _fmt_metric(stats.travel_time, "avg", ".2f"),
                str(stats.missed_pickups),
                f"{aggregate_idle_share(stats):.1%}",
            ]
        )
        if show_rejected:
            row.append(str(stats.rejected_count))
        rows.append(row)

    widths = [
        max(len(headers[col]), max(len(r[col]) for r in rows))
        for col in range(len(headers))
    ]

    def _render_row(cells: Sequence[str]) -> str:
        formatted = [
            cell.rjust(widths[i]) if align_right[i] else cell.ljust(widths[i])
            for i, cell in enumerate(cells)
        ]
        return "  ".join(formatted)

    lines = [
        _render_row(headers),
        "  ".join("-" * w for w in widths),
        *(_render_row(row) for row in rows),
    ]
    return "\n".join(lines) + "\n"


def _make_unique_slug(label: str, used_lower: set[str]) -> str:
    cleaned = _SLUG_INVALID_RE.sub("_", label).strip("._-")
    if not cleaned:
        cleaned = "run"
    candidate = cleaned
    suffix = 2
    while candidate.lower() in used_lower:
        candidate = f"{cleaned}_{suffix}"
        suffix += 1
    used_lower.add(candidate.lower())
    return candidate


def _paths_collide(a: Path, b: Path) -> bool:
    """Return True if two planned artifact paths resolve to the same destination."""
    ra = a.resolve()
    rb = b.resolve()
    return (
        ra == rb
        or tuple(p.lower() for p in ra.parts) == tuple(p.lower() for p in rb.parts)
        or (ra.exists() and rb.exists() and ra.samefile(rb))
    )


def _path_is_strict_ancestor(ancestor: Path, descendant: Path) -> bool:
    """Return True if `ancestor` is a parent directory of `descendant`."""
    ra = ancestor.resolve()
    rb = descendant.resolve()
    pa = tuple(p.lower() for p in ra.parts)
    pb = tuple(p.lower() for p in rb.parts)
    if len(pa) < len(pb) and pb[: len(pa)] == pa:
        return True
    if ra.exists():
        for parent in rb.parents:
            if parent.exists() and ra.samefile(parent):
                return True
    return False


def _plan_comparison_outputs(
    results: ComparisonResult | Sequence[ComparisonRun],
    output_dir: str | Path,
    *,
    summary_path: str | Path | None = None,
) -> ComparisonArtifacts:
    """Plan and validate all comparison output paths before creating or writing any file."""
    runs: Sequence[ComparisonRun] = (
        results.runs if isinstance(results, ComparisonResult) else results
    )
    out_dir = Path(output_dir)
    resolved_summary = (
        Path(summary_path) if summary_path is not None else (out_dir / "comparison.txt")
    )

    if _paths_collide(resolved_summary, out_dir):
        raise ValueError(
            f"summary_path ({resolved_summary}) cannot match output_dir ({out_dir})"
        )
    if _path_is_strict_ancestor(resolved_summary, out_dir):
        raise ValueError(
            f"summary_path ({resolved_summary}) cannot be an ancestor of output_dir ({out_dir})"
        )

    used_lower: set[str] = set()
    event_log_paths: dict[str, Path] = {}
    for run in runs:
        slug = _make_unique_slug(run.label, used_lower)
        dest = out_dir / f"{slug}.json"
        if (
            _paths_collide(resolved_summary, dest)
            or _path_is_strict_ancestor(resolved_summary, dest)
            or _path_is_strict_ancestor(dest, resolved_summary)
        ):
            raise ValueError(
                f"summary_path ({resolved_summary}) collides with event log output path ({dest})"
            )
        event_log_paths[run.label] = dest

    return ComparisonArtifacts(summary_path=resolved_summary, event_log_paths=event_log_paths)


def write_comparison_outputs(
    results: ComparisonResult | Sequence[ComparisonRun],
    output_dir: str | Path,
    *,
    summary_path: str | Path | None = None,
) -> ComparisonArtifacts:
    """Write the comparison summary table and one EventLog JSON per run."""
    runs: Sequence[ComparisonRun] = (
        results.runs if isinstance(results, ComparisonResult) else results
    )
    artifacts = _plan_comparison_outputs(runs, output_dir, summary_path=summary_path)

    Path(output_dir).mkdir(parents=True, exist_ok=True)
    write_text(artifacts.summary_path, format_comparison_table(runs))
    for run in runs:
        write_text(artifacts.event_log_paths[run.label], run.event_log.to_json(indent=2))

    return artifacts
