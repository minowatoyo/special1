"""lens_status.py: 台帳の集計だけを出す（読み取り専用）。合成の台帳のみ。"""
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "w5"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lens_status as LS  # noqa: E402
from forecastlib.ledger import AppendOnlyLedger  # noqa: E402


def test_status_counts_and_does_not_write(tmp_path):
    led = AppendOnlyLedger(tmp_path / "ledger" / "lens.jsonl")
    led.append_event("lens_universe", {"n": 1})
    led.append_event("lens_packet", {"time": "2026-12-02T02:30:00Z", "symbol": "TSE:1111"})
    led.append_event("lens_packet", {"time": "2026-12-02T02:45:00Z", "symbol": "TSE:1111"})
    led.append_event("lens_pass", {"at": "2026-12-02T12:00:00+09:00", "packets": 2, "dup": 0, "no_packet": 0, "ai_calls": 0, "signals": 0, "ai_failed": 0, "n_errors": 0})
    before = (tmp_path / "ledger" / "lens.jsonl").read_bytes()
    st = LS.status(tmp_path, datetime(2099, 1, 1, tzinfo=timezone.utc))
    assert st["rows"] == 4 and st["by_type"] == {"lens_universe": 1, "lens_packet": 2, "lens_pass": 1}
    assert st["packet_times_distinct"] == 2 and st["last_pass"]["packets"] == 2
    assert st["ledger"]["ok"] is True and st["minutes_since_last_row"] > 0
    assert (tmp_path / "ledger" / "lens.jsonl").read_bytes() == before                         # 台帳に書かない
