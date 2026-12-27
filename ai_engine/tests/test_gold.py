"""Tests for gold dataset validation and evaluation harness metrics."""
from evaluation.gold import DEFAULT_GOLD_PATH, load_gold, summarize_gold
from evaluation.run_eval import _FakeEvalBackend, compute_metrics, evaluate


def test_gold_v0_is_valid_and_balanced():
    cases = load_gold()
    assert len(cases) >= 40
    summary = summarize_gold(cases)
    assert set(summary["urgency"].keys()) == {"critical", "high", "medium", "low"}
    assert "hinglish" in summary["language"]
    assert "hi" in summary["language"]
    assert "injection" in summary["category"]


def test_eval_harness_runs_with_fake_backend():
    cases = load_gold()[:10]
    metrics, rows = evaluate(cases, backend=_FakeEvalBackend(), verbose=False)
    assert metrics["total"] == 10
    assert len(rows) == 10
    assert 0.0 <= metrics["crit_high_recall"] <= 1.0
    assert 0.0 <= metrics["false_alarm_rate"] <= 1.0


def test_compute_metrics_identifies_missed_and_false_alarms():
    rows = [
        {"id": "1", "expected_urgency": "critical", "got_urgency": "medium", "expected_type": "medical", "got_type": "medical", "fallback_used": False, "unsupported_evidence": [], "latency_sec": 1.0},
        {"id": "2", "expected_urgency": "low", "got_urgency": "high", "expected_type": "other", "got_type": "other", "fallback_used": False, "unsupported_evidence": [], "latency_sec": 1.0},
    ]
    m = compute_metrics(rows)
    assert m["crit_high_recall"] == 0.0
    assert m["false_alarm_rate"] == 1.0
    assert len(m["missed"]) == 1
    assert len(m["false_alarms"]) == 1


def test_heldout_set_is_valid_and_separate_from_gold():
    heldout = load_gold(DEFAULT_GOLD_PATH.with_name("heldout_v1.jsonl"))
    assert len(heldout) == 40
    assert not {c.text.lower() for c in heldout} & {c.text.lower() for c in load_gold()}
