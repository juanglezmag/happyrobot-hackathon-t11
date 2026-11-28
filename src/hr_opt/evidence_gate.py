"""Lab: signal-quality gate on the failure profile, before the Brain diagnoses.

If the champion fails in only a handful of calls, or no pattern is backed by enough failed calls,
a diagnosis would be fitted to noise and the proposals would be re-testing nothing. The gate is a
deterministic function of the `FailureProfile` (counts only, no LLM) that says whether there is
enough signal, how confident we are, and why not. The loop logs a `no_signal` event with the
reasons, then extends the profile once with fresh disjoint profile seeds or stops.

It only gates diagnosis; it never promotes or rejects a candidate (principle 1).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from hr_opt.transcript import FailureProfile

Confidence = Literal["low", "medium", "high"]


@dataclass(frozen=True)
class GateResult:
    sufficient: bool
    confidence: Confidence
    failed_calls: int
    best_support: int  # failed calls showing the best-supported pattern
    supported_patterns: list[str] = field(default_factory=list)
    blocking_reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class EvidenceGate:
    min_failed_calls: int = 4  # fewer failures than this: nothing to learn from
    min_support: int = 2  # failed calls a pattern needs to count as a usable signal
    max_errored_frac: float = 0.3  # share of API-errored traces tolerated in the profile

    def __post_init__(self) -> None:
        if self.min_failed_calls < 1 or self.min_support < 1:
            raise ValueError("min_failed_calls and min_support must be >= 1")

    def assess(self, profile: FailureProfile) -> GateResult:
        failed = round(profile.n * (1.0 - profile.conversion))
        support = {p.pattern: round(p.share_of_failures * failed) for p in profile.patterns}
        supported = [p.pattern for p in profile.patterns if support[p.pattern] >= self.min_support]
        best = max(support.values(), default=0)
        reasons: list[str] = []
        if failed < self.min_failed_calls:
            reasons.append(f"only {failed} failed calls (need >= {self.min_failed_calls})")
        if failed >= self.min_failed_calls and not supported:
            reasons.append(
                f"no pattern in >= {self.min_support} failed calls (best support {best})"
            )
        total = profile.n + profile.errored
        if total and profile.errored / total > self.max_errored_frac:
            reasons.append(
                f"{profile.errored} of {total} calls errored (> {self.max_errored_frac:.0%})"
            )
        if reasons:
            confidence: Confidence = "low"
        elif failed >= 4 * self.min_failed_calls and best >= 4 * self.min_support:
            confidence = "high"
        elif failed >= 2 * self.min_failed_calls and best >= 2 * self.min_support:
            confidence = "medium"
        else:
            confidence = "low"
        return GateResult(
            sufficient=not reasons,
            confidence=confidence,
            failed_calls=failed,
            best_support=best,
            supported_patterns=supported,
            blocking_reasons=reasons,
        )
