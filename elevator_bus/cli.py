"""Command-line entry point for running a single elevator simulation."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from elevator_bus import (
    Dispatcher,
    FairCostDispatcher,
    RoundRobinDispatcher,
    SimulationConfig,
    StayIdlePolicy,
    TimingConfig,
    compute_summary,
    format_summary,
    list_dispatchers,
    list_idle_policies,
    load_requests_csv,
    simulate,
    write_positions_csv,
    write_summary,
    write_viewer_html,
)
from elevator_bus.io import write_text


def _parse_int_list(raw: str) -> list[int]:
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if not parts:
        raise argparse.ArgumentTypeError("expected a comma-separated list of integers")
    try:
        return [int(p) for p in parts]
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer list {raw!r}") from exc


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


def build_parser() -> argparse.ArgumentParser:
    defaults = SimulationConfig()
    parser = argparse.ArgumentParser(
        prog="python -m elevator_bus",
        description="Run a discrete-time destination-dispatch elevator simulation on a requests CSV.",
    )
    parser.add_argument("requests_csv", type=Path, help="Path to requests CSV (time,id,source,dest)")
    parser.add_argument(
        "--floors",
        type=int,
        default=defaults.num_floors,
        help=f"Number of floors (default: {defaults.num_floors})",
    )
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
        "--idle-prior-weights",
        type=_parse_idle_prior_weights,
        default=None,
        help="Floor prior weights for adaptive idle policy, e.g. '1:4,6:2' or '{\"1\": 4}'",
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


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        config = SimulationConfig(
            num_floors=args.floors,
            num_elevators=args.elevators,
            capacity=args.capacity,
            timing=TimingConfig(
                door_open_ticks=args.door_open_ticks,
                transfer_ticks_per_passenger=args.transfer_ticks,
                door_close_ticks=args.door_close_ticks,
            ),
            starting_floors=tuple(args.starting_floors) if args.starting_floors is not None else None,
            served_floors=tuple(args.served_floors) if args.served_floors is not None else None,
            idle_prior_weights=args.idle_prior_weights,
        )
    except ValueError as exc:
        parser.error(str(exc))

    dispatcher: Dispatcher | str | None = args.dispatcher
    if args.fairness_weight is not None or args.fairness_exponent is not None:
        if args.dispatcher != FairCostDispatcher.name:
            parser.error(
                "--fairness-weight and --fairness-exponent require --dispatcher fair_cost"
            )
        try:
            dispatcher = FairCostDispatcher(
                fairness_weight=(
                    FairCostDispatcher.DEFAULT_FAIRNESS_WEIGHT
                    if args.fairness_weight is None
                    else args.fairness_weight
                ),
                fairness_exponent=(
                    FairCostDispatcher.DEFAULT_FAIRNESS_EXPONENT
                    if args.fairness_exponent is None
                    else args.fairness_exponent
                ),
            )
        except ValueError as exc:
            parser.error(str(exc))

    try:
        rows = load_requests_csv(args.requests_csv)
    except OSError as exc:
        parser.error(f"cannot read {args.requests_csv}: {exc.strerror}")
    except UnicodeDecodeError as exc:
        parser.error(f"cannot read {args.requests_csv}: {exc}")

    log = simulate(
        rows,
        config=config,
        dispatcher=dispatcher,
        idle_policy=args.idle_policy,
    )
    summary = compute_summary(log)

    positions_path = args.positions_out or (args.output_dir / "positions.csv")
    summary_path = args.summary_out or (args.output_dir / "summary.txt")

    write_positions_csv(log, positions_path)
    write_summary(summary, summary_path)
    if args.event_log_out is not None:
        write_text(args.event_log_out, log.to_json(indent=2))
    if args.viewer_out is not None:
        write_viewer_html(log, args.viewer_out)

    print(format_summary(summary), end="")
    return 0
