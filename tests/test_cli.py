"""Tests for CSV loading and command-line error handling."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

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
    # emit clear rejected reasons and summary diagnostics without unhandled exceptions.
    for name, body, expected_missing in (
        ("wrong_hdr.csv", "foo,bar\n", "time, id, source, dest"),
        ("no_hdr_1row.csv", "0,p1,1,4\n", "time, id, source, dest"),
        ("partial_hdr.csv", "time,id,source\n0,p1,1\n", "dest"),
    ):
        p = tmp_path / name
        p.write_text(body, encoding="utf-8")
        rows = load_requests_csv(p)
        log = simulate(rows, num_floors=10, num_elevators=2)
        summary = compute_summary(log)
        text = format_summary(summary)
        assert summary.total_passengers == 0
        assert summary.rejected_count >= 1
        assert f"CSV missing required header(s): {expected_missing}" in summary.rejected[0].reason
        assert f"[header] CSV missing required header(s): {expected_missing}" in text
        assert EventLog.from_json(log.to_json()).ticks == log.ticks

        out_dir = tmp_path / f"out_{p.stem}"
        assert cli_main([str(p), "--output-dir", str(out_dir)]) == 0
        cli_out = capsys.readouterr().out
        assert f"CSV missing required header(s): {expected_missing}" in cli_out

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
