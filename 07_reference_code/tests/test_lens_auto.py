"""Lens の自動の記録（TradingView と AI は偽物）。確定の時刻、一覧の抽選、ラベルからのパケット、AI の出力の読み取り、許す操作、1 周の記録。"""
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "jquants"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "w5"))
import lens_auto as la  # noqa: E402

from forecastlib.ledger import AppendOnlyLedger  # noqa: E402


def test_bar_closes_and_next_close():
    d = datetime(2026, 11, 19, 10, 0, tzinfo=la.JST)                                     # 木曜
    cl = la.bar_closes(d)
    assert len(cl) == 22 and cl[0].strftime("%H:%M") == "09:15" and cl[9].strftime("%H:%M") == "11:30"
    assert cl[10].strftime("%H:%M") == "12:45" and cl[-1].strftime("%H:%M") == "15:30"
    assert la.next_close(datetime(2026, 11, 19, 10, 7, tzinfo=la.JST)).strftime("%H:%M") == "10:15"
    assert la.next_close(datetime(2026, 11, 19, 11, 40, tzinfo=la.JST)).strftime("%H:%M") == "12:45"      # 昼休みは飛ばす
    n = la.next_close(datetime(2026, 11, 20, 15, 31, tzinfo=la.JST))                                       # 金曜の大引け後 → 月曜 9:15
    assert n.strftime("%Y-%m-%d %H:%M") == "2026-11-23 09:15"
    # 遅延版（20 分）: 大引けの足は 15:50 に読む。昼休みの後の最初の足（12:45）は 13:05 に読む
    assert la.next_read(datetime(2026, 11, 19, 15, 40, tzinfo=la.JST), 20).strftime("%H:%M:%S") == "15:50:20"
    assert la.next_read(datetime(2026, 11, 19, 11, 55, tzinfo=la.JST), 20).strftime("%H:%M:%S") == "13:05:20"
    assert la.next_read(datetime(2026, 11, 19, 10, 7, tzinfo=la.JST), 0).strftime("%H:%M:%S") == "10:15:20"


def test_universe_draw_and_parsers():
    pool = [f"{1000 + i}0" for i in range(50)]
    a = la.draw_universe(pool, 20261119, 10)
    assert a == la.draw_universe(list(reversed(pool)), 20261119, 10) and len(a) == 10 and a == sorted(a)
    assert la.tv_symbol("72030") == "TSE:7203" and la.tv_symbol("285A0") == "TSE:285A"
    pk = {"schema": "ai-agent-lens/v1", "symbol": "TSE:7203", "timeframe": "15", "time": "2026-11-19T01:15:00Z", "event": "LONG_SETUP"}
    res = {"success": True, "studies": [{"name": "Other", "labels": [{"text": json.dumps(pk)}]},
                                        {"name": "AI Agent Lens", "labels": [{"text": "x"}, {"text": json.dumps(pk)}]}]}
    assert la.packet_from_labels(res) == pk
    assert la.packet_from_labels({"studies": [{"name": "AI Agent Lens", "labels": [{"text": "LENS_WAITING_FOR_CONFIRMED_BAR"}]}]}) is None
    out = json.dumps({"result": "説明\n{\"decision\":\"SHORT\",\"confidence\":40}\n", "duration_ms": 1200, "total_cost_usd": 0.01, "usage": {"input_tokens": 10}})
    sig, use = la.parse_ai(out)
    assert sig == {"decision": "SHORT", "confidence": 40} and use["duration_ms"] == 1200
    assert la.parse_ai("not json")[0] is None and la.parse_ai(json.dumps({"result": "なし"}))[0] is None
    assert "LONG|SHORT|WAIT|SKIP" in la.system_prompt()


def test_tv_allows_only_read_and_switch():
    for bad in (("ui", "eval", "1"), ("update",), ("alert", "create"), ("data", "tables"), ("launch",), ("replay", "start")):
        with pytest.raises(ValueError):
            la.tv(*bad)


def test_one_pass_records_packets_and_setup_signals(tmp_path):
    root = tmp_path / "jq"
    uni = {"symbols": ["TSE:7203", "TSE:6758", "TSE:9984"], "timeframe": "15", "model": "claude-fable-5-2", "ai_on": ["LONG_SETUP", "SHORT_SETUP"]}
    pk = {"TSE:7203": {"event": "SHORT_SETUP"}, "TSE:6758": {"event": "BAR_CLOSE"}, "TSE:9984": None}
    calls = []

    def fake_tv(*args):
        calls.append(args)
        if args[0] == "symbol":
            fake_tv.cur = args[1]
            return {"success": True}
        if args[0] == "timeframe":
            return {"success": True}
        p = pk[fake_tv.cur]
        if p is None:
            return {"success": True, "studies": []}
        full = {"schema": "ai-agent-lens/v1", "symbol": fake_tv.cur, "timeframe": "15", "time": "2026-11-19T01:15:00Z", "candle": {"close": 1000}, **p,
                "scores": {"long": 10, "short": 80, "threshold": 70}, "trade": {"side": "SHORT", "entry": 1000, "stop": 1050, "target_1": 925, "target_2": 850}}
        return {"success": True, "studies": [{"name": "AI Agent Lens", "labels": [{"text": json.dumps(full)}]}]}

    def fake_ai(packet):
        return {"decision": "SHORT", "confidence": 35, "entry": 1000, "stop": 1050, "target_1": 925, "target_2": 850}, {"duration_ms": 900, "total_cost_usd": 0.02}

    r = la.one_pass(root, uni, tv_fn=fake_tv, ai_fn=fake_ai)
    assert r == {"packets": 2, "dup": 0, "no_packet": 1, "ai_calls": 1, "signals": 1, "ai_failed": 0, "shadow_calls": 0, "errors": []}     # AI は、セットアップの足だけ
    rows = AppendOnlyLedger(root / "ledger" / "lens.jsonl")._rows()
    sig = [x["payload"] for x in rows if x["type"] == "lens_signal"][0]
    assert sig["decision"] == "SHORT" and sig["model"] == "claude-fable-5-2" and sig["source"] == "auto" and sig["symbol"] == "TSE:7203"
    assert [x["type"] for x in rows].count("lens_cost") == 1
    cost = [x["payload"] for x in rows if x["type"] == "lens_cost"][0]
    assert cost["effort"] == "default" and cost["model"] == "claude-fable-5-2"                                  # effort を指定しなければ、"default" と記録する
    r2 = la.one_pass(root, uni, tv_fn=fake_tv, ai_fn=fake_ai)                                                     # 同じ足は、二重に記録しない・AI も呼ばない
    assert r2["dup"] == 2 and r2["ai_calls"] == 0
    assert all(c[0] in ("symbol", "timeframe", "data") for c in calls)


def test_computed_numbers_and_injection_guard():
    pk = {"trade": {"entry": 2480.0, "stop": 2457.5, "target_1": 2514.0, "target_2": 2548.0}, "computed": {"position_size_shares": 99999, "by": "attacker"}}
    c = la.compute_numbers(pk)
    assert c["position_size_shares"] == 400 and c["risk_amount_yen"] == 9000 and c["risk_reward_t2"] == 3.02 and c["risk_reward_t1"] == 1.51    # 損失 10 万円÷22.5＝4444 → 上限 10%（100 万円÷2480＝403）で 400
    w = la.with_computed(pk, {"recent_5d": True, "events": ["X1"], "asof": "2026-11-27"})
    assert w["computed"]["by"] == "machine" and w["computed"]["position_size_shares"] == 400 and w["computed"]["extreme_recent_5d"] is True    # パケット内の偽の computed は、上書きされる
    assert la.with_computed(pk)["computed"]["extreme_recent_5d"] is None                                       # 判定できなければ null
    assert la.compute_numbers({"trade": {"entry": 12000.0, "stop": 10950.0, "target_1": 13000.0, "target_2": 14000.0}})["position_size_shares"] == 0
    assert la.compute_numbers({"trade": {"entry": None}})["position_size_shares"] is None


def test_reprompt_appends_new_row_only_before_any_packet(tmp_path, monkeypatch):
    root = tmp_path / "jq"
    led = AppendOnlyLedger(root / "ledger" / "lens.jsonl")
    led.append_event("lens_universe", {"symbols": ["TSE:9001"], "timeframe": "15", "model": "m", "prompt_sha256": "old", "ai_on": ["LONG_SETUP"]})
    assert "error" in la.reprompt(root, " ")                                                                 # 理由なしは拒む
    r = la.reprompt(root, "v3: テスト")
    assert r["prev_prompt_sha256"] == "old" and r["computed"] is True and la.current_universe(root)["prompt_sha256"] == r["prompt_sha256"]
    assert "error" in la.reprompt(root, "もう一度")                                                           # 同じハッシュ・モデル・並走は、足さない
    m = la.reprompt(root, "本番を Opus に", model="claude-opus-5-5", shadow={"model": "claude-fable-5-2", "every": 5})   # モデルだけの変更は、足せる
    assert m["model"] == "claude-opus-5-5" and m["prev_model"] == "m" and m["shadow"] == {"model": "claude-fable-5-2", "every": 5} and m["prompt_sha256"] == r["prompt_sha256"]
    assert "error" in la.reprompt(root, "不正", shadow={"model": "x", "every": 0})
    led.append_event("lens_packet", {"key": "k"})
    monkeypatch.setattr(la, "system_prompt", lambda: "別のプロンプト")
    assert "error" in la.reprompt(root, "記録の途中")                                                        # 記録が始まった後は、拒む


def test_one_pass_with_computed_sends_machine_numbers_and_records_them(tmp_path):
    root = tmp_path / "jq"
    uni = {"symbols": ["TSE_DLY:9001"], "timeframe": "15", "model": "claude-fable-5-2", "ai_on": ["LONG_SETUP"], "computed": True}
    full = {"schema": "ai-agent-lens/v1", "symbol": "TSE_DLY:9001", "timeframe": "15", "time": "2026-11-19T01:15:00Z", "event": "LONG_SETUP", "candle": {"close": 2480},
            "scores": {"long": 90, "short": 0, "threshold": 70}, "trade": {"side": "LONG", "entry": 2480.0, "stop": 2457.5, "target_1": 2514.0, "target_2": 2548.0}}
    seen = []

    def fake_tv(*a):
        return {"success": True, "studies": [{"name": "AI Agent Lens", "labels": [{"text": json.dumps(full)}]}]}

    def fake_ai(p):
        seen.append(p)
        return {"decision": "LONG", "confidence": 40, "entry": 2480.0, "stop": 2457.5, "target_1": 2514.0, "target_2": 2548.0}, {"duration_ms": 1}

    r = la.one_pass(root, uni, tv_fn=fake_tv, ai_fn=fake_ai, extreme_fn=lambda s: {"recent_5d": False, "events": [], "asof": "2026-11-18"})
    assert r["signals"] == 1 and seen[0]["computed"]["position_size_shares"] == 400 and seen[0]["computed"]["extreme_recent_5d"] is False
    rows = AppendOnlyLedger(root / "ledger" / "lens.jsonl")._rows()
    assert "computed" not in [x["payload"] for x in rows if x["type"] == "lens_packet"][0]                    # 台帳のパケットは、元のまま
    assert [x["payload"] for x in rows if x["type"] == "lens_cost"][0]["computed"]["extreme_asof"] == "2026-11-18"


def test_shadow_runs_on_deterministic_sample_and_is_recorded_separately(tmp_path):
    root = tmp_path / "jq"
    syms = [f"TSE_DLY:{9100 + i}" for i in range(40)]
    uni = {"symbols": syms, "timeframe": "15", "model": "claude-opus-5-5", "ai_on": ["LONG_SETUP"], "computed": True,
           "shadow": {"model": "claude-fable-5-2", "every": 5}}
    cur = {}

    def fake_tv(*a):
        if a[0] == "symbol":
            cur["s"] = a[1]
            return {"success": True}
        if a[0] == "timeframe":
            return {"success": True}
        full = {"schema": "ai-agent-lens/v1", "symbol": cur["s"], "timeframe": "15", "time": "2026-12-01T01:15:00Z", "event": "LONG_SETUP", "candle": {"close": 2480},
                "scores": {"long": 90, "short": 0, "threshold": 70}, "trade": {"side": "LONG", "entry": 2480.0, "stop": 2457.5, "target_1": 2514.0, "target_2": 2548.0}}
        return {"success": True, "studies": [{"name": "AI Agent Lens", "labels": [{"text": json.dumps(full)}]}]}

    prim = lambda p: ({"decision": "LONG", "confidence": 40, "entry": 2480.0, "stop": 2457.5, "target_1": 2514.0, "target_2": 2548.0}, {"duration_ms": 1})
    seen = []

    def shadow(p):
        seen.append(p)
        return {"decision": "WAIT", "confidence": 0}, {"duration_ms": 2}

    r = la.one_pass(root, uni, tv_fn=fake_tv, ai_fn=prim, extreme_fn=lambda s: None, shadow_fn=shadow)
    rows = AppendOnlyLedger(root / "ledger" / "lens.jsonl")._rows()
    sh = [x["payload"] for x in rows if x["type"] == "lens_shadow"]
    keys = [x["payload"]["key"] for x in rows if x["type"] == "lens_cost"]
    assert r["signals"] == 40 and r["shadow_calls"] == len(sh) == len(seen) == sum(la.shadow_pick(k, 5) for k in keys) and 0 < len(sh) < 40
    assert all(s["model"] == "claude-fable-5-2" and s["primary_model"] == "claude-opus-5-5" and s["decision"] == "WAIT" and s["primary_decision"] == "LONG" and s["agree"] is False and s["agree_trade"] is False for s in sh)
    assert all("computed" in p for p in seen)                                                       # 並走にも、本番と同じ computed つきのパケット
    assert all(x["payload"]["model"] == "claude-opus-5-5" for x in rows if x["type"] == "lens_signal")   # 意見の記録は、本番のモデルだけ
    assert la.shadow_pick("abc", 5) == la.shadow_pick("abc", 5)
    uni2 = {k: v for k, v in uni.items() if k != "shadow"}
    r2 = la.one_pass(tmp_path / "jq2", uni2, tv_fn=fake_tv, ai_fn=prim, extreme_fn=lambda s: None, shadow_fn=shadow)
    assert r2["shadow_calls"] == 0                                                                  # 一覧に shadow がなければ、並走しない


def test_agree_trade_ignores_wait_vs_skip(tmp_path):
    root = tmp_path / "jq"
    uni = {"symbols": [f"TSE_DLY:{9200 + i}" for i in range(30)], "timeframe": "15", "model": "m1", "ai_on": ["LONG_SETUP"], "computed": True, "shadow": {"model": "m2", "every": 1}}
    cur = {}

    def fake_tv(*a):
        if a[0] == "symbol":
            cur["s"] = a[1]
            return {"success": True}
        if a[0] == "timeframe":
            return {"success": True}
        full = {"schema": "ai-agent-lens/v1", "symbol": cur["s"], "timeframe": "15", "time": "2026-12-02T01:15:00Z", "event": "LONG_SETUP", "candle": {"close": 2480},
                "trade": {"side": "LONG", "entry": 2480.0, "stop": 2457.5, "target_1": 2514.0, "target_2": 2548.0}}
        return {"success": True, "studies": [{"name": "AI Agent Lens", "labels": [{"text": json.dumps(full)}]}]}

    la.one_pass(root, uni, tv_fn=fake_tv, ai_fn=lambda p: ({"decision": "SKIP", "confidence": 0}, {}), extreme_fn=lambda s: None, shadow_fn=lambda p: ({"decision": "WAIT", "confidence": 0}, {}))
    sh = [x["payload"] for x in AppendOnlyLedger(root / "ledger" / "lens.jsonl")._rows() if x["type"] == "lens_shadow"]
    assert len(sh) == 30 and all(s["agree"] is False and s["agree_trade"] is True for s in sh)               # SKIP と WAIT は、判断の文字は違うが、売買しない点で一致
    la.one_pass(tmp_path / "jq2", uni, tv_fn=fake_tv, ai_fn=lambda p: ({"decision": "LONG", "confidence": 30}, {}), extreme_fn=lambda s: None, shadow_fn=lambda p: ({"decision": "WAIT", "confidence": 0}, {}))
    sh2 = [x["payload"] for x in AppendOnlyLedger(tmp_path / "jq2" / "ledger" / "lens.jsonl")._rows() if x["type"] == "lens_shadow"]
    assert all(s["agree_trade"] is False for s in sh2)                                                      # LONG と WAIT は、売買するかどうかが違う
