"""Allow running the simulator via `python -m elevator_bus`."""

from __future__ import annotations

import sys

from elevator_bus.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
