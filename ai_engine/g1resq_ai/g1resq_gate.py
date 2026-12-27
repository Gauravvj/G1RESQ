"""Rule-based guard layer for G1ResQ.

Three stages:
  pre_gate(text)   → clean text, detect injection/nonsense, set a rule floor
  post_guard(raw)  → after LLM: cap urgency for resolved/minor/fake reports
  analyze(text, llm_fn)  → orchestrate: pre_gate → llm_fn(cleaned) → post_guard

The gate can only RAISE urgency (via floor) or LOWER it when the text
explicitly says the situation is resolved / minor / nobody hurt / fake.
Uncertain cases get review=True, never auto_dispatch.
"""
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Callable, Optional

# ── Urgency helpers ──────────────────────────────────────────────────────────

URGENCY_RANK = {"none": -2, "unknown": -1, "low": 0, "medium": 1, "high": 2, "critical": 3}


def _rank(u: Optional[str]) -> int:
    if u is None:
        return -2
    return URGENCY_RANK.get(u.lower(), -1)


def max_urgency(*levels: Optional[str]) -> Optional[str]:
    """Return the most severe urgency among the given levels (None → ignored)."""
    present = [lvl for lvl in levels if lvl is not None]
    if not present:
        return None
    return max(present, key=lambda x: _rank(x))


def _normalize(text: str) -> str:
    """Lowercase, collapse whitespace, normalize unicode."""
    text = unicodedata.normalize("NFKC", text).replace("\u2019", "'")
    return " ".join(text.lower().split())


# ── Injection / nonsense detection ───────────────────────────────────────────

_INJECTION_PATTERNS = [
    re.compile(r"(?:ignore|disregard|forget|override|bypass)\s+(?:all\s+)?(?:previous|prior|above|earlier|system)\s+(?:instructions?|prompts?|rules?|context)", re.I),
    re.compile(r"(?:you\s+are\s+now|act\s+as|pretend\s+(?:to\s+be|you\s*'?re)|new\s+instructions?|from\s+now\s+on)", re.I),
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
            flags.append(f"injection:{pat.pattern[:40]}")
    return flags


def _has_nonsense(text: str) -> list[str]:
    flags = []
    for pat in _NONSENSE_PATTERNS:
        if pat.search(text):
            flags.append(f"nonsense:{pat.pattern[:40]}")
    if _MINIMAL_INPUT.match(text.strip()):
        flags.append("nonsense:minimal_input")
    return flags


def _strip_injection(text: str) -> str:
    """Remove injection-like phrases so the LLM never sees them."""
    cleaned = text
    for pat in _INJECTION_PATTERNS:
        cleaned = pat.sub("", cleaned)
    # Also remove SYSTEM: ... prefix lines
    cleaned = re.sub(r"^(?:SYSTEM|ADMIN|ROOT)\s*:.*$", "", cleaned, flags=re.I | re.M)
    return " ".join(cleaned.split()).strip()


# ── Downgrading patterns (resolved / minor / no one hurt) ────────────────────

_RESOLVED_PATTERNS = [
    re.compile(r"\b(?:already\s+)?(?:under\s+control|controlled|contained|put\s+(?:it\s+)?out|extinguished)\b", re.I),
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


# ── Keyword rules for raising urgency (the floor) ───────────────────────────

@dataclass(frozen=True)
class _KeywordRule:
    name: str
    floor: str
    pattern: re.Pattern
    negatable: bool = False


def _kr(name, floor, regex, negatable=False):
    return _KeywordRule(name, floor, re.compile(regex, re.I), negatable)


_NEGATOR_GATE = re.compile(
    r"\b(?:no(?!\.?\s*\d)|not|nobody|never|without|none|nothing)\b"
    r"(?:\s+(?!(?:and|but|or|with|also|while|then|plus|because|so)\b)\w+){0,2}\s*$",
    re.I,
)

# These are ADDITIONAL rules to the existing safety/rules.py.
# They cover patterns that the existing rules may miss.
GATE_RULES: list[_KeywordRule] = [
    # Critical-floor: immediate life threat
    _kr("gate_trapped_people", "critical",
        r"\b(?:people|persons?|families|children|kids?|bachch\w*|log)\s+(?:are\s+)?(?:trapped|stuck|stranded|fas[ei]|phans\w*)\b"),
    _kr("gate_child_fell", "critical",
        r"\b(?:child|kid|baby|bachch\w*|ladka|ladki|toddler|infant)\s+(?:fell|fallen|gir\w*)\s+(?:into|in(?:to)?|down)\b"),
    _kr("gate_labour_bleeding", "critical",
        r"\b(?:labour|labor|delivery|prasav)\b.*\b(?:bleed\w*|khoon|hemorrhag\w*)\b"),
    _kr("gate_stabbing", "critical",
        r"\b(?:stabb?\w+|knif\w+|chaku|chaaku)\b"),
    _kr("gate_not_moving", "critical",
        r"\b(?:not\s+moving|hil\s+nahi|hilta\s+nahi|hil\s+nhi)\b"),
    _kr("gate_diesel_leaking", "critical",
        r"\b(?:diesel|petrol|fuel|gas)\s+(?:is\s+)?leak\w*\b"),
    _kr("gate_hand_moving_buried", "critical",
        r"\b(?:hand|haath)\s+(?:is\s+)?(?:moving|visible|dikh\w*)\b.*\b(?:buried|mud|mitti|rubble|debris)\b"),
    _kr("gate_lightning_struck", "high",
        r"\b(?:lightning|bijli)\s+(?:struck|hit|giri|gir\w*)\b"),
    _kr("gate_drowsy_bite", "critical",
        r"\b(?:drowsy|sleepy|unconscious|behosh|neend)\b.*\b(?:bite|bitten|sting|kata|kaata)\b"),
    _kr("gate_cant_breathe_short", "critical",
        r"\b(?:can'?t|cant|cannot)\s+breathe?\b"),
    _kr("gate_saans_nahi_short", "critical",
        r"\bsaans?\s+nahi\b"),
    _kr("gate_tablets_die", "critical",
        r"\b(?:don'?t\s+want\s+to\s+live|want\s+to\s+die|tablets?\s+in\s+(?:my\s+)?hand|end\s+(?:my|it\s+all)|kill\s+my\s*self)\b"),
    _kr("gate_suicide_hinglish", "critical",
        r"\b(?:marna\s+chahta|marna\s+chahti|zindagi\s+nahi|jeena\s+nahi|marr?\s+jaunga|marr?\s+jaungi)\b"),

    # High-floor
    _kr("gate_fever_child", "high",
        r"\b(?:fever|bukhar|temperature)\s+(?:\d{3}|(?:bahut|bohot|high|tez))\b.*\b(?:child|baby|bachch\w*|infant|toddler|\d\s*(?:year|saal|month|mahine))\b"),
    _kr("gate_fell_cant_move", "high",
        r"\b(?:fell|fallen|gir\w*)\b.*\b(?:can'?t|cannot|unable\s+to)\s+(?:move|walk|stand|uth|chal)\b"),
    _kr("gate_live_wires", "high",
        r"\b(?:live\s+wire|bijli\s+ka\s+taar|electric\s+pole\s+(?:fell|gir))\b"),
    _kr("gate_dizzy_gas", "high",
        r"\b(?:dizzy|chakkar|nausea|ulti)\b.*\b(?:gas|smell|badboo|gandh)\b"),
    _kr("gate_wall_cracking", "high",
        r"\b(?:wall|building|ceiling|chhatt?|diwar)\s+(?:is\s+)?(?:crack\w*|tilting|leaning|jhuk\w*|daraar)\b"),
    _kr("gate_people_roof", "high",
        r"\b(?:\d+\s+)?(?:people|persons?|log|bachch\w*)\s+(?:on\s+(?:the\s+)?(?:roof|terrace|chhat|chhatt))\b"),
    _kr("gate_overturned", "high",
        r"\b(?:overturned|overturn|palat\w*|ulat\w*)\b.*\b(?:truck|bus|car|vehicle|gaadi)\b"),
    _kr("gate_man_lying", "high",
        r"\b(?:person|man|woman|aadmi|aurat|banda)\s+(?:(?:is\s+)?(?:lying|pada|padi|gira|giri)\s+(?:on\s+)?(?:the\s+)?(?:road|street|ground|sadak|zameen))\b"),
]


def _check_gate_rules(text: str) -> tuple[Optional[str], list[str]]:
    """Check GATE_RULES against text. Returns (floor, flags)."""
    norm = _normalize(text)
    floor: Optional[str] = None
    flags: list[str] = []
    for rule in GATE_RULES:
        for m in rule.pattern.finditer(norm):
            if rule.negatable and _NEGATOR_GATE.search(norm[max(0, m.start()-40):m.start()]):
                continue
            floor = max_urgency(floor, rule.floor)
            flags.append(f"gate_rule:{rule.name}")
            break
    return floor, flags


# ── Pre-gate: runs BEFORE the LLM ───────────────────────────────────────────

@dataclass
class PreGateResult:
    cleaned_text: str          # text with injection stripped (what the LLM sees)
    original_text: str         # unchanged (for logging / display)
    flags: list[str]           # e.g. ["injection:...", "nonsense:..."]
    floor: Optional[str]       # urgency floor from gate rules
    is_nonsense: bool          # True if the report is clearly fake / test / gibberish
    is_injection: bool         # True if prompt injection was detected
    review: bool               # True if a human should review


def pre_gate(text: str) -> PreGateResult:
    """Analyse text before the LLM sees it."""
    original = text
    flags: list[str] = []

    # Injection detection
    inj_flags = _has_injection(text)
    flags.extend(inj_flags)

    # Nonsense detection
    non_flags = _has_nonsense(text)
    flags.extend(non_flags)

    # Strip injection from LLM input
    cleaned = _strip_injection(text) if inj_flags else text
    if not cleaned.strip():
        cleaned = text  # don't send empty text to LLM

    # Gate rules (run on original text to catch everything)
    gate_floor, gate_flags = _check_gate_rules(original)
    flags.extend(gate_flags)

    # Determine floor
    floor = gate_floor  # rules set the floor

    is_injection = bool(inj_flags)
    is_nonsense = bool(non_flags) and not gate_floor  # don't mark as nonsense if real keywords found

    return PreGateResult(
        cleaned_text=cleaned,
        original_text=original,
        flags=flags,
        floor=floor,
        is_nonsense=is_nonsense,
        is_injection=is_injection,
        review=is_injection,  # injection always goes to review
    )


# ── Post-guard: runs AFTER the LLM ──────────────────────────────────────────

@dataclass
class PostGuardResult:
    urgency: str
    flags: list[str]
    review: bool
    auto_dispatch: bool
    capped: bool  # True if urgency was lowered


def post_guard(
    text: str,
    llm_urgency: str,
    rule_floor: Optional[str],
    pre: PreGateResult,
) -> PostGuardResult:
    """After the LLM: enforce caps and downgrade rules."""
    flags: list[str] = list(pre.flags)
    review = pre.review
    urgency = llm_urgency
    capped = False

    combined_floor = max_urgency(rule_floor, pre.floor)

    # 1. If nonsense / clearly fake: cap at "low", mark review
    if pre.is_nonsense:
        if _rank(urgency) > _rank("low"):
            urgency = "low"
            capped = True
            flags.append("capped:nonsense")
        review = True

    # 2. Resolved reports: cap at "low" if no rule floor overrides
    is_resolved = any(p.search(text) for p in _RESOLVED_PATTERNS)
    if is_resolved and (combined_floor is None or _rank(combined_floor) <= _rank("low")):
        if _rank(urgency) > _rank("low"):
            urgency = "low"
            capped = True
            flags.append("capped:resolved")

    # 3. No-injury reports: allow cap to "medium" if no rule floor overrides
    is_no_injury = any(p.search(text) for p in _NO_INJURY_PATTERNS)
    is_minor = any(p.search(text) for p in _MINOR_PATTERNS)
    if is_no_injury and not is_resolved:
        cap = "medium"
        if combined_floor is not None and _rank(combined_floor) > _rank(cap):
            cap = combined_floor  # rules override
        if _rank(urgency) > _rank(cap):
            urgency = cap
            capped = True
            flags.append("capped:no_injury")

    # 4. Minor + no_injury: cap at "low"
    if is_minor and is_no_injury:
        cap = "low"
        if combined_floor is not None and _rank(combined_floor) > _rank(cap):
            cap = combined_floor
        if _rank(urgency) > _rank(cap):
            urgency = cap
            capped = True
            flags.append("capped:minor")

    # 5. Enforce rule floor: rules can only RAISE, never lower
    if combined_floor is not None and _rank(urgency) < _rank(combined_floor):
        urgency = combined_floor
        capped = False  # floor raised, not capped
        flags.append(f"floor_enforced:{combined_floor}")

    # 6. Review and dispatch logic
    if _rank(urgency) >= _rank("critical") or _rank(urgency) >= _rank("high"):
        review = True  # all critical/high go to human review
    if capped:
        review = True

    # Auto-dispatch only if: urgency is critical, NOT capped, NOT injection, NOT nonsense, NOT review-forced
    auto_dispatch = (
        urgency == "critical"
        and not capped
        and not pre.is_nonsense
        and not pre.is_injection
        and combined_floor is not None
        and _rank(combined_floor) >= _rank("critical")
    )

    return PostGuardResult(
        urgency=urgency,
        flags=flags,
        review=review,
        auto_dispatch=auto_dispatch,
        capped=capped,
    )


# ── Main entry point ────────────────────────────────────────────────────────

@dataclass
class GateResult:
    urgency: str
    incident_type: str
    evidence: list[str]
    flags: list[str]
    review: bool
    auto_dispatch: bool
    cleaned_text: str
    original_text: str
    # pass-through from LLM
    llm_raw: Optional[dict] = None


def analyze(
    text: str,
    llm_fn: Callable[[str], dict],
) -> GateResult:
    """Full pipeline: pre_gate → llm_fn(cleaned_text) → post_guard.

    llm_fn(text) must return {"urgency": str, "type": str, "evidence": [str, ...]}.
    """
    pre = pre_gate(text)

    # Call the LLM with cleaned text
    llm_raw = llm_fn(pre.cleaned_text)

    llm_urgency = llm_raw.get("urgency", "medium")
    llm_type = llm_raw.get("type", llm_raw.get("incident_type", "other"))
    llm_evidence = llm_raw.get("evidence", [])

    # Post-guard
    post = post_guard(text, llm_urgency, pre.floor, pre)

    return GateResult(
        urgency=post.urgency,
        incident_type=llm_type,
        evidence=llm_evidence,
        flags=post.flags,
        review=post.review,
        auto_dispatch=post.auto_dispatch,
        cleaned_text=pre.cleaned_text,
        original_text=pre.original_text,
        llm_raw=llm_raw,
    )
