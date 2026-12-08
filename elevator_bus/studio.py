"""Zero-dependency local interactive Launchpad / Studio HTTP server."""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import random
import re
import shlex
import sys
import threading
import time
import urllib.parse
import uuid
import webbrowser
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from elevator_bus.comparison import (
    BANKING_MODES,
    ComparisonRun,
    aggregate_idle_share,
    build_banking_served_floors,
    format_comparison_table,
    run_comparison,
)
from elevator_bus.cost_dispatchers import FairCostDispatcher, tune_fair_cost_dispatcher
from elevator_bus.engine import SimulationSession, run_simulation
from elevator_bus.io import (
    REQUIRED_CSV_HEADERS,
    DistributionStats,
    SummaryStats,
    compute_summary,
    format_summary,
    parse_requests_csv_text as _parse_requests_csv_text,
)
from elevator_bus.models import (
    Request,
    SimulationConfig,
    TimingConfig,
    _CsvHeaderDiagnostic,
)
from elevator_bus.strategies import (
    Dispatcher,
    StayIdlePolicy,
    UnknownStrategyError,
    list_dispatchers,
    list_idle_policies,
    resolve_dispatcher,
    resolve_idle_policy,
)
from elevator_bus.viewer import (
    _ASSETS_DIR,
    _assert_safe_inline_js,
    build_multi_comparison_viewer_payload,
    build_viewer_payload,
    compute_building_layout,
    compute_shaft_layout,
    render_multi_comparison_viewer_html,
    render_viewer_html,
)
from elevator_bus.workloads import (
    LIVE_FEED_MODES,
    LiveFeedGenerator,
    generate_workload,
    list_workload_regimes,
)

DEFAULT_HOST: str = "127.0.0.1"
DEFAULT_PORT: int = 8765
DEFAULT_PARETO_WEIGHTS: tuple[float, ...] = (0.0, 0.25, 0.5, 1.0, 2.0, 5.0)
_MAX_REQUEST_BODY_BYTES: int = 5 * 1024 * 1024  # 5 MiB
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")

_WORKLOAD_DEFAULTS: dict[str, dict[str, int]] = {
    "up_peak": {"num_floors": 12, "num_requests": 100, "duration": 300},
    "down_peak": {"num_floors": 12, "num_requests": 100, "duration": 300},
    "midday_interfloor": {"num_floors": 12, "num_requests": 120, "duration": 400},
    "tall_building_stress": {"num_floors": 60, "num_requests": 250, "duration": 400},
}

CURATED_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "perpetual_dance",
        "title": "Perpetual Dance",
        "subtitle": "Endless Live Feed · 16F · 6 cars · rand(floor)",
        "mode": "live",
        "compare": True,
        "num_floors": 16,
        "num_elevators": 6,
        "capacity": 8,
        "door_open_ticks": 1,
        "transfer_ticks_per_passenger": 1,
        "door_close_ticks": 1,
        "num_banks": None,
        "live_mode": "random",
        "arrival_rate": 0.7,
        "seed": 42,
        "run_a": {
            "dispatcher": "round_robin",
            "idle_policy": "stay",
            "banking_mode": "unbanded",
            "fairness_weight": 0.5,
            "fairness_exponent": 2.0,
        },
        "run_b": {
            "dispatcher": "cost_based",
            "idle_policy": "stay",
            "banking_mode": "unbanded",
            "fairness_weight": 0.5,
            "fairness_exponent": 2.0,
        },
    },
    {
        "id": "morning_rush",
        "title": "Morning Rush",
        "subtitle": "12F · 4 cars · up_peak · RR vs Cost-Based",
        "mode": "compare",
        "num_floors": 12,
        "num_elevators": 4,
        "capacity": 8,
        "door_open_ticks": 1,
        "transfer_ticks_per_passenger": 1,
        "door_close_ticks": 1,
        "num_banks": None,
        "workload": "up_peak",
        "seed": 0,
        "num_requests": 100,
        "duration": 260,
        "run_a": {
            "dispatcher": "round_robin",
            "idle_policy": "stay",
            "banking_mode": "unbanded",
            "fairness_weight": 0.5,
            "fairness_exponent": 2.0,
        },
        "run_b": {
            "dispatcher": "cost_based",
            "idle_policy": "stay",
            "banking_mode": "unbanded",
            "fairness_weight": 0.5,
            "fairness_exponent": 2.0,
        },
    },
    {
        "id": "fairness_pareto",
        "title": "Fairness vs Efficiency",
        "subtitle": "12F · 4 cars · midday · λ=0 vs λ=1.5",
        "mode": "compare",
        "num_floors": 12,
        "num_elevators": 4,
        "capacity": 8,
        "door_open_ticks": 1,
        "transfer_ticks_per_passenger": 1,
        "door_close_ticks": 1,
        "num_banks": None,
        "workload": "midday_interfloor",
        "seed": 7,
        "num_requests": 120,
        "duration": 360,
        "run_a": {
            "dispatcher": "cost_based",
            "idle_policy": "stay",
            "banking_mode": "unbanded",
            "fairness_weight": 0.0,
            "fairness_exponent": 2.0,
        },
        "run_b": {
            "dispatcher": "fair_cost",
            "idle_policy": "stay",
            "banking_mode": "unbanded",
            "fairness_weight": 1.5,
            "fairness_exponent": 2.0,
        },
    },
    {
        "id": "tall_tower_banking",
        "title": "Tall Tower Express Banking",
        "subtitle": "60F · 12 cars · equal vs balanced bands",
        "mode": "compare",
        "num_floors": 60,
        "num_elevators": 12,
        "capacity": 8,
        "door_open_ticks": 1,
        "transfer_ticks_per_passenger": 1,
        "door_close_ticks": 1,
        "num_banks": 4,
        "workload": "tall_building_stress",
        "seed": 0,
        "num_requests": 250,
        "duration": 400,
        "run_a": {
            "dispatcher": "cost_based",
            "idle_policy": "stay",
            "banking_mode": "equal_bands",
            "fairness_weight": 0.5,
            "fairness_exponent": 2.0,
        },
        "run_b": {
            "dispatcher": "cost_based",
            "idle_policy": "stay",
            "banking_mode": "balanced_bands",
            "fairness_weight": 0.5,
            "fairness_exponent": 2.0,
        },
    },
    {
        "id": "adaptive_idle_dwell",
        "title": "Adaptive Idle & Dwell",
        "subtitle": "16F · 4 cars · stay vs adaptive",
        "mode": "compare",
        "num_floors": 16,
        "num_elevators": 4,
        "capacity": 8,
        "door_open_ticks": 1,
        "transfer_ticks_per_passenger": 1,
        "door_close_ticks": 1,
        "num_banks": None,
        "workload": "midday_interfloor",
        "seed": 3,
        "num_requests": 120,
        "duration": 360,
        "run_a": {
            "dispatcher": "cost_based",
            "idle_policy": "stay",
            "banking_mode": "unbanded",
            "fairness_weight": 0.5,
            "fairness_exponent": 2.0,
        },
        "run_b": {
            "dispatcher": "cost_based",
            "idle_policy": "adaptive",
            "banking_mode": "unbanded",
            "fairness_weight": 0.5,
            "fairness_exponent": 2.0,
        },
    },
)


class StudioValidationError(ValueError):
    """Raised when an API request payload fails strict validation."""


class StudioNotFoundError(KeyError):
    """Raised when a referenced live session or resource does not exist."""


@dataclass(frozen=True, slots=True)
class _BuildingParams:
    num_floors: int
    num_elevators: int
    capacity: int
    timing: TimingConfig
    num_banks: int | None

    def to_config(self, banking_mode: str = "unbanded") -> SimulationConfig:
        served_floors = (
            build_banking_served_floors(
                banking_mode,
                num_floors=self.num_floors,
                num_elevators=self.num_elevators,
                num_banks=self.num_banks,
                capacity=self.capacity,
                timing=self.timing,
            )
            if banking_mode != "unbanded"
            else None
        )
        return SimulationConfig(
            num_floors=self.num_floors,
            num_elevators=self.num_elevators,
            capacity=self.capacity,
            timing=self.timing,
            served_floors=served_floors,
        )


@dataclass(frozen=True, slots=True)
class _RunSpec:
    dispatcher: str
    idle_policy: str
    banking_mode: str
    fairness_weight: float | None = None
    fairness_exponent: float | None = None
    label: str | None = None

    def resolve_dispatcher_instance(self) -> Dispatcher:
        if self.dispatcher == FairCostDispatcher.name and (
            self.fairness_weight is not None or self.fairness_exponent is not None
        ):
            return tune_fair_cost_dispatcher(
                self.dispatcher,
                fairness_weight=self.fairness_weight,
                fairness_exponent=self.fairness_exponent,
            )
        return resolve_dispatcher(self.dispatcher)

    def effective_fairness(self) -> tuple[float | None, float | None]:
        if self.dispatcher != FairCostDispatcher.name:
            return None, None
        w = (
            FairCostDispatcher.DEFAULT_FAIRNESS_WEIGHT
            if self.fairness_weight is None
            else self.fairness_weight
        )
        a = (
            FairCostDispatcher.DEFAULT_FAIRNESS_EXPONENT
            if self.fairness_exponent is None
            else self.fairness_exponent
        )
        return w, a

    def display_label(self) -> str:
        if self.label:
            return self.label
        disp_part = self.dispatcher
        w, a = self.effective_fairness()
        if w is not None and a is not None:
            if a == FairCostDispatcher.DEFAULT_FAIRNESS_EXPONENT:
                disp_part = f"{self.dispatcher}(w={w:g})"
            else:
                disp_part = f"{self.dispatcher}(w={w:g},a={a:g})"
        parts = [disp_part]
        if self.idle_policy != StayIdlePolicy.name:
            parts.append(self.idle_policy)
        if self.banking_mode != "unbanded":
            parts.append(self.banking_mode)
        return " / ".join(parts)


@dataclass(frozen=True, slots=True)
class _WorkloadSpec:
    csv_text: str | None
    workload: str | None
    seed: int
    num_requests: int | None
    duration: int | None


def _require_int(
    data: Mapping[str, Any],
    key: str,
    *,
    default: int | None = None,
    minimum: int | None = None,
    maximum: int | None = None,
    allow_none: bool = False,
) -> int | None:
    if key not in data or data[key] is None:
        if default is not None or allow_none:
            return default
        raise StudioValidationError(f"Missing required integer field {key!r}")
    val = data[key]
    if isinstance(val, bool) or not isinstance(val, int):
        raise StudioValidationError(f"{key} must be an integer, got {val!r}")
    if minimum is not None and val < minimum:
        raise StudioValidationError(f"{key} must be >= {minimum}, got {val}")
    if maximum is not None and val > maximum:
        raise StudioValidationError(f"{key} must be <= {maximum}, got {val}")
    return val


def _require_float(
    data: Mapping[str, Any],
    key: str,
    *,
    default: float | None = None,
    minimum: float | None = None,
    maximum: float | None = None,
    allow_none: bool = False,
) -> float | None:
    if key not in data or data[key] is None:
        if default is not None or allow_none:
            return default
        raise StudioValidationError(f"Missing required numeric field {key!r}")
    val = data[key]
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        raise StudioValidationError(f"{key} must be a finite number, got {val!r}")
    fval = float(val)
    if minimum is not None and fval < minimum:
        raise StudioValidationError(f"{key} must be >= {minimum}, got {fval}")
    if maximum is not None and fval > maximum:
        raise StudioValidationError(f"{key} must be <= {maximum}, got {fval}")
    return fval


def _require_bool(data: Mapping[str, Any], key: str, *, default: bool = False) -> bool:
    if key not in data or data[key] is None:
        return default
    val = data[key]
    if not isinstance(val, bool):
        raise StudioValidationError(f"{key} must be a boolean, got {val!r}")
    return val


def _require_choice(
    data: Mapping[str, Any],
    key: str,
    choices: Sequence[str],
    *,
    default: str | None = None,
) -> str:
    if key not in data or data[key] is None:
        if default is not None:
            return default
        raise StudioValidationError(f"Missing required field {key!r}")
    val = data[key]
    if not isinstance(val, str) or val not in choices:
        allowed = ", ".join(choices)
        raise StudioValidationError(f"Invalid {key} {val!r}; expected one of: {allowed}")
    return val


def _parse_building_params(data: Mapping[str, Any]) -> _BuildingParams:
    num_floors = _require_int(data, "num_floors", default=12, minimum=2, maximum=100)
    num_elevators = _require_int(data, "num_elevators", default=4, minimum=1, maximum=32)
    capacity = _require_int(data, "capacity", default=8, minimum=1, maximum=24)
    door_open = _require_int(data, "door_open_ticks", default=1, minimum=0, maximum=20)
    transfer = _require_int(
        data, "transfer_ticks_per_passenger", default=1, minimum=0, maximum=10
    )
    door_close = _require_int(data, "door_close_ticks", default=1, minimum=0, maximum=20)
    num_banks = _require_int(
        data, "num_banks", default=None, minimum=1, maximum=32, allow_none=True
    )
    assert num_floors is not None and num_elevators is not None and capacity is not None
    assert door_open is not None and transfer is not None and door_close is not None
    if num_banks is not None:
        if num_banks > num_elevators:
            raise StudioValidationError(
                f"num_banks ({num_banks}) cannot exceed num_elevators ({num_elevators})"
            )
        if num_banks > num_floors - 1:
            raise StudioValidationError(
                f"num_banks ({num_banks}) cannot exceed non-lobby floor count ({num_floors - 1})"
            )
    return _BuildingParams(
        num_floors=num_floors,
        num_elevators=num_elevators,
        capacity=capacity,
        timing=TimingConfig(
            door_open_ticks=door_open,
            transfer_ticks_per_passenger=transfer,
            door_close_ticks=door_close,
        ),
        num_banks=num_banks,
    )


def _parse_run_spec(
    raw: Mapping[str, Any],
    *,
    default_dispatcher: str = "cost_based",
    default_idle: str = "stay",
    default_banking: str = "unbanded",
) -> _RunSpec:
    dispatcher = _require_choice(raw, "dispatcher", list_dispatchers(), default=default_dispatcher)
    idle_policy = _require_choice(raw, "idle_policy", list_idle_policies(), default=default_idle)
    banking_mode = _require_choice(raw, "banking_mode", BANKING_MODES, default=default_banking)
    fw = _require_float(raw, "fairness_weight", default=None, minimum=0.0, maximum=100.0, allow_none=True)
    fe = _require_float(raw, "fairness_exponent", default=None, minimum=1.0, maximum=10.0, allow_none=True)
    label_raw = raw.get("label")
    label: str | None = None
    if label_raw is not None:
        if not isinstance(label_raw, str):
            raise StudioValidationError(f"label must be a string, got {label_raw!r}")
        stripped = label_raw.strip()
        if stripped:
            label = stripped[:80]
    return _RunSpec(
        dispatcher=dispatcher,
        idle_policy=idle_policy,
        banking_mode=banking_mode,
        fairness_weight=fw,
        fairness_exponent=fe,
        label=label,
    )


def _parse_workload_spec(data: Mapping[str, Any]) -> _WorkloadSpec:
    csv_raw = data.get("csv_text")
    if csv_raw is not None:
        if not isinstance(csv_raw, str):
            raise StudioValidationError("csv_text must be a string")
        if not csv_raw.strip():
            raise StudioValidationError("csv_text must not be blank or whitespace-only")
        return _WorkloadSpec(
            csv_text=csv_raw,
            workload=None,
            seed=0,
            num_requests=None,
            duration=None,
        )

    workload = _require_choice(data, "workload", list_workload_regimes(), default="up_peak")
    seed = _require_int(data, "seed", default=0, minimum=-2_147_483_648, maximum=2_147_483_647)
    num_requests = _require_int(
        data, "num_requests", default=None, minimum=0, maximum=2000, allow_none=True
    )
    duration = _require_int(
        data, "duration", default=None, minimum=0, maximum=5000, allow_none=True
    )
    assert seed is not None
    return _WorkloadSpec(
        csv_text=None,
        workload=workload,
        seed=seed,
        num_requests=num_requests,
        duration=duration,
    )


_STUDIO_MAX_CSV_ROWS = 2000
_STUDIO_MAX_CSV_TICK = 5000


def parse_requests_csv_text(csv_text: str) -> list[Any]:
    """Parse raw CSV text (`time,id,source,dest`) matching `load_requests_csv` semantics."""
    return _parse_requests_csv_text(csv_text)


def _validate_studio_csv_rows(rows: list[Any]) -> list[Any]:
    data_rows = [r for r in rows if not isinstance(r, _CsvHeaderDiagnostic)]
    if len(data_rows) > _STUDIO_MAX_CSV_ROWS:
        raise StudioValidationError(
            f"CSV exceeds Studio limit of {_STUDIO_MAX_CSV_ROWS} rows (got {len(data_rows)})"
        )
    for idx, row in enumerate(data_rows):
        if not isinstance(row, Mapping):
            continue
        raw_time = row.get("time")
        parsed_time: int | None = None
        if isinstance(raw_time, str):
            s = raw_time.strip()
            if s:
                try:
                    parsed_time = int(s)
                except ValueError:
                    parsed_time = None
        elif isinstance(raw_time, int) and not isinstance(raw_time, bool):
            parsed_time = raw_time
        if parsed_time is not None and parsed_time > _STUDIO_MAX_CSV_TICK:
            raise StudioValidationError(
                f"CSV row {idx + 1} has time={parsed_time}, exceeding Studio limit of {_STUDIO_MAX_CSV_TICK}"
            )
    return rows


def _load_workload_requests(
    spec: _WorkloadSpec,
    building: _BuildingParams,
    *,
    served_floors: tuple[frozenset[int], ...] | None = None,
) -> list[Any]:
    if spec.csv_text is not None:
        try:
            rows = parse_requests_csv_text(spec.csv_text)
        except csv.Error as exc:
            raise StudioValidationError(f"Malformed CSV input: {exc}") from exc
        return _validate_studio_csv_rows(rows)

    assert spec.workload is not None
    kwargs: dict[str, Any] = {
        "num_floors": building.num_floors,
        "seed": spec.seed,
    }
    if spec.num_requests is not None:
        kwargs["num_requests"] = spec.num_requests
    if spec.duration is not None:
        kwargs["duration"] = spec.duration
    if served_floors is not None:
        kwargs["served_floors"] = served_floors
    return generate_workload(spec.workload, **kwargs)


def _serialize_dist(dist: DistributionStats | None) -> dict[str, float] | None:
    if dist is None:
        return None
    return {
        "min": dist.min,
        "max": dist.max,
        "avg": dist.avg,
        "median": dist.median,
        "p95": dist.p95,
    }


def _serialize_summary(stats: SummaryStats) -> dict[str, Any]:
    return {
        "dispatcher_name": stats.dispatcher_name,
        "idle_policy_name": stats.idle_policy_name,
        "total_passengers": stats.total_passengers,
        "rejected_count": stats.rejected_count,
        "rejected": [r.to_dict() for r in stats.rejected],
        "total_ticks": stats.total_ticks,
        "missed_pickups": stats.missed_pickups,
        "idle_share": aggregate_idle_share(stats),
        "wait_time": _serialize_dist(stats.wait_time),
        "travel_time": _serialize_dist(stats.travel_time),
        "total_time": _serialize_dist(stats.total_time),
        "elevators": [
            {
                "id": e.id,
                "passengers_carried": e.passengers_carried,
                "peak_load": e.peak_load,
                "idle_ticks": e.idle_ticks,
                "idle_share": e.idle_share,
            }
            for e in stats.elevators
        ],
    }


def _append_building_cli_flags(cmd: list[str], building: _BuildingParams) -> None:
    cmd.extend(["--floors", str(building.num_floors)])
    cmd.extend(["--elevators", str(building.num_elevators)])
    cmd.extend(["--capacity", str(building.capacity)])
    default_timing = TimingConfig()
    t = building.timing
    if (
        t.door_open_ticks != default_timing.door_open_ticks
        or t.transfer_ticks_per_passenger != default_timing.transfer_ticks_per_passenger
        or t.door_close_ticks != default_timing.door_close_ticks
    ):
        cmd.extend(["--door-open-ticks", str(t.door_open_ticks)])
        cmd.extend(["--transfer-ticks", str(t.transfer_ticks_per_passenger)])
        cmd.extend(["--door-close-ticks", str(t.door_close_ticks)])


def _append_workload_cli_flags(cmd: list[str], spec: _WorkloadSpec) -> None:
    if spec.csv_text is not None:
        cmd.append("requests.csv")
        return
    assert spec.workload is not None
    cmd.extend(["--workload", spec.workload])
    if spec.seed != 0:
        cmd.extend(["--seed", str(spec.seed)])
    if spec.num_requests is not None:
        cmd.extend(["--num-requests", str(spec.num_requests)])
    if spec.duration is not None:
        cmd.extend(["--duration", str(spec.duration)])


def _build_single_cli_args(
    building: _BuildingParams,
    run_spec: _RunSpec,
    workload_spec: _WorkloadSpec,
    *,
    out_flag: str,
    out_path: str,
) -> list[str]:
    cmd = ["python", "-m", "elevator_bus"]
    _append_workload_cli_flags(cmd, workload_spec)
    _append_building_cli_flags(cmd, building)
    cmd.extend(["--dispatcher", run_spec.dispatcher])
    fw, fe = run_spec.effective_fairness()
    if fw is not None:
        cmd.extend(["--fairness-weight", f"{fw:g}"])
    if fe is not None and fe != FairCostDispatcher.DEFAULT_FAIRNESS_EXPONENT:
        cmd.extend(["--fairness-exponent", f"{fe:g}"])
    if run_spec.idle_policy != StayIdlePolicy.name:
        cmd.extend(["--idle-policy", run_spec.idle_policy])
    if run_spec.banking_mode != "unbanded":
        cmd.extend(["--banking-mode", run_spec.banking_mode])
        if building.num_banks is not None:
            cmd.extend(["--num-banks", str(building.num_banks)])
    cmd.extend([out_flag, out_path])
    return cmd


def _build_single_cli_command(
    building: _BuildingParams,
    run_spec: _RunSpec,
    workload_spec: _WorkloadSpec,
) -> str:
    return shlex.join(
        _build_single_cli_args(
            building,
            run_spec,
            workload_spec,
            out_flag="--viewer-out",
            out_path="replay.html",
        )
    )


def _build_compare_cli_command(
    building: _BuildingParams,
    run_specs: Sequence[_RunSpec],
    workload_spec: _WorkloadSpec,
) -> str:
    dispatchers = list(dict.fromkeys(r.dispatcher for r in run_specs))
    idles = list(dict.fromkeys(r.idle_policy for r in run_specs))
    bankings = list(dict.fromkeys(r.banking_mode for r in run_specs))
    fair_weights = list(
        dict.fromkeys(
            r.effective_fairness()[0]
            for r in run_specs
            if r.dispatcher == FairCostDispatcher.name and r.effective_fairness()[0] is not None
        )
    )
    fair_exps = list(
        dict.fromkeys(
            r.effective_fairness()[1]
            for r in run_specs
            if r.dispatcher == FairCostDispatcher.name and r.effective_fairness()[1] is not None
        )
    )

    # Check whether the CLI `compare` cross-product reproduces this exact set of runs.
    shared_exp = fair_exps[0] if len(fair_exps) == 1 else None
    disp_axis: list[tuple[str, float | None, float | None]] = []
    for d in dispatchers:
        if d == FairCostDispatcher.name:
            for w in fair_weights:
                disp_axis.append((d, w, shared_exp))
        else:
            disp_axis.append((d, None, None))
    expected_product = {
        (d, idle, bank, fw, fe)
        for bank in bankings
        for idle in idles
        for (d, fw, fe) in disp_axis
    }
    actual_keys = [
        (
            r.dispatcher,
            r.idle_policy,
            r.banking_mode,
            r.effective_fairness()[0],
            r.effective_fairness()[1],
        )
        for r in run_specs
    ]
    is_exact_compare = (
        len(fair_exps) <= 1
        and len(actual_keys) >= 2
        and len(actual_keys) == len(set(actual_keys))
        and set(actual_keys) == expected_product
    )

    if is_exact_compare:
        cmd = ["python", "-m", "elevator_bus", "compare"]
        _append_workload_cli_flags(cmd, workload_spec)
        _append_building_cli_flags(cmd, building)
        cmd.extend(["--dispatchers", ",".join(dispatchers)])

        if len(idles) > 1:
            cmd.extend(["--idle-policies", ",".join(idles)])
        elif idles and idles[0] != StayIdlePolicy.name:
            cmd.extend(["--idle-policy", idles[0]])

        if any(b != "unbanded" for b in bankings):
            cmd.extend(["--banking-modes", ",".join(bankings)])
            if building.num_banks is not None:
                cmd.extend(["--num-banks", str(building.num_banks)])

        if fair_weights:
            cmd.extend(["--fairness-weights", ",".join(f"{w:g}" for w in fair_weights)])
        if shared_exp is not None and shared_exp != FairCostDispatcher.DEFAULT_FAIRNESS_EXPONENT:
            cmd.extend(["--fairness-exponent", f"{shared_exp:g}"])

        cmd.extend(["--viewer-out", "compare.html"])
        return shlex.join(cmd)

    # Non-Cartesian or per-run-exponent pairs cannot be expressed by a single `compare`
    # cross-product; emit an exact multi-step CLI recipe that reproduces the runs verbatim.
    if len(run_specs) == 2:
        cmd_a = _build_single_cli_args(
            building,
            run_specs[0],
            workload_spec,
            out_flag="--event-log-out",
            out_path="run_a.json",
        )
        cmd_b = _build_single_cli_args(
            building,
            run_specs[1],
            workload_spec,
            out_flag="--event-log-out",
            out_path="run_b.json",
        )
        cmd_viewer = [
            "python",
            "-m",
            "elevator_bus.viewer",
            "run_a.json",
            "run_b.json",
            "--label-a",
            run_specs[0].display_label(),
            "--label-b",
            run_specs[1].display_label(),
            "-o",
            "compare.html",
        ]
        return f"{shlex.join(cmd_a)} && {shlex.join(cmd_b)} && {shlex.join(cmd_viewer)}"

    parts = [
        shlex.join(
            _build_single_cli_args(
                building,
                spec,
                workload_spec,
                out_flag="--event-log-out",
                out_path=f"run_{idx + 1}.json",
            )
        )
        for idx, spec in enumerate(run_specs)
    ]
    return " && ".join(parts)


def _execute_single_run(
    building: _BuildingParams,
    run_spec: _RunSpec,
    requests: list[Any],
) -> ComparisonRun:
    config = building.to_config(run_spec.banking_mode)
    disp = run_spec.resolve_dispatcher_instance()
    idle = resolve_idle_policy(run_spec.idle_policy)
    log = run_simulation(requests, config=config, dispatcher=disp, idle_policy=idle)
    log = replace(
        log,
        dispatcher_name=run_spec.dispatcher,
        idle_policy_name=run_spec.idle_policy,
    )
    summary = compute_summary(log)
    fw, fe = run_spec.effective_fairness()
    return ComparisonRun(
        label=run_spec.display_label(),
        dispatcher_name=run_spec.dispatcher,
        idle_policy_name=run_spec.idle_policy,
        event_log=log,
        summary=summary,
        banking_mode=run_spec.banking_mode,
        fairness_weight=fw,
        fairness_exponent=fe,
    )


def _execute_compare_request(
    data: Mapping[str, Any],
) -> tuple[list[ComparisonRun], _BuildingParams, list[_RunSpec], _WorkloadSpec]:
    building = _parse_building_params(data)
    workload_spec = _parse_workload_spec(data)

    if "runs" in data and data["runs"] is not None:
        raw_runs = data["runs"]
        if not isinstance(raw_runs, list) or len(raw_runs) < 2:
            raise StudioValidationError("runs must be a list of at least 2 run specs")
        if len(raw_runs) > 12:
            raise StudioValidationError("runs supports at most 12 runs per comparison")
        run_specs: list[_RunSpec] = []
        for idx, item in enumerate(raw_runs):
            if not isinstance(item, Mapping):
                raise StudioValidationError(f"runs[{idx}] must be an object")
            run_specs.append(_parse_run_spec(item))
    elif "run_a" in data or "run_b" in data:
        raw_a = data.get("run_a")
        raw_b = data.get("run_b")
        if raw_a is None or not isinstance(raw_a, Mapping):
            raise StudioValidationError("run_a must be an object")
        if raw_b is None or not isinstance(raw_b, Mapping):
            raise StudioValidationError("run_b must be an object")
        run_specs = [
            _parse_run_spec(raw_a, default_dispatcher="round_robin"),
            _parse_run_spec(raw_b, default_dispatcher="cost_based"),
        ]
    elif "dispatchers" in data and data["dispatchers"] is not None:
        raw_disps = data["dispatchers"]
        if not isinstance(raw_disps, list) or not raw_disps:
            raise StudioValidationError("dispatchers must be a non-empty list")
        valid_disps = set(list_dispatchers())
        for d in raw_disps:
            if not isinstance(d, str) or d not in valid_disps:
                raise StudioValidationError(f"Unknown dispatcher {d!r}")
        idle_policy = _require_choice(data, "idle_policy", list_idle_policies(), default="stay")
        raw_idles = data.get("idle_policies")
        if raw_idles is not None:
            if not isinstance(raw_idles, list) or not raw_idles:
                raise StudioValidationError("idle_policies must be a non-empty list")
            valid_idles = set(list_idle_policies())
            for ip in raw_idles:
                if not isinstance(ip, str) or ip not in valid_idles:
                    raise StudioValidationError(f"Unknown idle policy {ip!r}")
            idle_arg: Sequence[str] | None = raw_idles
            single_idle: str | None = None
        else:
            idle_arg = None
            single_idle = idle_policy

        raw_bankings = data.get("banking_modes")
        if raw_bankings is not None:
            if not isinstance(raw_bankings, list) or not raw_bankings:
                raise StudioValidationError("banking_modes must be a non-empty list")
            for bm in raw_bankings:
                if not isinstance(bm, str) or bm not in BANKING_MODES:
                    raise StudioValidationError(f"Unknown banking mode {bm!r}")
            banking_arg: Sequence[str] | None = raw_bankings
        else:
            banking_arg = None

        raw_fw = data.get("fairness_weights")
        fw_list: list[float] | None = None
        if raw_fw is not None:
            if not isinstance(raw_fw, list) or not raw_fw:
                raise StudioValidationError("fairness_weights must be a non-empty list")
            fw_list = [
                _require_float({"w": w}, "w", minimum=0.0, maximum=100.0) or 0.0
                for w in raw_fw
            ]
        fe = _require_float(data, "fairness_exponent", default=None, minimum=1.0, maximum=10.0, allow_none=True)

        requests = _load_workload_requests(workload_spec, building)
        result = run_comparison(
            requests,
            config=building.to_config("unbanded"),
            dispatchers=raw_disps,
            idle_policy=single_idle,
            idle_policies=idle_arg,
            fairness_weights=fw_list,
            fairness_exponent=fe,
            banking_modes=banking_arg,
            num_banks=building.num_banks if banking_arg is not None else None,
        )
        if len(result.runs) < 2:
            raise StudioValidationError("Comparison requires at least 2 runs")
        derived_specs = [
            _RunSpec(
                dispatcher=r.dispatcher_name,
                idle_policy=r.idle_policy_name,
                banking_mode=r.banking_mode or "unbanded",
                fairness_weight=r.fairness_weight,
                fairness_exponent=r.fairness_exponent,
                label=r.label,
            )
            for r in result.runs
        ]
        return list(result.runs), building, derived_specs, workload_spec
    else:
        run_specs = [
            _RunSpec(dispatcher="round_robin", idle_policy="stay", banking_mode="unbanded"),
            _RunSpec(dispatcher="cost_based", idle_policy="stay", banking_mode="unbanded"),
        ]

    # When all runs share one banded mode on a seeded workload, pass served_floors so trips stay servable.
    unique_bankings = {r.banking_mode for r in run_specs}
    served_for_gen = (
        building.to_config(next(iter(unique_bankings))).served_floors
        if len(unique_bankings) == 1 and next(iter(unique_bankings)) != "unbanded"
        else None
    )
    requests = _load_workload_requests(workload_spec, building, served_floors=served_for_gen)
    runs = [_execute_single_run(building, rs, requests) for rs in run_specs]
    return runs, building, run_specs, workload_spec


@dataclass
class _LiveSession:
    session_id: str
    compare: bool
    building: _BuildingParams
    spec_a: _RunSpec
    spec_b: _RunSpec | None
    session_a: SimulationSession
    session_b: SimulationSession | None
    feed: LiveFeedGenerator
    window_ticks: int
    burst_rng: random.Random
    pending_injections: list[tuple[str, int, int]] = field(default_factory=list)
    inject_seq: int = 0
    last_accessed: float = field(default_factory=time.monotonic)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def _entry_init_payload(
        self,
        run_id: str,
        spec: _RunSpec,
        session: SimulationSession,
    ) -> dict[str, Any]:
        cfg = session.config
        layout = compute_shaft_layout(cfg.num_elevators, cfg.num_floors)
        building_layout = compute_building_layout(
            cfg.num_elevators,
            cfg.num_floors,
            cfg.served_floors,
        )
        fw, fe = spec.effective_fairness()
        meta: dict[str, Any] = {"banking_mode": spec.banking_mode}
        if fw is not None:
            meta["fairness_weight"] = fw
        if fe is not None:
            meta["fairness_exponent"] = fe
        return {
            "id": run_id,
            "label": spec.display_label(),
            "event_log": {
                "config": cfg.to_dict(),
                "dispatcher": spec.dispatcher,
                "idle_policy": spec.idle_policy,
                "ticks": [],
                "events": [],
                "rejected": [],
            },
            "layout": layout.to_dict(),
            "building_layout": building_layout.to_dict(),
            "meta": meta,
        }

    def init_payload(self) -> dict[str, Any]:
        if self.compare and self.session_b is not None and self.spec_b is not None:
            entry_a = self._entry_init_payload("a", self.spec_a, self.session_a)
            entry_b = self._entry_init_payload("b", self.spec_b, self.session_b)
            if entry_a["label"] == entry_b["label"]:
                entry_a["label"] = f"{entry_a['label']} (A)"
                entry_b["label"] = f"{entry_b['label']} (B)"
            return {
                "schema_version": 1,
                "mode": "comparison",
                "window_ticks": self.window_ticks,
                "active_pair": ["a", "b"],
                "runs": [entry_a, entry_b],
            }
        single = self._entry_init_payload("single", self.spec_a, self.session_a)
        return {
            "schema_version": 1,
            "mode": "single",
            "window_ticks": self.window_ticks,
            "event_log": single["event_log"],
            "layout": single["layout"],
            "building_layout": single["building_layout"],
            "meta": single["meta"],
        }

    def _session_metrics(self, session: SimulationSession, last_res: dict[str, Any] | None) -> dict[str, Any]:
        if last_res is not None and "metrics" in last_res:
            return dict(last_res["metrics"])
        return {
            "total_requested": session.total_requested,
            "total_delivered": session.total_delivered,
            "active_waiting": session.active_waiting,
            "active_riding": session.active_riding,
            "missed_pickups": session.missed_pickups,
            "avg_wait": None,
            "p95_wait": None,
            "max_wait": None,
            "avg_total": None,
            "idle_share": 0.0,
            "throughput_per_100_ticks": 0.0,
        }

    def step(self, steps: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        with self.lock:
            self.last_accessed = time.monotonic()
            frames: list[dict[str, Any]] = []
            last_a: dict[str, Any] | None = None
            last_b: dict[str, Any] | None = None

            for _ in range(steps):
                t = self.session_a.tick
                injected = [
                    Request(time=t, id=pid, source=src, dest=dst)
                    for pid, src, dst in self.pending_injections
                ]
                self.pending_injections.clear()
                batch = [*injected, *self.feed.next_tick(t)]

                res_a = self.session_a.step(batch).to_dict()
                last_a = res_a
                if self.compare and self.session_b is not None:
                    res_b = self.session_b.step(batch).to_dict()
                    last_b = res_b
                    frames.append({"a": res_a, "b": res_b})
                else:
                    frames.append(res_a)

            counters: dict[str, Any] = {
                "tick": self.session_a.tick,
                "arrival_rate": self.feed.arrival_rate,
                "live_mode": self.feed.mode,
                "generated_count": self.feed.generated_count,
            }
            if self.compare and self.session_b is not None:
                counters["a"] = self._session_metrics(self.session_a, last_a)
                counters["b"] = self._session_metrics(self.session_b, last_b)
            else:
                counters.update(self._session_metrics(self.session_a, last_a))
            return frames, counters

    def update(
        self,
        *,
        arrival_rate: float | None = None,
        mode: str | None = None,
    ) -> dict[str, Any]:
        with self.lock:
            self.last_accessed = time.monotonic()
            if mode is not None:
                self.feed.set_mode(mode)
            if arrival_rate is not None:
                self.feed.set_arrival_rate(arrival_rate)
            return {
                "session_id": self.session_id,
                "tick": self.session_a.tick,
                "arrival_rate": self.feed.arrival_rate,
                "mode": self.feed.mode,
            }

    def inject(
        self,
        *,
        source: int | None = None,
        dest: int | None = None,
        burst: int | None = None,
    ) -> dict[str, Any]:
        with self.lock:
            self.last_accessed = time.monotonic()
            tick = self.session_a.tick
            added: list[dict[str, Any]] = []

            if burst is not None:
                reachable = self.feed.reachable_floors
                origins = [f for f, ds in reachable.items() if ds]
                if not origins:
                    raise StudioValidationError("No reachable floor pairs exist for burst injection")
                for _ in range(burst):
                    src = self.burst_rng.choice(origins)
                    dst = self.burst_rng.choice(reachable[src])
                    self.inject_seq += 1
                    pid = f"inj-{self.inject_seq}"
                    self.pending_injections.append((pid, src, dst))
                    added.append({"id": pid, "time": tick, "source": src, "dest": dst})
            else:
                assert source is not None and dest is not None
                self.inject_seq += 1
                pid = f"inj-{self.inject_seq}"
                self.pending_injections.append((pid, source, dest))
                added.append({"id": pid, "time": tick, "source": source, "dest": dest})

            return {
                "session_id": self.session_id,
                "tick": tick,
                "injected": added,
                "injected_count": len(added),
                "pending_count": len(self.pending_injections),
            }

    def export_html(self) -> tuple[str, str]:
        with self.lock:
            self.last_accessed = time.monotonic()
            log_a = replace(
                self.session_a.to_event_log(),
                dispatcher_name=self.spec_a.dispatcher,
                idle_policy_name=self.spec_a.idle_policy,
            )
            fw_a, fe_a = self.spec_a.effective_fairness()
            if self.compare and self.session_b is not None and self.spec_b is not None:
                log_b = replace(
                    self.session_b.to_event_log(),
                    dispatcher_name=self.spec_b.dispatcher,
                    idle_policy_name=self.spec_b.idle_policy,
                )
                fw_b, fe_b = self.spec_b.effective_fairness()
                run_a = ComparisonRun(
                    label=self.spec_a.display_label(),
                    dispatcher_name=self.spec_a.dispatcher,
                    idle_policy_name=self.spec_a.idle_policy,
                    event_log=log_a,
                    summary=compute_summary(log_a),
                    banking_mode=self.spec_a.banking_mode,
                    fairness_weight=fw_a,
                    fairness_exponent=fe_a,
                )
                run_b = ComparisonRun(
                    label=self.spec_b.display_label(),
                    dispatcher_name=self.spec_b.dispatcher,
                    idle_policy_name=self.spec_b.idle_policy,
                    event_log=log_b,
                    summary=compute_summary(log_b),
                    banking_mode=self.spec_b.banking_mode,
                    fairness_weight=fw_b,
                    fairness_exponent=fe_b,
                )
                html = render_multi_comparison_viewer_html(
                    [run_a, run_b],
                    default_pair=(0, 1),
                    title=f"elevator-bus · Live Export ({run_a.label} vs {run_b.label})",
                )
                return html, f"elevator-bus-live-compare-{self.session_id[:8]}.html"

            html = render_viewer_html(
                log_a,
                title=f"elevator-bus · Live Export ({self.spec_a.display_label()})",
                banking_mode=self.spec_a.banking_mode,
                fairness_weight=fw_a,
                fairness_exponent=fe_a,
            )
            return html, f"elevator-bus-live-{self.session_id[:8]}.html"


class StudioSessionManager:
    """Thread-safe registry of live Studio sessions with idle TTL and capacity eviction."""

    def __init__(
        self,
        *,
        session_ttl_seconds: float = 1800.0,
        max_sessions: int = 32,
    ) -> None:
        self._ttl = session_ttl_seconds
        self._max_sessions = max(1, max_sessions)
        self._lock = threading.Lock()
        self._sessions: dict[str, _LiveSession] = {}

    def _evict_expired_locked(self, now: float) -> int:
        expired = [
            sid
            for sid, sess in self._sessions.items()
            if (now - sess.last_accessed) > self._ttl
        ]
        for sid in expired:
            del self._sessions[sid]
        return len(expired)

    def create(self, data: Mapping[str, Any]) -> _LiveSession:
        building = _parse_building_params(data)
        live_mode = _require_choice(
            data,
            "mode" if "mode" in data else "live_mode",
            LIVE_FEED_MODES,
            default="random",
        )
        arrival_rate = _require_float(data, "arrival_rate", default=0.6, minimum=0.0, maximum=10.0)
        seed = _require_int(data, "seed", default=0, minimum=-2_147_483_648, maximum=2_147_483_647)
        window_ticks = _require_int(data, "window_ticks", default=300, minimum=10, maximum=2000)
        compare = _require_bool(data, "compare", default="run_b" in data and data["run_b"] is not None)
        assert arrival_rate is not None and seed is not None and window_ticks is not None

        raw_a = data.get("run_a")
        if raw_a is not None:
            if not isinstance(raw_a, Mapping):
                raise StudioValidationError("run_a must be an object")
            spec_a = _parse_run_spec(raw_a, default_dispatcher="round_robin" if compare else "cost_based")
        else:
            spec_a = _parse_run_spec(data, default_dispatcher="round_robin" if compare else "cost_based")

        spec_b: _RunSpec | None = None
        if compare:
            raw_b = data.get("run_b")
            if raw_b is not None:
                if not isinstance(raw_b, Mapping):
                    raise StudioValidationError("run_b must be an object")
                spec_b = _parse_run_spec(raw_b, default_dispatcher="cost_based")
            else:
                spec_b = _RunSpec(dispatcher="cost_based", idle_policy="stay", banking_mode="unbanded")

        cfg_a = building.to_config(spec_a.banking_mode)
        disp_a = spec_a.resolve_dispatcher_instance()
        idle_a = resolve_idle_policy(spec_a.idle_policy)
        session_a = SimulationSession(cfg_a, disp_a, idle_a, max_history_ticks=window_ticks)

        session_b: SimulationSession | None = None
        configs: list[SimulationConfig] = [cfg_a]
        if compare and spec_b is not None:
            cfg_b = building.to_config(spec_b.banking_mode)
            disp_b = spec_b.resolve_dispatcher_instance()
            idle_b = resolve_idle_policy(spec_b.idle_policy)
            session_b = SimulationSession(cfg_b, disp_b, idle_b, max_history_ticks=window_ticks)
            configs.append(cfg_b)

        feed = LiveFeedGenerator.from_configs(
            *configs,
            mode=live_mode,
            arrival_rate=arrival_rate,
            seed=seed,
        )

        sid = uuid.uuid4().hex[:16]
        live = _LiveSession(
            session_id=sid,
            compare=compare,
            building=building,
            spec_a=spec_a,
            spec_b=spec_b,
            session_a=session_a,
            session_b=session_b,
            feed=feed,
            window_ticks=window_ticks,
            burst_rng=random.Random(seed ^ 0x9E3779B9),
        )

        with self._lock:
            now = time.monotonic()
            self._evict_expired_locked(now)
            while len(self._sessions) >= self._max_sessions:
                oldest_sid = min(self._sessions, key=lambda k: self._sessions[k].last_accessed)
                del self._sessions[oldest_sid]
            self._sessions[sid] = live
        return live

    def get(self, session_id: Any) -> _LiveSession:
        if not isinstance(session_id, str) or not session_id.strip():
            raise StudioValidationError("session_id must be a non-empty string")
        with self._lock:
            now = time.monotonic()
            self._evict_expired_locked(now)
            sess = self._sessions.get(session_id)
            if sess is None:
                raise StudioNotFoundError(f"Unknown or expired live session: {session_id!r}")
            sess.last_accessed = now
            return sess

    def stop(self, session_id: Any) -> bool:
        if not isinstance(session_id, str) or not session_id.strip():
            raise StudioValidationError("session_id must be a non-empty string")
        with self._lock:
            self._evict_expired_locked(time.monotonic())
            if session_id not in self._sessions:
                raise StudioNotFoundError(f"Unknown or expired live session: {session_id!r}")
            del self._sessions[session_id]
            return True

    def active_count(self) -> int:
        with self._lock:
            self._evict_expired_locked(time.monotonic())
            return len(self._sessions)

    def close_all(self) -> None:
        with self._lock:
            self._sessions.clear()


def build_meta_payload() -> dict[str, Any]:
    """Return registered strategies, workload regimes, defaults, and curated presets."""
    default_timing = TimingConfig()
    return {
        "dispatchers": list(list_dispatchers()),
        "idle_policies": list(list_idle_policies()),
        "workload_regimes": list(list_workload_regimes()),
        "live_feed_modes": list(LIVE_FEED_MODES),
        "banking_modes": list(BANKING_MODES),
        "defaults": {
            "num_floors": 12,
            "num_elevators": 4,
            "capacity": 8,
            "door_open_ticks": default_timing.door_open_ticks,
            "transfer_ticks_per_passenger": default_timing.transfer_ticks_per_passenger,
            "door_close_ticks": default_timing.door_close_ticks,
            "dispatcher": "cost_based",
            "idle_policy": StayIdlePolicy.name,
            "banking_mode": "unbanded",
            "num_banks": None,
            "fairness_weight": FairCostDispatcher.DEFAULT_FAIRNESS_WEIGHT,
            "fairness_exponent": FairCostDispatcher.DEFAULT_FAIRNESS_EXPONENT,
            "workload": "up_peak",
            "seed": 0,
            "num_requests": 100,
            "duration": 300,
            "arrival_rate": 0.6,
            "live_mode": "random",
            "pareto_weights": list(DEFAULT_PARETO_WEIGHTS),
        },
        "workload_defaults": _WORKLOAD_DEFAULTS,
        "presets": list(CURATED_PRESETS),
    }


def _handle_simulate(data: Mapping[str, Any]) -> dict[str, Any]:
    building = _parse_building_params(data)
    raw_run = data.get("run")
    if raw_run is not None:
        if not isinstance(raw_run, Mapping):
            raise StudioValidationError("run must be an object")
        run_spec = _parse_run_spec(raw_run)
    else:
        run_spec = _parse_run_spec(data)
    workload_spec = _parse_workload_spec(data)

    cfg = building.to_config(run_spec.banking_mode)
    requests = _load_workload_requests(workload_spec, building, served_floors=cfg.served_floors)
    run = _execute_single_run(building, run_spec, requests)
    payload = build_viewer_payload(
        run.event_log,
        banking_mode=run.banking_mode,
        fairness_weight=run.fairness_weight,
        fairness_exponent=run.fairness_exponent,
    )
    return {
        "payload": payload,
        "summary": _serialize_summary(run.summary),
        "summary_text": format_summary(run.summary),
        "rejected": [r.to_dict() for r in run.summary.rejected],
        "cli_command": _build_single_cli_command(building, run_spec, workload_spec),
    }


def _handle_compare(data: Mapping[str, Any]) -> dict[str, Any]:
    runs, building, run_specs, workload_spec = _execute_compare_request(data)
    payload = build_multi_comparison_viewer_payload(runs, default_pair=(0, 1))
    run_summaries: list[dict[str, Any]] = []
    rejected_counts: dict[str, int] = {}
    for entry, run in zip(payload["runs"], runs, strict=True):
        rejected_counts[entry["id"]] = run.summary.rejected_count
        run_summaries.append(
            {
                "id": entry["id"],
                "label": entry["label"],
                "dispatcher": run.dispatcher_name,
                "idle_policy": run.idle_policy_name,
                "banking_mode": run.banking_mode,
                "fairness_weight": run.fairness_weight,
                "fairness_exponent": run.fairness_exponent,
                "summary": _serialize_summary(run.summary),
            }
        )
    return {
        "payload": payload,
        "runs": run_summaries,
        "table_text": format_comparison_table(runs),
        "rejected_counts": rejected_counts,
        "cli_command": _build_compare_cli_command(building, run_specs, workload_spec),
    }


def _handle_pareto(data: Mapping[str, Any]) -> dict[str, Any]:
    building = _parse_building_params(data)
    workload_spec = _parse_workload_spec(data)
    idle_policy = _require_choice(data, "idle_policy", list_idle_policies(), default="stay")
    banking_mode = _require_choice(data, "banking_mode", BANKING_MODES, default="unbanded")
    fairness_exponent = _require_float(
        data,
        "fairness_exponent",
        default=FairCostDispatcher.DEFAULT_FAIRNESS_EXPONENT,
        minimum=1.0,
        maximum=10.0,
    )
    assert fairness_exponent is not None

    raw_weights = data.get("fairness_weights")
    if raw_weights is None:
        weights = list(DEFAULT_PARETO_WEIGHTS)
    else:
        if not isinstance(raw_weights, list) or not raw_weights:
            raise StudioValidationError("fairness_weights must be a non-empty list of numbers")
        if len(raw_weights) > 20:
            raise StudioValidationError("fairness_weights supports at most 20 points")
        weights = []
        seen: set[float] = set()
        for raw_w in raw_weights:
            w = _require_float({"fairness_weight": raw_w}, "fairness_weight", minimum=0.0, maximum=100.0)
            assert w is not None
            if w in seen:
                raise StudioValidationError(f"duplicate fairness_weight: {w:g}")
            seen.add(w)
            weights.append(w)

    cfg = building.to_config(banking_mode)
    requests = _load_workload_requests(workload_spec, building, served_floors=cfg.served_floors)
    result = run_comparison(
        requests,
        config=cfg,
        dispatchers=[FairCostDispatcher.name],
        idle_policy=idle_policy,
        fairness_weights=weights,
        fairness_exponent=fairness_exponent,
    )

    points: list[dict[str, Any]] = []
    for run in result.runs:
        stats = run.summary
        points.append(
            {
                "weight": run.fairness_weight,
                "fairness_exponent": run.fairness_exponent,
                "label": run.label,
                "mean_total": None if stats.total_time is None else stats.total_time.avg,
                "mean_wait": None if stats.wait_time is None else stats.wait_time.avg,
                "p95_wait": None if stats.wait_time is None else stats.wait_time.p95,
                "max_wait": None if stats.wait_time is None else stats.wait_time.max,
                "mean_travel": None if stats.travel_time is None else stats.travel_time.avg,
                "missed_pickups": stats.missed_pickups,
                "idle_share": aggregate_idle_share(stats),
                "total_passengers": stats.total_passengers,
                "rejected_count": stats.rejected_count,
            }
        )

    cmd = ["python", "-m", "elevator_bus", "compare"]
    _append_workload_cli_flags(cmd, workload_spec)
    _append_building_cli_flags(cmd, building)
    cmd.extend(["--dispatchers", FairCostDispatcher.name])
    cmd.extend(["--fairness-weights", ",".join(f"{w:g}" for w in weights)])
    if fairness_exponent != FairCostDispatcher.DEFAULT_FAIRNESS_EXPONENT:
        cmd.extend(["--fairness-exponent", f"{fairness_exponent:g}"])
    if idle_policy != StayIdlePolicy.name:
        cmd.extend(["--idle-policy", idle_policy])
    if banking_mode != "unbanded":
        cmd.extend(["--banking-modes", banking_mode])
        if building.num_banks is not None:
            cmd.extend(["--num-banks", str(building.num_banks)])
    cmd.extend(["--viewer-out", "pareto.html"])

    return {
        "fairness_exponent": fairness_exponent,
        "points": points,
        "table_text": format_comparison_table(result),
        "cli_command": shlex.join(cmd),
    }


def _handle_export_html(
    data: Mapping[str, Any],
    manager: StudioSessionManager,
) -> tuple[str, str]:
    mode = _require_choice(data, "mode", ("single", "compare", "live"), default="single")
    if mode == "live":
        sess = manager.get(data.get("session_id"))
        return sess.export_html()

    if mode == "compare":
        runs, _building, _specs, _workload = _execute_compare_request(data)
        html = render_multi_comparison_viewer_html(runs, default_pair=(0, 1))
        slug = _SAFE_FILENAME_RE.sub("_", f"{runs[0].label}_vs_{runs[1].label}").strip("._-")
        return html, f"elevator-bus-compare-{slug[:48] or 'export'}.html"

    building = _parse_building_params(data)
    raw_run = data.get("run")
    if raw_run is not None:
        if not isinstance(raw_run, Mapping):
            raise StudioValidationError("run must be an object")
        run_spec = _parse_run_spec(raw_run)
    else:
        run_spec = _parse_run_spec(data)
    workload_spec = _parse_workload_spec(data)

    cfg = building.to_config(run_spec.banking_mode)
    requests = _load_workload_requests(workload_spec, building, served_floors=cfg.served_floors)
    run = _execute_single_run(building, run_spec, requests)
    html = render_viewer_html(
        run.event_log,
        banking_mode=run.banking_mode,
        fairness_weight=run.fairness_weight,
        fairness_exponent=run.fairness_exponent,
    )
    slug = _SAFE_FILENAME_RE.sub("_", run.label).strip("._-")
    return html, f"elevator-bus-{slug[:48] or 'replay'}.html"


@lru_cache(maxsize=1)
def _load_studio_assets() -> tuple[str, str]:
    css_raw = (_ASSETS_DIR / "studio.css").read_text(encoding="utf-8")
    js_raw = (_ASSETS_DIR / "studio.js").read_text(encoding="utf-8")
    studio_js = _assert_safe_inline_js("studio.js", js_raw)
    return css_raw, studio_js


@lru_cache(maxsize=1)
def _default_bootstrap_log() -> Any:
    cfg = SimulationConfig(num_floors=12, num_elevators=4, capacity=8)
    reqs = generate_workload("up_peak", num_floors=12, num_requests=20, duration=40, seed=0)
    return run_simulation(
        reqs,
        config=cfg,
        dispatcher=resolve_dispatcher("cost_based"),
        idle_policy=resolve_idle_policy("stay"),
    )


_STUDIO_TOGGLE_BUTTON_HTML = (
    '\n        <button type="button" id="btn-studio-toggle" '
    'class="btn btn-studio-toggle active" aria-expanded="true" '
    'title="Toggle Launchpad Controls (L)">☰ Launchpad</button>'
)

_STUDIO_DRAWER_HTML = """  <!-- Collapsible Studio Launchpad Drawer -->
  <aside id="studio-drawer" class="studio-drawer" aria-label="Studio Launchpad Controls">
    <div class="studio-drawer-head">
      <div class="studio-drawer-title-group">
        <span class="studio-badge">STUDIO</span>
        <span class="studio-drawer-title">Launchpad</span>
        <span id="studio-status" class="studio-status">Ready</span>
      </div>
      <button type="button" id="btn-studio-close" class="btn btn-sm" title="Collapse Launchpad (L)">✕</button>
    </div>

    <div id="studio-error-banner" class="studio-banner studio-banner-error collapsed" role="alert">
      <span id="studio-error-text"></span>
      <button type="button" id="btn-studio-error-dismiss" class="btn btn-sm">×</button>
    </div>

    <div id="studio-rejected-banner" class="studio-banner studio-banner-warn collapsed">
      <span id="studio-rejected-text"></span>
    </div>

    <div class="studio-drawer-body">
      <section class="studio-section">
        <div class="studio-sec-head">
          <span class="studio-sec-title">Interview Presets</span>
          <span class="studio-sec-sub">1-click demos</span>
        </div>
        <div id="studio-presets" class="studio-preset-grid"></div>
      </section>

      <section class="studio-section">
        <div class="studio-mode-tabs" role="tablist" aria-label="Studio execution mode">
          <button type="button" class="studio-mode-tab" data-studio-mode="single" role="tab">Single Replay</button>
          <button type="button" class="studio-mode-tab active" data-studio-mode="compare" role="tab">Compare (A vs B)</button>
          <button type="button" class="studio-mode-tab" data-studio-mode="live" role="tab">Perpetual Live</button>
        </div>

        <div id="studio-live-dual-row" class="studio-inline-row collapsed">
          <label class="studio-check-label">
            <input type="checkbox" id="studio-live-compare" checked>
            <span>Side-by-Side (Run A vs Run B)</span>
          </label>
        </div>
      </section>

      <section class="studio-section">
        <div class="studio-sec-head">
          <span class="studio-sec-title">Algorithm Selector</span>
          <div class="studio-quick-pills" id="studio-banking-quick">
            <button type="button" class="studio-chip" data-quick-banking="unbanded" title="Set Run A &amp; B banking to unbanded">Unbanded</button>
            <button type="button" class="studio-chip" data-quick-banking="equal_vs_balanced" title="Set Run A=equal_bands, Run B=balanced_bands">Equal vs Bal</button>
          </div>
        </div>

        <div class="studio-run-card studio-run-card-a">
          <div class="studio-run-head"><span class="run-dot run-dot-a"></span><span id="studio-run-a-title">Run A</span></div>
          <div class="studio-grid-2">
            <label class="studio-field"><span>Dispatcher</span><select id="studio-disp-a"></select></label>
            <label class="studio-field"><span>Idle Policy</span><select id="studio-idle-a"></select></label>
          </div>
          <div class="studio-grid-2">
            <label class="studio-field"><span>Banking</span><select id="studio-bank-a"></select></label>
            <label class="studio-field studio-fair-a"><span>Fairness α</span><input type="number" id="studio-fe-a" min="1" max="10" step="0.5" value="2"></label>
          </div>
          <div class="studio-slider-row studio-fair-a">
            <label for="studio-fw-a">Fairness λ <strong id="studio-fw-a-val">0.5</strong></label>
            <input type="range" id="studio-fw-a" min="0" max="5" step="0.05" value="0.5">
          </div>
        </div>

        <div id="studio-run-card-b" class="studio-run-card studio-run-card-b">
          <div class="studio-run-head"><span class="run-dot run-dot-b"></span><span>Run B</span></div>
          <div class="studio-grid-2">
            <label class="studio-field"><span>Dispatcher</span><select id="studio-disp-b"></select></label>
            <label class="studio-field"><span>Idle Policy</span><select id="studio-idle-b"></select></label>
          </div>
          <div class="studio-grid-2">
            <label class="studio-field"><span>Banking</span><select id="studio-bank-b"></select></label>
            <label class="studio-field studio-fair-b"><span>Fairness α</span><input type="number" id="studio-fe-b" min="1" max="10" step="0.5" value="2"></label>
          </div>
          <div class="studio-slider-row studio-fair-b">
            <label for="studio-fw-b">Fairness λ <strong id="studio-fw-b-val">1.5</strong></label>
            <input type="range" id="studio-fw-b" min="0" max="5" step="0.05" value="1.5">
          </div>
        </div>
      </section>

      <section class="studio-section">
        <div class="studio-sec-head">
          <span class="studio-sec-title">Building &amp; Dwell</span>
          <div class="studio-quick-pills">
            <button type="button" id="btn-dwell-0t" class="studio-chip" title="Instant 0-tick dwell (0/0/0)">0t</button>
            <button type="button" id="btn-dwell-realistic" class="studio-chip active" title="Realistic 2t + n*t dwell (1/1/1)">2t+n·t</button>
          </div>
        </div>
        <div class="studio-grid-4">
          <label class="studio-field"><span>Floors</span><input type="number" id="studio-floors" min="2" max="100" value="12"></label>
          <label class="studio-field"><span>Cars</span><input type="number" id="studio-elevators" min="1" max="32" value="4"></label>
          <label class="studio-field"><span>Cap</span><input type="number" id="studio-capacity" min="1" max="24" value="8"></label>
          <label class="studio-field"><span>Banks</span><input type="number" id="studio-num-banks" min="1" max="32" placeholder="Auto"></label>
        </div>
        <div class="studio-grid-3">
          <label class="studio-field"><span>Open</span><input type="number" id="studio-door-open" min="0" max="20" value="1"></label>
          <label class="studio-field"><span>Xfer</span><input type="number" id="studio-transfer" min="0" max="10" value="1"></label>
          <label class="studio-field"><span>Close</span><input type="number" id="studio-door-close" min="0" max="20" value="1"></label>
        </div>
      </section>

      <section id="studio-batch-workload-sec" class="studio-section">
        <div class="studio-sec-head">
          <span class="studio-sec-title">Workload</span>
          <div class="studio-quick-pills">
            <button type="button" id="btn-src-regime" class="studio-chip active">Regime</button>
            <button type="button" id="btn-src-csv" class="studio-chip">Custom CSV</button>
          </div>
        </div>

        <div id="studio-regime-pane">
          <div class="studio-grid-2">
            <label class="studio-field"><span>Regime</span><select id="studio-workload"></select></label>
            <label class="studio-field"><span>Seed</span><input type="number" id="studio-seed" value="0"></label>
          </div>
          <div class="studio-grid-2">
            <label class="studio-field"><span>Requests</span><input type="number" id="studio-num-requests" min="0" max="2000" value="100"></label>
            <label class="studio-field"><span>Duration</span><input type="number" id="studio-duration" min="0" max="5000" value="300"></label>
          </div>
        </div>

        <div id="studio-csv-pane" class="collapsed">
          <div class="studio-csv-actions">
            <label class="btn btn-sm studio-file-btn">Upload CSV<input type="file" id="studio-csv-file" accept=".csv,.txt"></label>
            <button type="button" id="btn-csv-sample" class="btn btn-sm">Load Sample</button>
            <span id="studio-csv-status" class="studio-sec-sub">time,id,source,dest</span>
          </div>
          <textarea id="studio-csv-text" rows="4" placeholder="time,id,source,dest&#10;0,p1,1,8&#10;2,p2,1,5"></textarea>
        </div>

        <div class="studio-action-row">
          <button type="button" id="btn-studio-run" class="btn btn-primary studio-btn-wide">Run Comparison</button>
        </div>
      </section>

      <section id="studio-live-feed-sec" class="studio-section collapsed">
        <div class="studio-sec-head">
          <span class="studio-sec-title">Perpetual Live Feed</span>
          <span id="studio-live-pill" class="studio-live-pill">IDLE</span>
        </div>

        <div class="studio-live-counters" id="studio-live-counters">
          <div class="studio-counter"><span>Tick</span><strong id="live-c-tick">0</strong></div>
          <div class="studio-counter"><span>Served</span><strong id="live-c-delivered">0</strong></div>
          <div class="studio-counter"><span>Waiting</span><strong id="live-c-waiting">0</strong></div>
          <div class="studio-counter"><span>Riding</span><strong id="live-c-riding">0</strong></div>
        </div>

        <div class="studio-slider-row">
          <label for="studio-live-rate">Arrival Rate <strong id="studio-live-rate-val">0.70</strong> pax/t</label>
          <input type="range" id="studio-live-rate" min="0" max="4" step="0.05" value="0.7">
        </div>

        <div class="studio-grid-2">
          <label class="studio-field"><span>Feed Pattern</span><select id="studio-live-mode"></select></label>
          <label class="studio-field"><span>Seed</span><input type="number" id="studio-live-seed" value="42"></label>
        </div>

        <div class="studio-inject-row">
          <button type="button" id="btn-live-burst" class="btn btn-accent">+ Burst 10</button>
          <input type="number" id="studio-inj-src" class="studio-mini-num" min="1" max="100" value="1" title="Source floor">
          <span class="studio-arrow">→</span>
          <input type="number" id="studio-inj-dst" class="studio-mini-num" min="1" max="100" value="10" title="Destination floor">
          <button type="button" id="btn-live-inject" class="btn">+ Add Trip</button>
        </div>

        <div class="studio-action-row">
          <button type="button" id="btn-live-start-reset" class="btn btn-primary studio-btn-wide">Start / Reset Perpetual Live</button>
          <button type="button" id="btn-live-stop" class="btn">Stop</button>
        </div>
      </section>

      <section class="studio-section">
        <div class="studio-sec-head">
          <span class="studio-sec-title">Fairness Pareto Explorer</span>
          <button type="button" id="btn-run-pareto" class="btn btn-sm btn-accent">Run Pareto Sweep</button>
        </div>
        <div id="studio-pareto-wrap" class="studio-pareto-wrap collapsed">
          <canvas id="studio-pareto-canvas" width="310" height="145"></canvas>
          <div id="studio-pareto-hint" class="studio-sec-sub">Click any λ point to compare against cost_based</div>
        </div>
      </section>

      <section class="studio-section">
        <div class="studio-sec-head">
          <span class="studio-sec-title">CLI &amp; Offline Export</span>
          <button type="button" id="btn-export-html" class="btn btn-sm btn-primary">Export Offline HTML</button>
        </div>
        <div class="studio-cli-box">
          <code id="studio-cli-cmd">python -m elevator_bus studio</code>
          <button type="button" id="btn-copy-cli" class="btn btn-sm">Copy</button>
        </div>
      </section>
    </div>
  </aside>
"""


def render_studio_html(
    *,
    title: str = "elevator-bus · Interactive Launchpad Studio",
) -> str:
    """Render the interactive Launchpad / Studio HTML page reusing the offline 3D viewer."""
    base_html = render_viewer_html(
        _default_bootstrap_log(),
        title=title,
        banking_mode="unbanded",
    )
    studio_css, studio_js = _load_studio_assets()

    html = base_html.replace("</head>", f"  <style>\n{studio_css}\n  </style>\n</head>", 1)
    html = html.replace(
        '<div class="brand-group">',
        f'<div class="brand-group">{_STUDIO_TOGGLE_BUTTON_HTML}',
        1,
    )
    html = html.replace(
        '  <div id="analytics-hover-tip"></div>',
        f'{_STUDIO_DRAWER_HTML}\n  <div id="analytics-hover-tip"></div>',
        1,
    )
    html = html.replace("</body>", f"  <script>\n{studio_js}\n  </script>\n</body>", 1)
    return html


class StudioHTTPServer(ThreadingHTTPServer):
    """Loopback-only threaded HTTP server hosting the elevator-bus Studio."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[BaseHTTPRequestHandler],
        *,
        session_manager: StudioSessionManager,
    ) -> None:
        self.session_manager = session_manager
        super().__init__(server_address, handler_class)

    @property
    def host(self) -> str:
        return str(self.server_address[0])

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def server_close(self) -> None:
        self.session_manager.close_all()
        super().server_close()


_LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})


def _is_loopback_host(host_header: str, expected_port: int) -> bool:
    raw = host_header.strip()
    if not raw or any(ch.isspace() or ch in "/?@#" for ch in raw):
        return False
    try:
        parsed = urllib.parse.urlsplit(f"http://{raw}")
        port = parsed.port
    except ValueError:
        return False
    if (
        parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        return False
    hostname = (parsed.hostname or "").lower()
    if hostname not in _LOOPBACK_HOSTNAMES:
        return False
    if port is not None and port != expected_port:
        return False
    return True


def _is_allowed_origin(origin_header: str, expected_port: int) -> bool:
    raw = origin_header.strip()
    if not raw or any(ch.isspace() for ch in raw):
        return False
    try:
        parsed = urllib.parse.urlsplit(raw)
        port = parsed.port
    except ValueError:
        return False
    if (
        parsed.scheme.lower() != "http"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        return False
    hostname = (parsed.hostname or "").lower()
    if hostname not in _LOOPBACK_HOSTNAMES:
        return False
    effective_port = 80 if port is None else port
    return effective_port == expected_port


class _StudioRequestHandler(BaseHTTPRequestHandler):
    server: StudioHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Suppress default stderr access log spam during interactive runs and tests.
        return

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: Mapping[str, Any]) -> None:
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, raw, "application/json; charset=utf-8")

    def _send_error_json(self, status: int, message: str) -> None:
        self._send_json(status, {"error": message})

    def _read_json_body(self) -> dict[str, Any]:
        length_raw = self.headers.get("Content-Length")
        if length_raw is None:
            return {}
        try:
            length = int(length_raw)
        except ValueError as exc:
            raise StudioValidationError(f"Invalid Content-Length header: {length_raw!r}") from exc
        if length < 0:
            raise StudioValidationError("Negative Content-Length")
        if length > _MAX_REQUEST_BODY_BYTES:
            raise StudioValidationError(
                f"Request body too large ({length} bytes; limit {_MAX_REQUEST_BODY_BYTES})"
            )
        if length == 0:
            return {}
        raw_bytes = self.rfile.read(length)
        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StudioValidationError(f"Malformed JSON request body: {exc}") from exc
        if not isinstance(parsed, dict):
            raise StudioValidationError("JSON request body must be an object")
        return parsed

    def do_GET(self) -> None:  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        try:
            if path in ("/", "/index.html"):
                html = render_studio_html()
                self._send_bytes(
                    HTTPStatus.OK,
                    html.encode("utf-8"),
                    "text/html; charset=utf-8",
                )
                return
            if path == "/api/meta":
                self._send_json(HTTPStatus.OK, build_meta_payload())
                return
            if path == "/favicon.ico":
                self.send_response(HTTPStatus.NO_CONTENT)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            self._send_error_json(HTTPStatus.NOT_FOUND, f"Unknown endpoint: {path}")
        except Exception:  # pragma: no cover - defensive fallback
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "Internal server error")

    def _validate_post_security(self) -> bool:
        expected_port = self.server.server_port
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1 or not _is_loopback_host(hosts[0], expected_port):
            self._send_error_json(
                HTTPStatus.FORBIDDEN,
                "Forbidden Host header: Studio accepts loopback hosts only",
            )
            return False

        origins = self.headers.get_all("Origin") or []
        if origins:
            if len(origins) != 1 or not _is_allowed_origin(origins[0], expected_port):
                self._send_error_json(
                    HTTPStatus.FORBIDDEN,
                    "Forbidden Origin header: cross-origin POST requests are not allowed",
                )
                return False

        ct_raw = self.headers.get("Content-Type", "")
        media_type = ct_raw.split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            self._send_error_json(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                "Content-Type must be application/json",
            )
            return False

        return True

    def do_POST(self) -> None:  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        manager = self.server.session_manager
        try:
            if not self._validate_post_security():
                return
            if path not in (
                "/api/simulate",
                "/api/compare",
                "/api/pareto",
                "/api/export-html",
                "/api/live/start",
                "/api/live/step",
                "/api/live/update",
                "/api/live/inject",
                "/api/live/stop",
                "/api/live/export-html",
            ):
                self._send_error_json(HTTPStatus.NOT_FOUND, f"Unknown endpoint: {path}")
                return

            data = self._read_json_body()

            if path == "/api/simulate":
                self._send_json(HTTPStatus.OK, _handle_simulate(data))
                return

            if path == "/api/compare":
                self._send_json(HTTPStatus.OK, _handle_compare(data))
                return

            if path == "/api/pareto":
                self._send_json(HTTPStatus.OK, _handle_pareto(data))
                return

            if path == "/api/export-html":
                html, filename = _handle_export_html(data, manager)
                self._send_bytes(
                    HTTPStatus.OK,
                    html.encode("utf-8"),
                    "text/html; charset=utf-8",
                    extra_headers={"Content-Disposition": f'attachment; filename="{filename}"'},
                )
                return

            if path == "/api/live/start":
                sess = manager.create(data)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "session_id": sess.session_id,
                        "mode": "comparison" if sess.compare else "single",
                        "live_mode": sess.feed.mode,
                        "arrival_rate": sess.feed.arrival_rate,
                        "payload": sess.init_payload(),
                        "cli_command": _build_live_cli_command(sess),
                    },
                )
                return

            if path == "/api/live/step":
                sess = manager.get(data.get("session_id"))
                steps = _require_int(data, "steps", default=1, minimum=1, maximum=50)
                assert steps is not None
                frames, counters = sess.step(steps)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "session_id": sess.session_id,
                        "mode": "comparison" if sess.compare else "single",
                        "tick": sess.session_a.tick,
                        "frames": frames,
                        "counters": counters,
                    },
                )
                return

            if path == "/api/live/update":
                sess = manager.get(data.get("session_id"))
                has_rate = "arrival_rate" in data and data["arrival_rate"] is not None
                has_mode = ("mode" in data and data["mode"] is not None) or (
                    "live_mode" in data and data["live_mode"] is not None
                )
                if not has_rate and not has_mode:
                    raise StudioValidationError("Provide at least one of 'arrival_rate' or 'mode'")
                rate = (
                    _require_float(data, "arrival_rate", minimum=0.0, maximum=10.0)
                    if has_rate
                    else None
                )
                mode_key = "mode" if "mode" in data and data["mode"] is not None else "live_mode"
                mode = _require_choice(data, mode_key, LIVE_FEED_MODES) if has_mode else None
                updated = sess.update(arrival_rate=rate, mode=mode)
                self._send_json(HTTPStatus.OK, updated)
                return

            if path == "/api/live/inject":
                sess = manager.get(data.get("session_id"))
                has_burst = "burst" in data and data["burst"] is not None
                has_trip = ("source" in data and data["source"] is not None) or (
                    "dest" in data and data["dest"] is not None
                )
                if not has_burst and not has_trip:
                    raise StudioValidationError("Provide either 'burst' or ('source' and 'dest')")
                if has_burst and has_trip:
                    raise StudioValidationError("Cannot combine 'burst' with explicit ('source', 'dest')")
                if has_burst:
                    burst = _require_int(data, "burst", minimum=1, maximum=100)
                    result = sess.inject(burst=burst)
                else:
                    nf = sess.building.num_floors
                    src = _require_int(data, "source", minimum=1, maximum=nf)
                    dst = _require_int(data, "dest", minimum=1, maximum=nf)
                    if src == dst:
                        raise StudioValidationError(
                            f"source ({src}) and dest ({dst}) must be different floors"
                        )
                    result = sess.inject(source=src, dest=dst)
                self._send_json(HTTPStatus.OK, result)
                return

            if path == "/api/live/stop":
                sid = data.get("session_id")
                manager.stop(sid)
                self._send_json(HTTPStatus.OK, {"session_id": sid, "stopped": True})
                return

            if path == "/api/live/export-html":
                sess = manager.get(data.get("session_id"))
                html, filename = sess.export_html()
                self._send_bytes(
                    HTTPStatus.OK,
                    html.encode("utf-8"),
                    "text/html; charset=utf-8",
                    extra_headers={"Content-Disposition": f'attachment; filename="{filename}"'},
                )
                return
        except StudioNotFoundError as exc:
            self._send_error_json(HTTPStatus.NOT_FOUND, str(exc))
        except (StudioValidationError, UnknownStrategyError, ValueError, TypeError) as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
        except Exception:  # pragma: no cover - defensive fallback
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "Internal server error")

    def do_PUT(self) -> None:  # noqa: N802
        self._send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, "Method not allowed")

    def do_DELETE(self) -> None:  # noqa: N802
        self._send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, "Method not allowed")


def _build_live_cli_command(sess: _LiveSession) -> str:
    workload_equiv = _WorkloadSpec(
        csv_text=None,
        workload=(
            sess.feed.mode if sess.feed.mode in list_workload_regimes() else "midday_interfloor"
        ),
        seed=sess.feed.seed,
        num_requests=None,
        duration=None,
    )
    if sess.compare and sess.spec_b is not None:
        return _build_compare_cli_command(sess.building, [sess.spec_a, sess.spec_b], workload_equiv)
    return _build_single_cli_command(sess.building, sess.spec_a, workload_equiv)


def _validate_port(port: int) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or port < 0 or port > 65535:
        raise ValueError(f"port must be an integer in 0..65535, got {port!r}")
    return port


def create_studio_server(
    port: int = DEFAULT_PORT,
    *,
    auto_fallback: bool = True,
    session_ttl_seconds: float = 1800.0,
    max_sessions: int = 32,
) -> StudioHTTPServer:
    """Create a loopback-bound (`127.0.0.1`) Studio HTTP server without starting it."""
    validated_port = _validate_port(port)
    manager = StudioSessionManager(
        session_ttl_seconds=session_ttl_seconds,
        max_sessions=max_sessions,
    )

    if validated_port == 0 or not auto_fallback:
        return StudioHTTPServer(
            (DEFAULT_HOST, validated_port),
            _StudioRequestHandler,
            session_manager=manager,
        )

    candidates = [*range(validated_port, min(65536, validated_port + 20)), 0]
    last_exc: OSError | None = None
    for candidate in candidates:
        try:
            return StudioHTTPServer(
                (DEFAULT_HOST, candidate),
                _StudioRequestHandler,
                session_manager=manager,
            )
        except OSError as exc:
            last_exc = exc
            continue
    assert last_exc is not None
    raise last_exc


def build_studio_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m elevator_bus studio",
        description=(
            "Start the zero-dependency interactive elevator-bus Launchpad / Studio "
            "web server bound strictly to 127.0.0.1."
        ),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Local TCP port on 127.0.0.1 (default: {DEFAULT_PORT}; use 0 for ephemeral port)",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="Do not automatically open the Studio URL in the default browser",
    )
    return parser


def run_studio(
    port: int = DEFAULT_PORT,
    *,
    open_browser: bool = True,
    auto_fallback: bool = True,
) -> int:
    """Start the Studio HTTP server on 127.0.0.1 and serve until interrupted."""
    server = create_studio_server(port=port, auto_fallback=auto_fallback)
    url = server.url
    print(f"elevator-bus Studio listening on {url} (Press Ctrl+C to stop)", flush=True)
    browser_timer: threading.Timer | None = None
    if open_browser:
        browser_timer = threading.Timer(0.25, webbrowser.open, args=(url,))
        browser_timer.daemon = True
        browser_timer.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if browser_timer is not None:
            browser_timer.cancel()
        server.server_close()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_studio_parser()
    args = parser.parse_args(argv)
    try:
        validated_port = _validate_port(args.port)
    except ValueError as exc:
        parser.error(str(exc))
    return run_studio(port=validated_port, open_browser=not args.no_open)


if __name__ == "__main__":
    raise SystemExit(main())
