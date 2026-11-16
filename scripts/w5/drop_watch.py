"""市場全体の大幅下落の後の「戻り」の記録と採点（基準 2・3・5 の自動判定、基準 6 の採点）。仕様は docs/w5_protocol.md「6 つの基準の固定」。

  python scripts/w5/drop_watch.py check  --code 7203 [--asof 2026-11-13]     # 判定だけ（台帳に書かない）
  python scripts/w5/drop_watch.py record --code 7203 --check "..." --exit "..." [--note ...]   # 基準 2・3・5 を全て満たすときだけ、台帳に追記
  python scripts/w5/drop_watch.py score                                         # 21・63 営業日後の採点（基準 6）
  python scripts/w5/drop_watch.py summary                                       # 局面ごとの集計（12 局面未満は結論を出さない）

- 局面: TOPIX の前日比 −3% 以下の日。前の下落日から 21 営業日以内は同じ局面。起点 t ＝ 最初の下落日。基準日 asof までの、最新の局面を使う。
- 基準 2: 下落日 t の残差 z が −1 より大きく +1 より小さい。かつ t−5〜t+5（基準日まで）に決算・修正の開示がない。
- 基準 3: t−21〜t−1 のベータ調整後の超過 > −σ × √21。
- 基準 5: 基準日の、TOPIX の戻りの割合 < 0.5。
- 基準 6: 基準日の翌営業日の終値 → 21・63 営業日後の終値の、ベータ調整後の超過（銘柄のリターン − β × TOPIX のリターン。β は t−1 までの 250 日）。
  比べる相手: 同じ局面で、売買代金 60 日平均 ≥ 5 億円、z が −1〜+1、期間中に開示のない銘柄の平均。台帳 `ledger/watchlist.jsonl` に、種類 `drop_add`・`drop_outcome` で追記する。
J-Quants の生の表は出さない（集計だけ）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "07_reference_code"))
sys.path.insert(0, str(Path(__file__).parent))
import market_drop_study as md  # noqa: E402
from forecastlib.ledger import AppendOnlyLedger  # noqa: E402

THR, DEEP = -0.03, -0.04
HORIZONS = (21, 63)
PRE_WIN = 21
DISC_WIN = 5
MAX_AGE = 63
MIN_EPISODES = 12


# ---------------- 純関数（テスト対象） ----------------
def latest_episode(rets: np.ndarray, asof: int, thr: float = THR, gap: int = md.GAP) -> dict | None:
    """行 asof までの、最新の局面。None ＝ 下落日がない。"""
    idx = [i for i in range(1, asof + 1) if rets[i] <= thr]
    if not idx:
        return None
    ids = md.episode_ids(idx, gap)
    days = [d for d, e in zip(idx, ids) if e == ids[-1]]
    return {"t": days[0], "days": days, "deep": any(rets[d] <= DEEP for d in days)}


def judge(z: float, disclosed: bool, pre_excess: float, sigma: float, retrace: float, age: int) -> dict:
    """基準 2・3・5 の判定。age ＝ 基準日 − 起点 t（営業日）。"""
    c2z = bool(np.isfinite(z) and -1 < z < 1)
    c2d = not disclosed
    c3 = bool(np.isfinite(pre_excess) and np.isfinite(sigma) and pre_excess > -sigma * np.sqrt(PRE_WIN))
    c5 = bool(np.isfinite(retrace) and retrace < 0.5)
    fresh = 0 <= age <= MAX_AGE
    return {"c2_z": c2z, "c2_no_disclosure": c2d, "c3_not_already_falling": c3, "c5_retrace_below_half": c5, "within_63d": fresh,
            "eligible": bool(c2z and c2d and c3 and c5 and fresh)}


def window_rows(t: int, asof: int, n: int, win: int = DISC_WIN) -> tuple[int, int]:
    """開示を見る行の範囲 [t−win, min(t+win, asof, n−1)]。"""
    return max(t - win, 0), min(t + win, asof, n - 1)


def episode_diffs(rows: list[dict]) -> dict:
    """採点済みの行 → 局面ごとの（銘柄の超過 − 比べる相手の平均）の平均 → 局面にわたる平均。"""
    by = {}
    for r in rows:
        if r.get("diff") is not None and np.isfinite(r["diff"]):
            by.setdefault(r["episode"], []).append(r["diff"])
    per = [float(np.mean(v)) for v in by.values()]
    n = len(per)
    return {"episodes": n, "mean_over_episodes": round(float(np.mean(per)), 5) if per else None,
            "positive_episodes": int(sum(x > 0 for x in per)),
            "conclusion": f"{MIN_EPISODES} 局面未満。結論を出さない" if n < MIN_EPISODES else f"{MIN_EPISODES} 局面以上（それでも、小さな標本）"}


# ---------------- 読み込み ----------------
class Ctx:
    def __init__(self, root: Path):
        self.root = root
        self.dates, self.C, px, va, _ = md.load()
        self.codes = np.array(px.columns)
        self.P = px.to_numpy(float)
        self.V = va.to_numpy(float)
        with np.errstate(divide="ignore", invalid="ignore"):
            self.R = np.vstack([np.full((1, self.P.shape[1]), np.nan), self.P[1:] / self.P[:-1] - 1])
        self.rets = np.r_[np.nan, self.C[1:] / self.C[:-1] - 1]
        f = pd.read_parquet(root / "data" / "jquants" / "processed" / "fins_summary.parquet", columns=["DiscDate", "Code"])
        f["Code"] = f["Code"].astype(str)
        f["row"] = self.dates.searchsorted(pd.DatetimeIndex(pd.to_datetime(f["DiscDate"])), side="left")
        self.disc = f[["Code", "row"]]
        self.ledger = AppendOnlyLedger(root / "data" / "jquants" / "ledger" / "watchlist.jsonl")

    def row_of(self, asof: str | None) -> int:
        if not asof:
            return len(self.dates) - 1
        r = int(self.dates.searchsorted(pd.Timestamp(asof), side="left"))
        if r >= len(self.dates) or self.dates[r] != pd.Timestamp(asof):
            raise SystemExit(f"{asof} は、TOPIX の営業日ではない")
        return r

    def disclosed_codes(self, t: int, asof: int) -> set:
        lo, hi = window_rows(t, asof, len(self.dates))
        d = self.disc
        return set(d.loc[(d.row >= lo) & (d.row <= hi), "Code"])


def norm_code(c: str) -> str:
    return c if len(c) == 5 else c + "0"


def assess(cx: Ctx, code: str, asof: int) -> dict:
    code = norm_code(code)
    if code not in set(cx.codes):
        return {"error": f"{code} は、価格の表にない"}
    ep = latest_episode(cx.rets, asof)
    if ep is None:
        return {"code": code, "error": "基準日までに、TOPIX −3% 以下の下落日がない"}
    t = ep["t"]
    j = int(np.where(cx.codes == code)[0][0])
    sd = md.stock_day(t, cx.P, cx.V, cx.R, cx.C, cx.rets)
    beta, sigma, z = float(sd["beta"][j]), float(sd["sigma"][j]), float(sd["z"][j])
    pre = (float(md.adj_excess(cx.P[t - 1 - PRE_WIN:t - PRE_WIN, j], cx.P[t - 1:t, j], np.array([beta]), cx.C[t - 1 - PRE_WIN], cx.C[t - 1])[0])
           if t - 1 - PRE_WIN >= 0 else float("nan"))
    k = asof - t
    retrace = md.recovery_fraction(cx.C, t, k) if k > 0 else 0.0
    j5 = judge(z, code in cx.disclosed_codes(t, asof), pre, sigma, retrace, k)
    return {"code": code, "asof": str(cx.dates[asof].date()), "episode_start": str(cx.dates[t].date()), "episode_days": len(ep["days"]), "deep": ep["deep"],
            "age_days": k, "beta": round(beta, 3), "sigma": round(sigma, 4), "z": round(z, 2), "pre_excess_21d": round(pre, 4),
            "pre_threshold": round(-sigma * float(np.sqrt(PRE_WIN)), 4), "market_retrace": round(retrace, 3), "in_liquid_universe": bool(sd["elig"][j]), **j5}


# ---------------- 台帳 ----------------
def record(cx: Ctx, code: str, asof_s: str | None, view: str, check: str, exit_: str, note: str) -> dict:
    asof = cx.row_of(asof_s)
    a = assess(cx, code, asof)
    if "error" in a:
        return a
    if not a["in_liquid_universe"]:
        return {**a, "recorded": False, "reason": "売買代金 60 日平均が 5 億円未満（または β が出ない）。比べる相手が作れない"}
    if not a["eligible"]:
        return {**a, "recorded": False, "reason": "基準 2・3・5 のどれかを満たさない。通常の観察は、watchlist.py（premise_failed の注記）で"}
    row = cx.ledger.append_event("drop_add", {k: a[k] for k in ("code", "asof", "episode_start", "episode_days", "deep", "age_days", "beta", "sigma", "z", "pre_excess_21d",
                                                               "market_retrace")} | {"view": view, "check_when": check, "exit_if": exit_, "note": note})
    return {**a, "recorded": True, "seq": row.get("seq"), "ledger": cx.ledger.verify()}


def score(cx: Ctx) -> dict:
    rows = cx.ledger._rows()
    done = {(r["payload"]["add_seq"], r["payload"]["h"]) for r in rows if r["type"] == "drop_outcome"}
    n = len(cx.dates)
    new = {h: 0 for h in HORIZONS}
    pending = 0
    for r in (x for x in rows if x["type"] == "drop_add"):
        p = r["payload"]
        a = int(cx.dates.searchsorted(pd.Timestamp(p["asof"]), side="left"))
        t = int(cx.dates.searchsorted(pd.Timestamp(p["episode_start"]), side="left"))
        j = int(np.where(cx.codes == p["code"])[0][0])
        for h in HORIZONS:
            if (r["seq"], h) in done:
                continue
            e = a + 1 + h
            if e >= n:
                pending += 1
                continue
            s0, s1 = a + 1, e
            ex = float(md.adj_excess(cx.P[s0:s0 + 1, j], cx.P[s1:s1 + 1, j], np.array([p["beta"]]), cx.C[s0], cx.C[s1])[0])
            sd = md.stock_day(t, cx.P, cx.V, cx.R, cx.C, cx.rets)
            discl = cx.disclosed_codes(t, min(a + 1 + h, n - 1))
            peer = sd["elig"] & (sd["bin"] == 2) & ~np.isin(cx.codes, list(discl))
            pe = md.adj_excess(cx.P[s0], cx.P[s1], sd["beta"], cx.C[s0], cx.C[s1])[peer]
            pe = pe[np.isfinite(pe)]
            base = {"add_seq": r["seq"], "h": h, "code": p["code"], "episode": p["episode_start"]}
            if not np.isfinite(ex) or len(pe) < 20:
                cx.ledger.append_event("drop_outcome", {**base, "status": "no_data", "peers": int(len(pe))})
                continue
            pm = float(pe.mean())
            cx.ledger.append_event("drop_outcome", {**base, "status": "scored", "excess": round(ex, 5), "peer_mean": round(pm, 5), "peers": int(len(pe)),
                                                    "diff": round(ex - pm, 5), "buy": str(cx.dates[s0].date()), "sell": str(cx.dates[s1].date())})
            new[h] += 1
    return {"scored_new": new, "pending": pending, "ledger": cx.ledger.verify()}


def summary(root: Path) -> dict:
    led = AppendOnlyLedger(root / "data" / "jquants" / "ledger" / "watchlist.jsonl")
    rows = led._rows()
    out = [r["payload"] for r in rows if r["type"] == "drop_outcome" and r["payload"].get("status") == "scored"]
    res = {"recorded": sum(r["type"] == "drop_add" for r in rows), "by_horizon": {}}
    for h in HORIZONS:
        sel = [o for o in out if o["h"] == h]
        res["by_horizon"][h] = {"stocks": len(sel), "mean_diff": round(float(np.mean([o["diff"] for o in sel])), 5) if sel else None, **episode_diffs(sel)}
    res["ledger"] = led.verify()
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["check", "record", "score", "summary"])
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--code")
    ap.add_argument("--asof")
    ap.add_argument("--view", default="戻る", choices=["戻る", "戻らない"])
    ap.add_argument("--check", default="")
    ap.add_argument("--exit", default="")
    ap.add_argument("--note", default="")
    a = ap.parse_args()
    root = Path(a.root)
    if a.cmd == "summary":
        res = summary(root)
    else:
        cx = Ctx(root)
        if a.cmd == "score":
            res = score(cx)
        else:
            if not a.code:
                sys.exit("--code が必要")
            res = assess(cx, a.code, cx.row_of(a.asof)) if a.cmd == "check" else record(cx, a.code, a.asof, a.view, a.check, a.exit, a.note)
    print(json.dumps(res, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
