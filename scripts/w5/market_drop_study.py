"""市場全体の大幅下落の後（記述。発見期間のみ）。仕様は docs/w5_protocol.md「市場全体の大幅下落の後」。検定ではない。台帳には書かない。ローカル PC で実行。出力は集計のみ。

  PYTHONIOENCODING=utf-8 python scripts/w5/market_drop_study.py

解釈した点（プロトコルに明記がないので、ここで決めた）:
- 営業日の暦は TOPIX の日付。銘柄の日次リターンは調整後終値（adj_close）の前日比（前日か当日が欠けたら欠損）。
- 局面: 下落日を並べ、直前の下落日から 21 営業日以内なら同じ局面（鎖状）。−3% と −4% は、それぞれ別に局面を作る。
- β: t−1 までの 250 営業日（下落日 d について、行 d−250〜d−1）の、銘柄リターン = 切片 + β × TOPIX で回帰（有効な 120 日以上）。σ は残差の標準偏差（自由度 n−2）。
  下落日の e = 銘柄 − β × TOPIX（切片は引かない、プロトコルの式どおり）。
- 対象: d−1 までの 60 営業日の売買代金の平均（欠損は 0）が 5 億円以上、かつ、d の銘柄リターンが有効、かつ β が出る。市場区分・普通株の絞りは、かけていない（プロトコルは売買代金だけ）。
- 発見期間: 局面の起点 t について、行 t+64（= t+1+63）が存在し、その日付が 2022-04-04 より前。
- 「その後」の超過は、t+1 の終値から t+1+h の終値まで。銘柄のリターン − β × TOPIX のリターン。β は t−1 までの値。
- 「ベータなしの単純な超過が −2% 以上」は、銘柄 − TOPIX ≥ −0.02。「z > −1」と食い違う = 片方だけ満たす。
- T1 の z = 前日までの 60 日の TOPIX 日次リターンの標準偏差（自由度 1）で割った当日のリターン。最高値は d−59〜d の終値。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
PROC = ROOT / "data" / "jquants" / "processed"
OUT = ROOT / "data" / "jquants" / "results" / "market_drop"

DISCOVERY_END = pd.Timestamp("2022-04-04")      # これ以降は確認期間
GAP = 21
BETA_WIN, BETA_MIN = 250, 120
VA_WIN, VA_MIN = 60, 5e8
HORIZONS = (5, 21, 63)
BINS = ("z<=-2", "-2<z<=-1", "-1<z<1", "z>=1")
T3_CODES = ["58020", "45920", "45930", "47550", "72030", "69960"]
T3_DATE = pd.Timestamp("2026-11-06")
T3_FWD_FROM = pd.Timestamp("2026-11-06")


# ---------------- 中心の関数（純関数。テスト対象） ----------------
def episode_ids(idx, gap: int = GAP) -> list[int]:
    """下落日の行番号（昇順）→ 局面の番号（1 から）。直前の下落日から gap 以内なら同じ局面。"""
    out, cur, prev = [], 0, None
    for i in idx:
        if prev is None or i - prev > gap:
            cur += 1
        out.append(cur)
        prev = i
    return out


def beta_sigma(r: np.ndarray, m: np.ndarray, min_obs: int = BETA_MIN):
    """r: (T, N) 銘柄の日次リターン（欠損 NaN）、m: (T,) TOPIX。切片付き OLS の β と残差の標準偏差（自由度 n−2）。n < min_obs は NaN。"""
    v = np.isfinite(r)
    n = v.sum(0).astype(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        mx = (v * m[:, None]).sum(0) / n
        r0 = np.where(v, r, 0.0)
        my = r0.sum(0) / n
        dx = np.where(v, m[:, None] - mx, 0.0)
        dy = np.where(v, r - my, 0.0)
        sxx, sxy, syy = (dx * dx).sum(0), (dx * dy).sum(0), (dy * dy).sum(0)
        beta = sxy / sxx
        ss = np.maximum(syy - beta * sxy, 0.0)
        sigma = np.sqrt(ss / (n - 2))
    bad = n < min_obs
    beta = np.where(bad, np.nan, beta)
    sigma = np.where(bad, np.nan, sigma)
    return beta, sigma, n


def classify(z: np.ndarray) -> np.ndarray:
    """z → 区分 0..3（BINS の順）。NaN は -1。"""
    out = np.full(z.shape, -1)
    ok = np.isfinite(z)
    out[ok & (z <= -2)] = 0
    out[ok & (z > -2) & (z <= -1)] = 1
    out[ok & (z > -1) & (z < 1)] = 2
    out[ok & (z >= 1)] = 3
    return out


def recovery_fraction(c: np.ndarray, t: int, k: int) -> float:
    """戻りの割合 = (C[t+k] − C[t]) ÷ (C[t−1] − C[t])。"""
    return float((c[t + k] - c[t]) / (c[t - 1] - c[t]))


def episode_summary(c: np.ndarray, t: int, horizon: int = 63) -> dict:
    """市場の局面のまとめ。戻りの割合が 0.5・1.0 に届くまでの営業日数（horizon 以内。なければ None）、
    21 営業日以内の二番底（t+1〜t+21 に C[t] を下回る終値）、t+1 の終値から 5・21・63 営業日後のリターン。"""
    reach = {}
    for lv in (0.5, 1.0):
        reach[lv] = None
        for k in range(1, horizon + 1):
            if recovery_fraction(c, t, k) >= lv:
                reach[lv] = k
                break
    second = bool((c[t + 1:t + 22] < c[t]).any())
    fwd = {h: float(c[t + 1 + h] / c[t + 1] - 1) for h in HORIZONS}
    return {"days_to_0.5": reach[0.5], "days_to_1.0": reach[1.0], "second_bottom_21d": second,
            **{f"topix_fwd_{h}": fwd[h] for h in HORIZONS}}


def adj_excess(p0: np.ndarray, p1: np.ndarray, beta: np.ndarray, m0: float, m1: float) -> np.ndarray:
    """ベータ調整後の超過 = 銘柄のリターン − β × TOPIX のリターン。"""
    return (p1 / p0 - 1) - beta * (m1 / m0 - 1)


def episode_bin_means(excess: np.ndarray, bins: np.ndarray) -> list[dict]:
    """1 局面の、区分ごとの超過の平均と銘柄数。"""
    out = []
    for b in range(4):
        sel = (bins == b) & np.isfinite(excess)
        out.append({"n": int(sel.sum()), "mean": float(excess[sel].mean()) if sel.any() else None})
    return out


def across_episodes(per_episode: list[dict]) -> dict:
    """局面ごとの平均（None は除く）の、局面にわたる平均・局面の数・正の局面の数。"""
    v = [e["mean"] for e in per_episode if e["mean"] is not None]
    return {"mean_over_episodes": float(np.mean(v)) if v else None, "episodes": len(v), "positive_episodes": int(sum(x > 0 for x in v))}


# ---------------- 補助 ----------------
def q(a, ps=(5, 25, 50, 75, 95)):
    a = np.asarray(a, float)
    a = a[np.isfinite(a)]
    return {f"p{p}": (round(float(np.percentile(a, p)), 5) if len(a) else None) for p in ps}


def rr(x, n=5):
    return None if x is None or not np.isfinite(x) else round(float(x), n)


def load():
    tp = pd.read_parquet(PROC / "topix_daily.parquet", columns=["date", "close"]).sort_values("date").drop_duplicates("date")
    dates = pd.DatetimeIndex(tp["date"])
    pr = pd.read_parquet(PROC / "prices_daily.parquet", columns=["date", "code", "adj_close", "turnover"])
    pr["code"] = pr["code"].astype(str)
    in_cal = pr["date"].isin(dates)
    n_off = int((~in_cal).sum())
    pr = pr[in_cal]
    px = pr.pivot_table(index="date", columns="code", values="adj_close", aggfunc="last").reindex(dates)
    va = pr.pivot_table(index="date", columns="code", values="turnover", aggfunc="last").reindex(dates)
    del pr
    return dates, tp["close"].to_numpy(float), px, va, n_off


def stock_day(d, P, V, R, M, rets):
    """下落日 d（行）の銘柄ごとの β・σ・e・z・対象。"""
    lo = d - BETA_WIN
    beta, sigma, n = beta_sigma(R[lo:d], rets[lo:d]) if lo >= 0 else (np.full(R.shape[1], np.nan),) * 3
    va60 = np.nan_to_num(V[d - VA_WIN:d]).mean(0) if d - VA_WIN >= 0 else np.full(R.shape[1], np.nan)
    rd = R[d]
    elig = np.isfinite(rd) & np.isfinite(beta) & np.isfinite(sigma) & (sigma > 0) & (va60 >= VA_MIN)
    e = rd - beta * rets[d]
    z = e / sigma
    return {"beta": beta, "sigma": sigma, "ret": rd, "e": e, "z": z, "elig": elig, "bin": classify(z), "va60": va60}


def pool(days, SD, mret, label_filter):
    """下落日の集合 → 銘柄日の集計（T2）。"""
    B, S, Z, X, K = [], [], [], [], []
    for d in days:
        s = SD[d]
        k = s["elig"]
        B.append(s["beta"][k]); S.append(s["sigma"][k]); Z.append(s["z"][k]); X.append(s["ret"][k] - mret[d]); K.append(s["bin"][k])
    if not B:
        return {"stock_days": 0}
    B, S, Z, X, K = map(np.concatenate, (B, S, Z, X, K))
    n = len(Z)
    a = X >= -0.02
    b = Z > -1
    return {"down_days": len(days), "stock_days": int(n), "beta_q": q(B), "sigma_q": q(S), "z_q": q(Z),
            "bin_share": {BINS[i]: rr((K == i).mean(), 4) for i in range(4)},
            "simple_excess_ge_-2pct_share": rr(a.mean(), 4), "z_gt_-1_share": rr(b.mean(), 4),
            "disagree_share_total": rr((a != b).mean(), 4),
            "only_simple_excess_ok_share": rr((a & ~b).mean(), 4), "only_z_gt_-1_share": rr((b & ~a).mean(), 4),
            "both_share": rr((a & b).mean(), 4), "neither_share": rr((~a & ~b).mean(), 4)}


def main():
    dates, C, px, va, n_off = load()
    nD = len(dates)
    codes = np.array(px.columns)
    P = px.to_numpy(float)
    V = va.to_numpy(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        R = np.vstack([np.full((1, P.shape[1]), np.nan), P[1:] / P[:-1] - 1])
    rets = np.r_[np.nan, C[1:] / C[:-1] - 1]
    out = {"meta": {"topix_days": nD, "first": str(dates[0].date()), "last": str(dates[-1].date()), "codes": len(codes), "price_rows_off_calendar": n_off,
                    "universe_filter": "turnover60>=5e8 only (no market/common-stock filter)"}}
    disc_ok = lambda t: (t + 64 < nD) and (dates[t + 64] < DISCOVERY_END)  # noqa: E731

    # ---- 下落日と局面
    th = {}
    for name, lv in (("m3", -0.03), ("m4", -0.04)):
        idx = [i for i in range(1, nD) if rets[i] <= lv]
        ids = episode_ids(idx)
        th[name] = {"idx": idx, "ids": ids}
    out["check"] = {"m3_days": len(th["m3"]["idx"]), "m3_episodes": max(th["m3"]["ids"]), "m4_days": len(th["m4"]["idx"]), "m4_episodes": max(th["m4"]["ids"]),
                    "expected": {"m3_days": 28, "m3_episodes": 11, "m4_days": 9, "m4_episodes": 7}}
    t_2026 = int(np.where(dates == T3_DATE)[0][0])
    out["check"]["2026-11-06_ret"] = rr(rets[t_2026], 5)

    # ---- T1
    idx3, ids3 = th["m3"]["idx"], th["m3"]["ids"]
    starts = {}
    for d, e in zip(idx3, ids3):
        starts.setdefault(e, d)
    idx4set = set(th["m4"]["idx"])
    rows = []
    for d, e in zip(idx3, ids3):
        sd = np.nanstd(rets[d - 60:d], ddof=1) if d >= 61 else np.nan
        rows.append({"date": str(dates[d].date()), "ret": rr(rets[d], 5), "episode": e, "episode_start": d == starts[e],
                     "z_vs_60d_sd": rr(rets[d] / sd, 3), "ret_5d": rr(C[d] / C[d - 5] - 1, 5) if d >= 5 else None,
                     "dd_from_60d_high": rr(C[d] / C[max(0, d - 59):d + 1].max() - 1, 5), "is_m4": d in idx4set})
    eps = []
    for e, t in starts.items():
        members = [d for d, ee in zip(idx3, ids3) if ee == e]
        eps.append({"episode": e, "start": str(dates[t].date()), "down_days_m3": len(members), "contains_m4": any(d in idx4set for d in members),
                    "discovery": bool(disc_ok(t))})
    eps4 = []
    for e in range(1, max(th["m4"]["ids"]) + 1):
        mem = [d for d, ee in zip(th["m4"]["idx"], th["m4"]["ids"]) if ee == e]
        eps4.append({"episode_m4": e, "start": str(dates[mem[0]].date()), "down_days_m4": len(mem), "discovery": bool(disc_ok(mem[0]))})
    out["T1"] = {"down_days_m3": rows, "episodes_m3": eps, "episodes_m4_separate": eps4}

    # ---- T2
    SD = {d: stock_day(d, P, V, R, C, rets) for d in sorted(set(idx3) | set(th["m4"]["idx"]) | {t_2026})}
    out["T2"] = {"m3_all": pool(idx3, SD, rets, None), "m4_all": pool(th["m4"]["idx"], SD, rets, None), "2026-11-06": pool([t_2026], SD, rets, None)}

    # ---- T3（2026-11-06 の 6 銘柄。この日以降の「その後」を出してよいのは、この 6 銘柄だけ）
    last = nD - 1
    s = SD[t_2026]
    fins = pd.read_parquet(PROC / "fins_summary.parquet", columns=["DiscDate", "Code", "DocType", "CurPerType"])
    fins["Code"] = fins["Code"].astype(str)
    out["meta"]["fins_code_len_counts"] = {str(k): int(v) for k, v in fins["Code"].str.len().value_counts().items()}
    t3 = {}
    win = dates[max(0, t_2026 - 5):t_2026 + 6]
    for cd in T3_CODES:
        j = int(np.where(codes == cd)[0][0]) if cd in codes else None
        if j is None:
            t3[cd] = {"error": "code not found"}
            continue
        be = s["beta"][j]
        p, m = P[:, j], C
        f = fins[(fins["Code"] == cd) & fins["DiscDate"].isin(win)]
        t3[cd] = {"beta": rr(be, 4), "sigma_daily": rr(s["sigma"][j], 5), "ret_t": rr(s["ret"][j], 5), "e": rr(s["e"][j], 5), "z": rr(s["z"][j], 3),
                  "bin": BINS[s["bin"][j]] if s["bin"][j] >= 0 else None,
                  "adj_excess_t-21..t-1": rr(adj_excess(p[t_2026 - 22], p[t_2026 - 1], be, m[t_2026 - 22], m[t_2026 - 1]), 5),
                  "adj_excess_t": rr(adj_excess(p[t_2026 - 1], p[t_2026], be, m[t_2026 - 1], m[t_2026]), 5),
                  "adj_excess_t+1..last": rr(adj_excess(p[t_2026], p[last], be, m[t_2026], m[last]), 5),
                  "recovery_stock_last": rr((p[last] - p[t_2026]) / (p[t_2026 - 1] - p[t_2026]), 4),
                  "recovery_topix_last": rr((m[last] - m[t_2026]) / (m[t_2026 - 1] - m[t_2026]), 4),
                  "last_close_above_t_close": bool(p[last] > p[t_2026]),
                  "disclosures_within_5d": [{"date": str(r.DiscDate.date()), "doc_type": r.DocType, "per_type": r.CurPerType} for r in f.itertuples()],
                  "eligible_5e8": bool(s["elig"][j]), "va60_yen": rr(s["va60"][j], 0)}
    out["T3"] = {"t": str(dates[t_2026].date()), "last": str(dates[last].date()), "rows_after_t": last - t_2026, "stocks": t3}

    # ---- T4（発見期間の局面だけ）
    disc_eps = [(e, starts[e]) for e in starts if disc_ok(starts[e])]
    m4_eps = {e for e, t in disc_eps if any(ee == e and d in idx4set for d, ee in zip(idx3, ids3))}
    mk = []
    for e, t in disc_eps:
        r = episode_summary(C, t)
        r.update({"episode": e, "start": str(dates[t].date()), "contains_m4": e in m4_eps})
        mk.append(r)
    out["T4"] = {"discovery_episodes_m3": len(disc_eps), "discovery_episodes_m3_with_m4": len(m4_eps), "market": mk}

    def agg(sel):
        sub = [r for r in mk if sel(r)]
        out_ = {"episodes": len(sub)}
        for lv in ("0.5", "1.0"):
            v = [r[f"days_to_{lv}"] for r in sub]
            hit = [x for x in v if x is not None]
            out_[f"reached_{lv}_within_63"] = len(hit)
            out_[f"median_days_{lv}_among_reached"] = float(np.median(hit)) if hit else None
        out_["second_bottom_episodes"] = int(sum(r["second_bottom_21d"] for r in sub))
        for h in HORIZONS:
            v = [r[f"topix_fwd_{h}"] for r in sub]
            out_[f"topix_fwd_{h}"] = {"mean": rr(np.mean(v)) if v else None, "positive": int(sum(x > 0 for x in v)), "n": len(v)}
        return out_
    out["T4"]["market_summary_m3"] = agg(lambda r: True)
    out["T4"]["market_summary_m3_with_m4"] = agg(lambda r: r["contains_m4"])

    stk = {}
    for label, sel in (("m3", lambda e: True), ("m3_with_m4", lambda e: e in m4_eps)):
        res = {}
        for h in HORIZONS:
            per_bin = [[] for _ in range(4)]
            detail = []
            for e, t in disc_eps:
                if not sel(e):
                    continue
                assert disc_ok(t)                      # 確認期間の「その後」は計算しない
                s_ = SD[t]
                k = s_["elig"]
                ex = adj_excess(P[t + 1], P[t + 1 + h], s_["beta"], C[t + 1], C[t + 1 + h])
                ex = np.where(k, ex, np.nan)
                bm = episode_bin_means(ex, s_["bin"])
                detail.append({"episode": e, "start": str(dates[t].date()), "bins": [{"n": b["n"], "mean": rr(b["mean"])} for b in bm]})
                for b in range(4):
                    per_bin[b].append(bm[b])
            res[f"h{h}"] = {"by_bin": {BINS[b]: {k_: rr(v, 5) if isinstance(v, float) else v for k_, v in across_episodes(per_bin[b]).items()} for b in range(4)},
                            "per_episode": detail}
        stk[label] = res
    out["T4"]["stocks"] = stk

    OUT.mkdir(parents=True, exist_ok=True)
    txt = json.dumps(out, ensure_ascii=False, indent=1)
    (OUT / "summary.json").write_text(txt, encoding="utf-8")
    print(txt)


if __name__ == "__main__":
    main()
