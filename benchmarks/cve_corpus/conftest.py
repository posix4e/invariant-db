"""Make the stage scripts and the miner importable wherever pytest is started from."""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
for entry in (HERE, HERE.parents[1] / "miner" / "src"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))
