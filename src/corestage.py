"""The board stage, from `core`: decisions.json of the cut, from the tidy log data/tidy/parsed.jsonl; its row cache is kept under ~/.cache/lfg-core."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # core/ sits beside src/
from core import board, data, plan, state  # noqa: E402

CACHE = Path.home() / ".cache/lfg-core/rows.pkl"


def main() -> None:
    """Write reports/decisions.json from the log as it stands."""
    root = Path(os.environ.get("FF_ROOT", "./data"))
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    d = data.load(str(root / "tidy/parsed.jsonl"), state.TABLES, str(CACHE))
    (root.parent / "reports/decisions.json").write_text(json.dumps(board.make(plan.make(d)), indent=1, ensure_ascii=False, default=float, allow_nan=False))
