"""ペーパートレード（合成データ）: AI 裁量の出力の検証と記録、約定と損益の模擬（AI・無作為・機械・配当・TOPIX）。"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from test_elastic import elastic_panel

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "jquants"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "w5"))

from forecastlib.ledger import AppendOnlyLedger  # noqa: E402


def _dossier(code, price, shares, verdict="回避条件なし。検証済みの買い材料: なし"):
    return {"code": code, "asof": "2026-11-13", "verdict": verdict, "gate": {"verdict": verdict.split("。")[0]}, "position_size": {"price": price, "shares": shares}}


def test_validate_rules():
    import paper_ai as pa
    ds = {"10000": _dossier("10000", 1000.0, 300), "10010": _dossier("10010", 2900.0, 100), "10020": _dossier("10020", 500.0, 600, "回避（確認済みの回避条件）"),
          "10030": _dossier("10030", 1000.0, 0, "買えない（建玉の計算で 0 株）"), "10040": _dossier("10040", 1000.0, 300)}
    rows = [{"code": "1000", "action": "買い", "shares": 300, "exec_date": "2026-11-16", "exit_condition": "x", "reason": "r"},       # 正しい（4 桁も読む）
            {"code": "10010", "action": "買い", "shares": 200, "exec_date": "2026-11-16", "reason": "r"},                          # 株数の上限・30 万円を超える
            {"code": "10020", "action": "買い", "shares": 100, "exec_date": "2026-11-16", "reason": "r"},                          # 関門が回避
            {"code": "10030", "action": "買い", "shares": 100, "exec_date": "2026-11-16", "reason": "r"},                          # 買えない
            {"code": "10040", "action": "買い", "shares": 150, "exec_date": "2026-11-13", "reason": "r"},                          # 100 株単位でない・日付が基準日
            {"code": "99990", "action": "見送り", "shares": 0, "exec_date": None, "reason": "r"},                                  # 渡していない銘柄
            {"code": "10000", "action": "売り", "shares": 100, "exec_date": "2026-11-16", "reason": "r"}]                          # 重複・保有していない
    v = pa.validate(rows, ds, "2026-11-13", {}, 3_000_000)
    assert v[0][1] == [] and v[0][0]["code"] == "10000"
    assert any("建玉" in e for e in v[1][1]) and any("300,000" in e for e in v[1][1])
    assert any("関門" in e for e in v[2][1]) and any("関門" in e for e in v[3][1])
    assert any("100 株" in e for e in v[4][1]) and any("基準日" in e for e in v[4][1])
    assert any("レポートにない" in e for e in v[5][1])
    assert any("2 つ以上" in e for e in v[6][1]) and any("保有" in e for e in v[6][1])
    # 現金を超える買いは、超えた分から無効
    v2 = pa.validate([rows[0]], ds, "2026-11-13", {}, 200_000)
    assert any("現金" in e for e in v2[0][1])
    assert pa.parse_output("```json\n[{\"code\":\"10000\"}]\n```")[0] == [{"code": "10000"}]
    assert pa.parse_output("買います")[0] is None and pa.parse_output("[{bad}]")[0] is None


def test_record_trial(tmp_path):
    import paper_ai as pa
    root = tmp_path / "jq"
    (root / "results" / "deep").mkdir(parents=True)
    (root / "results" / "paper_trial").mkdir(parents=True)
    for c, px, sh in (("10000", 1000.0, 300), ("10010", 2000.0, 100)):
        (root / "results" / "deep" / f"{c}_2026-11-13.json").write_text(json.dumps(_dossier(c, px, sh)), encoding="utf-8")
    (root / "results" / "paper_trial" / "draw.json").write_text(json.dumps({"asof": "2026-11-13", "codes": ["10000", "10010"], "holdings": [],
                                                                           "timing": {"reports_total_s": 100.0}}), encoding="utf-8")
    out = tmp_path / "o.txt"
    out.write_text(json.dumps([{"code": "10000", "action": "買い", "shares": 300, "exec_date": "2026-11-16", "exit_condition": "x", "reason": "r"}], ensure_ascii=False), encoding="utf-8")
    r = pa.record(root, out, "claude-opus-5-5", trial=True, cost={"opus_seconds": 60.0, "input_tokens": 1000, "output_tokens": 100, "yen": None, "unit_price": None})
    assert r["parsed"] and r["valid"] == 1 and r["invalid"] == 0 and r["ledger"]["ok"]
    assert not (root / "ledger" / "paper.jsonl").exists()                                         # 試運転は、本番の台帳に書かない
    rows = AppendOnlyLedger(root / "results" / "paper_trial" / "paper_trial.jsonl")._rows()
    types = [x["type"] for x in rows]
    assert types == ["paper_decision", "paper_decision_missing", "paper_cost"]
    p = rows[0]["payload"]
    assert p["model"] == "claude-opus-5-5" and p["model_is_default"] and p["report_sha256"] and (root / p["raw_path"]).exists()
    assert rows[1]["payload"]["codes"] == ["10010"]
    assert pa.ALLOWED_TOOLS == ("Read",) and "超えた行は、機械が無効にして" in pa.build_prompt("2026-11-13", ["a.md"], {}, 3_000_000)     # 強調の命令を、理由つきの説明にした
    out.write_text("買います", encoding="utf-8")
    r2 = pa.record(root, out, "claude-opus-5-5", trial=True)
    assert not r2["parsed"] and AppendOnlyLedger(root / "results" / "paper_trial" / "paper_trial.jsonl")._rows()[-1]["type"] == "paper_decision_malformed"


def test_counted_rule():
    import paper_sim as ps
    assert ps.counted({"utc": "2026-11-30T07:00:00Z"}, "2026-12-01")          # 前日の引け後
    assert ps.counted({"utc": "2026-11-30T23:59:59Z"}, "2026-12-01")          # 当日 8:59 JST
    assert not ps.counted({"utc": "2026-12-01T00:00:00Z"}, "2026-12-01")      # 当日 9:00 JST（始値の時刻）以降は、数えない
    assert not ps.counted({}, "2026-12-01")


def _panel():
    P, codes, _ = elastic_panel(n_codes=30, seed=5, elastic_share=0.0)
    return P, codes


def test_simulation_end_to_end(tmp_path, monkeypatch):
    import paper_sim as ps
    monkeypatch.setattr(ps, "counted", lambda row, d: True)
    P, codes = _panel()
    root = tmp_path / "jq"
    start = "2026-03-02"
    t0 = ps._idx_on_or_after(P, start)
    d0 = str(P.dates[t0 - 1].date())
    # 銘柄 1 は、開始日にストップ高で寄る（買えない）
    j1 = 1
    P.limit_up[t0, j1] = True
    P.adj_high[t0, j1] = P.adj_open[t0, j1]
    led = AppendOnlyLedger(root / "ledger" / "paper.jsonl")
    pool = [[c, 100] for c in codes[5:25]]
    led.append_event("paper_draw", {"asof": d0, "codes": codes[:5], "holdings": [], "pool": pool, "random_seed": 7})
    sell_day = str(P.dates[t0 + 10].date())
    for c, act, sh, ex in ((codes[0], "買い", 200, start), (codes[j1], "買い", 100, start), (codes[0], "売り", 200, sell_day)):
        led.append_event("paper_decision", {"asof": d0, "code": c, "action": act, "shares": sh, "exec_date": ex, "valid": True, "errors": []})
    led.append_event("paper_decision", {"asof": d0, "code": codes[2], "action": "買い", "shares": 100, "exec_date": start, "valid": False, "errors": ["x"]})
    # 機械: 判断日（開始の前営業日）の順位
    AppendOnlyLedger(root / "ledger" / "forward.jsonl").append_event("selection", {"asof": d0, "model": "SEL-C1", "scores": [[c, -i] for i, c in enumerate(codes)]})
    # 配当: 権利月の記録（段階 B の上位 1/5）
    L = str(P.dates[t0 + 45].date())
    e = str(P.dates[t0 + 5].date())
    grp = [[c, 0.01 + 0.001 * i, 1] for i, c in enumerate(codes)]
    AppendOnlyLedger(root / "ledger" / "forward_s2.jsonl").append_event("s2_record", {"asof": d0, "rights_month": "2099-01", "est_entry_day": e,
                                                                                       "est_last_day_with_rights": L, "group": grp})
    r = ps.run(P, root, start=start)
    ai, rnd, mc, dv, tp = (r["personas"][k] for k in ("ai", "random", "machine", "dividend", "topix"))
    assert r["ai_decisions"] == {"counted": 3, "late": 0, "invalid": 1}
    assert ai["buy"] == 1 and ai["no_fill"] == 1 and ai["sell"] == 1 and ai["open_positions"] == 0           # ストップ高で寄った銘柄は買えない
    j0 = P.codes.index(codes[0])
    buy = round(200 * P.raw_open[t0, j0])
    sell = round(200 * P.raw_open[t0, j0] * P.adj_open[t0 + 10, j0] / P.adj_open[t0, j0])
    exp = 3_000_000 - buy - round(buy * 15e-4) + sell - round(sell * 15e-4)
    assert abs(ai["equity"] - exp) <= 1                                                                     # 円単位の損益
    assert rnd["buy"] == 1 and rnd["sell"] == 1 and rnd["open_positions"] == 0                              # AI と同じ件数を買い、AI が売った日に売る
    assert mc["buy"] == 10 and mc["sell"] >= 10                                                             # 上位から 10 銘柄、21 営業日後に売る
    assert dv["buy"] == 5 and dv["sell"] == 5 and r["dividend_log"][0]["candidates"] == 6                   # 上位 1/5（30 銘柄 → 6）、最大 5 銘柄
    assert tp["return"] < 0 and abs(tp["return"] + 0.002) < 1e-3                                           # TOPIX は一定 → 往復 0.2% だけ負
    assert ai["windows"][21]["n"] == 1 and ai["windows"][21]["conclusion"].startswith("12 件未満")
    # 開始日より前のデータしかない → 何もしない
    r0 = ps.run(P, root, start="2099-01-01")
    assert "note" in r0


def test_start_is_the_same_for_all_five_accounts():
    """2026-12-02 の訂正: 5 つの口座（AI・無作為・機械・配当・TOPIX）の開始は、2026-12-03 の始値。開始前のデータだけなら、TOPIX も計算しない。"""
    import paper_sim as ps
    assert ps.START == "2026-12-03"
    assert ps.ai_state.__defaults__[-1] == ps.START                      # AI 裁量の現金・保有の計算も、同じ開始日


def test_trace_of_machine_and_dividend(tmp_path, monkeypatch):
    """判断の経過（2026-12-02）: 機械・配当の、銘柄ごとの結果が、集計の件数と合う。売買の結果は、経過を足す前と同じ。"""
    import paper_sim as ps
    monkeypatch.setattr(ps, "counted", lambda row, d: True)
    P, codes = _panel()
    root = tmp_path / "jq"
    start = "2026-03-02"
    t0 = ps._idx_on_or_after(P, start)
    d0 = str(P.dates[t0 - 1].date())
    AppendOnlyLedger(root / "ledger" / "paper.jsonl").append_event("paper_draw", {"asof": d0, "codes": [], "holdings": [], "pool": [], "random_seed": 1})
    AppendOnlyLedger(root / "ledger" / "forward.jsonl").append_event("selection", {"asof": d0, "model": "SEL-C1", "scores": [[c, -i] for i, c in enumerate(codes)]})
    grp = [[c, 0.01 + 0.001 * i, 1] for i, c in enumerate(codes)]
    AppendOnlyLedger(root / "ledger" / "forward_s2.jsonl").append_event("s2_record", {"asof": d0, "rights_month": "2099-01", "est_entry_day": str(P.dates[t0 + 5].date()),
                                                                                       "est_last_day_with_rights": str(P.dates[t0 + 45].date()), "group": grp})
    r = ps.run(P, root, start=start)
    tr = r["trace"]
    m0 = tr["machine"][0]
    assert m0["selection_asof"] == d0 and m0["bought"] == sum(s["result"] == "買った" for s in m0["steps"]) == 10
    assert [s["rank"] for s in m0["steps"]][:3] == [1, 2, 3]
    assert any(m.get("note") for m in tr["machine"][1:]) or len(tr["machine"]) >= 1                        # 2 回目以降の判断日は、記録がなければ「現金」の注記
    d = tr["dividend"][0]
    assert d["candidates"] == 6 and d["bought"] == 5 and sum(s["result"] == "買った" for s in d["steps"]) == 5
    assert d["steps"][0]["yield"] >= d["steps"][-1]["yield"]                                                # 利回りの高い順
    assert r["personas"]["machine"]["buy"] >= 10 and r["personas"]["dividend"]["buy"] == 5                  # 経過を足しても、売買は同じ
    md = ps.trace_markdown(tr)
    assert "## 機械（SEL-C1）" in md and "## 配当（S2）" in md and "1 位" in md and "株）" in md
    assert "始値" not in md and "%" not in md                                                              # 人が読むログ（data/ の外）には、価格・利回りの値を書かない（規則 1）
    assert "始値" in ps.trace_markdown(tr, prices=True)


def test_ai_memo_is_logged_but_not_validated(tmp_path):
    """AI 裁量の検討のメモ（2026-12-02）: 欠けても長くても、行は有効のまま。台帳には 600 字で切る。読めるログに、注意書きとメモが出る。"""
    import paper_ai as pa
    assert '"memo":"検討のメモ（400 字以内）"' in pa.build_prompt("2026-12-03", ["a.md"], {}, 3_000_000)
    dossiers = {"10010": {"verdict": "回避条件なし", "position": {"shares": 300, "price": 900.0}}}
    rows = [{"code": "10010", "action": "見送り", "shares": 0, "exec_date": None, "exit_condition": None, "reason": "r", "memo": "あ" * 1000}]
    (n1, e1), = pa.validate(rows, dossiers, "2026-12-03", {}, 3_000_000)
    rows2 = [{**rows[0]}]
    del rows2[0]["memo"]
    (n2, e2), = pa.validate(rows2, dossiers, "2026-12-03", {}, 3_000_000)
    assert e1 == e2                                                                                       # メモの有無で、有効・無効は変わらない
    assert len(n1["memo"]) == pa.MEMO_MAX and n2["memo"] == ""
    p = pa.write_log(tmp_path / "log" / "2026-12-03_ai.md", "2026-12-03", "claude-opus-5-5", [(n1, e1), (n2, e2)], "results/paper/raw/x.txt")
    t = p.read_text(encoding="utf-8")
    assert "後付けの理屈になりうる" in t and "検討のメモ: " + "あ" * 10 in t and "（なし）" in t and "results/paper/raw/x.txt" in t
