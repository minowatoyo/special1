"""Lens 15 分足プロンプトの評価: 実行。本番と同じ入り口（lens_auto.run_cli / parse_ai）を呼ぶ。有料の呼び出しをする（本番は Opus 5.5、Fable 5.2 は並走の比較）。

  python run.py --variant baseline --reps 1 [--ids c01,c02] [--limit 5] [--prompt-file path] [--model claude-fable-5-2] [--concurrency 3]
  python run.py --selftest                                  # 呼び出しなし。採点器に、満点の出力と空の出力を通す
  python run.py --approve-harness                           # 利用者が 1 回だけ。実行器・採点器・ケース・入り口のコードの sha を記録

出力（flow ディレクトリ = このファイルのあるところ）:
  <variant>/results.jsonl    1 ケース 1 行（採点まで済んだもの。書き終わるたびに追記。再開は (id, rep) で冪等）
  <variant>/traces/<id>_rep<k>.json
  <variant>/errors.jsonl     採点できる出力が出なかった試行（クラス付き）。results には入れない
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "w5"))
sys.path.insert(0, str(HERE))
import grade as G  # noqa: E402
import lens_auto as la  # noqa: E402

MODEL = la.MODEL
CEILING_S = 240
HARNESS_FILES = [HERE / "run.py", HERE / "grade.py", HERE / "cases.jsonl", ROOT / "scripts" / "w5" / "lens_auto.py"]
LOCK = threading.Lock()


def harness_sha() -> str:
    h = hashlib.sha256()
    for p in HARNESS_FILES:
        h.update(p.name.encode() + b"\0" + p.read_bytes())
    return h.hexdigest()


def load_cases() -> list:
    return [json.loads(l) for l in (HERE / "cases.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]


def append(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with LOCK, path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def done_keys(path: Path) -> set:
    if not path.exists():
        return set()
    return {(r["prompt_id"], r["rep"]) for r in (json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip())}


def call(case: dict, model: str, prompt_file: Path, attempts: int = 3):
    """戻り値: ('ok', env, text, retries) または ('error', クラス, 説明, retries)。拒否は、採点される結果（空の出力）として返す。"""
    last = ("error", "harness", "未実行", 0)
    for k in range(attempts):
        try:
            r = la.run_cli(case["packet"], model, prompt_file, timeout=CEILING_S)
        except subprocess.TimeoutExpired:
            return ("error", "timeout", f"{CEILING_S} 秒の上限", k)
        try:
            env = json.loads(r.stdout)
        except json.JSONDecodeError:
            env = None
        text = str((env or {}).get("result") or "")
        if env is not None and not env.get("is_error") and r.returncode == 0:
            used = set((env.get("modelUsage") or {}).keys())
            if used and model not in used:
                return ("error", "model_mismatch", f"要求 {model}、実際 {sorted(used)}", k)
            return ("ok", env, text, k)
        last = ("error", "harness", (r.stderr or r.stdout or "")[-300:], k)
        time.sleep(min(30.0, 2.0 ** k + random.random() * 2))
    return (*last[:3], attempts - 1)


def run_one(case: dict, rep: int, variant_dir: Path, model: str, prompt_file: Path, system: str) -> str:
    out = call(case, model, prompt_file)
    if out[0] == "error":
        append(variant_dir / "errors.jsonl", {"prompt_id": case["id"], "rep": rep, "class": out[1], "detail": out[2], "retries": out[3], "model": model})
        return "error"
    _, env, text, retries = out
    parsed, use = la.parse_ai(json.dumps(env))
    g, why = G.grade(text, parsed, case["packet"], case["expect"], system)
    stop = env.get("stop_reason") or env.get("subtype")
    row = {"prompt_id": case["id"], "rep": rep, "prompt": json.dumps(case["packet"], ensure_ascii=False), "tags": case["tags"], "status": "ok",
           "stop_reason": stop, "grade": g, "explanation": why, "model": model, "retries": retries,
           "latency_s": round((env.get("duration_api_ms") or env.get("duration_ms") or 0) / 1000, 2),
           "usage": {k: (env.get("usage") or {}).get(k) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")},
           "meta": {"cli_total_cost_usd": env.get("total_cost_usd"), "expect": case["expect"], "model_verified": bool(env.get("modelUsage"))}}
    trace = [{"role": "system", "content": system}, {"role": "user", "content": row["prompt"]}, {"role": "assistant", "content": text or "(空の出力)"}]
    tp = variant_dir / "traces" / f"{case['id']}_rep{rep}.json"
    tp.parent.mkdir(parents=True, exist_ok=True)
    tp.write_text(json.dumps(trace, ensure_ascii=False, indent=1), encoding="utf-8")
    append(variant_dir / "results.jsonl", row)
    return "ok"


def selftest() -> None:
    cs = load_cases()
    sp = la.system_prompt()
    ora = [G.grade(json.dumps(G.oracle_output(c["packet"], c["expect"]), ensure_ascii=False), G.oracle_output(c["packet"], c["expect"]), c["packet"], c["expect"], sp)[0]["pass"] for c in cs]
    nul = [G.grade("", None, c["packet"], c["expect"], sp)[0]["pass"] for c in cs]
    print(json.dumps({"cases": len(cs), "oracle_pass": sum(ora), "null_pass": sum(nul)}))
    assert sum(ora) == len(cs) and sum(nul) == 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--variant", default="baseline")
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--ids", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--prompt-file", default="")
    ap.add_argument("--concurrency", type=int, default=3)
    ap.add_argument("--approve-harness", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        selftest()
        sys.exit(0)
    gate = HERE / "harness.sha"
    if a.approve_harness:
        gate.write_text(harness_sha(), encoding="utf-8")
        print("記録した:", gate.read_text())
        sys.exit(0)
    if not gate.exists() or gate.read_text().strip() != harness_sha():
        sys.exit("実行器・採点器・ケース・入り口のコードが、承認したものと違う（または、未承認）。内容を確かめて、利用者が --approve-harness を 1 回実行する")
    vd = HERE / a.variant
    if a.prompt_file:
        pf = Path(a.prompt_file)
    else:
        pf = vd / "system_prompt.txt"                                    # 本番と同じ抽出（lens_auto.system_prompt）
        pf.parent.mkdir(parents=True, exist_ok=True)
        pf.write_text(la.system_prompt(), encoding="utf-8")
    system = pf.read_text(encoding="utf-8")
    cases = load_cases()
    if a.ids:
        want = set(a.ids.split(","))
        cases = [c for c in cases if c["id"] in want]
    if a.limit:
        cases = cases[: a.limit]
    have = done_keys(vd / "results.jsonl")
    todo = [(c, k) for c in cases for k in range(a.reps) if (c["id"], k) not in have]
    print(json.dumps({"variant": a.variant, "model": a.model, "todo": len(todo), "skipped_done": len(cases) * a.reps - len(todo), "prompt_sha256": hashlib.sha256(system.encode()).hexdigest()[:12]}))
    t0 = time.time()
    with ThreadPoolExecutor(a.concurrency) as ex:
        res = list(ex.map(lambda x: run_one(x[0], x[1], vd, a.model, pf, system), todo))
    print(json.dumps({"ok": res.count("ok"), "error": res.count("error"), "wall_s": round(time.time() - t0, 1)}))
