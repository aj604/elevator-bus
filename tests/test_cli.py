"""Tests for CSV loading and command-line error handling."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from elevator_bus.cli import main as cli_main
from elevator_bus.io import load_requests_csv

SAMPLE = "time,id,source,dest\n0,p1,1,4\n2,p2,4,1\n"


def test_load_requests_csv_ignores_utf8_bom(tmp_path: Path) -> None:
    plain = tmp_path / "plain.csv"
    bom = tmp_path / "bom.csv"
    plain.write_text(SAMPLE, encoding="utf-8")
    bom.write_bytes(b"\xef\xbb\xbf" + SAMPLE.encode("utf-8"))

    expected = load_requests_csv(plain)
    assert len(expected) == 2
    assert load_requests_csv(bom) == expected


def test_cli_missing_input_file_is_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing.csv"
    with pytest.raises(SystemExit) as exc_info:
        cli_main([str(missing), "--output-dir", str(tmp_path / "out")])

    assert exc_info.value.code != 0
    err = capsys.readouterr().err
    assert "error:" in err
    assert str(missing) in err
    assert "Traceback" not in err


def test_cli_bad_config_is_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    csv_path = tmp_path / "requests.csv"
    csv_path.write_text(SAMPLE, encoding="utf-8")
    with pytest.raises(SystemExit) as exc_info:
        cli_main(
            [
                str(csv_path),
                "--elevators",
                "2",
                "--starting-floors",
                "1",
                "--output-dir",
                str(tmp_path / "out"),
            ]
        )

    assert exc_info.value.code != 0
    err = capsys.readouterr().err
    assert "error: starting_floors length (1) must equal num_elevators (2)" in err
    assert not (tmp_path / "out").exists()


def test_cli_module_bad_floors_has_no_traceback(tmp_path: Path) -> None:
    csv_path = tmp_path / "requests.csv"
    csv_path.write_text(SAMPLE, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "elevator_bus", str(csv_path), "--floors", "1",
         "--output-dir", str(tmp_path / "out")],
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode != 0
    assert "Traceback" not in proc.stderr
    assert "error: num_floors must be >= 2, got 1" in proc.stderr


def test_hostile_and_degenerate_csv_inputs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from elevator_bus import (
        EventLog,
        compute_summary,
        format_summary,
        render_viewer_html,
        simulate,
    )

    # 1. Empty, whitespace-only, and header-only CSVs produce 0-passenger, 0-rejected runs cleanly.
    for name, body in (
        ("empty.csv", ""),
        ("whitespace.csv", "   \n\n"),
        ("header_only.csv", "time,id,source,dest\n"),
    ):
        p = tmp_path / name
        p.write_text(body, encoding="utf-8")
        assert load_requests_csv(p) == []
        out_dir = tmp_path / f"out_{p.stem}"
        assert cli_main([str(p), "--output-dir", str(out_dir)]) == 0
        out = capsys.readouterr().out
        assert "Passengers served: 0 | Rejected rows: 0" in out
        assert "Wait time:   n/a" in out

    # 2. All-invalid CSV completes cleanly with 0 served and all rows rejected.
    all_bad = tmp_path / "all_bad.csv"
    all_bad.write_text(
        "time,id,source,dest\n-1,p1,1,4\n0,p2,3,3\n0,p3,1,99\n",
        encoding="utf-8",
    )
    assert cli_main([str(all_bad), "--floors", "10", "--output-dir", str(tmp_path / "out_bad")]) == 0
    bad_out = capsys.readouterr().out
    assert "Passengers served: 0 | Rejected rows: 3" in bad_out
    assert "Wait time:   n/a" in bad_out

    assert cli_main([
        "compare", str(all_bad), "--floors", "10", "--dispatchers", "round_robin,cost_based",
        "--output-dir", str(tmp_path / "cmp_bad"),
    ]) == 0
    cmp_bad_out = capsys.readouterr().out
    assert "n/a" in cmp_bad_out and "Rejected" in cmp_bad_out

    # 3. Missing-header CSVs (wrong header-only, headerless single row, partial headers with rows)
    # emit clear rejected reasons and summary diagnostics across EventLog, JSON, viewer, and CLI
    # with no leaked internal sentinel keys.
    from elevator_bus.viewer import extract_viewer_payload

    for name, body, expected_missing, expected_headers in (
        ("wrong_hdr.csv", "foo,bar\n", "time, id, source, dest", ["foo", "bar"]),
        ("no_hdr_1row.csv", "0,p1,1,4\n", "time, id, source, dest", ["0", "p1", "1", "4"]),
        ("partial_hdr.csv", "time,id,source\n0,p1,1\n", "dest", ["time", "id", "source"]),
    ):
        p = tmp_path / name
        p.write_text(body, encoding="utf-8")
        rows = load_requests_csv(p)
        assert rows[0] == {}
        log = simulate(rows, num_floors=10, num_elevators=2)
        summary = compute_summary(log)
        text = format_summary(summary)
        assert summary.total_passengers == 0
        assert summary.rejected_count >= 1

        # Normalized directly on EventLog.rejected (no sentinel dict leakage).
        header_row = log.rejected[0]
        assert header_row.row_index is None
        assert header_row.raw == expected_headers
        assert f"CSV missing required header(s): {expected_missing}" in header_row.reason
        assert summary.rejected[0] == header_row
        assert f"[header] CSV missing required header(s): {expected_missing}" in text

        # Clean JSON serialization and lossless round-trip summary/viewer diagnostics.
        raw_json = log.to_json()
        assert "_csv_header" not in raw_json
        assert f"CSV missing required header(s): {expected_missing}" in raw_json
        reloaded = EventLog.from_json(raw_json)
        assert reloaded.to_dict() == log.to_dict()
        assert reloaded.rejected[0].row_index is None
        assert f"CSV missing required header(s): {expected_missing}" in reloaded.rejected[0].reason
        assert format_summary(compute_summary(reloaded)) == text

        viewer_html = render_viewer_html(log)
        assert "_csv_header" not in viewer_html
        viewer_rej0 = extract_viewer_payload(viewer_html)["event_log"]["rejected"][0]
        assert viewer_rej0["row_index"] is None
        assert viewer_rej0["raw"] == str(expected_headers)
        assert f"CSV missing required header(s): {expected_missing}" in viewer_rej0["reason"]

        out_dir = tmp_path / f"out_{p.stem}"
        assert cli_main([str(p), "--output-dir", str(out_dir)]) == 0
        cli_out = capsys.readouterr().out
        assert f"[header] CSV missing required header(s): {expected_missing}" in cli_out
        assert "_csv_header" not in cli_out

    # 4. Corrupt CSV (non-UTF-8 or field exceeding csv.field_size_limit) fails cleanly (no traceback).
    import csv as _csv

    bad_utf8 = tmp_path / "bad_utf8.csv"
    bad_utf8.write_bytes(b"\xff\xfe\x00\x00")
    huge_field = tmp_path / "huge_field.csv"
    huge_field.write_text(
        f"time,id,source,dest\n0,{'x' * (_csv.field_size_limit() + 10)},1,4\n",
        encoding="utf-8",
    )
    for bad_path in (bad_utf8, huge_field):
        with pytest.raises(SystemExit) as exc_info:
            cli_main([str(bad_path), "--output-dir", str(tmp_path / f"out_{bad_path.stem}")])
        assert exc_info.value.code == 2
        err = capsys.readouterr().err
        assert "cannot read" in err and "Traceback" not in err

    # 5. Huge tick gap (t=0 and t=2000) completes cleanly with accurate summary, JSON, and viewer.
    gap_csv = tmp_path / "gap.csv"
    gap_csv.write_text("time,id,source,dest\n0,p1,1,5\n2000,p2,5,1\n", encoding="utf-8")
    gap_log = simulate(load_requests_csv(gap_csv), num_floors=10, num_elevators=2)
    gap_summary = compute_summary(gap_log)
    assert gap_summary.total_passengers == 2
    assert gap_summary.rejected_count == 0
    assert gap_summary.total_ticks > 2000
    assert EventLog.from_json(gap_log.to_json()).ticks == gap_log.ticks
    assert 'data-viewer-mode="single"' in render_viewer_html(gap_log)


def test_valid_csv_with_extra_and_sentinel_named_columns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from elevator_bus import EventLog, compute_summary, format_summary, simulate

    csv_path = tmp_path / "extra_cols.csv"
    csv_path.write_text(
        " time , id , source , dest , _csv_header_error , _csv_headers \n"
        "0,p1,1,4,benign,extra\n"
        "-1,p2,1,4,benign,extra\n"
        "-2,p3,1,4,,\n"
        "0,p4,3,3,override_attempt,ignored,trailing_unnamed\n",
        encoding="utf-8",
    )

    log = simulate(load_requests_csv(csv_path), num_floors=10, num_elevators=2)
    summary = compute_summary(log)
    expected_rejected = [
        (1, "invalid time '-1'"),
        (2, "invalid time '-2'"),
        (3, "source equals dest (3)"),
    ]
    assert summary.total_passengers == 1
    assert [(r.row_index, r.reason) for r in log.rejected] == expected_rejected
    assert [(r.row_index, r.reason) for r in summary.rejected] == expected_rejected

    formatted = format_summary(summary)
    assert "[header]" not in formatted
    assert "[row 1] invalid time '-1'" in formatted
    assert "[row 2] invalid time '-2'" in formatted
    assert "[row 3] source equals dest (3)" in formatted
    assert format_summary(compute_summary(EventLog.from_json(log.to_json()))) == formatted

    out_dir = tmp_path / "out_extra"
    assert cli_main([str(csv_path), "--output-dir", str(out_dir)]) == 0
    cli_out = capsys.readouterr().out
    assert "Passengers served: 1 | Rejected rows: 3" in cli_out
    assert "[row 1] invalid time '-1'" in cli_out
    assert "[header]" not in cli_out


def test_single_cli_workload_and_banking_flags(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from elevator_bus import EventLog, compute_summary

    # 1. Single-run CLI with --workload, --seed, --num-requests, --duration, --banking-mode, --num-banks.
    out_dir = tmp_path / "wl_out"
    log_path = tmp_path / "wl.json"
    viewer_path = tmp_path / "wl.html"
    rc = cli_main(
        [
            "--workload",
            "up_peak",
            "--seed",
            "7",
            "--num-requests",
            "12",
            "--duration",
            "30",
            "--elevators",
            "4",
            "--banking-mode",
            "balanced_bands",
            "--num-banks",
            "2",
            "--dispatcher",
            "cost_based",
            "--output-dir",
            str(out_dir),
            "--event-log-out",
            str(log_path),
            "--viewer-out",
            str(viewer_path),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "Passengers served: 12 | Rejected rows: 0" in out
    assert viewer_path.is_file()
    log = EventLog.from_json(log_path.read_text(encoding="utf-8"))
    assert log.config.num_floors == 12  # up_peak preset default
    assert len(set(log.config.resolved_served_floors())) == 2
    assert compute_summary(log).total_passengers == 12

    # Same seed produces identical run.
    log2_path = tmp_path / "wl2.json"
    assert (
        cli_main(
            [
                "--workload",
                "up_peak",
                "--seed",
                "7",
                "--num-requests",
                "12",
                "--duration",
                "30",
                "--elevators",
                "4",
                "--banking-mode",
                "balanced_bands",
                "--num-banks",
                "2",
                "--dispatcher",
                "cost_based",
                "--output-dir",
                str(tmp_path / "wl_out2"),
                "--event-log-out",
                str(log2_path),
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert EventLog.from_json(log2_path.read_text(encoding="utf-8")) == log

    # tall_building_stress defaults to 60 floors when --floors is omitted.
    tall_log_path = tmp_path / "tall.json"
    assert (
        cli_main(
            [
                "--workload",
                "tall_building_stress",
                "--num-requests",
                "6",
                "--duration",
                "20",
                "--output-dir",
                str(tmp_path / "tall_out"),
                "--event-log-out",
                str(tall_log_path),
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert EventLog.from_json(tall_log_path.read_text(encoding="utf-8")).config.num_floors == 60

    # 2. Validation and mutual-exclusivity errors.
    csv_path = tmp_path / "reqs.csv"
    csv_path.write_text(SAMPLE, encoding="utf-8")
    err_out = tmp_path / "err_out"
    error_cases = [
        (["--output-dir", str(err_out)], "requests_csv"),
        ([str(csv_path), "--workload", "up_peak", "--output-dir", str(err_out)], "cannot pass both"),
        ([str(csv_path), "--seed", "1", "--output-dir", str(err_out)], "require --workload"),
        ([str(csv_path), "--num-requests", "5", "--output-dir", str(err_out)], "require --workload"),
        ([str(csv_path), "--duration", "20", "--output-dir", str(err_out)], "require --workload"),
        ([str(csv_path), "--num-banks", "2", "--output-dir", str(err_out)], "requires --banking-mode"),
        (
            [str(csv_path), "--served-floors", "1-5;1,6-10", "--banking-mode", "equal_bands", "--output-dir", str(err_out)],
            "cannot combine --served-floors with --banking-mode",
        ),
        (
            ["--workload", "up_peak", "--elevators", "2", "--banking-mode", "equal_bands", "--num-banks", "4", "--output-dir", str(err_out)],
            "num_banks",
        ),
    ]
    for argv, expected in error_cases:
        with pytest.raises(SystemExit) as exc_info:
            cli_main(argv)
        assert exc_info.value.code == 2
        err = capsys.readouterr().err
        assert expected in err and "Traceback" not in err
        assert not err_out.exists()


def test_compare_cli_viewer_out_compare_pair_and_collision_guards(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from elevator_bus.viewer import extract_viewer_payload

    csv_path = tmp_path / "reqs.csv"
    csv_path.write_text(SAMPLE, encoding="utf-8")

    # 1. Default pair picks first and last comparison runs.
    cmp_out = tmp_path / "cmp_default"
    viewer_default = tmp_path / "cmp_default.html"
    rc = cli_main(
        [
            "compare",
            "--workload",
            "up_peak",
            "--seed",
            "3",
            "--num-requests",
            "10",
            "--duration",
            "20",
            "--dispatchers",
            "round_robin,nearest_car,cost_based",
            "--output-dir",
            str(cmp_out),
            "--viewer-out",
            str(viewer_default),
        ]
    )
    assert rc == 0
    capsys.readouterr()
    assert viewer_default.is_file()
    payload = extract_viewer_payload(viewer_default.read_text(encoding="utf-8"))
    assert payload["mode"] == "comparison"
    assert [r["label"] for r in payload["runs"]] == ["round_robin", "nearest_car", "cost_based"]
    runs_by_id = {r["id"]: r["label"] for r in payload["runs"]}
    assert [runs_by_id[rid] for rid in payload["active_pair"]] == ["round_robin", "cost_based"]

    # 2. Explicit --compare-pair works even when a label contains a comma inside parentheses.
    cmp_pair_out = tmp_path / "cmp_pair"
    viewer_pair = tmp_path / "cmp_pair.html"
    rc = cli_main(
        [
            "compare",
            str(csv_path),
            "--floors",
            "6",
            "--dispatchers",
            "round_robin,fair_cost",
            "--fairness-weights",
            "0,2",
            "--fairness-exponent",
            "3",
            "--output-dir",
            str(cmp_pair_out),
            "--viewer-out",
            str(viewer_pair),
            "--compare-pair",
            "round_robin,fair_cost(w=2,a=3)",
        ]
    )
    assert rc == 0
    capsys.readouterr()
    pair_payload = extract_viewer_payload(viewer_pair.read_text(encoding="utf-8"))
    assert [r["label"] for r in pair_payload["runs"]] == [
        "round_robin",
        "fair_cost(w=0,a=3)",
        "fair_cost(w=2,a=3)",
    ]
    pair_by_id = {r["id"]: r["label"] for r in pair_payload["runs"]}
    assert [pair_by_id[rid] for rid in pair_payload["active_pair"]] == [
        "round_robin",
        "fair_cost(w=2,a=3)",
    ]

    # 3. Validation errors and collision guards prevent writing any outputs.
    guard_out = tmp_path / "guard_out"
    error_cases = [
        (
            ["compare", str(csv_path), "--dispatchers", "round_robin,cost_based", "--output-dir", str(guard_out), "--compare-pair", "round_robin,cost_based"],
            "--compare-pair requires --viewer-out",
        ),
        (
            ["compare", str(csv_path), "--dispatchers", "round_robin", "--output-dir", str(guard_out), "--viewer-out", str(tmp_path / "v.html")],
            "at least 2 comparison runs",
        ),
        (
            ["compare", str(csv_path), "--dispatchers", "round_robin,cost_based", "--output-dir", str(guard_out), "--viewer-out", str(tmp_path / "v.html"), "--compare-pair", "only_one"],
            "expected 'labelA,labelB'",
        ),
        (
            ["compare", str(csv_path), "--dispatchers", "round_robin,cost_based", "--output-dir", str(guard_out), "--viewer-out", str(tmp_path / "v.html"), "--compare-pair", "round_robin,missing_lbl"],
            "unknown --compare-pair label",
        ),
        (
            ["compare", str(csv_path), "--dispatchers", "round_robin,cost_based", "--output-dir", str(guard_out), "--viewer-out", str(tmp_path / "v.html"), "--compare-pair", "round_robin,round_robin"],
            "must be distinct",
        ),
        (
            ["compare", str(csv_path), "--dispatchers", "round_robin,cost_based", "--output-dir", str(guard_out), "--viewer-out", str(csv_path)],
            "would overwrite input file",
        ),
        (
            ["compare", str(csv_path), "--dispatchers", "round_robin,cost_based", "--output-dir", str(guard_out), "--viewer-out", str(guard_out / "comparison.txt")],
            "collides",
        ),
        (
            ["compare", str(csv_path), "--dispatchers", "round_robin,cost_based", "--output-dir", str(guard_out), "--viewer-out", str(guard_out / "ROUND_ROBIN.JSON")],
            "collides",
        ),
        (
            ["compare", str(csv_path), "--dispatchers", "round_robin,cost_based", "--output-dir", str(guard_out), "--viewer-out", str(guard_out)],
            "cannot match output directory",
        ),
    ]
    for argv, expected in error_cases:
        with pytest.raises(SystemExit) as exc_info:
            cli_main(argv)
        assert exc_info.value.code == 2
        err = capsys.readouterr().err
        assert expected in err and "Traceback" not in err
        assert not guard_out.exists()
        assert csv_path.read_text(encoding="utf-8") == SAMPLE


def test_example_csvs_run_out_of_the_box(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    sample_csv = repo_root / "examples" / "sample.csv"
    rush_csv = repo_root / "examples" / "morning_rush.csv"
    assert sample_csv.is_file()
    assert rush_csv.is_file()

    # Exact smoke command from CI / assignment prompt.
    sample_out = tmp_path / "sample_out"
    proc_sample = subprocess.run(
        [
            sys.executable,
            "-m",
            "elevator_bus",
            str(sample_csv),
            "--floors",
            "60",
            "--elevators",
            "4",
            "--output-dir",
            str(sample_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_sample.returncode == 0, proc_sample.stderr
    assert "Passengers served: 3 | Rejected rows: 0" in proc_sample.stdout
    assert (sample_out / "positions.csv").is_file()
    assert (sample_out / "summary.txt").is_file()

    # morning_rush.csv works with default flags out-of-the-box.
    rush_out = tmp_path / "rush_out"
    proc_rush = subprocess.run(
        [
            sys.executable,
            "-m",
            "elevator_bus",
            str(rush_csv),
            "--output-dir",
            str(rush_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_rush.returncode == 0, proc_rush.stderr
    assert "Passengers served: 30 | Rejected rows: 0" in proc_rush.stdout
    assert (rush_out / "positions.csv").is_file()
    assert (rush_out / "summary.txt").is_file()


def test_csv_floors_are_inferred_when_flag_is_omitted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from elevator_bus import EventLog

    sample_csv = Path(__file__).resolve().parent.parent / "examples" / "sample.csv"

    # The assignment's sample (floors up to 51) is fully served with no flags at all.
    log_path = tmp_path / "bare.json"
    assert cli_main([
        str(sample_csv), "--output-dir", str(tmp_path / "bare"), "--event-log-out", str(log_path),
    ]) == 0
    captured = capsys.readouterr()
    assert "Passengers served: 3 | Rejected rows: 0" in captured.out
    assert "using 51 floors" in captured.err
    assert EventLog.from_json(log_path.read_text(encoding="utf-8")).config.num_floors == 51

    assert cli_main(["compare", str(sample_csv), "--output-dir", str(tmp_path / "cmp")]) == 0
    captured = capsys.readouterr()
    assert "n/a" not in captured.out
    assert "using 51 floors" in captured.err

    # An explicit --floors always wins: out-of-range rows are rejected, not accommodated.
    assert cli_main([str(sample_csv), "--floors", "10", "--output-dir", str(tmp_path / "f10")]) == 0
    captured = capsys.readouterr()
    assert "Passengers served: 0 | Rejected rows: 3" in captured.out
    assert captured.err == ""

    # A typo'd floor above the inference ceiling is rejected instead of sizing the building.
    typo_csv = tmp_path / "typo.csv"
    typo_csv.write_text("time,id,source,dest\n0,a,1,5\n0,b,1,999999\n", encoding="utf-8")
    typo_log = tmp_path / "typo.json"
    assert cli_main([
        str(typo_csv), "--output-dir", str(tmp_path / "typo"), "--event-log-out", str(typo_log),
    ]) == 0
    captured = capsys.readouterr()
    assert "Passengers served: 1 | Rejected rows: 1" in captured.out
    assert captured.err == ""
    assert EventLog.from_json(typo_log.read_text(encoding="utf-8")).config.num_floors == 10


def test_simulate_infers_floors_when_num_floors_is_omitted() -> None:
    from elevator_bus import Request, simulate

    # The assignment's sample rows, passed straight to the public function.
    sample = [(0, "passenger1", 1, 51), (0, "passenger2", 1, 37), (10, "passenger3", 20, 1)]
    log = simulate(sample)
    assert log.config.num_floors == 51
    assert not log.rejected

    # An explicit num_floors always wins.
    assert len(simulate(sample, num_floors=10).rejected) == 3

    # Works for every accepted row shape and a one-shot iterator; floors above the
    # inference ceiling are rejected rather than sizing the building.
    mixed = iter([
        {"time": 0, "id": "a", "source": 1, "dest": 40},
        Request(0, "b", 2, 30),
        (0, "c", 1, 999999),
    ])
    mixed_log = simulate(mixed)
    assert mixed_log.config.num_floors == 40
    assert [r.row_index for r in mixed_log.rejected] == [2]

    # In-range workloads keep the 10-floor default.
    assert simulate([(0, "p", 1, 5)]).config.num_floors == 10

    # An iterator that reuses one mutable row object still yields distinct requests.
    def reused_rows() -> Any:
        row: dict[str, Any] = {}
        for i in range(2):
            row.update(time=i, id=str(i), source=1, dest=8 + i)
            yield row

    reused_log = simulate(reused_rows())
    assert not reused_log.rejected
    assert {e.passenger_id for e in reused_log.events} == {"0", "1"}


def test_rejected_rows_do_not_size_the_building(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from elevator_bus import EventLog, simulate

    # A row with one out-of-ceiling endpoint or source == dest never resizes the building.
    assert simulate([(0, "ok", 1, 12), (0, "typo", 21, 999999)]).config.num_floors == 12
    assert simulate([(0, "ok", 1, 12), (0, "same", 30, 30)]).config.num_floors == 12
    assert simulate([(0, "ok", 1, 12), (0, "neg", -3, 40)]).config.num_floors == 12

    # Under banking, a typo row must not push a valid trip out of every bank.
    csv_path = tmp_path / "in.csv"
    csv_path.write_text("time,id,source,dest\n0,valid,10,12\n0,typo,21,999999\n", encoding="utf-8")
    log_path = tmp_path / "run.json"
    assert cli_main([
        str(csv_path), "--banking-mode", "equal_bands",
        "--output-dir", str(tmp_path / "out"), "--event-log-out", str(log_path),
    ]) == 0
    out = capsys.readouterr().out
    assert "Passengers served: 1 | Rejected rows: 1" in out
    log = EventLog.from_json(log_path.read_text(encoding="utf-8"))
    assert log.config.num_floors == 12
    assert "source floor 21 out of range 1..12" in log.rejected[0].reason


def test_clean_room_stdlib_isolated_cli_and_viewer_smoke(tmp_path: Path) -> None:
    """Verify zero third-party runtime imports using python -S (site-packages disabled)."""
    import json
    import os

    repo_root = Path(__file__).resolve().parent.parent
    env = {
        **os.environ,
        "PYTHONPATH": str(repo_root),
        "PYTHONDONTWRITEBYTECODE": "1",
    }

    def run_isolated(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-S", *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    # 1. Single-run CSV (examples/sample.csv)
    csv_out = tmp_path / "csv_out"
    csv_log = csv_out / "event_log.json"
    csv_html = csv_out / "viewer.html"
    r1 = run_isolated(
        "-m",
        "elevator_bus",
        str(repo_root / "examples" / "sample.csv"),
        "--floors",
        "60",
        "--output-dir",
        str(csv_out),
        "--event-log-out",
        str(csv_log),
        "--viewer-out",
        str(csv_html),
    )
    assert r1.returncode == 0, r1.stderr
    assert "Passengers served: 3 | Rejected rows: 0" in r1.stdout
    pos_lines = (csv_out / "positions.csv").read_text(encoding="utf-8").splitlines()
    log_data = json.loads(csv_log.read_text(encoding="utf-8"))
    assert len(pos_lines) == len(log_data["ticks"]) > 0
    assert (csv_out / "summary.txt").is_file()
    assert csv_html.is_file() and csv_html.stat().st_size > 10_000

    # 2. Single-run --workload
    wk_out = tmp_path / "wk_out"
    r2 = run_isolated(
        "-m",
        "elevator_bus",
        "--workload",
        "up_peak",
        "--seed",
        "7",
        "--num-requests",
        "20",
        "--duration",
        "60",
        "--output-dir",
        str(wk_out),
    )
    assert r2.returncode == 0, r2.stderr
    assert "Passengers served: 20 | Rejected rows: 0" in r2.stdout

    # 3. compare --viewer-out
    cmp_out = tmp_path / "cmp_out"
    cmp_html = cmp_out / "compare.html"
    r3 = run_isolated(
        "-m",
        "elevator_bus",
        "compare",
        "--workload",
        "up_peak",
        "--seed",
        "7",
        "--num-requests",
        "20",
        "--duration",
        "60",
        "--output-dir",
        str(cmp_out),
        "--viewer-out",
        str(cmp_html),
    )
    assert r3.returncode == 0, r3.stderr
    assert (cmp_out / "comparison.txt").is_file()
    assert cmp_html.is_file() and cmp_html.stat().st_size > 10_000

    # 4. viewer CLI
    viewer_out = tmp_path / "viewer_cli.html"
    r4 = run_isolated("-m", "elevator_bus.viewer", str(csv_log), "-o", str(viewer_out))
    assert r4.returncode == 0, r4.stderr
    assert viewer_out.is_file() and viewer_out.stat().st_size > 10_000

    # 5. studio CLI + server import/render under -S
    r5 = run_isolated(
        "-c",
        (
            "from elevator_bus.studio import build_meta_payload, render_studio_html; "
            "assert len(build_meta_payload()['presets']) == 5; "
            "assert 'studio-drawer' in render_studio_html()"
        ),
    )
    assert r5.returncode == 0, r5.stderr


def test_delimiter_only_csv_header_emits_diagnostic(tmp_path: Path) -> None:
    """A delimiter-only header row (e.g. ',,,\\n') must emit a missing-header diagnostic, not []."""
    from elevator_bus import compute_summary, simulate
    from elevator_bus.io import parse_requests_csv_text
    from elevator_bus.studio import parse_requests_csv_text as studio_parse_csv

    for body in (",,,\n", ",\n", " , , , \n"):
        p = tmp_path / "delim_only.csv"
        p.write_text(body, encoding="utf-8")
        rows_file = load_requests_csv(p)
        rows_text = parse_requests_csv_text(body)
        rows_studio = studio_parse_csv(body)
        assert len(rows_file) == 1
        assert len(rows_text) == 1
        assert len(rows_studio) == 1

        log = simulate(rows_file, num_floors=10, num_elevators=2)
        summary = compute_summary(log)
        assert summary.total_passengers == 0
        assert summary.rejected_count == 1
        assert log.rejected[0].row_index is None
        assert "CSV missing required header(s): time, id, source, dest" in log.rejected[0].reason

    # Truly empty / whitespace-only inputs remain valid empty workloads.
    for empty_body in ("", "   \n\n\t\n", "\ufeff   \n"):
        assert parse_requests_csv_text(empty_body) == []
        assert studio_parse_csv(empty_body) == []
