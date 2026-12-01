"""ペーパートレードの抽選（合成データ）。母集団の絞り込み（共通の枠）、種の再現性、本番は抽選の行をレポートの前に台帳へ、試運転は台帳に書かない。"""
import sys
from pathlib import Path

from test_deepdive import _world

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "jquants"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "w5"))


def test_pool_draw_and_ledger(tmp_path, monkeypatch):
    import deep_dive as dd
    import paper_draw as pdw
    import schema
    from forecastlib.ledger import AppendOnlyLedger
    P, codes, root = _world(tmp_path)
    ctx = dd.prepare(root)
    assert pdw.pool_of(ctx) == []                                               # 合成の売買代金は 1 億円（段階 B）→ 段階 A の母集団は空
    monkeypatch.setattr(schema, "VA_MIN", 0.0)
    pool = pdw.pool_of(ctx)
    assert pool and pool == sorted(pool)
    for c in pool:                                                              # 母集団は、資金 300 万円で 100 株以上（30 万円以内）
        ps = dd.position_for(ctx, P.codes.index(c), pdw.CAPITAL)
        assert ps["shares"] >= 100 and ps["shares"] * ps["price"] <= 300_000 + 1e-6
    small = pdw.pool_of(ctx, capital=1_000)                                     # 資金が小さいと、買える銘柄はない
    assert small == []
    a, b = pdw.draw(pool, 20261201, 5), pdw.draw(pool, 20261201, 5)
    assert a == b and len(a) == min(5, len(pool)) and set(a) <= set(pool)       # 同じ種 → 同じ抽選
    assert pdw.draw(pool, 1, len(pool) + 10) == sorted(pool)                    # 母集団より多くは、取らない
    # 試運転: 台帳に書かない
    r = pdw.run(root, [], n=3, trial=True, ctx=ctx)
    assert r["trial"] and not (root / "ledger" / "paper.jsonl").exists() and (root / "results" / "paper_trial" / "draw.json").exists()
    assert r["seed"] == int(r["asof"].replace("-", "")) and r["timing"]["n_reports"] == len(r["codes"])
    # 本番: 抽選の行（種・母集団のハッシュ・銘柄）が、台帳に入る。保有中の銘柄は、抽選と別に、レポートを作る
    held = codes[0][:4]
    r2 = pdw.run(root, [held], n=3, ctx=ctx)
    rows = AppendOnlyLedger(root / "ledger" / "paper.jsonl")._rows()
    assert [x["type"] for x in rows] == ["paper_draw", "paper_report_timing"]                  # 抽選の行は、レポートより前
    assert rows[0]["payload"]["codes"] == r2["codes"] and rows[0]["payload"]["holdings"] == [codes[0]] and rows[1]["payload"]["draw_seq"] == 0
    assert rows[0]["payload"]["pool"] and all(s >= 100 for _, s in rows[0]["payload"]["pool"]) and rows[0]["payload"]["random_seed"] == pdw.random_seed_of(r2["asof"])
    assert r2["ledger"] == {"ok": True, "rows": 2, "first_bad": None}
    assert any(x["held"] and x["code"] == codes[0] for x in r2["reports"])
    assert all(x["shares"] is not None for x in r2["reports"] if not x["error"])
