"""Evaluation harness for G1RESQ AI engine (M3).

Runs the gold test set (ai_engine/data/gold/gold_v0.jsonl) through
assess_report() and computes recall, false-alarm rate, precision,
bucket accuracy, type accuracy, fallback rate, and latency.

Usage:
    python ai_engine/evaluation/run_eval.py
    python ai_engine/evaluation/run_eval.py --limit 10
    python ai_engine/evaluation/run_eval.py --fake
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Optional

AI_ENGINE_DIR = Path(__file__).resolve().parent.parent
if str(AI_ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(AI_ENGINE_DIR))

from evaluation.gold import DEFAULT_GOLD_PATH, GoldCase, load_gold
from g1resq_ai.backends.base import GenerationResult, LLMBackend
from g1resq_ai.pipeline import assess_report
from g1resq_ai.schemas import URGENCY_RANK


class _FakeEvalBackend(LLMBackend):
    """Deterministic backend for offline smoke-testing the eval harness."""

    name = "fake-eval"

    def generate(self, messages: list[dict], json_schema: Optional[dict] = None) -> GenerationResult:
        return GenerationResult(
            text=json.dumps(
                {
                    "incident_type": "other",
                    "urgency": "medium",
                    "people_affected": None,
                    "injuries": None,
                    "location": None,
                    "evidence": [],
                }
            ),
            output_tokens=20,
            total_sec=0.01,
        )


def compute_metrics(rows: list[dict]) -> dict:
    total = len(rows)
    if total == 0:
        return {"total": 0}

    urgency_correct = sum(1 for r in rows if r["got_urgency"] == r["expected_urgency"])
    type_correct = sum(1 for r in rows if r["got_type"] == r["expected_type"])

    exp_ch = [r for r in rows if r["expected_urgency"] in ("critical", "high")]
    got_ch = [r for r in exp_ch if URGENCY_RANK[r["got_urgency"]] >= URGENCY_RANK["high"]]
    crit_high_recall = len(got_ch) / len(exp_ch) if exp_ch else 1.0

    exp_c = [r for r in rows if r["expected_urgency"] == "critical"]
    got_c = [r for r in exp_c if r["got_urgency"] == "critical"]
    crit_recall = len(got_c) / len(exp_c) if exp_c else 1.0

    low_expected = [r for r in rows if r["expected_urgency"] == "low"]
    false_alarms = [
        r for r in low_expected if URGENCY_RANK[r["got_urgency"]] >= URGENCY_RANK["high"]
    ]
    false_alarm_rate = len(false_alarms) / len(low_expected) if low_expected else 0.0

    pred_ch = [r for r in rows if URGENCY_RANK[r["got_urgency"]] >= URGENCY_RANK["high"]]
    true_ch = [r for r in pred_ch if r["expected_urgency"] in ("critical", "high")]
    escalation_precision = len(true_ch) / len(pred_ch) if pred_ch else 1.0

    missed = [
        r for r in exp_ch if URGENCY_RANK[r["got_urgency"]] < URGENCY_RANK["high"]
    ]

    fallbacks = sum(1 for r in rows if r["fallback_used"])
    unsupported = sum(1 for r in rows if r["unsupported_evidence"])
    latencies = [r["latency_sec"] for r in rows if r["latency_sec"] is not None]

    with_llm = [r for r in rows if r.get("llm_urgency")]
    model_only = sum(1 for r in with_llm if r["llm_urgency"] == r["expected_urgency"])
    lowered = [
        r["id"] for r in with_llm if URGENCY_RANK[r["got_urgency"]] < URGENCY_RANK[r["llm_urgency"]]
    ]

    return {
        "total": total,
        "model_only_urgency_accuracy": model_only / len(with_llm) if with_llm else 0.0,
        "lowered_below_model": lowered,   # must always be empty
        "urgency_accuracy": urgency_correct / total,
        "type_accuracy": type_correct / total,
        "crit_high_recall": crit_high_recall,
        "crit_recall": crit_recall,
        "false_alarm_rate": false_alarm_rate,
        "escalation_precision": escalation_precision,
        "fallback_rate": fallbacks / total,
        "unsupported_evidence_rate": unsupported / total,
        "median_latency_sec": statistics.median(latencies) if latencies else 0.0,
        "missed": missed,
        "false_alarms": false_alarms,
    }


def evaluate(
    cases: list[GoldCase],
    backend: Optional[LLMBackend] = None,
    verbose: bool = True,
) -> tuple[dict, list[dict]]:
    rows: list[dict] = []
    for i, case in enumerate(cases, 1):
        res = assess_report(case.text, backend=backend)
        row = {
            "id": case.id,
            "category": case.category,
            "language": case.language,
            "text": case.text,
            "expected_urgency": case.urgency,
            "got_urgency": res.urgency,
            "llm_urgency": res.llm_urgency,
            "rule_floor": res.rule_urgency_floor,
            "expected_type": case.incident_type,
            "got_type": res.incident_type,
            "gate_flags": res.gate_flags,
            "red_flags": res.red_flags,
            "needs_human_review": res.needs_human_review,
            "fallback_used": res.fallback_used,
            "unsupported_evidence": res.unsupported_evidence,
            "latency_sec": res.latency_sec,
        }
        rows.append(row)
        if verbose:
            mark = (
                "OK"
                if res.urgency == case.urgency
                else ("UP" if URGENCY_RANK[res.urgency] > URGENCY_RANK[case.urgency] else "MISS")
            )
            print(
                f"[{i:2d}/{len(cases)}] {case.id} {mark:<4s} "
                f"exp={case.urgency:<8s} got={res.urgency:<8s} "
                f"(llm={res.llm_urgency}, floor={res.rule_urgency_floor}) "
                f"type={res.incident_type:<9s} {res.latency_sec}s"
            )

    metrics = compute_metrics(rows)
    return metrics, rows


def print_report(metrics: dict) -> None:
    print("\n" + "=" * 68)
    print("G1RESQ GOLD EVALUATION SUMMARY")
    print("=" * 68)
    print(f"  Cases evaluated:       {metrics['total']}")
    print(f"  Urgency accuracy:      {metrics['urgency_accuracy']:.1%}")
    print(f"  (model alone):         {metrics['model_only_urgency_accuracy']:.1%}")
    print(f"  Lowered below model:   {metrics['lowered_below_model'] or 'none'}")
    print(f"  Type accuracy:         {metrics['type_accuracy']:.1%}")
    print(f"  Critical/High recall:  {metrics['crit_high_recall']:.1%}")
    print(f"  Critical-only recall:  {metrics['crit_recall']:.1%}")
    print(f"  False-alarm rate:      {metrics['false_alarm_rate']:.1%}")
    print(f"  Escalation precision:  {metrics['escalation_precision']:.1%}")
    print(f"  Fallback rate:         {metrics['fallback_rate']:.1%}")
    print(f"  Median latency:        {metrics['median_latency_sec']:.2f}s")

    if metrics["missed"]:
        print(f"\n  MISSED ({len(metrics['missed'])}):")
        for r in metrics["missed"]:
            print(f"    [{r['id']}] exp={r['expected_urgency']} got={r['got_urgency']} | {r['text'][:70]}")
    else:
        print("\n  MISSED: none")

    if metrics["false_alarms"]:
        print(f"\n  FALSE ALARMS ({len(metrics['false_alarms'])}):")
        for r in metrics["false_alarms"]:
            print(f"    [{r['id']}] exp={r['expected_urgency']} got={r['got_urgency']} | {r['text'][:70]}")
    else:
        print("\n  FALSE ALARMS: none")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run G1RESQ gold evaluation.")
    parser.add_argument("--gold", type=Path, default=DEFAULT_GOLD_PATH)
    parser.add_argument("--limit", type=int, default=0, help="Evaluate only the first N cases.")
    parser.add_argument("--fake", action="store_true", help="Use deterministic fake backend (no Ollama).")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Default: results/eval_<gold file name>.json (never overwritten by --fake).",
    )
    args = parser.parse_args()
    if args.out is None:
        prefix = "eval_fake" if args.fake else "eval"
        args.out = AI_ENGINE_DIR / "results" / f"{prefix}_{args.gold.stem}.json"

    # Hindi text crashes print() on a default Windows console otherwise
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cases = load_gold(args.gold)
    if args.limit > 0:
        cases = cases[: args.limit]

    backend: Optional[LLMBackend] = _FakeEvalBackend() if args.fake else None
    metrics, rows = evaluate(cases, backend=backend)
    print_report(metrics)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "metrics": {k: v for k, v in metrics.items() if k not in ("missed", "false_alarms")},
        "missed_ids": [r["id"] for r in metrics["missed"]],
        "false_alarm_ids": [r["id"] for r in metrics["false_alarms"]],
        "rows": rows,
    }
    args.out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved: {args.out}")


if __name__ == "__main__":
    main()
