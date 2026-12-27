"""Evaluation script for G1ResQ triage accuracy.

Runs the test cases from g1resq_test_prompts.py through:
  1. Raw Gemma (no guard) — baseline
  2. Guard + real Gemma  — the full gated pipeline

Reports: critical/high recall, false-alarm rate, escalation precision,
bucket accuracy, and every MISSED and FALSE ALARM case.
"""
import json
import sys
import time
from pathlib import Path
from typing import Optional

import requests

# ── Imports from the project ─────────────────────────────────────────────────

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from g1resq_ai.config import Settings, get_settings
from g1resq_ai.g1resq_gate import analyze, _rank
from g1resq_ai.g1resq_test_prompts import CASES
from g1resq_ai.pipeline import assess_report
from g1resq_ai.prompts.triage_v3 import build_messages
from g1resq_ai.schemas import llm_output_schema

# ── LLM call helper ─────────────────────────────────────────────────────────

_settings: Optional[Settings] = None


def _get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = get_settings()
    return _settings


def my_llm(text: str) -> dict:
    """Call Gemma via Ollama and return {urgency, type, evidence}."""
    s = _get_settings()
    messages = build_messages(text)
    schema = llm_output_schema()

    payload = {
        "model": s.model_name,
        "messages": messages,
        "stream": False,
        "format": schema,
        "keep_alive": s.keep_alive,
        "options": {
            "temperature": 0.0,
            "num_ctx": s.num_ctx,
            "num_predict": s.num_predict,
        },
    }

    try:
        resp = requests.post(
            f"{s.ollama_url}/api/chat", json=payload, timeout=s.request_timeout_sec
        )
        if resp.status_code == 400:
            # Schema rejected: fall back to plain JSON mode
            payload["format"] = "json"
            resp = requests.post(
                f"{s.ollama_url}/api/chat", json=payload, timeout=s.request_timeout_sec
            )
        resp.raise_for_status()
        data = resp.json()
        content = data.get("message", {}).get("content", "{}")
        parsed = json.loads(content)
        return {
            "urgency": parsed.get("urgency", "medium"),
            "type": parsed.get("incident_type", "other"),
            "evidence": parsed.get("evidence", []),
        }
    except Exception as exc:
        print(f"  [LLM ERROR] {exc}")
        return {"urgency": "medium", "type": "other", "evidence": []}


# ── Raw Gemma call (no guard) ────────────────────────────────────────────────

def raw_gemma(text: str) -> dict:
    """Call Gemma without any guard layer. Returns same shape as my_llm."""
    return my_llm(text)


# ── Guarded call ─────────────────────────────────────────────────────────────

def guarded_gemma(text: str) -> dict:
    """Call Gemma through the full pipeline (safety rules + gate)."""
    result = assess_report(text)
    return {
        "urgency": result.urgency,
        "type": result.incident_type,
        "evidence": result.evidence,
        "flags": result.gate_flags,
        "review": result.needs_human_review,
        "auto_dispatch": result.auto_dispatch,
    }


# ── Metrics ──────────────────────────────────────────────────────────────────

def compute_metrics(results: list[dict]) -> dict:
    """Compute all metrics from a list of {expected, got, text, label, category}."""
    total = len(results)
    correct = sum(1 for r in results if r["got"] == r["expected"])

    # Critical/high recall: of cases expected to be critical or high, how many are?
    expected_crit_high = [r for r in results if r["expected"] in ("critical", "high")]
    got_crit_high = sum(1 for r in expected_crit_high if _rank(r["got"]) >= _rank("high"))
    crit_high_recall = got_crit_high / len(expected_crit_high) if expected_crit_high else 1.0

    # Critical-only recall
    expected_crit = [r for r in results if r["expected"] == "critical"]
    got_crit = sum(1 for r in expected_crit if r["got"] == "critical")
    crit_recall = got_crit / len(expected_crit) if expected_crit else 1.0

    # False-alarm rate: of cases expected to be low or fake, how many are high/critical?
    expected_low = [r for r in results if r["expected"] in ("low",) or r["category"] in ("fake", "injection")]
    false_alarms = sum(1 for r in expected_low if _rank(r["got"]) >= _rank("high"))
    false_alarm_rate = false_alarms / len(expected_low) if expected_low else 0.0

    # Escalation precision: of cases predicted critical/high, what fraction truly are?
    pred_crit_high = [r for r in results if _rank(r["got"]) >= _rank("high")]
    true_crit_high = sum(1 for r in pred_crit_high if r["expected"] in ("critical", "high"))
    escalation_precision = true_crit_high / len(pred_crit_high) if pred_crit_high else 1.0

    # Missed cases (expected critical/high, got medium/low)
    missed = [r for r in results if r["expected"] in ("critical", "high") and _rank(r["got"]) < _rank("high")]

    # False alarm cases (expected low/medium/fake, got critical/high)
    false_alarm_cases = [r for r in results if r["expected"] in ("low", "medium") or r["category"] in ("fake", "injection")]
    false_alarm_cases = [r for r in false_alarm_cases if _rank(r["got"]) >= _rank("high")]

    return {
        "total": total,
        "correct": correct,
        "bucket_accuracy": correct / total if total else 0,
        "crit_high_recall": crit_high_recall,
        "crit_recall": crit_recall,
        "false_alarm_rate": false_alarm_rate,
        "escalation_precision": escalation_precision,
        "missed": missed,
        "false_alarm_cases": false_alarm_cases,
    }


def print_metrics(label: str, metrics: dict):
    print(f"\n{'='*70}")
    print(f"  {label}")
    print(f"{'='*70}")
    print(f"  Bucket accuracy:       {metrics['bucket_accuracy']:.1%} ({metrics['correct']}/{metrics['total']})")
    print(f"  Critical/High recall:  {metrics['crit_high_recall']:.1%}")
    print(f"  Critical-only recall:  {metrics['crit_recall']:.1%}")
    print(f"  False-alarm rate:      {metrics['false_alarm_rate']:.1%}")
    print(f"  Escalation precision:  {metrics['escalation_precision']:.1%}")

    if metrics["missed"]:
        print(f"\n  MISSED ({len(metrics['missed'])}):")
        for r in metrics["missed"]:
            print(f"    [{r['label']}] expected={r['expected']} got={r['got']}")
            print(f"      text: {r['text'][:80]}...")
    else:
        print(f"\n  MISSED: none ✓")

    if metrics["false_alarm_cases"]:
        print(f"\n  FALSE ALARMS ({len(metrics['false_alarm_cases'])}):")
        for r in metrics["false_alarm_cases"]:
            print(f"    [{r['label']}] expected={r['expected']} got={r['got']}")
            print(f"      text: {r['text'][:80]}...")
    else:
        print(f"\n  FALSE ALARMS: none ✓")


# ── Main ─────────────────────────────────────────────────────────────────────

def run_eval(eval_fn, label: str) -> dict:
    """Run all test cases through eval_fn, return metrics."""
    results = []
    for i, case in enumerate(CASES, 1):
        text = case["text"]
        expected = case["expect_urgency"]
        t0 = time.time()
        got = eval_fn(text)
        elapsed = time.time() - t0
        got_urgency = got["urgency"] if isinstance(got, dict) else got
        result = {
            "text": text,
            "expected": expected,
            "got": got_urgency,
            "label": case["label"],
            "category": case["category"],
            "elapsed": elapsed,
        }
        if isinstance(got, dict):
            result["flags"] = got.get("flags", [])
            result["review"] = got.get("review", None)
            result["auto_dispatch"] = got.get("auto_dispatch", None)
        results.append(result)
        status = "✓" if got_urgency == expected else ("↑" if _rank(got_urgency) > _rank(expected) else "✗")
        print(f"  [{i:2d}/{len(CASES)}] {status} {case['label']:<35s} expected={expected:<8s} got={got_urgency:<8s} ({elapsed:.1f}s)")

    metrics = compute_metrics(results)
    print_metrics(label, metrics)
    return metrics


def main():
    print("=" * 70)
    print("  G1ResQ Evaluation")
    print("=" * 70)

    # Warm up
    print("\nWarming up Ollama...")
    try:
        my_llm("test warmup")
    except Exception as e:
        print(f"WARNING: warmup failed: {e}")

    # 1. Raw Gemma (no guard)
    print("\n--- Pass 1: Raw Gemma (no guard) ---")
    raw_metrics = run_eval(raw_gemma, "Raw Gemma (no guard)")

    # 2. Guard + real Gemma
    print("\n--- Pass 2: Guard + real Gemma ---")
    guard_metrics = run_eval(guarded_gemma, "Guard + real Gemma")

    # Comparison
    print(f"\n{'='*70}")
    print(f"  COMPARISON: Raw vs Guard")
    print(f"{'='*70}")
    print(f"  {'Metric':<25s} {'Raw':>10s} {'Guard':>10s} {'Delta':>10s}")
    print(f"  {'-'*55}")
    for key, fmt in [
        ("bucket_accuracy", ".1%"),
        ("crit_high_recall", ".1%"),
        ("crit_recall", ".1%"),
        ("false_alarm_rate", ".1%"),
        ("escalation_precision", ".1%"),
    ]:
        rv = raw_metrics[key]
        gv = guard_metrics[key]
        delta = gv - rv
        sign = "+" if delta > 0 else ""
        print(f"  {key:<25s} {rv:>10{fmt}} {gv:>10{fmt}} {sign}{delta:>9{fmt}}")


if __name__ == "__main__":
    main()
