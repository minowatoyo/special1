"""paper_ai.py: 作業用コピー（stage）・後始末・「実行できる最初の日」の差し込み。合成データのみ。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "w5"))
import paper_ai as PA  # noqa: E402


def _mk(tmp_path, names=("11110_2026-12-01.md", "22220_2026-12-01.md")):
    src = tmp_path / "data" / "results" / "deep"
    src.mkdir(parents=True)
    out = []
    for n in names:
        p = src / n
        p.write_text(f"# {n}\n集計だけ\n", encoding="utf-8")
        out.append(p)
    return out


def test_prompt_default_is_unchanged_and_first_exec_is_inserted(tmp_path):
    md = _mk(tmp_path)
    base = PA.build_prompt("2026-12-01", md, {}, 3_000_000)
    assert "実行は、基準日の翌営業日の始値か、それより後の日（日付は、あなたが選ぶ）。" in base          # 従来の文のまま（省略時）
    withx = PA.build_prompt("2026-12-01", md, {}, 3_000_000, "2026-12-03")
    assert "実行は、2026-12-03 の始値か、それより後の日（日付は、あなたが選ぶ。2026-12-03 より前の日は選べない）。" in withx
    assert "基準日の翌営業日の始値か" not in withx
    assert base.replace("実行は、基準日の翌営業日の始値か、それより後の日（日付は、あなたが選ぶ）。", "X") == \
        withx.replace("実行は、2026-12-03 の始値か、それより後の日（日付は、あなたが選ぶ。2026-12-03 より前の日は選べない）。", "X")     # ほかの行は同じ


def test_stage_copies_md_only_and_staged_prompt_differs_only_in_paths(tmp_path):
    md = _mk(tmp_path)
    wd = tmp_path / "work" / "paper_inputs" / "2026-12-01"
    staged = PA.stage_inputs(md, wd)
    assert [p.name for p in staged] == [p.name for p in md]
    assert all(p.read_bytes() == q.read_bytes() for p, q in zip(md, staged))                  # 中身は同じ（ハッシュが一致する）
    assert all(str(p).startswith(str((wd / "deep").resolve())) for p in staged)
    a = PA.build_prompt("2026-12-01", md, {}, 3_000_000, "2026-12-03")
    b = PA.build_prompt("2026-12-01", staged, {}, 3_000_000, "2026-12-03")
    for p, q in zip(md, staged):
        b = b.replace(str(q), str(p))
    assert a == b                                                                              # 規則・出力の形は、一字も変わらない（パスの行だけ）


def test_stage_refuses_non_md(tmp_path):
    raw = tmp_path / "prices_daily.parquet"
    raw.write_bytes(b"x")
    with pytest.raises(ValueError):
        PA.stage_inputs([raw], tmp_path / "work" / "paper_inputs" / "2026-12-01")
    assert not (tmp_path / "work" / "paper_inputs" / "2026-12-01" / "deep" / "prices_daily.parquet").exists()


def test_cleanup_removes_only_paper_inputs_dir(tmp_path):
    md = _mk(tmp_path)
    wd = tmp_path / "work" / "paper_inputs" / "2026-12-01"
    PA.stage_inputs(md, wd)
    assert PA.cleanup_inputs(wd) is True and not wd.exists()
    other = tmp_path / "keep"
    other.mkdir()
    (other / "f.txt").write_text("x")
    assert PA.cleanup_inputs(other) is False and (other / "f.txt").exists()                   # paper_inputs の下以外は、消さない
    assert md[0].exists()                                                                      # 元のレポートは、そのまま


def test_work_dir_is_outside_data_and_ignored_by_git():
    root = Path(__file__).resolve().parents[2]
    assert PA.WORK_DIR == root / "work" / "paper_inputs"
    assert "data" not in PA.WORK_DIR.relative_to(root).parts
    assert "work/paper_inputs/" in (root / ".gitignore").read_text(encoding="utf-8")
