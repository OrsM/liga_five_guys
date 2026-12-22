"""The board stage, from `core`: decisions.json of the cut, from the tidy log data/tidy/parsed.jsonl; its row cache is kept under ~/.cache/lfg-core."""
import json
from datetime import datetime, timezone
from pathlib import Path
import ingest
import publish
from ffcore.parse import snapshot_stamp
from sources import source_for
from unlike import unlike  # puts core/ on the path
from core import board, data, plan, state

CACHE = Path.home() / ".cache/lfg-core/log.pkl"

def main() -> None:
    """Write reports/decisions.json from the log as it stands: the board, when the pages of each table were last read (`sources`; stale when one due in the last fetch was not, or when it is `unlike` itself), and which tables of publish.PAGES, the account's, are stale (`unread`)."""
    now, pages, last = datetime.now(timezone.utc), ingest.state(), ingest.latest_stamp() or ""
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    d = data.load(str(ingest.TIDY / "parsed.jsonl"), state.TABLES, str(CACHE))
    p = plan.make(d)
    wrong = unlike(d, (*publish.NEWS, "api_market", "api_offer"))
    fresh = {k for k, r in pages.items() if r["sig"] and (page := source_for(k)) and (r["seen"] == last or not k.startswith(tuple(publish.PAGES)) and not ingest.due(page, pages, last))}
    wanted = {t: set(d[t]["page"]) for t in state.TABLES} | {"api_offer": {"api_offer_" + r["player_team_id"] for r in p["acc"]["squad"]}}
    seen = {t: snapshot_stamp(min((pages[k]["seen"] for k in own & pages.keys()), default=data.fetches(d, t)[-1])) or now for t, own in sorted(wanted.items())}
    made = dict(generated_at=board.utc(now), market_at=board.utc(seen["api_market"]), unread=[t for t in publish.PAGES if wanted[t] - fresh or t in wrong], **board.make(p),
                sources=[dict(src=t, at=board.utc(at), hours=round((now - at).total_seconds() / 3600, 1), status="stale" if wanted[t] - fresh or t in wrong else "ok") for t, at in seen.items()])
    publish.board_path().write_text(json.dumps(made, indent=1, ensure_ascii=False, default=float, allow_nan=False))
