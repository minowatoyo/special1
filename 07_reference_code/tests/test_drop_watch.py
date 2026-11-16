"""大幅下落の後の記録（合成データ）。局面の検出、基準 2・3・5 の判定、局面ごとの集計。"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "w5"))
import drop_watch as dw  # noqa: E402


def _rets(n, drops):
    r = np.zeros(n)
    r[0] = np.nan
    for i, v in drops.items():
        r[i] = v
    return r


def test_latest_episode_uses_first_day_and_deep_flag():
    r = _rets(200, {10: -0.031, 40: -0.032, 50: -0.045, 60: -0.031})
    ep = dw.latest_episode(r, 100)
    assert ep["t"] == 40 and ep["days"] == [40, 50, 60] and ep["deep"]      # 40→50→60 は 21 日以内の鎖。10 は別の局面
    assert dw.latest_episode(r, 30)["t"] == 10 and not dw.latest_episode(r, 30)["deep"]
    assert dw.latest_episode(_rets(50, {}), 40) is None
    assert dw.latest_episode(r, 39)["t"] == 10                              # 基準日より後の下落日は、見ない


def test_judge_each_criterion():
    ok = dict(z=0.2, disclosed=False, pre_excess=-0.02, sigma=0.02, retrace=0.3, age=3)
    assert dw.judge(**ok)["eligible"]
    assert not dw.judge(**{**ok, "z": -1.16})["c2_z"]                        # 楽天のような、個別に売られた
    assert not dw.judge(**{**ok, "z": 1.98})["eligible"]
    assert not dw.judge(**{**ok, "disclosed": True})["eligible"]
    assert not dw.judge(**{**ok, "pre_excess": -0.10})["c3_not_already_falling"]   # -0.02*sqrt(21)=-0.0917 より下
    assert dw.judge(**{**ok, "pre_excess": -0.09})["c3_not_already_falling"]
    assert not dw.judge(**{**ok, "retrace": 1.005})["c5_retrace_below_half"]  # 11-13 の TOPIX
    assert not dw.judge(**{**ok, "retrace": 0.5})["c5_retrace_below_half"]    # ちょうど 0.5 は、届いた
    assert not dw.judge(**{**ok, "age": 64})["eligible"]
    assert not dw.judge(**{**ok, "z": float("nan")})["eligible"]


def test_window_rows_is_clipped_by_asof():
    assert dw.window_rows(100, 102, 500) == (95, 102)                        # 基準日より後の開示は、知らない
    assert dw.window_rows(3, 50, 500) == (0, 8)
    assert dw.window_rows(100, 400, 120) == (95, 105)


def test_episode_diffs_averages_within_episode_first():
    rows = [{"episode": "A", "diff": 0.10}, {"episode": "A", "diff": 0.20}, {"episode": "B", "diff": -0.05}, {"episode": "C", "diff": None}]
    d = dw.episode_diffs(rows)
    assert d["episodes"] == 2 and abs(d["mean_over_episodes"] - 0.05) < 1e-9 and d["positive_episodes"] == 1
    assert "結論を出さない" in d["conclusion"]
    assert dw.episode_diffs([])["mean_over_episodes"] is None
