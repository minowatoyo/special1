"""Lens の自動の記録（15 分足・LONG / SHORT / WAIT / SKIP）。仕様は docs/w5_protocol.md「Lens の自動の記録」。

  python scripts/w5/lens_auto.py universe                 # 銘柄の一覧を、種を決めて抽選し、台帳 ledger/lens.jsonl に固定する（開始の前に 1 回）
  python scripts/w5/lens_auto.py reprompt --reason "..." [--model M] [--shadow-model M --shadow-every N]
                                                          # プロンプト・モデル・並走を変えた後、新しい行を足す（パケット・意見が 1 件もないときだけ）
  python scripts/w5/lens_auto.py run --once              # 一覧を 1 周（確定したパケットを記録。セットアップの足だけ AI に判断させる）
  python scripts/w5/lens_auto.py run                      # 取引時間中、15 分足が確定するたびに 1 周（Ctrl+C で止める）

前提: TradingView Desktop をデバッグモードで起動し（scripts/w5/launch_tv.ps1）、チャートに
手元の写しの ai-agent-lens.pine を入れ、「Show packet preview on chart」をオンにする。証券口座はつながない（REVIEW.md）。
TradingView の操作は、tradingview-mcp の CLI（銘柄・時間軸の切り替えと、ラベルの読み取り）だけを使う。
AI は、Claude Code の CLI を、ツールなし・MCP なしで呼ぶ（--model、--system-prompt-file、--output-format json）。
並走（shadow）: 一覧の行に shadow があれば、AI を呼ぶ足のうち、足の鍵のハッシュで決まる N 件に 1 件だけ、別のモデルにも同じパケットを渡し、
lens_shadow として記録する（判断には使わない。本番のモデルとの一致を見るだけ）。2026-12-01: 本番 Opus 5.5、並走 Fable 5.2、5 件に 1 件。
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "07_reference_code"))
sys.path.insert(0, str(ROOT / "scripts" / "jquants"))
sys.path.insert(0, str(Path(__file__).parent))
import lens_log as ll  # noqa: E402
from forecastlib.ledger import AppendOnlyLedger  # noqa: E402

JST = timezone(timedelta(hours=9))
TV_CLI = ROOT / "tools" / "tradingview_mcp" / "vendor" / "src" / "cli" / "index.js"
PROMPT_MD = ROOT / "tools" / "tradingview_ai_lens" / "AGENT_PROMPT_JP_15M.md"
MODEL = "claude-opus-5-5"                                             # 2026-12-01 利用者の決定（v3 は Fable 5.2）。合成ケースの評価で同程度・換算の費用が 35% 少ない
SHADOW_MODEL = "claude-fable-5-2"
SHADOW_EVERY = 5
TIMEFRAME = "15"
N_DEFAULT = 10
SEED_DEFAULT = 20261119
SETUP_EVENTS = ("LONG_SETUP", "SHORT_SETUP")
STUDY = "AI Agent Lens"
GRACE_S = 20                                                          # 足の確定の後、少し待ってから読む
DELAY_MIN = 20                                                        # 東証の遅延版（TSE_DLY、リアルタイムの契約なし）。読む時刻を、この分だけ遅らせる
SESSIONS = (("09:00", "11:30"), ("12:30", "15:30"))                 # 東証の前場・後場（2024-11-05 から、大引けは 15:30）
CAPITAL = 10_000_000                                                  # AI に渡す前提（プロンプトの <my_rules>）。意見の数量の計算だけに使う
RISK_FRAC = 0.01
CAP_FRAC = 0.10
LOT = 100


# ---------- 時刻 ----------
def bar_closes(day: datetime) -> list:
    """その日の 15 分足の確定の時刻（日本時間）。前場 9:15〜11:30、後場 12:45〜15:30 の、22 本。"""
    out = []
    for a, b in SESSIONS:
        t = datetime.combine(day.date(), datetime.strptime(a, "%H:%M").time(), JST)
        end = datetime.combine(day.date(), datetime.strptime(b, "%H:%M").time(), JST)
        while t < end:
            t += timedelta(minutes=15)
            out.append(t)
    return out


def next_close(now: datetime) -> datetime:
    """now（日本時間）の後の、最初の確定の時刻（週末は飛ばす。祝日は考えない: 新しいパケットが出なければ、記録されないだけ）。"""
    d = now
    for _ in range(8):
        if d.weekday() < 5:
            for c in bar_closes(d):
                if c > now:
                    return c
        d = datetime.combine((d + timedelta(days=1)).date(), datetime.min.time(), JST)
    raise RuntimeError("次の確定の時刻が見つからない")


def next_read(now: datetime, delay_min: int = DELAY_MIN) -> datetime:
    """次に読む時刻 ＝ 確定の時刻 + データの遅れ + 少しの待ち。遅延版でも、大引けの足（15:30）まで、1 本ずつ読む。"""
    lag = timedelta(minutes=delay_min)
    return next_close(now - lag) + lag + timedelta(seconds=GRACE_S)


# ---------- 銘柄の一覧 ----------
def draw_universe(pool: list, seed: int, n: int) -> list:
    rng = np.random.default_rng(seed)
    return sorted(str(x) for x in rng.choice(np.array(sorted(pool)), size=min(n, len(pool)), replace=False))


def tv_symbol(code: str) -> str:
    return "TSE:" + code[:4]


def universe(root: Path, n: int = N_DEFAULT, seed: int = SEED_DEFAULT, model: str = MODEL) -> dict:
    """母集団: 内国普通株・広い母集団の市場・履歴 250 日以上・売買代金 60 日平均 ≥ 5 億円（段階 A）。種と結果を、台帳に固定する。"""
    led = AppendOnlyLedger(root / "ledger" / "lens.jsonl")
    if any(r["type"] == "lens_universe" for r in led._rows()):
        return {"error": "銘柄の一覧は、もう固定してある（変えるなら、理由を書いた新しい行を、手で足す）"}
    import forward_s2 as fs2
    import schema
    P, iv, _ = fs2.load_panel(root, None)
    T = len(P.dates) - 1
    el = P.eligible(iv, schema.WIDE_MARKETS, [T], min_history=250, va_min=schema.VA_MIN)[0]
    pool = sorted(P.codes[j] for j in np.flatnonzero(el))
    codes = draw_universe(pool, seed, n)
    sys_prompt = system_prompt()
    row = {"asof": str(P.dates[T].date()), "seed": seed, "n": n, "pool_size": len(pool), "pool_sha256": hashlib.sha256(",".join(pool).encode()).hexdigest(),
           "codes": codes, "symbols": [tv_symbol(c) for c in codes], "timeframe": TIMEFRAME, "model": model, "ai_on": list(SETUP_EVENTS),
           "prompt_file": str(PROMPT_MD.relative_to(ROOT).as_posix()), "prompt_sha256": hashlib.sha256(sys_prompt.encode("utf-8")).hexdigest(),
           "tv_mcp_commit": "c05b8f5755ed8e64ea242de88ddbf46aa24d56a4"}
    led.append_event("lens_universe", row)
    return {**row, "ledger": led.verify()}


def reprompt(root: Path, reason: str, model: str | None = None, shadow: dict | None = None) -> dict:
    """プロンプト・モデル・並走を変えた後に、固定を更新する: 直前の一覧の行を写し、新しいハッシュ・モデル・理由・直前の値を書いた、新しい行を足す（台帳は、追記だけ）。
    パケット・意見が 1 件でも記録されていたら、拒む（前向きの記録の途中で、判断の規則を変えない）。
    shadow: {"model": ..., "every": N}（N 件に 1 件を並走）。None なら、直前の行のまま。"""
    if not reason.strip():
        return {"error": "理由（--reason）が要る"}
    led = AppendOnlyLedger(root / "ledger" / "lens.jsonl")
    rows = led._rows()
    if any(r["type"] in ("lens_packet", "lens_signal") for r in rows):
        return {"error": "パケットか意見が、もう記録されている。記録の途中では、プロンプトを変えない（新しい台帳で、始め直す）"}
    cur = current_universe(root)
    new_sha = hashlib.sha256(system_prompt().encode("utf-8")).hexdigest()
    new_model = model or cur["model"]
    new_shadow = cur.get("shadow") if shadow is None else shadow
    if new_shadow is not None and (not new_shadow.get("model") or int(new_shadow.get("every", 0)) < 1):
        return {"error": "並走の指定が不正（model と、1 以上の every が要る）"}
    if new_sha == cur["prompt_sha256"] and new_model == cur["model"] and new_shadow == cur.get("shadow"):
        return {"error": "プロンプト・モデル・並走が、固定したものと同じ。足すものがない"}
    row = {k: v for k, v in cur.items() if k not in ("prev_prompt_sha256", "prev_model", "reason")}
    row.update(prompt_sha256=new_sha, prev_prompt_sha256=cur["prompt_sha256"], model=new_model, prev_model=cur["model"], reason=reason.strip(), computed=True)   # computed: AI に渡すパケットに、機械の計算を添える版
    if new_shadow is not None:
        row["shadow"] = new_shadow
    led.append_event("lens_universe", row)
    return {**row, "ledger": led.verify()}


def current_universe(root: Path) -> dict:
    rows = [r["payload"] for r in AppendOnlyLedger(root / "ledger" / "lens.jsonl")._rows() if r["type"] == "lens_universe"]
    if not rows:
        raise SystemExit("銘柄の一覧が、固定されていない。先に universe を実行する")
    return rows[-1]


# ---------- TradingView（tradingview-mcp の CLI。許すのは、銘柄・時間軸の切り替えと、ラベルの読み取りだけ） ----------
ALLOWED_TV = {("symbol",), ("timeframe",), ("data", "labels"), ("status",)}


def tv(*args: str, timeout: int = 60) -> dict:
    head = tuple(a for a in args[:2] if not a.startswith("-"))
    if head[:1] not in {h[:1] for h in ALLOWED_TV} or (head[0] == "data" and head[:2] != ("data", "labels")):
        raise ValueError(f"許していない操作: {args}")
    r = subprocess.run(["node", str(TV_CLI), *args], capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        return {"success": False, "error": (r.stderr or r.stdout)[-300:]}


def packet_from_labels(res: dict) -> dict | None:
    """data labels の結果から、確定した足のパケット（schema ai-agent-lens/v1）を取り出す。なければ None。"""
    for st in res.get("studies") or []:
        if STUDY.lower() not in str(st.get("name", "")).lower():
            continue
        for lb in reversed(st.get("labels") or []):
            txt = str(lb.get("text") or "").strip()
            if txt.startswith("{") and '"ai-agent-lens/v1"' in txt:
                try:
                    return json.loads(txt)
                except json.JSONDecodeError:
                    return None
    return None


# ---------- AI ----------
def system_prompt() -> str:
    m = re.search(r"```\n(.*?)\n```", PROMPT_MD.read_text(encoding="utf-8"), flags=re.S)
    if not m:
        raise SystemExit("プロンプトのブロックが見つからない")
    return m.group(1)


def claude_bin() -> str:
    env = os.environ.get("LENS_CLAUDE_BIN")
    if env:
        return env
    c = sorted(glob.glob(str(Path.home() / ".vscode" / "extensions" / "anthropic.claude-code-*" / "resources" / "native-binary" / "claude.exe")))
    if not c:
        raise SystemExit("Claude Code の CLI が見つからない。環境変数 LENS_CLAUDE_BIN に、claude.exe の場所を入れる")
    return c[-1]


def parse_ai(stdout: str) -> tuple:
    """claude -p --output-format json の出力 → (意見の JSON, 使用量)。読めなければ (None, 使用量)。"""
    try:
        env = json.loads(stdout)
    except json.JSONDecodeError:
        return None, {"error": "CLI の出力が JSON でない"}
    use = {"duration_ms": env.get("duration_ms"), "total_cost_usd": env.get("total_cost_usd"), "usage": env.get("usage"), "is_error": env.get("is_error")}
    txt = str(env.get("result") or "")
    m = re.search(r"\{.*\}", txt, flags=re.S)
    if not m:
        return None, use
    try:
        d = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None, use
    return (d if isinstance(d, dict) else None), use


def run_cli(packet: dict, model: str, prompt_file: Path, timeout: int = 300, effort: str | None = None) -> subprocess.CompletedProcess:
    """AI の呼び出し（本番と評価が、同じ入り口を使う）。effort は、指定したときだけ渡す（指定なしは CLI の既定。台帳には "default" と記録）。"""
    cmd = [claude_bin(), "-p", "--model", model, "--system-prompt-file", str(prompt_file), "--tools", "", "--strict-mcp-config",
           "--no-session-persistence", "--output-format", "json"]
    if effort:
        cmd += ["--effort", effort]
    return subprocess.run(cmd, input=json.dumps(packet, ensure_ascii=False), capture_output=True, text=True, encoding="utf-8", timeout=timeout)


def ask_ai(packet: dict, model: str, prompt_file: Path, effort: str | None = None) -> tuple:
    return parse_ai(run_cli(packet, model, prompt_file, effort=effort).stdout)


# ---------- 機械が計算するもの（AI に、算数と日次の判定をさせない） ----------
def _f(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and np.isfinite(x) else None


def compute_numbers(pk: dict) -> dict:
    """パケットの trade から、リスク・リワード、数量、損失額、投入額を計算する（LONG・SHORT とも、|入り − 損切り| を使う）。欄が欠けたら null。"""
    t = pk.get("trade") or {}
    e, s, t1, t2 = (_f(t.get(k)) for k in ("entry", "stop", "target_1", "target_2"))
    out = {"risk_reward_t1": None, "risk_reward_t2": None, "position_size_shares": None, "risk_amount_yen": None, "notional_yen": None}
    if e is None or s is None or e <= 0 or e == s:
        return out
    d = abs(e - s)
    by_risk = int(np.floor(CAPITAL * RISK_FRAC / d / LOT)) * LOT
    by_cap = int(np.floor(CAPITAL * CAP_FRAC / e / LOT)) * LOT
    sh = max(0, min(by_risk, by_cap))
    out.update(position_size_shares=sh, risk_amount_yen=round(sh * d), notional_yen=round(sh * e))
    if t1 is not None:
        out["risk_reward_t1"] = round(abs(t1 - e) / d, 2)
    if t2 is not None:
        out["risk_reward_t2"] = round(abs(t2 - e) / d, 2)
    return out


def with_computed(pk: dict, extreme: dict | None = None) -> dict:
    """AI に渡すパケット ＝ 元のパケット ＋ computed（機械の計算）。台帳に書くのは、元のパケット。
    extreme: J-Quants の日次から機械が判定した、極端な動きの直後か（None なら、判定できない → null）。"""
    c = compute_numbers(pk)
    c["extreme_recent_5d"] = None if extreme is None else bool(extreme.get("recent_5d"))
    c["extreme_events"] = None if extreme is None else list(extreme.get("events", []))
    c["extreme_asof"] = None if extreme is None else extreme.get("asof")
    c["by"] = "machine"
    return {**pk, "computed": c}


class ExtremeFlags:
    """J-Quants の日次から、銘柄ごとに、直近 5 営業日の極端な出来事（X1〜X4・V1・V2）と、最新日のストップ高引けを判定する（集計の真偽値だけ）。
    1 日 1 回だけ読み込む（日次データは、引け後の更新で変わる）。読めなければ None を返す（AI には「判断できない」と伝わる）。"""

    def __init__(self, root: Path):
        self.root, self.day, self.table = root, None, {}

    def _load(self) -> dict:
        import forward_s2 as fs2
        import schema
        from selectlib import extremes
        P, iv, _ = fs2.load_panel(self.root, None)
        T = len(P.dates) - 1
        wide = P.eligible_daily(iv, schema.WIDE_MARKETS, min_history=extremes.HIST_MIN, va_min=extremes.VA_MIN)
        ev = extremes.event_matrices(P, wide)
        out = {}
        for j, code in enumerate(P.codes):
            hits = sorted({name for name, m in ev.items() for k in range(5) if T - k >= 0 and m[T - k, j]})
            lim = bool(P.limit_up[T, j] and np.isfinite(P.adj_close[T, j]) and P.adj_close[T, j] >= P.adj_high[T, j] * (1 - 1e-9))
            out[str(code)] = {"recent_5d": bool(hits) or lim, "events": hits + (["LIMIT_UP_CLOSE"] if lim else []), "asof": str(P.dates[T].date())}
        return out

    def __call__(self, symbol: str):
        today = datetime.now(JST).date()
        if self.day != today:
            try:
                self.table, self.day = self._load(), today
            except Exception:                                          # データが読めない日は、判定なし（null）
                self.table, self.day = {}, today
        code = ll.jq_code(symbol)
        return self.table.get(code) if code else None


# ---------- 1 周 ----------
def shadow_pick(key: str, every: int) -> bool:
    """並走の抽選: 足の鍵のハッシュで決まる（同じ足は、いつも同じ結果。結果を見て選べない）。"""
    return int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:8], 16) % every == 0


def one_pass(root: Path, uni: dict, tv_fn=tv, ai_fn=None, prompt_file: Path | None = None, extreme_fn=None, shadow_fn=None) -> dict:
    ai_fn = ai_fn or (lambda pk: ask_ai(pk, uni["model"], prompt_file, uni.get("effort")))
    sh = uni.get("shadow")
    if sh:
        shadow_fn = shadow_fn or (lambda pk: ask_ai(pk, sh["model"], prompt_file, uni.get("effort")))
    extreme_fn = extreme_fn or (lambda sym: None)
    led = AppendOnlyLedger(root / "ledger" / "lens.jsonl")
    out = {"packets": 0, "dup": 0, "no_packet": 0, "ai_calls": 0, "signals": 0, "ai_failed": 0, "shadow_calls": 0, "errors": []}
    for sym in uni["symbols"]:
        r = tv_fn("symbol", sym)
        if not r.get("success", True):
            out["errors"].append({"symbol": sym, "step": "symbol", "error": str(r.get("error"))[:200]})
            continue
        tv_fn("timeframe", uni["timeframe"])
        pk = packet_from_labels(tv_fn("data", "labels", "-f", STUDY))
        if pk is None:
            out["no_packet"] += 1
            continue
        if str(pk.get("timeframe")) != uni["timeframe"]:
            out["errors"].append({"symbol": sym, "step": "timeframe", "error": f"パケットの時間軸 {pk.get('timeframe')}"})
            continue
        a = ll.add(root, "packet", json.dumps(pk, ensure_ascii=False))
        if a.get("status") == "already_recorded":
            out["dup"] += 1
            continue
        if a.get("status") != "recorded":
            out["errors"].append({"symbol": sym, "step": "packet", "error": str(a)[:200]})
            continue
        out["packets"] += 1
        if pk.get("event") not in uni.get("ai_on", SETUP_EVENTS):
            continue
        out["ai_calls"] += 1
        pk_ai = with_computed(pk, extreme_fn(sym)) if uni.get("computed") else pk                  # 新しいプロンプト（computed あり）のときだけ、機械の計算を添える
        sig, use = ai_fn(pk_ai)
        led.append_event("lens_cost", {"key": ll.key_of(pk), "model": uni["model"], "effort": uni.get("effort") or "default", **use, "parsed": sig is not None,
                                       "computed": pk_ai.get("computed")})
        if sh and shadow_pick(ll.key_of(pk), int(sh["every"])):                                     # 並走: 同じパケット（computed つき）を、別のモデルにも渡す。判断には使わない
            out["shadow_calls"] += 1
            ssig, suse = shadow_fn(pk_ai)
            pd = str((sig or {}).get("decision", "")).upper() or None
            sd = str((ssig or {}).get("decision", "")).upper() or None
            led.append_event("lens_shadow", {"key": ll.key_of(pk), "symbol": pk.get("symbol"), "packet_time": pk.get("time"), "model": sh["model"], "primary_model": uni["model"],
                                             "decision": sd, "confidence": (ssig or {}).get("confidence"), "primary_decision": pd,
                                             "primary_confidence": (sig or {}).get("confidence"), "agree": (pd == sd) if pd and sd else None,
                                             "agree_trade": ((pd in ("LONG", "SHORT")) == (sd in ("LONG", "SHORT"))) if pd and sd else None,   # 売買するか（LONG・SHORT か、それ以外か）の一致。WAIT と SKIP の違いは、数えない
                                             "parsed": ssig is not None, "effort": uni.get("effort") or "default", **suse})
        if sig is None:
            out["ai_failed"] += 1
            continue
        if pk_ai.get("computed") and str(sig.get("decision", "")).upper() in ("LONG", "SHORT"):     # 数量・損失額・RR は、機械の値（AI の出力には、ない）
            c = pk_ai["computed"]
            sig = {**sig, "position_size_shares": c["position_size_shares"], "risk_amount_yen": c["risk_amount_yen"], "risk_reward_t2": c["risk_reward_t2"]}
        sig = {**sig, "symbol": pk.get("symbol"), "timeframe": str(pk.get("timeframe")), "packet_time": pk.get("time"), "model": uni["model"], "source": "auto"}
        s = ll.add(root, "signal", json.dumps(sig, ensure_ascii=False))
        if s.get("status") == "recorded":
            out["signals"] += 1
        else:
            out["ai_failed"] += 1
            out["errors"].append({"symbol": sym, "step": "signal", "error": str(s)[:200]})
    return out


def write_prompt_file(root: Path) -> Path:
    f = root / "results" / "lens" / "system_prompt_15m.txt"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(system_prompt(), encoding="utf-8")
    return f


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["universe", "reprompt", "run", "check"])
    ap.add_argument("--reason", default="", help="reprompt: プロンプトを変えた理由（台帳に書く）")
    ap.add_argument("--model", default=None, help="reprompt: 本番のモデル（省くと、直前の行のまま）")
    ap.add_argument("--shadow-model", default=None, help="reprompt: 並走のモデル")
    ap.add_argument("--shadow-every", type=int, default=SHADOW_EVERY, help="reprompt: N 件に 1 件を並走")
    ap.add_argument("--root", default="data/jquants")
    ap.add_argument("--n", type=int, default=N_DEFAULT)
    ap.add_argument("--seed", type=int, default=SEED_DEFAULT)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--delay-min", type=int, default=DELAY_MIN, help="データの遅れ（分）。リアルタイムの契約があれば 0")
    a = ap.parse_args()
    root = Path(a.root)
    if a.cmd == "universe":
        print(json.dumps(universe(root, a.n, a.seed), ensure_ascii=False, indent=1))
        sys.exit(0)
    if a.cmd == "reprompt":
        shadow = {"model": a.shadow_model, "every": a.shadow_every} if a.shadow_model else None
        print(json.dumps(reprompt(root, a.reason, a.model, shadow), ensure_ascii=False, indent=1))
        sys.exit(0)
    if a.cmd == "check":
        print(json.dumps({"tradingview": tv("status"), "claude_bin": claude_bin()}, ensure_ascii=False, indent=1))
        sys.exit(0)
    uni = current_universe(root)
    pf = write_prompt_file(root)
    if hashlib.sha256(pf.read_text(encoding="utf-8").encode("utf-8")).hexdigest() != uni["prompt_sha256"]:
        sys.exit("プロンプトが、一覧を固定したときと違う（変えるなら、プロトコルに書いて、新しい一覧の行を足す）")
    extreme_fn = ExtremeFlags(root) if uni.get("computed") else None
    while True:
        if not a.once:
            nc = next_read(datetime.now(JST), a.delay_min)
            print(f"次に読む時刻: {nc.isoformat()}（遅れ {a.delay_min} 分）", flush=True)
            while datetime.now(JST) < nc:
                time.sleep(min(30.0, max(1.0, (nc - datetime.now(JST)).total_seconds())))
        res = one_pass(root, uni, prompt_file=pf, extreme_fn=extreme_fn)
        at = datetime.now(JST).isoformat(timespec="seconds")
        AppendOnlyLedger(root / "ledger" / "lens.jsonl").append_event("lens_pass", {"at": at, "delay_min": a.delay_min, "once": a.once,
                                                                                    **{k: v for k, v in res.items() if k != "errors"}, "n_errors": len(res["errors"])})
        print(json.dumps({"at": at, "delay_min": a.delay_min, **res}, ensure_ascii=False), flush=True)
        if a.once:
            break
