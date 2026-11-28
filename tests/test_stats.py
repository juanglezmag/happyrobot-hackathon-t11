import pytest

from hr_opt.mock_platform import DEFAULT_SCENARIOS, MockPlatform
from hr_opt.stats import mcnemar_exact, paired_counts

TRAIN = [s for s in DEFAULT_SCENARIOS if s.split == "train"]
SEEDS = range(10)
GOOD = (
    "You are a consultative sales agent. Do discovery: ask questions to understand needs. "
    "Address concerns and handle each objection. Do not close early. Summarize before asking."
)


def test_mcnemar_known_values():
    assert mcnemar_exact(0, 0) == 1.0
    assert mcnemar_exact(10, 0) == pytest.approx(1 / 1024)
    assert mcnemar_exact(5, 5, "two-sided") == pytest.approx(1.0)


def test_detects_real_improvement():
    p = MockPlatform()
    base = p.get_version()
    cand = p.create_candidate(base.id, GOOD)
    counts = paired_counts(p.run_eval(base.id, TRAIN, SEEDS), p.run_eval(cand.id, TRAIN, SEEDS))
    assert counts.b > counts.c
    assert mcnemar_exact(counts.b, counts.c) < 0.01


def test_no_signal_without_change():
    p = MockPlatform()
    base = p.get_version()
    clone = p.create_candidate(base.id, base.prompt, note="identical")
    counts = paired_counts(p.run_eval(base.id, TRAIN, SEEDS), p.run_eval(clone.id, TRAIN, SEEDS))
    assert counts.b == counts.c == 0
    assert mcnemar_exact(counts.b, counts.c) == 1.0


def test_unpaired_data_is_rejected():
    p = MockPlatform()
    v = p.get_version().id
    with pytest.raises(ValueError):
        paired_counts(p.run_eval(v, TRAIN, range(3)), p.run_eval(v, TRAIN, range(4)))
