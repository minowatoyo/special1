"""Lens の記録の状況（集計だけ）。台帳 lens.jsonl の、種類ごとの件数・最後の記録の時刻・最後の読み取りの結果・台帳の検査。
J-Quants の生の表は、読まない。読み取り専用（台帳に書かない）。

  python scripts/w5/lens_status.py [--root data/jquants]
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "07_reference_code"))
from forecastlib.ledger import AppendOnlyLedger  # noqa: E402


def status(root: Path, now: datetime | None = None) -> dict:
    path = Path(root) / "ledger" / "lens.jsonl"
    rows = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    now = now or datetime.now(timezone.utc)
    last = rows[-1] if rows else None
    passes = [r for r in rows if r["type"] == "lens_pass"]
    lp = passes[-1] if passes else None
    pk = [r for r in rows if r["type"] == "lens_packet"]
    out = {"rows": len(rows), "by_type": dict(Counter(r["type"] for r in rows)),
           "last_row_utc": last["utc"] if last else None,
           "minutes_since_last_row": round((now - datetime.fromisoformat(last["utc"].replace("Z", "+00:00"))).total_seconds() / 60, 1) if last else None,
           "last_pass": None if lp is None else {k: lp["payload"].get(k) for k in ("at", "packets", "dup", "no_packet", "ai_calls", "signals", "ai_failed", "n_errors")},
           "packet_times_distinct": len({r["payload"].get("time") for r in pk}),
           "ledger": AppendOnlyLedger(path).verify()}
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="data/jquants")
    print(json.dumps(status(Path(ap.parse_args().root)), ensure_ascii=False, indent=1))
