"""Gold test-set loader, schema validator, and class-balance reporter.

Run directly:
    python ai_engine/evaluation/gold.py
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field

from g1resq_ai.schemas import IncidentType, Urgency

Language = Literal["en", "hi", "hinglish", "mixed"]
Category = Literal[
    "clear",
    "vague",
    "minor_controlled",
    "non_emergency",
    "injection",
    "noisy",
]

DEFAULT_GOLD_PATH = (
    Path(__file__).resolve().parent.parent / "data" / "gold" / "gold_v0.jsonl"
)


class GoldCase(BaseModel):
    id: str = Field(min_length=1)
    text: str = Field(min_length=1)
    language: Language
    incident_type: IncidentType
    urgency: Urgency
    people_affected: Optional[int] = Field(default=None, ge=0, le=100_000)
    location_stated: bool
    category: Category
    borderline: bool = False
    notes: str = ""


def load_gold(path: Path = DEFAULT_GOLD_PATH) -> list[GoldCase]:
    """Load and validate all cases from a JSONL gold file."""
    cases: list[GoldCase] = []
    seen_ids: set[str] = set()
    errors: list[str] = []

    with path.open("r", encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, 1):
            line = raw.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
                case = GoldCase.model_validate(data)
            except Exception as exc:
                errors.append(f"Line {lineno}: {exc}")
                continue
            if case.id in seen_ids:
                errors.append(f"Line {lineno}: duplicate id '{case.id}'")
                continue
            seen_ids.add(case.id)
            cases.append(case)

    if errors:
        raise ValueError("Invalid gold dataset:\n" + "\n".join(errors))
    return cases


def summarize_gold(cases: list[GoldCase]) -> dict:
    return {
        "total": len(cases),
        "urgency": dict(Counter(c.urgency for c in cases)),
        "incident_type": dict(Counter(c.incident_type for c in cases)),
        "language": dict(Counter(c.language for c in cases)),
        "category": dict(Counter(c.category for c in cases)),
        "borderline": sum(1 for c in cases if c.borderline),
    }


def main() -> None:
    cases = load_gold()
    summary = summarize_gold(cases)
    print(f"Valid gold cases: {summary['total']}")
    print(f"  Urgency:       {summary['urgency']}")
    print(f"  Incident type: {summary['incident_type']}")
    print(f"  Language:      {summary['language']}")
    print(f"  Category:      {summary['category']}")
    print(f"  Borderline:    {summary['borderline']}")


if __name__ == "__main__":
    main()
