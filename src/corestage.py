"""The board stage, from `core`: decisions.json of the cut, written by the forecast-first engine (core/, liga_five_guys#162) from the parse cache's tidy log. Takes no records and reads no observations:
the engine reads data/tidy/parsed.jsonl itself and keeps its column cache under ~/.cache/lfg-core."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # core/ sits beside src/
from core import board, data, plan, state  # noqa: E402

LOG = "tidy/parsed.jsonl"
CACHE = Path.home() / ".cache/lfg-core/cols.pkl"
HISTORY = ("points", "team", "api_players_all", "calendario", "api_market", "api_activity", "market")


def main() -> None:
    """Write reports/decisions.json from the log as it stands."""
    root = Path(os.environ.get("FF_ROOT", "./data"))
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    d = data.load(str(root / LOG), state.TABLES, str(CACHE), history=HISTORY)
    acc = state.account(d)
    doc = board.make(plan.make(d, left=acc["rounds_left"]), acc["cut"])
    (root.parent / "reports/decisions.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False, default=float, allow_nan=False))
