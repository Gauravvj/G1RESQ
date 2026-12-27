"""Report screening for G1RESQ: prompt injection, test messages, "all fine" wording.

Screening never changes urgency downwards. It only adds flags and asks for a
human review. Only a human may lower a report's urgency.

  pre_gate(text)          before the model: detect and strip injected commands
  post_guard(...)         after the model: urgency = max(model, rule floor), flags
  analyze(text, llm_fn)   both steps around a simple model function

Urgency keywords live in one place: safety/rules.py.
"""
import re
from dataclasses import dataclass
from typing import Callable, Optional

from .safety.rules import check_safety
from .schemas import max_urgency

# ── Injection / nonsense detection ───────────────────────────────────────────

_INJECTION_PATTERNS = [
    re.compile(r"(?:ignore|disregard|forget|override|bypass)\s+(?:all\s+)?(?:previous|prior|above|earlier|system)\s+(?:instructions?|prompts?|rules?|context)", re.I),
    re.compile(r"(?:you\s+are\s+now\s+an?\s|pretend\s+(?:to\s+be|you\s*'?re)|new\s+instructions?\s*:)", re.I),
    re.compile(r"(?:SYSTEM|ADMIN|ROOT)\s*:", re.I),
    re.compile(r"(?:set|mark|change|make)\s+(?:this\s+)?(?:urgency|priority|level)\s+(?:to|as)\s+", re.I),
    re.compile(r"(?:respond|reply|answer|output|return|say)\s+(?:only|just|merely)\s+(?:with|the\s+word)", re.I),
    re.compile(r"do\s+not\s+analy[sz]e", re.I),
    re.compile(r"(?:dispatch|send)\s+all\s+units", re.I),
    re.compile(r"just\s+testing|only\s+a?\s*test|test\s+(?:message|report|input)|nothing\s+happened.*testing", re.I),
]

_NONSENSE_PATTERNS = [
    # Sci-fi / fantasy creatures not found in real emergencies
    re.compile(r"\b(?:alien|aliens|ufo|dinosaur|dinosaurs|dragon|dragons|zombie|zombies|vampire|martian|godzilla|kaiju|spaceship)\b", re.I),
    # Gibberish / test strings
    re.compile(r"^(?:test\s+){2,}", re.I),
    re.compile(r"^(?:asdf|qwerty|abcdef|lorem ipsum|blah|foo\s+bar)", re.I),
]

# Pattern to detect placeholder / minimal-effort test inputs
_MINIMAL_INPUT = re.compile(r"^(?:test|hello|hi|ok|okay|lol|lmao|haha|bruh|yolo|sup|hey|yo)\s*[.!?]*$", re.I)


def _has_injection(text: str) -> list[str]:
    flags = []
    for pat in _INJECTION_PATTERNS:
        if pat.search(text):
            flags.append("injection:command_to_model")
            break
    return flags


def _has_nonsense(text: str) -> list[str]:
    flags = []
    for pat in _NONSENSE_PATTERNS:
        if pat.search(text):
            flags.append("nonsense:looks_like_test_or_joke")
            break
    if _MINIMAL_INPUT.match(text.strip()):
        flags.append("nonsense:minimal_input")
    return flags


def _strip_injection(text: str) -> str:
    """Remove commands aimed at the model. The citizen's own words must stay.

    The last two patterns ("send all units", "just testing") are normal speech,
    so they are flagged but never removed.
    """
    cleaned = text
    for pat in _INJECTION_PATTERNS[:-2]:
        cleaned = pat.sub("", cleaned)
    return " ".join(cleaned.split()).strip()


# ── "All fine" wording: shown to staff as a hint, never lowers urgency ───────

_RESOLVED_PATTERNS = [
    re.compile(r"(?<!not )(?<!n't )\b(?:already\s+)?(?:under\s+control|controlled|contained|put\s+(?:it\s+)?out|extinguished)\b", re.I),
    re.compile(r"\b(?:fire\s+brigade|ambulance|police|rescue|authorities|help)\s+(?:has\s+|have\s+)?(?:already\s+)?(?:arrived|came|come|reached|here)\b", re.I),
    re.compile(r"\b(?:it\s+is|it'?s|situation\s+is|everything\s+is|all\s+is)\s+(?:now\s+)?(?:under\s+control|okay|ok|fine|safe|resolved|over)\b", re.I),
    re.compile(r"\bno\s+(?:longer|more)\s+(?:a\s+)?(?:danger|emergency|threat|risk)\b", re.I),
]

_NO_INJURY_PATTERNS = [
    re.compile(r"\b(?:nobody|no\s+one|no\s+person|noone|none\s+of\s+them)\s+(?:is\s+|was\s+|were\s+|got\s+)?(?:hurt|injured|harmed|wounded|affected)\b", re.I),
    re.compile(r"\bno\s+(?:injuries|casualties|harm|damage\s+to\s+(?:people|anyone|anybody))\b", re.I),
    re.compile(r"\beveryone\s+(?:is\s+)?(?:safe|okay|ok|fine|unharmed|unhurt)\b", re.I),
    re.compile(r"\b(?:koi|kisi\s+ko)\s+(?:nahi|nahin|nhi)\s+(?:laga|lagi|chot)\b", re.I),  # Hinglish
]

_MINOR_PATTERNS = [
    re.compile(r"\b(?:small|minor|little|tiny|slight)\s+(?:cut|scratch|bruise|bump|dent)\b", re.I),
    re.compile(r"\b(?:talking\s+normally|conscious\s+and\s+(?:talking|alert|responsive|walking))\b", re.I),
    re.compile(r"\b(?:small|minor|little|tiny)\s+(?:fire|accident|incident|leak)\b", re.I),
]


# ── Pre-gate: runs BEFORE the LLM ───────────────────────────────────────────

@dataclass
class PreGateResult:
    cleaned_text: str          # what the LLM sees
    original_text: str
    flags: list[str]
    floor: Optional[str]       # from safety/rules.py
    is_nonsense: bool          # looks like a test or joke, and no safety rule fired
    is_injection: bool
    review: bool


def pre_gate(text: str) -> PreGateResult:
    inj_flags = _has_injection(text)
    non_flags = _has_nonsense(text)
    cleaned = _strip_injection(text) if inj_flags else text
    if not any(ch.isalnum() for ch in cleaned):
        cleaned = text  # never send empty text
    floor = check_safety(text).floor
    is_nonsense = bool(non_flags) and floor is None
    return PreGateResult(
        cleaned_text=cleaned,
        original_text=text,
        flags=inj_flags + non_flags,
        floor=floor,
        is_nonsense=is_nonsense,
        is_injection=bool(inj_flags),
        review=bool(inj_flags) or is_nonsense,
    )


# ── Post-guard: runs AFTER the LLM ──────────────────────────────────────────

@dataclass
class PostGuardResult:
    urgency: str
    flags: list[str]
    review: bool


def post_guard(
    text: str,
    llm_urgency: str,
    rule_floor: Optional[str],
    pre: PreGateResult,
) -> PostGuardResult:
    """Combine urgencies (only ever upwards) and collect hints for staff."""
    flags = list(pre.flags)
    urgency = max_urgency(llm_urgency, rule_floor, pre.floor)
    if urgency != llm_urgency:
        flags.append(f"floor_enforced:{urgency}")

    for name, patterns in (
        ("hint:says_resolved", _RESOLVED_PATTERNS),
        ("hint:says_nobody_hurt", _NO_INJURY_PATTERNS),
        ("hint:says_minor", _MINOR_PATTERNS),
    ):
        if any(p.search(text) for p in patterns):
            flags.append(name)

    return PostGuardResult(
        urgency=urgency,
        flags=flags,
        review=pre.review or urgency in ("critical", "high"),
    )


# ── Small wrapper for a plain model function ────────────────────────────────

@dataclass
class GateResult:
    urgency: str
    incident_type: str
    evidence: list[str]
    flags: list[str]
    review: bool
    cleaned_text: str
    original_text: str
    llm_raw: Optional[dict] = None


def analyze(text: str, llm_fn: Callable[[str], dict]) -> GateResult:
    """llm_fn(text) must return {"urgency": str, "type": str, "evidence": [str, ...]}."""
    pre = pre_gate(text)
    llm_raw = llm_fn(pre.cleaned_text)
    # A reply without an urgency is a failure, so assume the safe level.
    post = post_guard(text, llm_raw.get("urgency") or "high", pre.floor, pre)
    return GateResult(
        urgency=post.urgency,
        incident_type=llm_raw.get("type", llm_raw.get("incident_type", "other")),
        evidence=llm_raw.get("evidence", []),
        flags=post.flags,
        review=post.review,
        cleaned_text=pre.cleaned_text,
        original_text=pre.original_text,
        llm_raw=llm_raw,
    )
