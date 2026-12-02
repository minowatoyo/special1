"""build_processed.py --if-changed の判定（新しい取得もコードの変更もなければ飛ばす）。合成のディレクトリのみ。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "jquants"))
import build_processed as BP  # noqa: E402


def _root(tmp_path, checkpoint=b'{"files": []}\n'):
    (tmp_path / "_meta").mkdir()
    (tmp_path / "_meta" / "checkpoint.jsonl").write_bytes(checkpoint)
    out = tmp_path / "processed"
    out.mkdir()
    for n in BP.REQUIRED_OUTPUTS:
        (out / n).write_bytes(b"x")
    return out


def _stamp(out, tmp_path):
    (out / BP.STAMP).write_text(json.dumps({"signature": BP.source_signature(tmp_path)}), encoding="utf-8")


def test_skip_only_when_stamp_matches_and_outputs_exist(tmp_path):
    out = _root(tmp_path)
    assert BP.should_skip(tmp_path) is False                     # 印がない → 作る
    _stamp(out, tmp_path)
    assert BP.should_skip(tmp_path) is True                      # 同じ入力・同じコード・出力あり → 飛ばす
    (tmp_path / "_meta" / "checkpoint.jsonl").write_bytes(b'{"files": []}\n{"files": ["new"]}\n')
    assert BP.should_skip(tmp_path) is False                     # 新しい取得 → 作る


def test_rebuild_when_output_missing_or_stamp_broken(tmp_path):
    out = _root(tmp_path)
    _stamp(out, tmp_path)
    (out / "prices_daily.parquet").unlink()
    assert BP.should_skip(tmp_path) is False                     # 出力が欠けている → 作る
    (out / "prices_daily.parquet").write_bytes(b"x")
    assert BP.should_skip(tmp_path) is True
    (out / BP.STAMP).write_text("{壊れた", encoding="utf-8")
    assert BP.should_skip(tmp_path) is False                     # 印が壊れている → 作る


def test_signature_depends_on_code(tmp_path, monkeypatch):
    _root(tmp_path)
    a = BP.source_signature(tmp_path)
    fake = tmp_path / "fake_build.py"
    fake.write_text("# 変えたコード", encoding="utf-8")
    monkeypatch.setattr(BP, "__file__", str(fake))
    assert BP.source_signature(tmp_path) != a                    # 加工のコードが変われば、必ず作り直す
