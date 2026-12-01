"""ペーパートレードの AI 裁量: 判断日ごとの抽選と、深掘りレポートの作成。仕様は docs/w5_protocol.md「AI 裁量が見る銘柄・頻度・開始」。

  python scripts/w5/paper_draw.py --trial                        # 試運転（台帳に書かない。results/paper_trial/ に出す）
  python scripts/w5/paper_draw.py --holdings 7203,6758           # 本番（抽選の行を、レポートを作る前に、台帳 ledger/paper.jsonl に書く）

母集団（抽選の前に、共通の枠で絞る）: 内国普通株・広い母集団の市場・履歴 250 日以上・売買代金 60 日平均 ≥ 5 億円（段階 A）で、
資金 300 万円の建玉の計算（損失の予算 1%・資金の 10%・売買代金の 1%）で、100 株以上になる銘柄。関門（極端な動き・ストップ高）は、抽選の後に、レポートで判定する。
種は、判断日（データの最終日）の YYYYMMDD。銘柄コードの順に並べた母集団から、numpy の default_rng(種).choice で、重複なしに N 銘柄。
画面には、件数・ハッシュ・銘柄ごとの判定と所要時間だけを出す。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "07_reference_code"))
sys.path.insert(0, str(ROOT / "scripts" / "jquants"))
sys.path.insert(0, str(Path(__file__).parent))
import deep_dive as dd  # noqa: E402
import schema  # noqa: E402
from forecastlib.ledger import AppendOnlyLedger  # noqa: E402

CAPITAL = 3_000_000
N_DRAW = 20
RULE = "pool=domestic_common&WIDE_MARKETS&hist>=250&va60>=5e8&position_size(capital=3e6).shares>=100; seed=YYYYMMDD(asof); default_rng(seed).choice(sorted(pool), N, replace=False)"


def pool_with_shares(ctx: dict, capital: float = CAPITAL) -> list:
    """抽選の母集団と、建玉の計算の株数（上限）: [[コード, 株数], ...]（銘柄コードの順）。"""
    P = ctx["P"]
    va = ctx["va60_T"]
    cand = np.flatnonzero(ctx["elig_T"] & np.isfinite(va) & (va >= schema.VA_MIN))
    out = [[P.codes[j], int(dd.position_for(ctx, int(j), capital).get("shares", 0))] for j in cand]
    return sorted([c, s] for c, s in out if s >= 100)


def pool_of(ctx: dict, capital: float = CAPITAL) -> list:
    """抽選の母集団（銘柄コードの順）。"""
    return [c for c, _ in pool_with_shares(ctx, capital)]


def random_seed_of(asof: str) -> int:
    """比較（無作為）の種。判断日から決まり、抽選の行に、先に記録する。"""
    return int(hashlib.sha256(f"paper_random|{asof}".encode()).hexdigest()[:8], 16)


def draw(pool: list, seed: int, n: int = N_DRAW) -> list:
    if not pool:
        return []
    rng = np.random.default_rng(seed)
    return sorted(str(x) for x in rng.choice(np.array(sorted(pool)), size=min(n, len(pool)), replace=False))


def run(root: Path, holdings: list, n: int = N_DRAW, trial: bool = False, seed: int | None = None, capital: float = CAPITAL, ctx: dict | None = None) -> dict:
    t0 = time.perf_counter()
    ctx = ctx or dd.prepare(root)
    t_prep = time.perf_counter() - t0
    asof = str(ctx["P"].dates[ctx["T"]].date())
    seed = int(asof.replace("-", "")) if seed is None else int(seed)
    pool_sh = pool_with_shares(ctx, capital)
    pool = [c for c, _ in pool_sh]
    picks = draw(pool, seed, n)
    holdings = [dd.sp.norm_code(h) for h in holdings]
    rec = {"asof": asof, "seed": seed, "n": n, "pool_size": len(pool), "pool_sha256": hashlib.sha256(",".join(pool).encode()).hexdigest(),
           "codes": picks, "holdings": holdings, "capital_yen": int(capital), "rule": RULE, "data_manifest_sha256": ctx["sha"],
           "pool": pool_sh, "random_seed": random_seed_of(asof)}             # 母集団（コード・上限の株数）と、比較（無作為）の種
    if not trial:                                                        # 抽選の行は、レポートを作る前に、台帳へ
        led = AppendOnlyLedger(root / "ledger" / "paper.jsonl")
        rec["seq"] = led.append_event("paper_draw", rec).get("seq")
    res, per = [], []
    for c in list(dict.fromkeys(picks + holdings)):
        t1 = time.perf_counter()
        d = dd.main(root, c, capital, ctx=ctx)
        per.append(time.perf_counter() - t1)
        res.append({"code": d["code"], "held": d["code"] in holdings, "verdict": d.get("verdict"), "error": d.get("error"),
                    "shares": (d.get("position_size") or {}).get("shares"), "json": (d.get("files") or {}).get("json")})
    timing = {"prepare_s": round(t_prep, 1), "reports_total_s": round(sum(per), 1), "reports_max_s": round(max(per), 1) if per else None, "n_reports": len(per)}
    out = {**rec, "reports": res, "timing": timing, "trial": trial}
    if trial:
        d = root / "results" / "paper_trial"
        d.mkdir(parents=True, exist_ok=True)
        (d / "draw.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    else:
        led = AppendOnlyLedger(root / "ledger" / "paper.jsonl")
        led.append_event("paper_report_timing", {"asof": asof, "draw_seq": rec["seq"], "timing": timing,
                                                 "errors": [x["code"] for x in res if x["error"]]})
        out["ledger"] = led.verify()
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="data/jquants")
    ap.add_argument("--n", type=int, default=N_DRAW)
    ap.add_argument("--holdings", default="", help="保有中の銘柄（カンマ区切り）。抽選とは別に、毎回レポートを作る")
    ap.add_argument("--trial", action="store_true", help="試運転: 台帳に書かず、results/paper_trial/draw.json に出す")
    ap.add_argument("--seed", type=int, default=None, help="試運転だけ: 種を指定（本番は、判断日の YYYYMMDD）")
    a = ap.parse_args()
    if a.seed is not None and not a.trial:
        sys.exit("--seed は、--trial のときだけ")
    r = run(Path(a.root), [x.strip() for x in a.holdings.split(",") if x.strip()], a.n, a.trial, a.seed)
    print(json.dumps({k: v for k, v in r.items() if k not in ("rule", "pool")}, ensure_ascii=False, indent=1, default=float))
