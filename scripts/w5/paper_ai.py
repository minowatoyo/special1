"""ペーパートレードの AI 裁量: 指示文の作成・出力の形の検証・判断の行の記録・時間と費用の行。仕様は docs/w5_protocol.md「ペーパートレード」。

  python scripts/w5/paper_ai.py prompt [--trial]                         # 最新の抽選の行から、Opus 5.5 に渡す指示文を作る（results/paper/prompt_<基準日>.txt）
  python scripts/w5/paper_ai.py record --output out.json --model claude-opus-5-5 [--trial] [--opus-seconds 68 --input-tokens .. --output-tokens .. --yen .. --unit-price "..."]

判断の行は、機械が台帳に書く（エージェントは、台帳を直接書き換えない）。形に合わない行も、理由（errors）つきで記録し、数えない（valid=false）。
出力の全文は results/paper/raw/ に保存し、台帳には、そのハッシュと場所を書く。--trial は、台帳 results/paper_trial/paper_trial.jsonl に書く（本番の台帳に混ぜない）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "07_reference_code"))
sys.path.insert(0, str(Path(__file__).parent))
from forecastlib.ledger import AppendOnlyLedger  # noqa: E402

MODEL = "claude-opus-5-5"
ALLOWED_TOOLS = ("Read",)       # この判断の呼び出しに許すツール。呼び出しは外（サブエージェントなど）で行うので、ここは推奨。実際に使った一覧は、--tools で paper_cost に残す
CAPITAL = 3_000_000
MAX_POSITION_YEN = 300_000
LOT = 100
ACTIONS = ("買い", "見送り", "売り")
REASON_MAX = 300
MEMO_MAX = 600          # 検討のメモ（台帳に残す長さ。全文は raw に残る）。形の検証の対象にしない


def ledger_path(root: Path, trial: bool) -> Path:
    return root / ("results/paper_trial/paper_trial.jsonl" if trial else "ledger/paper.jsonl")


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def latest_draw(root: Path, trial: bool) -> dict:
    """最新の抽選（本番は台帳の paper_draw の行、試運転は results/paper_trial/draw.json）。"""
    if trial:
        return json.loads((root / "results" / "paper_trial" / "draw.json").read_text(encoding="utf-8"))
    allr = AppendOnlyLedger(ledger_path(root, False))._rows()
    rows = [r for r in allr if r["type"] == "paper_draw"]
    if not rows:
        raise SystemExit("抽選の行がない。先に paper_draw.py を実行する")
    tm = [r["payload"]["timing"] for r in allr if r["type"] == "paper_report_timing" and r["payload"].get("draw_seq") == rows[-1]["seq"]]
    return {**rows[-1]["payload"], "seq": rows[-1]["seq"], "timing": tm[-1] if tm else None}


def report_paths(root: Path, codes: list, asof: str) -> dict:
    return {c: root / "results" / "deep" / f"{c}_{asof}.json" for c in codes}


def build_prompt(asof: str, md_files: list, holdings: dict, cash: int, first_exec: str | None = None) -> str:
    hold = "なし" if not holdings else "、".join(f"{c}: {s} 株" for c, s in sorted(holdings.items()))
    files = "\n".join(str(p) for p in md_files)
    exec_line = (f"実行は、{first_exec} の始値か、それより後の日（日付は、あなたが選ぶ。{first_exec} より前の日は選べない）。" if first_exec
                 else "実行は、基準日の翌営業日の始値か、それより後の日（日付は、あなたが選ぶ）。")
    return f"""あなたは、日本株のペーパートレード（紙の上の売買。実際の注文はしない）の「AI 裁量」の人格として、判断を出す。応答は日本語。

## 使ってよいもの
次の {len(md_files)} 個のファイル（銘柄ごとの「深掘りレポート」。集計だけで、生の価格表ではない）を、Read で読むこと。これ以外のファイルは読まず、コマンドもネットも使わない。判断の材料を、このレポートだけにするのは、後知恵（結果を知ったうえでの判断）を避けるため。
基準日は {asof}（引け後）。ファイル:
{files}

## 前提と規則（硬い枠）
- 資金 {CAPITAL:,} 円、現物のみ、買いのみ（信用・空売りなし）、100 株単位。今の現金は {cash:,} 円。現金は、余ってよい（無理に使い切らない）。
- 今の保有: {hold}。保有銘柄は、売る（全部または一部）か、持ち続ける（見送り）かを決める。
- 1 銘柄は、取得額で {MAX_POSITION_YEN:,} 円まで（資金の 10%）。損失の予算は、1 銘柄で資金の 1% まで（レポートの「建玉の計算」の株数が、上限を示す。超えた行は、機械が無効にして、理由つきで台帳に記録する）。
- レポートの判定が「回避」または「買えない（0 株）」の銘柄は、買えない（見送りにする）。
- {exec_line}
- 検証済みの買い材料（S2・順位予測の上位）が、ほとんどの銘柄で「なし」であることも、判断の材料に含めてよい。買う場合の根拠は、あなたの判断として、理由に書く。

## 出力（これだけ。前置き・後書きなし）
全銘柄について、次の JSON の配列を、コードブロックなしで出す。
[{{"code":"14170","action":"買い"|"見送り"|"売り","shares":整数（見送りは 0）,"exec_date":"YYYY-MM-DD"（見送りは null）,"exit_condition":"撤退の条件（価格または日付。見送りは null）","reason":"理由の抜粋（120 字以内）","memo":"検討のメモ（400 字以内）"}}, ...]
- memo（検討のメモ）は、後から判断を読み返すための記録。根拠、懸念、ほかの銘柄との比べ方、買うなら撤退の考え方、見送りなら何があれば買うか、を書く。採点には使わない。
- 「買い」の株数 ×（建玉の計算の価格）は、{MAX_POSITION_YEN:,} 円以下。買いの合計額は、今の現金以下。
- 「売り」は、保有銘柄だけ。株数は、保有株数以下。
- 形が守れない場合は、守れない理由を、reason に書く。
"""


LOG_DIR = ROOT / "work" / "paper_logs"         # 人が読むログ（data/ の外・.gitignore。Claude Code からも読める。J-Quants の価格は書かない）
WORK_DIR = ROOT / "work" / "paper_inputs"       # data/ の外（.gitignore）。サブエージェントが読める場所（Read(./data/**) は拒否のまま）


def stage_inputs(md_files: list, work_dir: Path) -> list:
    """レポート（.md。集計だけの文書）を work_dir/deep/ にコピーし、コピー先のパスのリストを返す。生の表・台帳は、コピーしない（.md 以外は拒む）。"""
    dst = work_dir / "deep"
    dst.mkdir(parents=True, exist_ok=True)
    out = []
    for p in md_files:
        p = Path(p)
        if p.suffix != ".md":
            raise ValueError(f".md 以外はコピーしない: {p.name}")
        q = dst / p.name
        q.write_bytes(p.read_bytes())
        out.append(q.resolve())
    return out


def cleanup_inputs(work_dir: Path) -> bool:
    """work_dir（work/paper_inputs/<基準日>）を消す。それ以外の場所は、消さない。"""
    import shutil
    wd = Path(work_dir).resolve()
    if wd.parent.name != "paper_inputs" or not wd.exists():
        return False
    shutil.rmtree(wd)
    return True


def parse_output(text: str) -> tuple:
    """出力から JSON の配列を取り出す（コードブロックで囲まれていても読む）。戻り値: (行のリスト, エラー)。"""
    s = text.strip()
    m = re.search(r"\[.*\]", s, flags=re.S)
    if not m:
        return None, "JSON の配列がない"
    try:
        rows = json.loads(m.group(0))
    except json.JSONDecodeError as e:
        return None, f"JSON として読めない（{e.msg}）"
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        return None, "配列の要素が、オブジェクトでない"
    return rows, None


def _is_blocked(verdict: str) -> bool:
    return (verdict.startswith("回避") and not verdict.startswith("回避条件なし")) or verdict.startswith("買えない")


def validate(rows: list, dossiers: dict, asof: str, holdings: dict, cash: int) -> list:
    """行ごとの検証。戻り値: [(正規化した行, エラーのリスト)]。買いの合計が現金を超えたら、超えた分以降の買いを、すべて無効にする（順番は出力の順）。"""
    out, spent, seen = [], 0, set()
    for r in rows:
        err = []
        code = str(r.get("code", "")).strip()
        code = code + "0" if len(code) == 4 else code
        act = r.get("action")
        try:
            sh = int(r.get("shares") or 0)
        except (TypeError, ValueError):
            sh, _ = 0, err.append("株数が整数でない")
        ex = r.get("exec_date")
        norm = {"code": code, "action": act, "shares": sh, "exec_date": ex, "exit_condition": r.get("exit_condition"),
                "reason": str(r.get("reason") or "")[:REASON_MAX], "memo": str(r.get("memo") or "")[:MEMO_MAX]}
        if code in seen:
            err.append("同じ銘柄の行が、2 つ以上")
        seen.add(code)
        if act not in ACTIONS:
            err.append(f"action は {ACTIONS} のどれか")
        if code not in dossiers:
            err.append("渡したレポートにない銘柄")
        if act in ("買い", "売り"):
            if sh <= 0 or sh % LOT:
                err.append("株数は、100 株単位の正の数")
            if not (isinstance(ex, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", ex) and ex > asof):
                err.append("実行する日は、基準日より後の YYYY-MM-DD")
        elif act == "見送り" and sh != 0:
            err.append("見送りの株数は 0")
        if act == "買い" and code in dossiers:
            d = dossiers[code]
            ps = d.get("position_size") or {}
            price = ps.get("price") or 0
            if _is_blocked(d.get("verdict") or d.get("gate", {}).get("verdict", "")):
                err.append("関門が「回避」または「買えない」")
            if sh > int(ps.get("shares") or 0):
                err.append(f"建玉の計算の株数（{ps.get('shares')}）を超える")
            if sh * price > MAX_POSITION_YEN + 1e-6:
                err.append(f"取得額が {MAX_POSITION_YEN:,} 円を超える")
            if not err:
                if spent + sh * price > cash + 1e-6:
                    err.append("買いの合計が、今の現金を超える")
                else:
                    spent += sh * price
        if act == "売り" and sh > int(holdings.get(code, 0)):
            err.append("保有株数を超える売り（または、保有していない）")
        out.append((norm, err))
    return out


def write_log(path: Path, asof: str, model: str, checked: list, raw_rel: str) -> Path:
    """人が読める判断のログ（銘柄ごとの判断・株数・実行日・撤退の条件・理由・検討のメモ）。メモは、モデルが書いた説明で、内部の過程と同じとは限らない。"""
    lines = [f"# AI 裁量の判断のログ（基準日 {asof}、{model}）", "",
             "メモは、モデルが書いた説明。判断を実際に決めた内部の過程と、同じとは限らない（後付けの理屈になりうる）。採点には使わない。",
             f"出力の全文: `{raw_rel}`", ""]
    for norm, err in checked:
        head = f"## {norm['code']}  {norm['action']}" + (f"  {norm['shares']} 株  実行 {norm['exec_date']}" if norm["action"] in ("買い", "売り") else "")
        lines += [head + ("" if not err else f"  （無効: {'、'.join(err)}）"), ""]
        if norm.get("exit_condition"):
            lines.append(f"- 撤退の条件: {norm['exit_condition']}")
        lines += [f"- 理由: {norm['reason']}", f"- 検討のメモ: {norm.get('memo') or '（なし）'}", ""]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def record(root: Path, output: Path, model: str, trial: bool = False, holdings: dict | None = None, cash: int | None = None, cost: dict | None = None) -> dict:
    holdings = holdings or {}
    cash = CAPITAL if cash is None else int(cash)
    draw = latest_draw(root, trial)
    asof = draw["asof"]
    codes = list(dict.fromkeys(draw["codes"] + draw.get("holdings", []) + list(holdings)))
    paths = report_paths(root, codes, asof)
    dossiers = {c: json.loads(p.read_text(encoding="utf-8")) for c, p in paths.items() if p.exists()}
    rsha = {c: sha256_file(p) for c, p in paths.items() if p.exists()}
    text = output.read_text(encoding="utf-8")
    raw_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    raw_dir = root / "results" / ("paper_trial" if trial else "paper") / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_rel = (raw_dir / f"{asof}_{raw_sha[:12]}.txt")
    raw_rel.write_text(text, encoding="utf-8")
    led = AppendOnlyLedger(ledger_path(root, trial))
    base = {"asof": asof, "model": model, "model_is_default": model == MODEL, "raw_sha256": raw_sha, "raw_path": str(raw_rel.relative_to(root).as_posix()),
            "draw_seq": draw.get("seq"), "cash_before": cash, "holdings_before": holdings}
    rows, perr = parse_output(text)
    n_valid = n_invalid = 0
    if rows is None:
        led.append_event("paper_decision_malformed", {**base, "error": perr})
        n_invalid = None
    else:
        checked = validate(rows, dossiers, asof, holdings, cash)
        write_log((root / "results" / "paper_trial" / "log" if trial else LOG_DIR) / f"{asof}_ai.md", asof, model, checked, base["raw_path"])   # 試運転は、試運転の置き場所
        for norm, err in checked:
            led.append_event("paper_decision", {**base, **norm, "report_sha256": rsha.get(norm["code"]), "valid": not err, "errors": err})
            n_valid += not err
            n_invalid += bool(err)
        missing = sorted(set(codes) - {n["code"] for n, _ in checked})
        if missing:
            led.append_event("paper_decision_missing", {**base, "codes": missing, "note": "渡したレポートのうち、出力に行がない銘柄（見送りとして扱う）"})
    if cost is not None:
        led.append_event("paper_cost", {"asof": asof, "model": model, **cost, "n_reports": len(dossiers),
                                        "malformed_rows": (n_invalid if n_invalid is not None else "whole_output")})
    return {"asof": asof, "parsed": rows is not None, "parse_error": perr, "valid": n_valid, "invalid": n_invalid, "raw": base["raw_path"], "ledger": led.verify()}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["prompt", "record"])
    ap.add_argument("--root", default="data/jquants")
    ap.add_argument("--trial", action="store_true")
    ap.add_argument("--first-exec", default=None, help="prompt: 実行できる最初の日 YYYY-MM-DD（指示文に書く。省略なら従来の文）")
    ap.add_argument("--stage", action="store_true", help="prompt: レポート（.md）と指示文を work/paper_inputs/<基準日>/ にコピーする（サブエージェントが data/ を読めないため）。台帳に paper_input_staged を足す")
    ap.add_argument("--cleanup", action="store_true", help="record: 記録のあと、work/paper_inputs/<基準日>/ を消す")
    ap.add_argument("--output", default=None, help="record: Opus 5.5 の出力を保存したファイル")
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--report-seconds", type=float, default=None)
    ap.add_argument("--opus-seconds", type=float, default=None)
    ap.add_argument("--input-tokens", type=int, default=None)
    ap.add_argument("--output-tokens", type=int, default=None)
    ap.add_argument("--total-tokens", type=int, default=None, help="入力・出力の内訳が分からないときの合計（サブエージェント経由など）")
    ap.add_argument("--path", default=None, help="呼び出しの経路（例: 'subagent' ／ 'api'）")
    ap.add_argument("--effort", default=None, help="呼び出しの effort（例: low / medium / high。分からなければ省略 → 台帳には 'default'）")
    ap.add_argument("--tools", default=None, help="呼び出しに許したツール（例: 'Read'。分からなければ省略 → 台帳には null）")
    ap.add_argument("--yen", type=float, default=None)
    ap.add_argument("--unit-price", default=None, help="費用の換算の単価と日付（例: '入力 $x/MTok・出力 $y/MTok・1$=150円・2026-11-17'）")
    a = ap.parse_args()
    root = Path(a.root)
    import paper_sim  # noqa: E402
    st = paper_sim.ai_state(root, a.trial)
    if a.cmd == "prompt":
        dr = latest_draw(root, a.trial)
        codes = list(dict.fromkeys(dr["codes"] + dr.get("holdings", []) + list(st["holdings"])))
        md = [p.with_suffix(".md").resolve() for p in report_paths(root, codes, dr["asof"]).values()]
        miss = [str(p) for p in md if not p.exists()]
        if miss:
            sys.exit(f"レポートがない: {miss}")
        out = root / "results" / ("paper_trial" if a.trial else "paper") / f"prompt_{dr['asof']}.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        text = build_prompt(dr["asof"], md, st["holdings"], st["cash"], a.first_exec)
        out.write_text(text, encoding="utf-8")
        info = {"prompt": str(out), "reports": len(md), "cash": st["cash"], "holdings": st["holdings"], "allowed_tools": list(ALLOWED_TOOLS)}
        if a.stage:
            wd = WORK_DIR / dr["asof"]
            staged = stage_inputs(md, wd)
            stext = build_prompt(dr["asof"], staged, st["holdings"], st["cash"], a.first_exec)
            (wd / "prompt.txt").write_text(stext, encoding="utf-8")
            AppendOnlyLedger(ledger_path(root, a.trial)).append_event("paper_input_staged", {
                "asof": dr["asof"], "first_exec": a.first_exec, "n_reports": len(md), "work_dir": wd.relative_to(ROOT).as_posix(),
                "prompt_sha256_original": sha256_file(out), "prompt_sha256_staged": sha256_file(wd / "prompt.txt"),      # ファイルのバイト列のハッシュ（Windows では改行が CRLF になる）
               
                "report_sha256": {p.name: sha256_file(p) for p in md}, "staged_sha256": {p.name: sha256_file(p) for p in staged}})
            info.update(staged_prompt=str(wd / "prompt.txt"), suggested_output=str(wd / "output.json"))
        print(json.dumps(info, ensure_ascii=False))
    else:
        if not a.output:
            sys.exit("--output が必要")
        cost = None
        if any(v is not None for v in (a.opus_seconds, a.input_tokens, a.output_tokens, a.total_tokens, a.yen, a.effort, a.tools)):
            dr = latest_draw(root, a.trial)
            t = dr.get("timing") or {}
            cost = {"report_seconds_total": a.report_seconds if a.report_seconds is not None else t.get("reports_total_s"), "report_seconds_max": t.get("reports_max_s"),
                    "prepare_seconds": t.get("prepare_s"), "opus_seconds": a.opus_seconds, "input_tokens": a.input_tokens, "output_tokens": a.output_tokens,
                    "total_tokens": a.total_tokens, "call_path": a.path, "effort": a.effort or "default", "tools": a.tools, "yen": a.yen, "unit_price": a.unit_price}
        res = record(root, Path(a.output), a.model, a.trial, st["holdings"], st["cash"], cost)
        if a.cleanup:
            res["cleanup"] = cleanup_inputs(WORK_DIR / res["asof"])
        print(json.dumps(res, ensure_ascii=False, indent=1))
