"""Paired statistics for small samples."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from math import ceil, comb, erfc, sqrt
from statistics import NormalDist
from typing import Literal

from hr_opt.contracts import EvalResult


@dataclass(frozen=True)
class PairedCounts:
    both: int  # both converted
    neither: int
    b: int  # baseline failed, candidate converted (wins)
    c: int  # baseline converted, candidate failed (losses)
    excluded: int = 0  # keys dropped because either side's trace errored (meta["error"])

    @property
    def n(self) -> int:
        return self.both + self.neither + self.b + self.c


def paired_counts(baseline: EvalResult, candidate: EvalResult) -> PairedCounts:
    """Pair traces by (scenario, seed). Raises if the key sets differ: unpaired data is a bug.

    A key whose trace errored on either side (`meta["error"]`, e.g. a persistent API failure)
    is dropped from BOTH sides, so a failure never counts as a loss for one version only.
    The number of dropped keys is reported as `excluded`.
    """
    bk, ck = baseline.by_key(), candidate.by_key()
    if bk.keys() != ck.keys():
        missing = bk.keys() ^ ck.keys()
        raise ValueError(f"unpaired traces: {sorted(missing)[:5]}...")
    both = neither = b = c = excluded = 0
    for k, bt in bk.items():
        if bt.meta.get("error") or ck[k].meta.get("error"):
            excluded += 1
            continue
        x, y = bt.converted, ck[k].converted
        if x and y:
            both += 1
        elif not x and not y:
            neither += 1
        elif y:
            b += 1
        else:
            c += 1
    return PairedCounts(both, neither, b, c, excluded)


def mcnemar_exact(
    b: int, c: int, alternative: Literal["greater", "two-sided"] = "greater"
) -> float:
    """Exact McNemar p-value via binomial test on discordant pairs.

    `greater` tests H1: candidate better than baseline (b > c).
    """
    n = b + c
    if n == 0:
        return 1.0

    def pmf(k: int) -> float:
        return comb(n, k) / 2**n

    if alternative == "greater":
        return min(1.0, sum(pmf(k) for k in range(b, n + 1)))
    observed = pmf(b)
    return min(1.0, sum(pmf(k) for k in range(n + 1) if pmf(k) <= observed + 1e-12))


# ---------------------------------------------------------------- unpaired (stage 2, HappyRobot)
# Buyers there cannot be seeded, so arms are independent samples: two-proportion z-test, or
# Cochran-Mantel-Haenszel when the buyer type (stratum) is known. Everything is stdlib.

_N = NormalDist()


@dataclass(frozen=True)
class TwoProportionResult:
    p_champion: float
    p_candidate: float
    diff: float  # candidate - champion
    z: float
    p_value: float  # for the requested alternative
    alternative: str
    ci95: tuple[float, float]  # unpooled Wald CI of the difference (descriptive)


def two_proportion_test(
    x_champion: int,
    n_champion: int,
    x_candidate: int,
    n_candidate: int,
    alternative: Literal["greater", "two-sided"] = "greater",
    continuity: bool = False,
) -> TwoProportionResult:
    """Pooled two-proportion z-test (independent samples).

    `greater` is the one-sided H1 candidate > champion (the promotion question);
    `two-sided` is H1 candidate != champion. z uses the pooled standard error (variance under
    H0). `continuity=True` applies the Yates correction (|diff| reduced by 1/2 (1/n1 + 1/n2)).
    """
    if min(n_champion, n_candidate) <= 0 or not (
        0 <= x_champion <= n_champion and 0 <= x_candidate <= n_candidate
    ):
        raise ValueError("need 0 <= x <= n and n > 0 in both arms")
    p1, p2 = x_champion / n_champion, x_candidate / n_candidate
    diff = p2 - p1
    pool = (x_champion + x_candidate) / (n_champion + n_candidate)
    se0 = sqrt(pool * (1 - pool) * (1 / n_champion + 1 / n_candidate))
    adj = 0.5 * (1 / n_champion + 1 / n_candidate) if continuity else 0.0
    eff = max(0.0, abs(diff) - adj) * (1 if diff >= 0 else -1)
    if se0 == 0:  # both arms all-success or all-failure: no evidence either way
        z, p = 0.0, 1.0
    else:
        z = eff / se0
        p = _N.cdf(-z) if alternative == "greater" else erfc(abs(z) / sqrt(2))
    se1 = sqrt(p1 * (1 - p1) / n_champion + p2 * (1 - p2) / n_candidate)
    ci = (diff - _N.inv_cdf(0.975) * se1, diff + _N.inv_cdf(0.975) * se1)
    return TwoProportionResult(p1, p2, diff, z, min(1.0, p), alternative, ci)


@dataclass(frozen=True)
class CMHResult:
    chi2: float  # CMH statistic, 1 df
    z: float  # signed square root (positive = candidate better), continuity-corrected
    p_two_sided: float
    p_greater: float  # one-sided H1: candidate > champion
    odds_ratio: float | None  # Mantel-Haenszel common odds ratio (None if undefined)
    risk_diff: float | None  # Mantel-Haenszel weighted risk difference
    strata_used: int


def cmh_test(tables: Sequence[tuple[int, int, int, int]], continuity: bool = True) -> CMHResult:
    """Cochran-Mantel-Haenszel test of conditional independence over 2x2 strata.

    Each table is (cand_success, cand_fail, champ_success, champ_fail). Statistic
    (sum(a - E))^2 / sum(Var) with E = n_cand * m_success / N, hypergeometric variance
    n_cand n_champ m_succ m_fail / (N^2 (N-1)), and the usual continuity correction 0.5
    (as R's mantelhaen.test). Strata with N < 2 carry no information and are skipped.
    """
    num = var = 0.0
    r_num = r_den = s_num = s_den = 0.0
    used = 0
    for a, b, c, d in tables:
        if min(a, b, c, d) < 0:
            raise ValueError("negative count in a stratum")
        n1, n2, m1, m0 = a + b, c + d, a + c, b + d
        n = n1 + n2
        if n < 2:
            continue
        used += 1
        num += a - n1 * m1 / n
        var += n1 * n2 * m1 * m0 / (n * n * (n - 1))
        r_num += a * d / n
        r_den += b * c / n
        s_num += (a * n2 - c * n1) / n
        s_den += n1 * n2 / n
    if used == 0 or var == 0:
        return CMHResult(0.0, 0.0, 1.0, 1.0, None, None, used)
    cc = 0.5 if continuity else 0.0
    mag = max(0.0, abs(num) - cc)
    chi2 = mag * mag / var
    z = (1 if num >= 0 else -1) * mag / sqrt(var)
    return CMHResult(
        chi2,
        z,
        erfc(sqrt(chi2 / 2)),
        _N.cdf(-z),
        r_num / r_den if r_den > 0 else None,
        s_num / s_den if s_den > 0 else None,
        used,
    )


def sample_size(
    p_baseline: float,
    mde: float,
    alpha: float = 0.05,
    power: float = 0.8,
    alternative: Literal["greater", "two-sided"] = "greater",
    continuity: bool = False,
    strata: Sequence[tuple[float, float]] | None = None,
) -> int:
    """Sample size PER ARM for a two-proportion test detecting p_baseline -> p_baseline + mde.

    n = (z_a sqrt(2 pbar qbar) + z_b sqrt(p1 q1 + p2 q2))^2 / mde^2 (z_a is one-sided for
    `greater`, alpha/2 for two-sided). `continuity=True` adds the Fleiss correction
    n' = n/4 (1 + sqrt(1 + 4/(n mde)))^2. `strata` = [(weight, baseline_rate), ...] (weights are
    normalized, equal absolute MDE and proportional allocation) averages the variance terms over
    strata, an approximation of the CMH design; it is only worth it when baselines differ a lot.
    """
    if not (0 < alpha < 1 and 0 < power < 1 and mde > 0):
        raise ValueError("need 0 < alpha < 1, 0 < power < 1 and mde > 0")
    za = _N.inv_cdf(1 - (alpha if alternative == "greater" else alpha / 2))
    zb = _N.inv_cdf(power)
    groups = list(strata) if strata else [(1.0, p_baseline)]
    total = sum(w for w, _ in groups)
    v0 = v1 = 0.0
    for w, p1 in groups:
        p2 = p1 + mde
        if not (p1 >= 0 and p2 <= 1) or w < 0:
            raise ValueError(f"baseline {p1} + mde {mde} must stay within [0, 1]")
        pbar = (p1 + p2) / 2
        v0 += w / total * 2 * pbar * (1 - pbar)
        v1 += w / total * (p1 * (1 - p1) + p2 * (1 - p2))
    n = (za * sqrt(v0) + zb * sqrt(v1)) ** 2 / mde**2
    if continuity:
        n = n / 4 * (1 + sqrt(1 + 4 / (n * mde))) ** 2
    return ceil(n - 1e-9)
