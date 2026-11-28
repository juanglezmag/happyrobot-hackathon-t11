import pytest
from pydantic import ValidationError

from hr_opt.contracts import Decision, DecisionKind
from hr_opt.history import HistoryEntry, append_history, prompt_diff, read_history


def _decision(cid: str = "v1") -> Decision:
    return Decision(kind=DecisionKind.REJECT, champion_id="v0", candidate_id=cid, reason="x")


def test_prompt_diff_is_unified():
    d = prompt_diff("Pitch.\nClose.", "Pitch.\nAsk questions.")
    assert d.startswith("--- champion\n+++ candidate\n")
    assert "-Close." in d and "+Ask questions." in d and " Pitch." in d
    assert prompt_diff("same", "same") == ""


def test_append_is_append_only_and_roundtrips(tmp_path):
    path = tmp_path / "nested" / "history.jsonl"
    assert read_history(path) == []
    append_history(HistoryEntry(decision=_decision("v1"), diff="+a", iteration=1), path)
    append_history(HistoryEntry(decision=_decision("v2"), iteration=2), path)
    append_history(HistoryEntry(event="calibration", data={"alpha": 0.01}), path)
    entries = read_history(path)
    assert [e.event for e in entries] == ["decision", "decision", "calibration"]
    assert entries[0].decision.candidate_id == "v1" and entries[0].diff == "+a"
    assert entries[2].data == {"alpha": 0.01} and entries[2].decision is None
    assert len(path.read_text().splitlines()) == 3


def test_decision_event_requires_decision():
    with pytest.raises(ValidationError):
        HistoryEntry()
