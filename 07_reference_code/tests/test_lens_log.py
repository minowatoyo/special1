"""AI Agent Lens のシグナルの前向きの記録（合成データ）。記号の変換、時刻、二重記録の防止、採点（超過・損切り/利確・未成熟は待つ）、集計。"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from test_rules import _write_processed
from test_seasonal import seasonal_panel

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "jquants"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "w5"))
import lens_log as ll  # noqa: E402


def test_symbol_time_and_class_helpers():
    assert ll.jq_code("TSE:7203") == "72030" and ll.jq_code("TSE:285A") == "285A0" and ll.jq_code("7203.T") == "72030"
    assert ll.jq_code("TSE_DLY:8425") == "84250"                                                   # ログインなし・契約なしの遅延版
    assert ll.jq_code("BINANCE:BTCUSDT") is None and ll.jq_code("NASDAQ:AAPL") is None
    assert ll.tf_class("D") == "daily" and ll.tf_class("1D") == "daily" and ll.tf_class("60") == "intraday" and ll.tf_class("5") == "intraday"
    assert ll.jst_date("2026-11-13T06:00:00Z") == pd.Timestamp("2026-11-13")                     # 日本時間 15:00
    assert ll.jst_date("2026-11-13T16:00:00Z") == pd.Timestamp("2026-11-14")                     # 日本時間では翌日
    assert ll.jst_date(1763013600) == ll.jst_date("2025-11-13T06:00:00Z") and ll.jst_date("bad") is None


def _packet(symbol, tf, time, close, event="LONG_SETUP", stop=None, t1=None, t2=None):
    return {"schema": "ai-agent-lens/v1", "event": event, "symbol": symbol, "timeframe": tf, "time": time, "regime": "TREND_UP", "candle": {"close": close},
            "scores": {"long": 80, "short": 0, "threshold": 70}, "trade": {"side": "LONG", "status": "ACTIVE", "entry": close, "stop": stop, "target_1": t1, "target_2": t2}}


def _signal(symbol, tf, time, decision, entry, stop, t1, t2):
    return {"symbol": symbol, "timeframe": tf, "packet_time": time, "decision": decision, "confidence": 55, "entry": entry, "stop": stop, "target_1": t1, "target_2": t2}


def test_record_score_summary_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(ll, "before_open", lambda utc, day: True)          # 合成データの日付は過去なので、記録の時刻の判定は、別のテストで見る
    P, codes, _ = seasonal_panel(n_codes=30, seed=51, turnover=1e9)
    t = 1500
    P.adj_open[t + 6:, 0] *= 1.05
    P.adj_high[t + 6:, 0] *= 1.05
    P.adj_low[t + 6:, 0] *= 1.05
    P.adj_close[t + 6:, 0] *= 1.05
    P.raw_open[t + 6:, 0] *= 1.05
    P.raw_close[t + 6:, 0] *= 1.05
    root = tmp_path / "jq"
    _write_processed(root, P, codes)
    ts = pd.Timestamp(P.dates[t]).strftime("%Y-%m-%d") + "T06:00:00Z"                              # 日本時間 15:00（日足の引け）
    entry = float(P.raw_close[t, 0])
    tv = "TSE:" + codes[0][:4]
    p = _packet(tv, "D", ts, entry, stop=entry * 0.80, t1=entry * 1.03, t2=entry * 1.30)
    s = _signal(tv, "D", ts, "LONG", entry, entry * 0.80, entry * 1.03, entry * 1.30)
    assert ll.add(root, "packet", json.dumps(p))["status"] == "recorded" and ll.add(root, "signal", json.dumps(s))["status"] == "recorded"
    assert ll.add(root, "packet", json.dumps(p))["status"] == "already_recorded"                  # 二重に記録しない
    assert "error" in ll.add(root, "packet", json.dumps({**p, "schema": "x"}))
    # WAIT（比べる相手）と、日本株でない銘柄
    ts2 = pd.Timestamp(P.dates[t]).strftime("%Y-%m-%d") + "T06:05:00Z"
    ll.add(root, "signal", json.dumps(_signal("TSE:" + codes[1][:4], "15", ts2, "WAIT", 100, 90, 110, 120)))
    r = ll.add(root, "signal", json.dumps(_signal("BINANCE:BTCUSDT", "60", ts2, "LONG", 100, 90, 110, 120)))
    assert r["scorable_with_jquants"] is False
    # まだ結果が出ない（直近の日）シグナル
    ts3 = pd.Timestamp(P.dates[-3]).strftime("%Y-%m-%d") + "T06:00:00Z"
    ll.add(root, "signal", json.dumps(_signal("TSE:" + codes[2][:4], "D", ts3, "LONG", 100, 90, 110, 120)))
    sc = ll.score(root)
    assert sc["scored_final"] == 2 and sc["unscorable"] == 1 and sc["pending"] == 1
    assert ll.score(root)["scored_final"] == 0                                                      # 二重に採点しない
    rows = ll.AppendOnlyLedger(root / "ledger" / "lens.jsonl")._rows()
    out = [r["payload"] for r in rows if r["type"] == "lens_outcome" and r["payload"].get("status") == "scored"]
    longs = [o for o in out if o["decision"] == "LONG"][0]
    assert longs["buy_day"] == str(P.dates[t + 1].date()) and longs["returns"]["5"]["excess"] > 0.03 and longs["returns"]["21"]["excess"] > 0.02
    assert longs["indicator_trade_21d"]["result"] == "target_1" and longs["indicator_trade_21d"]["day"] == 6
    assert abs(longs["same_day_close_vs_packet_price"]) < 1e-6
    res = ll.summary(root)
    assert res["packets"] == 1 and res["signals"] == 4 and res["scored"] == 2
    d = res["groups"]["daily"]["LONG"]
    assert d["n"] == 1 and d["excess_5d"]["mean"] > 0.03
    assert "結論を出さない" in res["groups"]["daily"]["conclusion"] and res["groups"]["intraday"] == {"WAIT": res["groups"]["intraday"].get("WAIT")}
    assert res["ledger"]["ok"]


def test_short_is_recorded_and_scored_with_reversed_levels(tmp_path, monkeypatch):
    """SHORT は、記録して採点する（売買はしない）。損切りは上、利確は下。集計は SHORT − 非 SHORT。"""
    monkeypatch.setattr(ll, "before_open", lambda utc, day: True)
    P, codes, _ = seasonal_panel(n_codes=30, seed=52, turnover=1e9)
    t = 1500
    for a in ("adj_open", "adj_high", "adj_low", "adj_close", "raw_open", "raw_close"):
        getattr(P, a)[t + 6:, 0] *= 0.80                                                          # 6 営業日後から −20%
    root = tmp_path / "jq"
    _write_processed(root, P, codes)
    ts = pd.Timestamp(P.dates[t]).strftime("%Y-%m-%d") + "T05:45:00Z"                              # 日本時間 14:45 の 15 分足
    entry = float(P.raw_close[t, 0])
    tv = "TSE:" + codes[0][:4]
    s = {**_signal(tv, "15", ts, "SHORT", entry, entry * 1.50, entry * 0.90, entry * 0.40), "model": "claude-fable-5-2", "source": "auto"}
    assert ll.add(root, "signal", json.dumps(s))["status"] == "recorded"
    assert "error" in ll.add(root, "signal", json.dumps({**s, "decision": "BUY", "packet_time": ts.replace("45", "30")}))   # 決めた 4 つ以外は、拒む
    ll.add(root, "signal", json.dumps(_signal("TSE:" + codes[1][:4], "15", ts, "WAIT", 100, 90, 110, 120)))
    assert ll.score(root)["scored_final"] == 2
    out = [r["payload"] for r in ll.AppendOnlyLedger(root / "ledger" / "lens.jsonl")._rows() if r["type"] == "lens_outcome"]
    sh = [o for o in out if o["decision"] == "SHORT"][0]
    assert sh["returns"]["21"]["excess"] < -0.02
    assert sh["indicator_trade_21d"] == {"result": "target_1", "day": 6, "side": "SHORT"}                  # 下の利確に、先に触れた
    rows = ll.AppendOnlyLedger(root / "ledger" / "lens.jsonl")._rows()
    assert [r["payload"]["model"] for r in rows if r["type"] == "lens_signal"][0] == "claude-fable-5-2"
    sg = [r["payload"] for r in rows if r["type"] == "lens_signal"]
    assert all(x["confidence_over_cap"] is False for x in sg)                                      # 上限（60）以下は、フラグなし
    over = ll.add(root, "signal", json.dumps({**_signal(tv, "15", ts.replace("45", "15"), "WAIT", entry, entry * 0.9, entry * 1.1, entry * 1.2), "confidence": 85}))
    assert over["status"] == "recorded"
    last = [r["payload"] for r in ll.AppendOnlyLedger(root / "ledger" / "lens.jsonl")._rows() if r["type"] == "lens_signal"][-1]
    assert last["confidence"] == 85 and last["confidence_over_cap"] is True                         # 値は直さず、フラグを付ける
    g = ll.summary(root)["groups"]["intraday"]
    assert g["SHORT"]["n"] == 1 and g["SHORT_minus_nonSHORT_21d"] < 0 and "結論を出さない" in g["SHORT_conclusion"]


def test_late_signal_is_excluded(tmp_path):
    """買いの日の始値より後に記録した意見は、採点はするが、集計に数えない。"""
    assert ll.before_open("2026-11-18T23:59:59Z", "2026-11-19") and not ll.before_open("2026-11-19T00:00:00Z", "2026-11-19")
    P, codes, _ = seasonal_panel(n_codes=30, seed=53, turnover=1e9)
    root = tmp_path / "jq"
    _write_processed(root, P, codes)
    ts = pd.Timestamp(P.dates[1500]).strftime("%Y-%m-%d") + "T05:45:00Z"
    ll.add(root, "signal", json.dumps(_signal("TSE:" + codes[0][:4], "15", ts, "LONG", 100, 90, 110, 120)))   # 今日の記録 ＝ 過去の日付に対しては遅れ
    assert ll.score(root)["scored_final"] == 1
    r = ll.summary(root)
    assert r["scored"] == 0 and r["late_excluded"] == 1
