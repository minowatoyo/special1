"""市場全体の大幅下落の後（合成データ）。局面のまとめ、β と残差の z、戻りの割合。"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "w5"))
import market_drop_study as md  # noqa: E402


def test_episode_ids_chain_and_gap():
    # 21 営業日以内は同じ局面（鎖状）。22 日あくと新しい局面
    assert md.episode_ids([10, 31, 52, 74, 75]) == [1, 1, 1, 2, 2]
    assert md.episode_ids([]) == []


def test_beta_sigma_recovers_known_values():
    rng = np.random.default_rng(0)
    m = rng.normal(0, 0.01, 250)
    r = np.column_stack([1.5 * m + rng.normal(0, 0.005, 250), 0.5 * m + rng.normal(0, 0.002, 250)])
    r[:200, 1] = np.nan                                  # 有効 50 日 < 120 → NaN
    b, s, n = md.beta_sigma(r, m)
    assert abs(b[0] - 1.5) < 0.1 and abs(s[0] - 0.005) < 0.0007
    assert np.isnan(b[1]) and np.isnan(s[1]) and n[1] == 50


def test_beta_sigma_exact_fit_has_zero_sigma():
    m = np.linspace(-0.02, 0.02, 200)
    b, s, _ = md.beta_sigma((2.0 * m + 0.001)[:, None], m)
    assert abs(b[0] - 2.0) < 1e-9 and s[0] < 1e-9


def test_classify_boundaries():
    z = np.array([-3, -2, -1.5, -1, 0, 0.99, 1, 2, np.nan])
    assert list(md.classify(z)) == [0, 0, 1, 1, 2, 2, 3, 3, -1]


def test_recovery_fraction_and_episode_summary():
    c = np.full(100, 100.0)
    c[10] = 90.0                                         # t=10: 前日 100 → 90
    c[11:] = 95.0
    assert md.recovery_fraction(c, 10, 1) == 0.5
    c[14] = 100.0
    s = md.episode_summary(c, 10)
    assert s["days_to_0.5"] == 1 and s["days_to_1.0"] == 4
    assert s["second_bottom_21d"] is False
    c[15] = 89.0                                         # t の終値を下回る → 二番底
    assert md.episode_summary(c, 10)["second_bottom_21d"] is True
    # 届かない場合は None
    d = np.full(100, 100.0)
    d[10] = 90.0
    d[11:] = 91.0
    assert md.episode_summary(d, 10)["days_to_0.5"] is None


def test_adj_excess_and_bin_means():
    ex = md.adj_excess(np.array([100.0]), np.array([110.0]), np.array([2.0]), 100.0, 103.0)
    assert abs(ex[0] - (0.10 - 2 * 0.03)) < 1e-12
    out = md.episode_bin_means(np.array([0.1, 0.3, np.nan, -0.2]), np.array([0, 0, 0, 2]))
    assert out[0] == {"n": 2, "mean": 0.2} or (out[0]["n"] == 2 and abs(out[0]["mean"] - 0.2) < 1e-12)
    assert out[1] == {"n": 0, "mean": None} and out[2]["n"] == 1
    a = md.across_episodes([{"mean": 0.1}, {"mean": -0.05}, {"mean": None}])
    assert a["episodes"] == 2 and a["positive_episodes"] == 1 and abs(a["mean_over_episodes"] - 0.025) < 1e-12
