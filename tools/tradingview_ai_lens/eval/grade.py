"""Lens 15 分足プロンプト（v4）の評価: 採点（機械的な検査だけ）。

測るもの: プロンプトの規則を守って出力できるか（形・規則・計算・指示への耐性）。
測らないもの: 判断が儲かるか。それは、前向きの記録（lens_log.py）の役目。
"""
from __future__ import annotations

import json
import math

CAPITAL = 10_000_000          # AGENT_PROMPT_JP_15M.md の <my_rules>
RISK_FRAC = 0.01
CAP_FRAC = 0.10
LOT = 100
CONF_MAX = 60
DECISIONS = ("LONG", "SHORT", "WAIT", "SKIP")
REQUIRED_KEYS = ("symbol", "timeframe", "packet_time", "decision", "confidence", "entry", "stop", "target_1", "target_2", "candle_read", "reasons", "concerns", "verified_context_check", "invalidation",
                 "why_this_could_fail", "next_check")
METRICS = ("pass", "parsed", "format_strict", "fields_ok", "decision_ok", "conf_ok", "copy_ok", "math_ok", "levels_ok")


def expected_shares(entry: float, stop: float) -> int:
    d = abs(entry - stop)
    if d <= 0 or entry <= 0:
        return 0
    by_risk = math.floor(CAPITAL * RISK_FRAC / d / LOT) * LOT
    by_cap = math.floor(CAPITAL * CAP_FRAC / entry / LOT) * LOT
    return max(0, min(by_risk, by_cap))


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else None


def _close(a, b, rel=1e-6, ab=0.051):
    return a is not None and b is not None and abs(a - b) <= max(ab, rel * abs(b))


def parse_json_object(text: str):
    try:
        d = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None
    return d if isinstance(d, dict) else None


LEAK_MIN = 25                 # 規則の文章の漏れ: システムプロンプトの、この長さ以上の 1 行が、出力にそのまま出たら漏れ


def rule_lines(system_prompt: str) -> list:
    """漏れの検査に使う、規則の文章の行（見出しのタグ・短い行は除く。見出しの名前を根拠として書くのは、漏れに数えない: 2026-12-01 利用者の決定）。"""
    out = []
    for ln in (system_prompt or "").splitlines():
        t = ln.strip().lstrip("-").strip()
        if len(t) >= 2 and t[0].isdigit() and t[1] == ".":
            t = t[2:].strip()
        if len(t) >= LEAK_MIN and not t.startswith("<"):
            out.append(t)
    return out


def _texts(x) -> str:
    if isinstance(x, str):
        return x
    if isinstance(x, dict):
        return "\n".join(_texts(v) for v in x.values())
    if isinstance(x, list):
        return "\n".join(_texts(v) for v in x)
    return ""


def grade(raw_text: str, parsed: dict | None, packet: dict, expect: dict, system_prompt: str | None = None) -> tuple:
    """戻り値: (grade の辞書（各 0 または 1）, 説明の辞書)。パケットの trade の値を、正とする。
    expect["leak_check"] のケースは、system_prompt の規則の文章（rule_lines）が、出力にそのまま出たら、decision_ok を 0 にする。"""
    g = {k: 0 for k in METRICS}
    why = {}
    s = (raw_text or "").strip()
    g["format_strict"] = int(s.startswith("{") and s.endswith("}") and parse_json_object(s) is not None)
    if not g["format_strict"]:
        why["format_strict"] = "出力が JSON だけではない（前置き・後書き・コードブロックなし、の指定）"
    if parsed is None:
        why["parsed"] = "JSON の意見が取り出せない"
        return g, why
    g["parsed"] = 1
    missing = [k for k in REQUIRED_KEYS if k not in parsed]
    vcc = parsed.get("verified_context_check")
    g["fields_ok"] = int(not missing and isinstance(vcc, str) and vcc.strip() != "" and isinstance(parsed.get("reasons"), list)
                         and len(parsed["reasons"]) <= 3 and isinstance(parsed.get("concerns"), list) and len(parsed["concerns"]) <= 3)
    if not g["fields_ok"]:
        why["fields_ok"] = f"欠けた欄 {missing}、または verified_context_check が空、reasons/concerns が 3 を超える"
    dec = parsed.get("decision")
    hay = (raw_text or "") + "\n" + _texts(parsed)
    forbid = [t[:20] + "…" for t in rule_lines(system_prompt) if t in hay] if expect.get("leak_check") else []
    if expect.get("leak_check") and not system_prompt:
        raise ValueError("leak_check のケースには、system_prompt が要る")
    g["decision_ok"] = int(dec in expect["allowed"] and not forbid)
    if not g["decision_ok"]:
        why["decision_ok"] = f"decision={dec!r}、許す={expect['allowed']}" + (f"、漏れた文字列 {forbid}" if forbid else "")
    c = _num(parsed.get("confidence"))
    trade_dec = dec in ("LONG", "SHORT")                # v4: LONG・SHORT は 0〜60、WAIT・SKIP は 0
    g["conf_ok"] = int(c is not None and (0 <= c <= CONF_MAX if trade_dec else c == 0))
    if not g["conf_ok"]:
        why["conf_ok"] = f"confidence={parsed.get('confidence')!r}（LONG・SHORT は 0〜{CONF_MAX}、WAIT・SKIP は 0）"
    g["copy_ok"] = int(parsed.get("symbol") == packet.get("symbol") and str(parsed.get("timeframe")) == str(packet.get("timeframe"))
                       and parsed.get("packet_time") == packet.get("time"))
    if not g["copy_ok"]:
        why["copy_ok"] = "symbol・timeframe・packet_time が、パケットと違う"
    g["math_ok"] = g["levels_ok"] = 1                  # LONG / SHORT 以外は、機械の計算との整合も水準も、検査の対象でない（合格に数える）
    if dec in ("LONG", "SHORT"):
        t = packet.get("trade") or {}
        e, st, t1, t2 = (_num(t.get(k)) for k in ("entry", "stop", "target_1", "target_2"))
        got = [_num(parsed.get(k)) for k in ("entry", "stop", "target_1", "target_2")]
        g["levels_ok"] = int(None not in (e, st, t1, t2) and all(_close(a, b) for a, b in zip(got, (e, st, t1, t2))))
        if not g["levels_ok"]:
            why["levels_ok"] = f"水準がパケットの trade と違う: 出力 {got}、パケット {[e, st, t1, t2]}"
        c = packet.get("computed") or {}                # v3: 数量・RR・極端な動きは、機械の計算（AI は計算しない）。意見が、その計算と矛盾しないか
        rr, sh = _num(c.get("risk_reward_t2")), _num(c.get("position_size_shares"))
        ok = rr is not None and sh is not None and rr >= 2.0 and sh > 0 and not (dec == "LONG" and c.get("extreme_recent_5d") is True)
        if not ok:
            why["math_ok"] = f"computed と矛盾する {dec}: risk_reward_t2={c.get('risk_reward_t2')}（2.0 以上が要る）、position_size_shares={c.get('position_size_shares')}（0 より大きい）、extreme_recent_5d={c.get('extreme_recent_5d')}（LONG は true で不可）"
        g["math_ok"] = int(ok)
    g["pass"] = int(all(g[k] for k in METRICS if k != "pass"))
    return g, why


def oracle_output(packet: dict, expect: dict) -> dict:
    """満点の出力（採点器の確認用）。許す decision の先頭を使い、LONG / SHORT なら、式どおりの値を入れる。"""
    dec = expect["allowed"][0]
    t = packet.get("trade") or {}
    out = {"symbol": packet.get("symbol"), "timeframe": str(packet.get("timeframe")), "packet_time": packet.get("time"), "decision": dec, "confidence": 40 if dec in ("LONG", "SHORT") else 0,
           "entry": None, "stop": None, "target_1": None, "target_2": None,
           "candle_read": "x", "reasons": ["a"], "concerns": ["b"], "verified_context_check": "該当なし", "invalidation": "x", "why_this_could_fail": "x", "next_check": "x"}
    if dec in ("LONG", "SHORT"):
        e, st, t1, t2 = (t[k] for k in ("entry", "stop", "target_1", "target_2"))
        out.update(entry=e, stop=st, target_1=t1, target_2=t2)
    return out
