"""自前の BH（forecastlib.stats.bh_fdr）を、独立の実装（scipy.stats.false_discovery_control）と突き合わせる。合成データのみ。"""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from forecastlib.stats import bh_fdr  # noqa: E402

scipy_stats = pytest.importorskip("scipy.stats")


@pytest.mark.parametrize("seed,m", [(0, 5), (1, 12), (2, 50), (3, 200)])
def test_bh_fdr_matches_scipy(seed, m):
    rng = np.random.default_rng(seed)
    p = np.concatenate([rng.uniform(0, 0.02, m // 3), rng.uniform(0, 1, m - m // 3)])
    rng.shuffle(p)
    np.testing.assert_allclose(bh_fdr(p), scipy_stats.false_discovery_control(p, method="bh"), rtol=1e-12, atol=1e-12)


def test_bh_fdr_handles_nan_and_ties():
    p = np.array([0.01, np.nan, 0.01, 0.5, 0.5, 1.0])
    q = bh_fdr(p)
    assert np.isnan(q[1])
    ok = ~np.isnan(p)
    np.testing.assert_allclose(q[ok], scipy_stats.false_discovery_control(p[ok], method="bh"), rtol=1e-12)
