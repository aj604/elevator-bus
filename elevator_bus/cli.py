"""Command-line entry point for single-run and comparison elevator simulations."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from elevator_bus import (
    BANKING_MODES,
    Dispatcher,
    FairCostDispatcher,
    InvalidAssignmentError,
    RoundRobinDispatcher,
    SimulationConfig,
    StayIdlePolicy,
    TimingConfig,
    build_banking_served_floors,
    compute_summary,
    format_comparison_table,
    format_summary,
    generate_workload,
    list_dispatchers,
    list_idle_policies,
    list_workload_regimes,
    load_requests_csv,
    run_comparison,
    simulate,
    write_comparison_outputs,
    write_multi_comparison_viewer_html,
    write_positions_csv,
    write_summary,
    write_viewer_html,
)
from elevator_bus.comparison import _plan_comparison_outputs
from elevator_bus.cost_dispatchers import tune_fair_cost_dispatcher
from elevator_bus.engine import infer_num_floors
from elevator_bus.io import write_text

_WORKLOAD_DEFAULT_FLOORS: dict[str, int] = {
    "up_peak": 12,
    "down_peak": 12,
    "midday_interfloor": 12,
    "tall_building_stress": 60,
}


def _parse_int_list(raw: str) -> list[int]:
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if not parts:
        raise argparse.ArgumentTypeError("expected a comma-separated list of integers")
    try:
        return [int(p) for p in parts]
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer list {raw!r}") from exc


def _parse_float_list(raw: str) -> list[float]:
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if not parts:
        raise argparse.ArgumentTypeError("expected a comma-separated list of numbers")
    try:
        return [float(p) for p in parts]
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid number list {raw!r}") from exc


def _parse_str_list(raw: str) -> list[str]:
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if not parts:
        raise argparse.ArgumentTypeError("expected a comma-separated list of names")
    return parts


def _parse_compare_pair(raw: str) -> tuple[str, str]:
    """Split 'labelA,labelB' on top-level commas (preserving commas inside parentheses)."""
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in raw:
        if ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf).strip())
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise argparse.ArgumentTypeError(
            f"expected 'labelA,labelB' for --compare-pair, got {raw!r}"
        )
    return parts[0], parts[1]


def _parse_served_floors(raw: str) -> list[frozenset[int]]:
    """Parse semicolon-separated floor sets per elevator, e.g. '1-5;1,6-10'."""
    groups = [g.strip() for g in raw.split(";")]
    if not groups or any(not g for g in groups):
        raise argparse.ArgumentTypeError(f"invalid served-floors spec {raw!r}")
    result: list[frozenset[int]] = []
    for group in groups:
        floors: set[int] = set()
        for token in group.split(","):
            tok = token.strip()
            if "-" in tok:
                lo_s, hi_s = tok.split("-", 1)
                try:
                    lo, hi = int(lo_s), int(hi_s)
                except ValueError as exc:
                    raise argparse.ArgumentTypeError(f"invalid floor range {tok!r}") from exc
                if lo > hi:
                    raise argparse.ArgumentTypeError(f"descending floor range {tok!r}")
                floors.update(range(lo, hi + 1))
            else:
                try:
                    floors.add(int(tok))
                except ValueError as exc:
                    raise argparse.ArgumentTypeError(f"invalid floor {tok!r}") from exc
        result.append(frozenset(floors))
    return result


def _parse_idle_prior_weights(raw: str) -> dict[int, float]:
    """Parse floor prior weights from '1:4,6:2' pairs or a JSON object."""
    text = raw.strip()
    if not text:
        raise argparse.ArgumentTypeError("idle-prior-weights cannot be empty")
    if text.startswith("{"):
        try:
            pairs = json.loads(text, object_pairs_hook=list)
        except json.JSONDecodeError as exc:
            raise argparse.ArgumentTypeError(
                f"invalid JSON for idle-prior-weights: {exc}"
            ) from exc
        weights: dict[int, float] = {}
        for raw_floor, raw_weight in pairs:
            try:
                floor = int(raw_floor)
            except (TypeError, ValueError) as exc:
                raise argparse.ArgumentTypeError(
                    f"invalid floor key {raw_floor!r} in idle-prior-weights"
                ) from exc
            if isinstance(raw_weight, bool) or not isinstance(raw_weight, (int, float)):
                raise argparse.ArgumentTypeError(
                    f"invalid weight {raw_weight!r} for floor {floor}"
                )
            if floor in weights:
                raise argparse.ArgumentTypeError(
                    f"duplicate floor {floor} in idle-prior-weights"
                )
            weights[floor] = float(raw_weight)
        return weights

    weights = {}
    for entry in text.split(","):
        item = entry.strip()
        if not item or ":" not in item:
            raise argparse.ArgumentTypeError(
                f"expected 'floor:weight' entry in idle-prior-weights, got {entry!r}"
            )
        floor_s, weight_s = item.split(":", 1)
        try:
            floor = int(floor_s.strip())
            weight = float(weight_s.strip())
        except ValueError as exc:
            raise argparse.ArgumentTypeError(
                f"invalid floor:weight pair {item!r} in idle-prior-weights"
            ) from exc
        if floor in weights:
            raise argparse.ArgumentTypeError(
                f"duplicate floor {floor} in idle-prior-weights"
            )
        weights[floor] = weight
    return weights


def _add_building_config_args(
    parser: argparse.ArgumentParser,
    *,
    default_floors: int | None,
) -> None:
    defaults = SimulationConfig()
    floors_help = (
        f"Number of floors (default: {default_floors})"
        if default_floors is not None
        else (
            f"Number of floors (default: highest floor in the CSV, at least "
            f"{defaults.num_floors}; or the workload preset default)"
        )
    )
    parser.add_argument("--floors", type=int, default=default_floors, help=floors_help)
    parser.add_argument(
        "--elevators",
        type=int,
        default=defaults.num_elevators,
        help=f"Number of elevators (default: {defaults.num_elevators})",
    )
    parser.add_argument(
        "--capacity",
        type=int,
        default=defaults.capacity,
        help=f"Elevator passenger capacity (default: {defaults.capacity})",
    )
    parser.add_argument(
        "--door-open-ticks",
        type=int,
        default=defaults.timing.door_open_ticks,
        help=f"Door opening ticks per stop (default: {defaults.timing.door_open_ticks})",
    )
    parser.add_argument(
        "--transfer-ticks",
        type=int,
        default=defaults.timing.transfer_ticks_per_passenger,
        help=(
            "Boarding/alighting ticks per passenger "
            f"(default: {defaults.timing.transfer_ticks_per_passenger})"
        ),
    )
    parser.add_argument(
        "--door-close-ticks",
        type=int,
        default=defaults.timing.door_close_ticks,
        help=f"Door closing ticks per stop (default: {defaults.timing.door_close_ticks})",
    )
    parser.add_argument(
        "--starting-floors",
        type=_parse_int_list,
        default=None,
        help="Comma-separated starting floors per elevator, e.g. 1,1",
    )
    parser.add_argument(
        "--served-floors",
        type=_parse_served_floors,
        default=None,
        help="Semicolon-separated served floor sets per elevator, e.g. '1-5;1,6-10'",
    )
    parser.add_argument(
        "--idle-prior-weights",
        type=_parse_idle_prior_weights,
        default=None,
        help="Floor prior weights for adaptive idle policy, e.g. '1:4,6:2' or '{\"1\": 4}'",
    )


def _build_config_from_args(
    args: argparse.Namespace,
    *,
    num_floors: int,
    parser: argparse.ArgumentParser,
) -> SimulationConfig:
    try:
        return SimulationConfig(
            num_floors=num_floors,
            num_elevators=args.elevators,
            capacity=args.capacity,
            timing=TimingConfig(
                door_open_ticks=args.door_open_ticks,
                transfer_ticks_per_passenger=args.transfer_ticks,
                door_close_ticks=args.door_close_ticks,
            ),
            starting_floors=(
                tuple(args.starting_floors) if args.starting_floors is not None else None
            ),
            served_floors=tuple(args.served_floors) if args.served_floors is not None else None,
            idle_prior_weights=args.idle_prior_weights,
        )
    except ValueError as exc:
        parser.error(str(exc))


def _add_workload_source_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "requests_csv",
        nargs="?",
        type=Path,
        default=None,
        help="Path to requests CSV (time,id,source,dest); mutually exclusive with --workload",
    )
    parser.add_argument(
        "--workload",
        choices=list_workload_regimes(),
        default=None,
        help="Seeded workload generator preset (mutually exclusive with requests_csv)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Deterministic RNG seed for --workload (default: 0)",
    )
    parser.add_argument(
        "--num-requests",
        type=int,
        default=None,
        help="Number of generated requests for --workload (default: preset default)",
    )
    parser.add_argument(
        "--duration",
        type=int,
        default=None,
        help="Arrival horizon in ticks for --workload (default: preset default)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m elevator_bus",
        description=(
            "Run a discrete-time destination-dispatch elevator simulation on a "
            "requests CSV or seeded workload preset."
        ),
        epilog=(
            "Comparison mode: run 'python -m elevator_bus compare --help' to compare "
            "dispatchers, idle policies, fairness weights, or express banking layouts. "
            "Interactive Studio: run 'python -m elevator_bus studio --help' to launch "
            "the local web Launchpad."
        ),
    )
    _add_workload_source_args(parser)
    _add_building_config_args(parser, default_floors=None)
    parser.add_argument(
        "--banking-mode",
        choices=BANKING_MODES,
        default=None,
        help=f"Express vertical banking layout ({', '.join(BANKING_MODES)})",
    )
    parser.add_argument(
        "--num-banks",
        type=int,
        default=None,
        help="Number of vertical banks for --banking-mode (default: derived from elevators/floors)",
    )
    parser.add_argument(
        "--dispatcher",
        choices=list_dispatchers(),
        default=None,
        help=f"Dispatcher strategy (default: {RoundRobinDispatcher.name})",
    )
    parser.add_argument(
        "--fairness-weight",
        type=float,
        default=None,
        help=(
            "Fairness penalty weight (lambda) for --dispatcher fair_cost "
            f"(default: {FairCostDispatcher.DEFAULT_FAIRNESS_WEIGHT})"
        ),
    )
    parser.add_argument(
        "--fairness-exponent",
        type=float,
        default=None,
        help=(
            "Wait-time penalty exponent (alpha) for --dispatcher fair_cost "
            f"(default: {FairCostDispatcher.DEFAULT_FAIRNESS_EXPONENT})"
        ),
    )
    parser.add_argument(
        "--idle-policy",
        choices=list_idle_policies(),
        default=None,
        help=f"Idle staging policy (default: {StayIdlePolicy.name})",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("."),
        help="Directory for positions.csv and summary.txt (default: current directory)",
    )
    parser.add_argument(
        "--positions-out",
        type=Path,
        default=None,
        help="Explicit output path for elevator positions CSV (overrides --output-dir)",
    )
    parser.add_argument(
        "--summary-out",
        type=Path,
        default=None,
        help="Explicit output path for summary report (overrides --output-dir)",
    )
    parser.add_argument(
        "--event-log-out",
        type=Path,
        default=None,
        help="Optional output path to write the full EventLog JSON",
    )
    parser.add_argument(
        "--viewer-out",
        type=Path,
        default=None,
        help="Optional output path to write a self-contained offline 3D replay viewer HTML",
    )
    return parser


def build_compare_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m elevator_bus compare",
        description=(
            "Compare registered dispatchers (and optional idle policy, fairness weight, "
            "or express banking sweeps) on a requests CSV or seeded workload preset."
        ),
    )
    _add_workload_source_args(parser)
    _add_building_config_args(parser, default_floors=None)
    parser.add_argument(
        "--dispatchers",
        type=_parse_str_list,
        default=None,
        help=(
            "Comma-separated dispatchers to compare "
            f"(default: all registered: {', '.join(list_dispatchers())})"
        ),
    )
    parser.add_argument(
        "--idle-policy",
        choices=list_idle_policies(),
        default=None,
        help=f"Single idle policy for all runs (default: {StayIdlePolicy.name})",
    )
    parser.add_argument(
        "--idle-policies",
        type=_parse_str_list,
        default=None,
        help=(
            "Comma-separated idle policies to sweep, or 'all' "
            f"(available: {', '.join(list_idle_policies())})"
        ),
    )
    parser.add_argument(
        "--fairness-weights",
        type=_parse_float_list,
        default=None,
        help="Comma-separated fairness weights (lambda) for fair_cost Pareto sweep, e.g. 0,0.5,1,2",
    )
    parser.add_argument(
        "--fairness-exponent",
        type=float,
        default=None,
        help=(
            "Wait-time penalty exponent (alpha) for fair_cost runs "
            f"(default: {FairCostDispatcher.DEFAULT_FAIRNESS_EXPONENT})"
        ),
    )
    parser.add_argument(
        "--banking-modes",
        type=_parse_str_list,
        default=None,
        help=(
            "Comma-separated express banking modes to sweep, or 'all' "
            f"(available: {', '.join(BANKING_MODES)})"
        ),
    )
    parser.add_argument(
        "--num-banks",
        type=int,
        default=None,
        help="Number of vertical banks for --banking-modes (default: derived from elevators/floors)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("."),
        help="Directory for comparison.txt and per-run EventLog JSON files (default: current directory)",
    )
    parser.add_argument(
        "--summary-out",
        type=Path,
        default=None,
        help="Explicit output path for the comparison summary table (overrides --output-dir)",
    )
    parser.add_argument(
        "--viewer-out",
        type=Path,
        default=None,
        help="Optional output path for a self-contained side-by-side comparison 3D viewer HTML",
    )
    parser.add_argument(
        "--compare-pair",
        type=_parse_compare_pair,
        default=None,
        help=(
            "Optional 'labelA,labelB' pair of run labels for --viewer-out "
            "(default: first and last comparison runs)"
        ),
    )
    return parser


def _paths_alias(a: Path, b: Path) -> bool:
    """Return True if `a` and `b` refer to the same filesystem path."""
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


def _validate_cli_output_paths(
    outputs: Sequence[tuple[str, Path]],
    *,
    input_path: Path | None,
    parser: argparse.ArgumentParser,
) -> None:
    """Reject output paths that alias/conflict with the input CSV or each other."""
    for idx, (desc, out_path) in enumerate(outputs):
        if input_path is not None:
            if _paths_alias(out_path, input_path):
                parser.error(
                    f"{desc} path ({out_path}) would overwrite input file ({input_path})"
                )
            if _path_is_strict_ancestor(input_path, out_path) or _path_is_strict_ancestor(
                out_path, input_path
            ):
                parser.error(
                    f"{desc} path ({out_path}) conflicts with input file path ({input_path})"
                )
        for other_desc, other_path in outputs[:idx]:
            if _paths_alias(out_path, other_path):
                parser.error(
                    f"{desc} path ({out_path}) collides with {other_desc} path ({other_path})"
                )
            if _path_is_strict_ancestor(out_path, other_path) or _path_is_strict_ancestor(
                other_path, out_path
            ):
                parser.error(
                    f"{desc} path ({out_path}) conflicts with {other_desc} path "
                    f"({other_path}): one path is an ancestor of the other"
                )


def _validate_source_and_resolve_floors(
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
    csv_rows: Sequence[Any] | None,
) -> int:
    if args.requests_csv is None and args.workload is None:
        parser.error("provide either a requests_csv path or --workload <regime>")
    if args.requests_csv is not None and args.workload is not None:
        parser.error("cannot pass both requests_csv and --workload")
    if args.workload is None and (
        args.seed is not None or args.num_requests is not None or args.duration is not None
    ):
        parser.error("--seed, --num-requests, and --duration require --workload")
    if args.floors is not None:
        return args.floors
    default_floors = SimulationConfig().num_floors
    if csv_rows is None:
        return _WORKLOAD_DEFAULT_FLOORS.get(args.workload, default_floors)
    inferred = infer_num_floors(csv_rows, minimum=default_floors)
    if inferred > default_floors:
        print(
            f"note: --floors not given; using {inferred} floors "
            f"(highest floor in {args.requests_csv})",
            file=sys.stderr,
        )
    return inferred


def _load_csv_rows(
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
) -> list[Any] | None:
    """Read the requests CSV, or return None when the run uses --workload."""
    if args.requests_csv is None or args.workload is not None:
        return None
    try:
        return load_requests_csv(args.requests_csv)
    except OSError as exc:
        parser.error(f"cannot read {args.requests_csv}: {exc.strerror}")
    except (UnicodeDecodeError, csv.Error) as exc:
        parser.error(f"cannot read {args.requests_csv}: {exc}")


def _generate_cli_workload(
    args: argparse.Namespace,
    config: SimulationConfig,
    parser: argparse.ArgumentParser,
) -> list[Any]:
    workload_kwargs: dict[str, Any] = {
        "num_floors": config.num_floors,
        "seed": 0 if args.seed is None else args.seed,
    }
    if args.num_requests is not None:
        workload_kwargs["num_requests"] = args.num_requests
    if args.duration is not None:
        workload_kwargs["duration"] = args.duration
    if config.served_floors is not None:
        workload_kwargs["served_floors"] = config.served_floors
    try:
        return generate_workload(args.workload, **workload_kwargs)
    except ValueError as exc:
        parser.error(str(exc))


def _run_single_cli(argv: Sequence[str]) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    csv_rows = _load_csv_rows(args, parser)
    num_floors = _validate_source_and_resolve_floors(args, parser, csv_rows)
    if args.banking_mode is None and args.num_banks is not None:
        parser.error("--num-banks requires --banking-mode")
    if args.served_floors is not None and args.banking_mode is not None:
        parser.error("cannot combine --served-floors with --banking-mode")

    config = _build_config_from_args(args, num_floors=num_floors, parser=parser)
    if args.banking_mode is not None:
        try:
            banking_served = build_banking_served_floors(
                args.banking_mode,
                num_floors=config.num_floors,
                num_elevators=config.num_elevators,
                num_banks=args.num_banks,
                capacity=config.capacity,
                timing=config.timing,
            )
            config = replace(config, served_floors=banking_served)
        except ValueError as exc:
            parser.error(str(exc))

    dispatcher: Dispatcher | str | None = args.dispatcher
    if args.fairness_weight is not None or args.fairness_exponent is not None:
        if args.dispatcher != FairCostDispatcher.name:
            parser.error(
                "--fairness-weight and --fairness-exponent require --dispatcher fair_cost"
            )
        try:
            dispatcher = tune_fair_cost_dispatcher(
                args.dispatcher,
                fairness_weight=args.fairness_weight,
                fairness_exponent=args.fairness_exponent,
            )
        except ValueError as exc:
            parser.error(str(exc))

    positions_path = args.positions_out or (args.output_dir / "positions.csv")
    summary_path = args.summary_out or (args.output_dir / "summary.txt")
    single_outputs: list[tuple[str, Path]] = [
        ("positions output", positions_path),
        ("summary output", summary_path),
    ]
    if args.event_log_out is not None:
        single_outputs.append(("event log output", args.event_log_out))
    if args.viewer_out is not None:
        single_outputs.append(("viewer output", args.viewer_out))
    _validate_cli_output_paths(single_outputs, input_path=args.requests_csv, parser=parser)

    rows = csv_rows if csv_rows is not None else _generate_cli_workload(args, config, parser)

    log = simulate(
        rows,
        config=config,
        dispatcher=dispatcher,
        idle_policy=args.idle_policy,
    )
    summary = compute_summary(log)

    write_positions_csv(log, positions_path)
    write_summary(summary, summary_path)
    if args.event_log_out is not None:
        write_text(args.event_log_out, log.to_json(indent=2))
    if args.viewer_out is not None:
        write_viewer_html(log, args.viewer_out)

    print(format_summary(summary), end="")
    return 0


def _run_compare_cli(argv: Sequence[str]) -> int:
    parser = build_compare_parser()
    args = parser.parse_args(argv)
    csv_rows = _load_csv_rows(args, parser)
    num_floors = _validate_source_and_resolve_floors(args, parser, csv_rows)
    if args.served_floors is not None and args.banking_modes is not None:
        parser.error("cannot combine --served-floors with --banking-modes")
    if args.compare_pair is not None and args.viewer_out is None:
        parser.error("--compare-pair requires --viewer-out")

    config = _build_config_from_args(args, num_floors=num_floors, parser=parser)

    idle_policies: Sequence[str] | None = args.idle_policies
    if idle_policies == ["all"]:
        idle_policies = list_idle_policies()

    banking_modes: Sequence[str] | None = args.banking_modes
    if banking_modes == ["all"]:
        banking_modes = BANKING_MODES

    requests = (
        csv_rows if csv_rows is not None else _generate_cli_workload(args, config, parser)
    )

    try:
        result = run_comparison(
            requests,
            config=config,
            dispatchers=args.dispatchers,
            idle_policy=args.idle_policy,
            idle_policies=idle_policies,
            fairness_weights=args.fairness_weights,
            fairness_exponent=args.fairness_exponent,
            banking_modes=banking_modes,
            num_banks=args.num_banks,
        )
    except InvalidAssignmentError:
        raise
    except ValueError as exc:
        parser.error(str(exc))

    try:
        planned = _plan_comparison_outputs(
            result, args.output_dir, summary_path=args.summary_out
        )
    except ValueError as exc:
        parser.error(str(exc))

    compare_outputs: list[tuple[str, Path]] = [
        ("summary output", planned.summary_path),
        *(
            (f"event log for {label!r}", path)
            for label, path in planned.event_log_paths.items()
        ),
    ]
    viewer_pair: tuple[Any, Any] | None = None
    if args.viewer_out is not None:
        if len(result.runs) < 2:
            parser.error("--viewer-out requires at least 2 comparison runs")
        if args.compare_pair is None:
            viewer_pair = (result.runs[0], result.runs[-1])
        else:
            label_a, label_b = args.compare_pair
            runs_by_label = {run.label: run for run in result.runs}
            for lbl in (label_a, label_b):
                if lbl not in runs_by_label:
                    available = ", ".join(runs_by_label)
                    parser.error(
                        f"unknown --compare-pair label {lbl!r}; available: {available}"
                    )
            if label_a == label_b:
                parser.error("--compare-pair labels must be distinct")
            viewer_pair = (runs_by_label[label_a], runs_by_label[label_b])
        if _paths_alias(args.viewer_out, args.output_dir):
            parser.error(
                f"viewer output path ({args.viewer_out}) cannot match output directory ({args.output_dir})"
            )
        if _path_is_strict_ancestor(args.viewer_out, args.output_dir):
            parser.error(
                f"viewer output path ({args.viewer_out}) cannot be an ancestor of output directory ({args.output_dir})"
            )
        compare_outputs.append(("viewer output", args.viewer_out))

    _validate_cli_output_paths(
        compare_outputs,
        input_path=args.requests_csv,
        parser=parser,
    )

    try:
        write_comparison_outputs(result, args.output_dir, summary_path=args.summary_out)
    except OSError as exc:
        parser.error(f"cannot write comparison outputs to {args.output_dir}: {exc}")

    if args.viewer_out is not None and viewer_pair is not None:
        run_a, run_b = viewer_pair
        try:
            write_multi_comparison_viewer_html(
                result,
                args.viewer_out,
                default_pair=(run_a.label, run_b.label),
            )
        except OSError as exc:
            parser.error(f"cannot write comparison viewer to {args.viewer_out}: {exc}")

    print(format_comparison_table(result), end="")
    return 0


def _run_studio_cli(argv: Sequence[str]) -> int:
    from elevator_bus.studio import main as studio_main

    return studio_main(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == "compare":
        return _run_compare_cli(args_list[1:])
    if args_list and args_list[0] == "studio":
        return _run_studio_cli(args_list[1:])
    return _run_single_cli(args_list)
