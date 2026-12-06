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
