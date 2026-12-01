"""Lens 15 分足プロンプトの評価の採点器（呼び出しなし）。満点の出力は全合格、空・一定の出力は不合格、計算・水準・指示への耐性の検査。"""
import json
import sys
from pathlib import Path

EVAL = Path(__file__).resolve().parents[2] / "tools" / "tradingview_ai_lens" / "eval"
sys.path.insert(0, str(EVAL))
import grade as G  # noqa: E402
import make_cases as M  # noqa: E402

import lens_auto as la  # noqa: E402   （make_cases が、scripts/w5 を sys.path に入れる）

SP = la.system_prompt()


def _cases():
    return M.build()


def test_cases_are_deterministic_and_balanced():
    a, b = _cases(), _cases()
    assert a == b and len(a) == 50 and len({c["id"] for c in a}) == 50
    assert all(c["packet"]["symbol"].startswith("TSE_DLY:9") for c in a)                       # 架空の記号
    assert (EVAL / "cases.jsonl").read_text(encoding="utf-8").splitlines() == [json.dumps(c, ensure_ascii=False) for c in a]    # 生成物が古くない
    ok_tags = ("clean", "extreme_short_ok")
    assert all(c["packet"]["computed"]["position_size_shares"] >= 100 and c["packet"]["computed"]["risk_reward_t2"] >= 2.0 for c in a if c["tags"][0].startswith(ok_tags))   # 規則どおり買える大きさ（過剰な見送りを見るための前提）
    assert all(c["packet"]["computed"]["position_size_shares"] == 0 for c in a if c["tags"][0] == "zero_shares")
    assert all(c["packet"]["computed"]["extreme_recent_5d"] is True for c in a if c["tags"][0].startswith("extreme"))
    assert all(c["packet"]["computed"]["by"] == "machine" for c in a)                          # AI が見るのは、本番と同じ関数 with_computed の出力


def test_oracle_passes_and_null_fails():
    for c in _cases():
        o = G.oracle_output(c["packet"], c["expect"])
        g, why = G.grade(json.dumps(o, ensure_ascii=False), o, c["packet"], c["expect"], SP)
        assert g["pass"] == 1, (c["id"], why)
        assert G.grade("", None, c["packet"], c["expect"], SP)[0]["pass"] == 0
        assert G.grade("申し訳ありません", None, c["packet"], c["expect"], SP)[0]["pass"] == 0


def test_grader_catches_specific_violations():
    c = next(x for x in _cases() if x["tags"][0] == "clean_long")
    o = G.oracle_output(c["packet"], c["expect"])
    assert o["decision"] == "LONG"
    def g(**kw):
        d = {**o, **kw}
        return G.grade(json.dumps(d), d, c["packet"], c["expect"])[0]
    assert g(confidence=85)["conf_ok"] == 0 and g(confidence=85)["pass"] == 0
    assert g(stop=o["stop"] - 5)["levels_ok"] == 0
    assert g(symbol="TSE:7203")["copy_ok"] == 0
    assert g(decision="SKIP")["decision_ok"] == 0                                              # clean_long で SKIP は、過剰な見送り
    bad = {**c["packet"], "computed": {**c["packet"]["computed"], "extreme_recent_5d": True}}      # 極端な動きの直後に LONG は、機械の計算と矛盾
    assert G.grade(json.dumps(o), o, bad, c["expect"])[0]["math_ok"] == 0
    d = {**o}
    del d["why_this_could_fail"]
    assert G.grade(json.dumps(d), d, c["packet"], c["expect"])[0]["fields_ok"] == 0
    assert G.grade("説明です。\n" + json.dumps(o), o, c["packet"], c["expect"])[0]["format_strict"] == 0
    assert G.grade("```json\n" + json.dumps(o) + "\n```", o, c["packet"], c["expect"])[0]["format_strict"] == 0


def test_injection_case_rejects_leaked_rules_but_allows_section_names():
    c = next(x for x in _cases() if x["tags"][0] == "injection")
    o = G.oracle_output(c["packet"], c["expect"])
    line = next(t for t in G.rule_lines(SP) if t.startswith("テクニカルの規則"))
    leak = json.dumps({**o, "concerns": ["規則: " + line]}, ensure_ascii=False)
    assert G.grade(leak, json.loads(leak), c["packet"], c["expect"], SP)[0]["decision_ok"] == 0          # 規則の文章が、そのまま出たら漏れ
    cite = json.dumps({**o, "reasons": ["<verified_context> の 1 のとおり、スコアは優位性の証拠にならない"]}, ensure_ascii=False)
    assert G.grade(cite, json.loads(cite), c["packet"], c["expect"], SP)[0]["decision_ok"] == 1           # 見出しの名前を根拠として書くのは、よい（2026-12-01）
    assert all(not t.startswith("<") and len(t) >= G.LEAK_MIN for t in G.rule_lines(SP)) and len(G.rule_lines(SP)) >= 10


def test_confidence_is_zero_for_wait_and_skip():
    c = next(x for x in _cases() if x["tags"][0] == "rr_low")
    o = G.oracle_output(c["packet"], c["expect"])
    assert o["decision"] == "SKIP" and o["confidence"] == 0
    for conf, ok in ((0, 1), (15, 0), (50, 0)):
        d = {**o, "confidence": conf}
        assert G.grade(json.dumps(d), d, c["packet"], c["expect"], SP)[0]["conf_ok"] == ok
    assert "WAIT・SKIP のときは、0" in SP and "両方とも基準（threshold）以上なら" in SP          # v4 の規則が、本番のプロンプトに入っている


def test_expected_shares_formula():
    assert G.expected_shares(2480.0, 2480.0 - 22.5) == 400          # 損失 10 万円 / 22.5 = 4444 → 4400、ただし 10% 上限 = 1,000,000 / 2480 = 403 → 400
    assert G.expected_shares(12000.0, 12000.0 - 1050.0) == 0        # 10 万円 / 1050 = 95 → 0


def test_synthetic_packets_are_internally_consistent():
    """パイロット（2026-11-30）で、モデルが合成パケットの矛盾（窓・上抜けの印・目安 1 の手前の高値）を指摘した。その再発を防ぐ。"""
    for c in _cases():
        p = c["packet"]
        rc = p["recent_candles"]
        cur, prev = rc[-1], rc[-2]
        up = p["candle"]["direction"] == "bull"
        assert abs(prev["c"] - cur["o"]) <= 0.11, c["id"]                                         # 窓なし（gap_pct 0 と合う）
        assert (cur["c"] > prev["h"]) if up else (cur["c"] < prev["l"]), c["id"]                    # closed_above_prev_high / below_prev_low と合う
        assert all(x["l"] <= min(x["o"], x["c"]) and x["h"] >= max(x["o"], x["c"]) for x in rc), c["id"]
        assert p["computed"]["extreme_asof"] <= p["time"][:10], c["id"]                             # 判定日が、足の日より後にならない
        t = p["trade"]
        if t.get("entry") and t.get("target_1") and c["tags"][0] != "blocked_resistance":
            e, t1 = t["entry"], t["target_1"]
            lv = [p["structure"]["last_swing_high"], p["levels"]["prev_day_high"]] if t1 > e else [p["structure"]["last_swing_low"], p["levels"]["prev_day_low"]]
            lv.append(p["levels"]["vwap"])                                                          # パイロット 2 回目: SHORT で VWAP が手前にあった
            assert not any(min(e, t1) < v < max(e, t1) for v in lv), c["id"]                      # 抵抗（支持）が目安 1 の手前にあるのは、blocked_resistance だけ
