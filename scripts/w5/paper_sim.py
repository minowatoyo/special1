"""ペーパートレードの約定と損益の模擬（3 人格 + 比較 2）。仕様は docs/w5_protocol.md「ペーパートレード」。
台帳（paper.jsonl・forward.jsonl・forward_s2.jsonl）と、J-Quants の価格だけから、毎回、最初から計算し直す（再現できる）。

  python scripts/w5/paper_sim.py summary [--trial] [--start 2026-12-01]

約定: 指定日（その日が休みなら、次の営業日）の始値。買いは、ストップ高で寄った（始値 ＝ 高値）・始値がないとき、約定しない。
売りは、ストップ安で寄った・始値がないとき、次の営業日に繰り延べる。片道 15 bps。TOPIX 買い持ちは、往復 0.2%（片道 0.1%）。
評価は、調整後終値（分割をまたいでも、株数 × 買いの未調整始値 × 調整後終値の比）。画面とファイルには、集計だけを出す。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "07_reference_code"))
sys.path.insert(0, str(ROOT / "scripts" / "jquants"))
sys.path.insert(0, str(Path(__file__).parent))
from forecastlib.ledger import AppendOnlyLedger  # noqa: E402
from selectlib import deepdive, seasonal  # noqa: E402

CAPITAL = 3_000_000
BPS = 15.0
TOPIX_ONE_WAY = 0.001
LOT = 100
START = "2026-12-03"
HORIZONS = (21, 63, 126)
MIN_N = 12
MACHINE = {"every": 21, "top": 40, "max_names": 10, "max_stale_days": 5}
DIVIDEND = {"top_share": 0.2, "tier": 1, "max_names": 5, "window_share": 0.5}


def _yen(x: float) -> int:
    return int(math.floor(x + 0.5))


def counted(row: dict, exec_date: str) -> bool:
    """判断の行が数えられるか: 台帳に書いた時刻（UTC）が、実行する日の始値より前（実行する日の 0 時 UTC ＝ 9 時 JST より前）。"""
    utc = row.get("utc")
    return bool(utc) and utc < f"{exec_date}T00:00:00Z"


def can_buy(P, t: int, j: int) -> bool:
    o, a = P.raw_open[t, j], P.adj_open[t, j]
    if not (np.isfinite(o) and np.isfinite(a)) or o <= 0:
        return False
    return not (P.limit_up[t, j] and a >= P.adj_high[t, j] * (1 - 1e-9))        # ストップ高で寄った


def can_sell(P, t: int, j: int) -> bool:
    o, a = P.raw_open[t, j], P.adj_open[t, j]
    if not (np.isfinite(o) and np.isfinite(a)) or o <= 0:
        return False
    return not (P.limit_down[t, j] and a <= P.adj_low[t, j] * (1 + 1e-9))        # ストップ安で寄った


def position_at(P, va60, t: int, j: int, capital: float = CAPITAL) -> dict:
    """t の引け後の建玉の計算（deep_dive と同じ: 未調整終値、直近の 21 日リターン、売買代金 60 日平均）。"""
    c = P.adj_close[max(t - 771, 0):t + 1, j]
    r21 = c[21:] / c[:-21] - 1.0 if len(c) > 21 else np.array([])
    return deepdive.position_size(float(P.raw_close[t, j]), r21, float(va60[t, j]), capital=capital)


class Book:
    """1 人格の口座。lots: 銘柄ごとの買いの束（先入れ先出しで売る）。"""

    def __init__(self, name: str, cash: float = CAPITAL):
        self.name, self.cash = name, int(cash)
        self.lots: dict = {}
        self.trades: list = []
        self.n = {"buy": 0, "sell": 0, "no_fill": 0, "no_cash": 0, "sell_delayed_days": 0, "unaffordable": 0}
        self.cost = 0
        self.equity: list = []

    def held(self, code: str) -> int:
        return sum(l["shares"] for l in self.lots.get(code, []))

    def buy(self, P, ci, t: int, code: str, shares: int, tag=None) -> bool:
        j = ci.get(code)
        if j is None or shares <= 0 or not can_buy(P, t, j):
            self.n["no_fill"] += 1
            return False
        notional = _yen(shares * P.raw_open[t, j])
        cost = _yen(notional * BPS / 1e4)
        if notional + cost > self.cash:
            self.n["no_cash"] += 1
            return False
        self.cash -= notional + cost
        self.cost += cost
        self.lots.setdefault(code, []).append({"shares": shares, "raw": float(P.raw_open[t, j]), "adj": float(P.adj_open[t, j]), "t": t, "tag": tag})
        self.trades.append({"t": t, "side": "buy", "code": code, "shares": shares, "notional": notional, "cost": cost, "tag": tag})
        self.n["buy"] += 1
        return True

    def sell(self, P, ci, t: int, code: str, shares: int | None = None) -> bool:
        """shares=None は全部。約定できなければ False（呼ぶ側が、次の営業日に繰り延べる）。"""
        j = ci.get(code)
        if j is None or code not in self.lots:
            return True
        if not can_sell(P, t, j):
            return False
        left = self.held(code) if shares is None else min(shares, self.held(code))
        while left > 0 and self.lots.get(code):
            l = self.lots[code][0]
            q = min(left, l["shares"])
            proceeds = _yen(q * l["raw"] * P.adj_open[t, j] / l["adj"])
            cost = _yen(proceeds * BPS / 1e4)
            self.cash += proceeds - cost
            self.cost += cost
            self.trades.append({"t": t, "side": "sell", "code": code, "shares": q, "notional": proceeds, "cost": cost, "tag": l["tag"], "t_buy": l["t"]})
            self.n["sell"] += 1
            l["shares"] -= q
            left -= q
            if l["shares"] == 0:
                self.lots[code].pop(0)
        if not self.lots[code]:
            del self.lots[code]
        return True

    def value(self, P, ci, t: int) -> float:
        v = float(self.cash)
        for code, ls in self.lots.items():
            j = ci[code]
            col = P.adj_close[:t + 1, j]
            fin = np.flatnonzero(np.isfinite(col))
            px = col[fin[-1]] if len(fin) else np.nan
            for l in ls:
                v += l["shares"] * l["raw"] * (px / l["adj"]) if np.isfinite(px) else l["shares"] * l["raw"]
        return v


def _try_buy(book: "Book", P, ci, t: int, code: str, shares: int, tag=None) -> str:
    """買って、結果の言葉を返す（判断の経過の記録用）。"""
    nf, nc = book.n["no_fill"], book.n["no_cash"]
    if book.buy(P, ci, t, code, shares, tag=tag):
        return "買った"
    if book.n["no_cash"] > nc:
        return "現金不足"
    return "約定しない（ストップ高で寄った・始値なし）" if book.n["no_fill"] > nf else "買えない"


def _idx_on_or_after(P, date: str) -> int | None:
    k = int(np.searchsorted(P.dates.values, pd.Timestamp(date).to_datetime64(), side="left"))
    return k if k < len(P.dates) else None


def _rows(path: Path) -> list:
    return AppendOnlyLedger(path)._rows() if path.exists() else []


def ai_decisions(rows: list) -> dict:
    """数える判断（valid かつ、実行する日の始値より前に記録）と、数えない件数。"""
    use, late, invalid = [], 0, 0
    for r in rows:
        if r["type"] != "paper_decision" or r["payload"]["action"] not in ("買い", "売り"):
            continue
        p = r["payload"]
        if not p["valid"]:
            invalid += 1
        elif not counted(r, p["exec_date"]):
            late += 1
        else:
            use.append({**p, "seq": r["seq"]})
    return {"use": use, "late": late, "invalid": invalid}


def run(P, root: Path, trial: bool = False, start: str = START, upto: int | None = None) -> dict:
    ci = {c: j for j, c in enumerate(P.codes)}
    T = len(P.dates) - 1 if upto is None else upto
    t0 = _idx_on_or_after(P, start)
    led = root / ("results/paper_trial/paper_trial.jsonl" if trial else "ledger/paper.jsonl")
    prow = _rows(led)
    draws = {r["payload"]["asof"]: r["payload"] for r in prow if r["type"] == "paper_draw"}
    dec = ai_decisions(prow)
    va60 = P.va60()
    books = {k: Book(k) for k in ("ai", "random", "machine", "dividend")}
    topix = {"units": 0.0, "cash": float(CAPITAL), "equity": []}
    out = {"start": start, "asof": str(P.dates[min(T, len(P.dates) - 1)].date()), "trial": trial}
    if t0 is None or t0 > T:
        out["note"] = "開始日より後のデータが、まだない"
        out["ai_decisions"] = {"counted": len(dec["use"]), "late": dec["late"], "invalid": dec["invalid"]}
        return out
    # --- 予定表（日付の位置ごと） ---
    sched: dict = {}
    for d in dec["use"]:
        k = _idx_on_or_after(P, d["exec_date"])
        if k is not None and k >= t0:
            sched.setdefault(k, []).append(("ai", d))
    # 機械: 21 営業日ごとの判断日（開始日の前営業日の引け後が最初）
    sel = [r["payload"] for r in _rows(root / "ledger" / "forward.jsonl") if r["type"] == "selection" and r["payload"].get("model") == "SEL-C1"]
    m_log = []
    trace = {"machine": [], "dividend": []}
    for td in range(t0 - 1, T, MACHINE["every"]):
        sched.setdefault(td + 1, []).append(("machine_sell", None))
        ok = [s for s in sel if pd.Timestamp(s["asof"]) <= P.dates[td] and pd.Timestamp(s["asof"]) >= P.dates[max(td - MACHINE["max_stale_days"], 0)]]
        if not ok:
            m_log.append({"decision": str(P.dates[td].date()), "status": "no_selection"})
            trace["machine"].append({"decision": str(P.dates[td].date()), "selection_asof": None, "bought": 0, "steps": [], "note": "判断日の前 5 営業日以内に、前向きの記録がない → この窓は現金"})
            continue
        s = max(ok, key=lambda x: x["asof"])
        order = [c for c, _ in sorted(s["scores"], key=lambda x: -x[1])][:MACHINE["top"]]
        sched[td + 1].append(("machine_buy", {"td": td, "order": order, "sel_asof": s["asof"]}))
    # 配当: S2 の記録（権利月ごと。買いの予定日より前の、最新の記録）
    s2 = [r["payload"] for r in _rows(root / "ledger" / "forward_s2.jsonl") if r["type"] == "s2_record"]
    months = seasonal.months(P)
    mpos = {str(p): i for i, p in enumerate(months["period"])}
    d_log = []
    for ym in sorted({r["rights_month"] for r in s2}):
        recs = [r for r in s2 if r["rights_month"] == ym]
        e = _idx_on_or_after(P, recs[-1]["est_entry_day"])
        if e is None or e < t0 or e > T:
            continue
        ok = [r for r in recs if pd.Timestamp(r["asof"]) < P.dates[e]]
        if not ok:
            d_log.append({"rights_month": ym, "status": "no_forward_record"})
            trace["dividend"].append({"rights_month": ym, "bought": 0, "steps": [], "note": "買いの日より前の、前向きの記録がない"})
            continue
        r = ok[-1]
        i = mpos.get(ym)
        month_done = i is not None and i < len(months["last"]) - 1
        if month_done:
            lag = 2 if P.dates[months["last"][i]] >= seasonal.T2_START else 3
            L = months["last"][i] - lag
        else:
            L = _idx_on_or_after(P, r["est_last_day_with_rights"])                # 月が終わるまでは、目安の日（祝日を無視）
        sched.setdefault(e, []).append(("div_buy", {"r": r, "L": L, "ym": ym}))
    # --- 日ごとに進める ---
    pending_sells: dict = {}                                                     # (人格, 銘柄) → 残りの株数（None は全部）
    rnd_match: dict = {}                                                         # AI の判断の seq → 無作為の銘柄
    rnd_used: dict = {}
    div_exits: dict = {}
    for t in range(t0, T + 1):
        if t == t0:
            topix["units"] = CAPITAL * (1 - TOPIX_ONE_WAY) / float(P.topix["open"].iloc[t])
            topix["cash"] = 0.0
        for (who, code), sh in list(pending_sells.items()):
            if books[who].sell(P, ci, t, code, sh):
                del pending_sells[(who, code)]
            else:
                books[who].n["sell_delayed_days"] += 1
        for kind, x in sched.get(t, []):
            if kind == "machine_sell":
                for code in list(books["machine"].lots):
                    if not books["machine"].sell(P, ci, t, code):
                        pending_sells[("machine", code)] = None
            elif kind == "machine_buy":
                got = 0
                steps = []
                for rank, code in enumerate(x["order"], 1):
                    if got >= MACHINE["max_names"]:
                        steps.append({"rank": rank, "code": code, "result": "上限の銘柄数に達した（見ていない）"})
                        continue
                    j = ci.get(code)
                    if j is None:
                        steps.append({"rank": rank, "code": code, "result": "価格の表にない"})
                        continue
                    sh = position_at(P, va60, x["td"], j).get("shares", 0)
                    if sh < LOT:
                        books["machine"].n["unaffordable"] += 1
                        steps.append({"rank": rank, "code": code, "result": "100 株が予算を超える（建玉の計算で 0 株）"})
                        continue
                    res_ = _try_buy(books["machine"], P, ci, t, code, sh, tag=x["sel_asof"])
                    got += res_ == "買った"
                    steps.append({"rank": rank, "code": code, "result": res_, "shares": sh, "open": float(P.raw_open[t, j]) if np.isfinite(P.raw_open[t, j]) else None})
                m_log.append({"decision": str(P.dates[x["td"]].date()), "bought": got})
                trace["machine"].append({"decision": str(P.dates[x["td"]].date()), "exec": str(P.dates[t].date()), "selection_asof": x["sel_asof"], "bought": got, "steps": steps})
        for kind, x in sched.get(t, []):
            if kind == "ai":
                b = books["ai"]
                if x["action"] == "売り":
                    if not b.sell(P, ci, t, x["code"], x["shares"]):
                        pending_sells[("ai", x["code"])] = x["shares"]
                    if b.held(x["code"]) == 0 and x["code"] not in [k[1] for k in pending_sells if k[0] == "ai"]:
                        for sq, rc in list(rnd_match.items()):              # 対応する無作為の銘柄も、同じ日に売る
                            if rc[0] == x["code"]:
                                if not books["random"].sell(P, ci, t, rc[1]):
                                    pending_sells[("random", rc[1])] = None
                                del rnd_match[sq]
                    continue
                if b.buy(P, ci, t, x["code"], x["shares"], tag=x["seq"]):
                    dr = draws.get(x["asof"])
                    if dr and dr.get("pool"):
                        key = x["asof"]
                        if key not in rnd_used:
                            perm = np.random.default_rng(dr["random_seed"]).permutation(len(dr["pool"]))
                            rnd_used[key] = {"perm": list(perm), "pos": 0}
                        st = rnd_used[key]
                        while st["pos"] < len(st["perm"]):
                            c, sh = dr["pool"][st["perm"][st["pos"]]]
                            st["pos"] += 1
                            if books["random"].held(c):
                                continue
                            if books["random"].buy(P, ci, t, c, int(sh), tag=x["seq"]):
                                rnd_match[x["seq"]] = (x["code"], c)
                                break
            elif kind == "div_buy":
                bk = books["dividend"]
                g = x["r"]["group"]
                ys = np.array([y for _, y, _ in g])
                rk = ys.argsort().argsort() / len(ys)
                cand = sorted([(y, c) for (c, y, tr), q in zip(g, rk) if q >= 1 - DIVIDEND["top_share"] and tr == DIVIDEND["tier"]], reverse=True)
                budget = DIVIDEND["window_share"] * bk.value(P, ci, t - 1)
                got = spent = 0
                steps = []
                for y, code in cand:
                    st_ = {"code": code, "yield": round(float(y), 4)}
                    if got >= DIVIDEND["max_names"]:
                        steps.append({**st_, "result": "上限の銘柄数に達した（見ていない）"})
                        continue
                    j = ci.get(code)
                    if j is None:
                        steps.append({**st_, "result": "価格の表にない"})
                        continue
                    if bk.held(code):
                        steps.append({**st_, "result": "保有中"})
                        continue
                    sh = position_at(P, va60, t - 1, j).get("shares", 0)
                    if sh < LOT:
                        bk.n["unaffordable"] += 1
                        steps.append({**st_, "result": "100 株が予算を超える（建玉の計算で 0 株）"})
                        continue
                    if np.isfinite(P.raw_open[t, j]) and spent + sh * P.raw_open[t, j] > budget:
                        steps.append({**st_, "result": "窓の予算を超える", "shares": sh})
                        continue
                    res_ = _try_buy(bk, P, ci, t, code, sh, tag=x["ym"])
                    steps.append({**st_, "result": res_, "shares": sh, "open": float(P.raw_open[t, j]) if np.isfinite(P.raw_open[t, j]) else None})
                    if res_ == "買った":
                        got += 1
                        spent += sh * P.raw_open[t, j]
                        div_exits.setdefault(x["L"], []).append(code)
                d_log.append({"rights_month": x["ym"], "entry": str(P.dates[t].date()), "candidates": len(cand), "bought": got})
                trace["dividend"].append({"rights_month": x["ym"], "entry": str(P.dates[t].date()),
                                          "planned_sell": str(P.dates[min(x["L"], len(P.dates) - 1)].date()) if x["L"] is not None else None,
                                          "budget_yen": _yen(budget), "candidates": len(cand), "bought": got, "steps": steps})
        for code in div_exits.pop(t, []):
            if not books["dividend"].sell(P, ci, t, code):
                pending_sells[("dividend", code)] = None
        for k, b in books.items():
            b.equity.append((b.value(P, ci, t), b.cash))
        topix["equity"].append(topix["units"] * float(P.topix["close"].iloc[t]) * (1 - TOPIX_ONE_WAY))
    # --- 集計 ---
    res = {}
    for k, b in books.items():
        eq = np.array([e for e, _ in b.equity])
        cs = np.array([c for _, c in b.equity])
        res[k] = {"equity": _yen(eq[-1]), "return": round(float(eq[-1] / CAPITAL - 1), 4), "cost_yen": b.cost, **b.n,
                  "cash_share_mean": round(float(np.mean(cs / eq)), 3), "open_positions": len(b.lots), "windows": windows(P, b, T)}
    res["topix"] = {"equity": _yen(topix["equity"][-1]), "return": round(float(topix["equity"][-1] / CAPITAL - 1), 4), "cost_yen": _yen(CAPITAL * TOPIX_ONE_WAY * 2)}
    trace["machine"].sort(key=lambda m: m["decision"])                            # 「記録なし」の窓は予定の時点で、買いの窓は約定の時点で足すので、日付の順に並べ直す
    out["trace"] = trace
    out.update({"days": T - t0 + 1, "personas": res, "machine_log": m_log[-12:], "dividend_log": d_log,
                "ai_decisions": {"counted": len(dec["use"]), "late": dec["late"], "invalid": dec["invalid"]},
                "note": f"運用の成立の確認。腕の評価ではない。{MIN_N} 件未満の区分は、結論を出さない"})
    return out


def windows(P, b: Book, T: int) -> dict:
    """固定の窓: 買いの日の終値から、h 営業日後の終値までの、TOPIX 超過（売買の損益とは別）。"""
    out = {}
    tc = P.topix["close"].to_numpy(dtype=float)
    ci = {c: j for j, c in enumerate(P.codes)}
    for h in HORIZONS:
        x = []
        for tr in b.trades:
            if tr["side"] != "buy" or tr["t"] + h > T:
                continue
            j, t = ci[tr["code"]], tr["t"]
            a0, a1 = P.adj_close[t, j], P.adj_close[t + h, j]
            if np.isfinite(a0) and np.isfinite(a1):
                x.append(a1 / a0 - tc[t + h] / tc[t])
        out[h] = {"n": len(x), "mean_excess": round(float(np.mean(x)), 4) if x else None,
                  "conclusion": "12 件未満。結論を出さない" if len(x) < MIN_N else "12 件以上（それでも、小さな標本）"}
    return out


def ai_state(root: Path, trial: bool = False, start: str = START) -> dict:
    """AI 裁量の今の現金と保有（約定済み + 実行の日がまだ来ていない判断）。判断がなければ、価格を読まない。"""
    led = root / ("results/paper_trial/paper_trial.jsonl" if trial else "ledger/paper.jsonl")
    dec = ai_decisions(_rows(led))["use"]
    if not dec:
        return {"cash": CAPITAL, "holdings": {}}
    import forward_s2 as fs2
    P, _, _ = fs2.load_panel(root, None)
    ci = {c: j for j, c in enumerate(P.codes)}
    T = len(P.dates) - 1
    b = Book("ai")
    t0 = _idx_on_or_after(P, start)
    if t0 is not None:
        for t in range(t0, T + 1):
            for d in [d for d in dec if _idx_on_or_after(P, d["exec_date"]) == t]:
                (b.buy(P, ci, t, d["code"], d["shares"]) if d["action"] == "買い" else b.sell(P, ci, t, d["code"], d["shares"]))
    hold = {c: b.held(c) for c in b.lots}
    cash = b.cash
    for d in dec:                                                                # 実行の日がまだ来ていない判断は、約定したものとみなす
        if d["exec_date"] < start:                                               # 開始の前の判断は、使わない
            continue
        k = _idx_on_or_after(P, d["exec_date"])
        if k is not None and t0 is not None:                                     # 約定の模擬で、もう処理した
            continue
        j = ci.get(d["code"])
        px = float(P.raw_close[T, j]) if j is not None else 0.0
        if d["action"] == "買い":
            hold[d["code"]] = hold.get(d["code"], 0) + d["shares"]
            cash -= _yen(d["shares"] * px * (1 + BPS / 1e4))
        else:
            hold[d["code"]] = max(hold.get(d["code"], 0) - d["shares"], 0)
            cash += _yen(d["shares"] * px * (1 - BPS / 1e4))
    return {"cash": int(cash), "holdings": {c: s for c, s in hold.items() if s > 0}}


def _qty(step: dict, prices: bool) -> str:
    if "shares" not in step:
        return ""
    return f"（{step['shares']} 株" + (f"、始値 {step['open']}" if prices and step.get("open") is not None else "") + "）"


def trace_markdown(trace: dict, prices: bool = False) -> str:
    """機械・配当の判断の経過（人が読める形）。規則で決まるので「思考」ではなく、経過の記録。"""
    L = ["# 機械（SEL-C1）・配当（S2）の判断の経過", "", "規則で決まる売買の、経過の記録（毎回、台帳と価格から計算し直す）。" + ("" if prices else "価格は書かない（規則 1。価格つきは data/jquants/results/paper/trace.json）。"), "", "## 機械（SEL-C1）", ""]
    for m in trace.get("machine", []):
        L.append(f"### 判断日 {m['decision']}" + (f" → 実行 {m['exec']}" if m.get("exec") else "") + f"（使った順位の記録: {m.get('selection_asof') or 'なし'}、買った {m['bought']} 銘柄）")
        if m.get("note"):
            L.append(f"- {m['note']}")
        for s_ in m.get("steps", []):
            L.append(f"- {s_['rank']} 位 {s_['code']}: {s_['result']}" + _qty(s_, prices))
        L.append("")
    L += ["## 配当（S2）", "", "候補は、予想配当利回りの高い順（利回りの値は、書かない）。", ""]
    for d in trace.get("dividend", []):
        head = f"### 権利月 {d['rights_month']}"
        if d.get("entry"):
            head += f"、買いの日 {d['entry']}、売りの予定 {d.get('planned_sell')}、窓の予算 {d.get('budget_yen', 0):,} 円"
        L.append(head + f"（候補 {d.get('candidates', 0)}、買った {d['bought']}）")
        if d.get("note"):
            L.append(f"- {d['note']}")
        for s_ in d.get("steps", []):
            L.append(f"- {s_['code']}: {s_['result']}" + _qty(s_, prices))
        L.append("")
    return "\n".join(L)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["summary"])
    ap.add_argument("--root", default="data/jquants")
    ap.add_argument("--trial", action="store_true")
    ap.add_argument("--start", default=START)
    a = ap.parse_args()
    import forward_s2 as fs2
    P, _, _ = fs2.load_panel(Path(a.root), None)
    r = run(P, Path(a.root), a.trial, a.start)
    d = Path(a.root) / "results" / ("paper_trial" if a.trial else "paper")
    d.mkdir(parents=True, exist_ok=True)
    (d / "summary.json").write_text(json.dumps(r, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    tr = r.get("trace") or {"machine": [], "dividend": []}
    (d / "trace.json").write_text(json.dumps(tr, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    ld = ROOT / "work" / "paper_logs" / ("trial" if a.trial else "")
    ld.mkdir(parents=True, exist_ok=True)
    (ld / "trace.md").write_text(trace_markdown(tr), encoding="utf-8")                 # data/ の外（Claude Code からも読める）。価格は書かない
    print(json.dumps(r, ensure_ascii=False, indent=1, default=float))
