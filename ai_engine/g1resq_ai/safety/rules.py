"""Rule-based safety layer: a deterministic urgency floor.

The LLM may raise urgency above the floor but never lower it. This guards
against the most dangerous failure (under-triage). It runs in well under a
millisecond, fully offline, so red flags can be shown before the model answers.

These lists are a starting point, not a finished medical vocabulary. Every rule
must be backed by a test, and the Hindi/Hinglish terms need review by a native
speaker. Matching is intentionally generous: over-triage is safer than missing
a life-threatening report.
"""
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Optional

from ..schemas import max_urgency


@dataclass(frozen=True)
class Rule:
    name: str
    floor: str                 # "critical" or "high"
    pattern: re.Pattern
    negatable: bool = False    # ignore the match if directly preceded by no/not/nobody...
    unless_contained: bool = False  # skip if the text says the fire is out / under control


def _rule(name: str, floor: str, regex: str, negatable: bool = False,
          unless_contained: bool = False) -> Rule:
    return Rule(name, floor, re.compile(regex, re.IGNORECASE), negatable, unless_contained)


RULES: list[Rule] = [
    # ---------- critical: immediate threat to life ----------
    _rule("not_breathing", "critical",
          r"\b(?:not|isn'?t|doesn'?t|didn'?t|stopped|stops|no longer|can'?t|cannot|unable to|barely|hardly)"
          r"\s+(?:be\s+|able to\s+)?breath(?:e|es|ing)\b"),
    _rule("cardiac", "critical",
          r"\b(?:no\s+pulse|without\s+a\s+pulse|pulseless|cardiac\s+arrest|heart\s+attack|heart\s+stopped)\b"),
    _rule("unconscious", "critical",
          r"\b(?:(?<!not )(?<!n't )unconscious|unresponsive|not\s+responding|not\s+responsive|not\s+waking|won'?t\s+wake)\b"),
    _rule("severe_bleeding", "critical",
          r"\b(?:bleeding\s+(?:heavily|badly|profusely|a\s+lot)|heavy\s+bleeding|severe\s+bleeding"
          r"|(?:lot|lots)\s+of\s+blood|blood\s+everywhere|bleeding\s+out"
          r"|won'?t\s+stop\s+bleeding|bleeding\s+won'?t\s+stop)\b", negatable=True),
    _rule("trapped", "critical",
          r"\b(?:trapped|stuck\s+under|pinned\s+(?:under|down)|buried(?!\s+in\s+(?:work|paper|debt|homework))|under\s+(?:the\s+)?(?:rubble|debris)"
          r"|can'?t\s+get\s+out|cannot\s+get\s+out)\b", negatable=True),
    _rule("drowning", "critical", r"\b(?:drown(?:ing|ed)?|swept\s+away)\b", negatable=True),
    # Hinglish (romanized Hindi)
    _rule("hinglish_breathing", "critical", r"\b(?:saans|sans|saas)\s+(?:nahi|nahin|nhi|band|ruk)"),
    _rule("hinglish_unconscious", "critical", r"\b(?:behosh|bezosh|hosh\s+nahi|hosh\s+nhi)\b"),
    _rule("hinglish_trapped", "critical",
          r"\b(?:phans\w*|malb[ae]|dab(?:a|e|i)?\s+(?:hua|hue|hui|gaya|gaye|gayi))\b"),
    _rule("hinglish_drowning", "critical", r"\bdoob\w*"),
    _rule("hinglish_heavy_blood", "critical", r"\b(?:bahut|bohot|bahot|zyada|jyada)\s+(?:khoon|khun)\b"),
    _rule("hinglish_heart", "critical", r"\bdil\s+ka\s+daura\b"),
    # Hindi (Devanagari). No \b here: word boundaries are unreliable around combining marks.
    _rule("hindi_critical", "critical",
          r"(?:सांस|साँस)\s*(?:नहीं|बंद|रुक)|बेहोश|फंस|मलबा|मलबे|डूब|दिल का दौरा|बहुत खून"),

    # ---------- critical: added after the audit ----------
    _rule("choking", "critical",
          r"\b(?:chok(?:e|es|ed|ing)|throat\s+(?:is\s+)?(?:closing|swelling|swollen\s+shut)"
          r"|severe\s+allergic|anaphyla\w+)\b", negatable=True),
    _rule("turning_blue", "critical",
          r"\b(?:turn(?:s|ed|ing)?|gone|going|went|lips?\s+(?:are|is))\s+blue\b", negatable=True),
    _rule("no_heartbeat", "critical", r"\b(?:no|without\s+a?)\s*heart\s*beat\b"),
    _rule("weapon_attack", "critical",
          r"\b(?:stabb?\w+|knif\w+|chaku|chaaku|gun\s*shot|got\s+shot|(?:was|been|is|were)\s+shot"
          r"|shot\s+(?:in|at|him|her|them|me)|attack\w*\b.{0,40}\b(?:axe|knife|sword|gun|rod))\b", negatable=True),
    _rule("people_in_fire", "critical",
          r"\b(?:fire|burning|flames)\b(?:(?!\b(?:nobody|no\s+one|noone|everyone|empty)\b).){0,80}"
          r"\b(?:inside|trapped|stuck)\b", negatable=True, unless_contained=True),
    _rule("people_stuck", "critical",
          r"\b(?:people|persons?|families|children|kids?|bachch\w*|log)\s+(?:are\s+)?(?:andar\s+)?"
          r"(?:trapped|stuck|stranded|fas[ei]|phans\w*)\b", negatable=True),
    _rule("fell_into", "critical",
          r"\b(?:fell|fallen|falling)\s+(?:in|into|down)\s+(?:\w+\s+){0,2}"
          r"(?:well|borewell|bore\s*well|river|canal|lake|pond|drain|manhole|pit)\b", negatable=True),
    _rule("labour_bleeding", "critical",
          r"\b(?:labour|labor|delivery|prasav|pregnant)\b.*\b(?:bleed\w*|khoon|hemorrhag\w*)\b"),
    _rule("not_moving", "critical", r"\b(?:not\s+moving|hil\s+nahi|hilta\s+nahi|hil\s+nhi)\b"),
    _rule("fuel_leak", "critical", r"\b(?:diesel|petrol|fuel)\s+(?:is\s+)?leak(?:s|ing|ed)?\b", negatable=True),
    _rule("hand_visible_buried", "critical",
          r"\b(?:hand|haath)\s+(?:is\s+)?(?:moving|visible|dikh\w*)\b.*\b(?:buried|mud|mitti|rubble|debris)\b"),
    _rule("drowsy_after_bite", "critical",
          r"\b(?:drowsy|sleepy|unconscious|behosh|neend)\b.*\b(?:bite|bitten|sting|kata|kaata)\b"),
    _rule("cant_breathe", "critical", r"\b(?:can'?t|cant|cannot)\s+breathe?\b"),
    _rule("self_harm", "critical",
          r"\b(?:don'?t\s+want\s+to\s+live|want(?:s)?\s+to\s+die|tablets?\s+in\s+(?:my\s+)?hand"
          r"|end\s+(?:my\s+life|it\s+all)|kill(?:ing)?\s+(?:my|him|her)\s*self|suicid\w+|cut\s+(?:his|her|my)\s+wrists?"
          r"|marna\s+chaht[ai]|jeena\s+nahi|marr?\s+jaung[ai])\b", negatable=True),
    _rule("deaths", "critical", r"\b(?:people|persons?|men|women|children|\d+)\s+(?:are\s+|were\s+)?(?:dead|killed)\b",
          negatable=True),
    _rule("hinglish_not_conscious", "critical", r"\bhosh\s+(?:mein|me|main)\s+(?:nahi|nahin|nhi)\b"),
    _rule("hinglish_fell_into", "critical",
          r"\b(?:ku[ae]n|kua|kuwe|kuye|borewell|nadi|nehar|nahar|naale?)\s+(?:mein|me|main)\s+gir\w*"),
    _rule("hindi_not_conscious", "critical", r"होश\s*में\s*नहीं|(?:कुएं|कुएँ|कुआं|बोरवेल|नदी|नहर|नाले)\s*में\s*गिर|दम\s*घुट"),

    # ---------- high: serious, needs a fast response ----------
    _rule("bleeding", "high", r"\b(?:bleed(?:ing|s)?|(?<!donate )blood(?!\s+(?:camp|donation|donor|bank|test|group|pressure|sugar)))\b", negatable=True),
    _rule("fracture", "high",
          r"\b(?:fractur\w+|broken\s+(?:leg|arm|bone|bones|back|neck|rib|ribs|spine|skull))\b"),
    _rule("chest_pain", "high",
          r"\b(?:chest\s+(?:pain|tightness)|pain\s+in\s+(?:the\s+|my\s+|his\s+|her\s+)?chest)\b"),
    _rule("breathing_difficulty", "high",
          r"\b(?:(?:difficulty|trouble|problems?|struggling)\s+(?:in\s+|with\s+|to\s+)?breath(?:e|ing)"
          r"|hard\s+to\s+breathe|short(?:ness)?\s+of\s+breath|breathless\w*|gasping)\b"),
    _rule("seizure", "high", r"\b(?:seizures?|convulsion\w*)\b"),
    _rule("stroke", "high", r"\b(?:stroke|paralys\w+|slurred\s+speech)\b"),
    _rule("poisoning", "high", r"\b(?:poison\w*|overdos\w+)\b"),
    _rule("severe_burns", "high", r"\b(?:severe(?:ly)?\s+burn\w*|badly\s+burn\w*|burn\w*\s+badly)\b"),
    _rule("electric_shock", "high", r"\b(?:electrocut\w*|electric\s+shock|live\s+wires?|electric\s+pole\s+(?:fell|gir))\b", negatable=True),
    _rule("snakebite", "high", r"\b(?:snake\s*bite\w*|bitten\s+by\s+(?:a\s+)?snake)\b"),
    _rule("fainting", "high",
          r"\b(?:faint(?:ed|ing)?|passed\s+out|(?:he|she|they|someone|somebody|person|man|woman|child|boy|girl"
          r"|baby|father|mother|brother|sister|husband|wife|grandfather|grandmother|papa|mummy)"
          r"\s+(?:has\s+|have\s+|just\s+|suddenly\s+)*collapsed)\b"),
    _rule("gas_or_blast", "high",
          r"\b(?:gas\s+leak\w*|explosion|exploded|blast|cylinder\s+(?:blast|burst|leak\w*))\b", negatable=True),
    _rule("fire_spreading", "high",
          r"\b(?:fire\s+(?:is\s+)?spreading|spreading\s+fire|on\s+fire|caught\s+fire)\b", negatable=True),
    _rule("structure_collapse", "high",
          r"\b(?:(?:building|house|roof|wall|bridge|ceiling|structure)\s+(?:has\s+|have\s+|just\s+)?collaps\w*"
          r"|collapsed\s+(?:building|house|roof|wall|bridge)|landslide|mudslide|cave-?in)\b", negatable=True),
    _rule("flood_rising", "high",
          r"\b(?:(?:water|flood\w*)\s+(?:level\s+)?(?:is\s+)?(?:rising|entering|entered)"
          r"|rising\s+(?:water|flood\w*)|flash\s+flood)\b"),
    _rule("hinglish_high", "high",
          r"\b(?:(?:khoon|khun)\b|aag\s+lag\w*|bhukamp|zalzala|dhamaka|haddi\s+(?:toot|tut)\w*"
          r"|paani\s+(?:bhar|badh|chadh)\w*)"),
    _rule("hindi_high", "high", r"खून|आग\s*लग|भूकंप|धमाका|हड्डी\s*टूट|पानी\s*(?:भर|बढ)"),

    # ---------- high: added after the audit ----------
    _rule("active_fire", "high",
          r"\b(?:flames?|(?:is|are|was)\s+burning|(?:house|home|building|shop|car|bus|forest|warehouse|factory|flat"
          r"|hotel|school|hospital)\s+(?:is\s+)?(?:burning|fire)|fire\s+(?:in|at|on|inside|near))\b",
          negatable=True, unless_contained=True),
    _rule("fire_not_controlled", "high",
          r"\b(?:not|isn'?t|out\s+of)\s+(?:yet\s+)?(?:under\s+)?control(?:led)?\b"),
    _rule("fit", "high", r"\b(?:having|has|had|getting)\s+(?:a\s+)?fits?\b", negatable=True),
    _rule("shaking_ground", "high",
          r"\b(?:earth\s*quake|(?:earth|ground|building|house)\s+(?:is\s+)?shaking|walls?\s+(?:is\s+|are\s+)?falling)\b",
          negatable=True),
    _rule("assault", "high", r"\b(?:attacking|attacked|assault\w*|beating\s+(?:him|her|me|my))\b", negatable=True),
    _rule("lightning", "high", r"\b(?:lightning|bijli)\s+(?:struck|hit|giri|gir\w*)\b"),
    _rule("fever_child", "high",
          r"\b(?:fever|bukhar|temperature)\s+(?:\d{3}|(?:bahut|bohot|high|tez))\b.*"
          r"\b(?:child|baby|bachch\w*|infant|toddler|\d\s*(?:year|saal|month|mahine))\b"),
    _rule("fell_cant_move", "high",
          r"\b(?:fell|fallen|gir\w*)\b.*\b(?:can'?t|cannot|unable\s+to)\s+(?:move|walk|stand|uth|chal)\b"),
    _rule("dizzy_gas", "high",
          r"\b(?:dizzy|chakkar|nausea|ulti)\b.*\b(?:gas|smell|badboo|gandh)\b"
          r"|\b(?:gas|smell|badboo|gandh)\b.*\b(?:dizzy|chakkar|nausea|ulti)\b"),
    _rule("structure_failing", "high",
          r"\b(?:wall|building|ceiling|chhatt?|diwar)\s+(?:is\s+)?(?:crack\w*|tilting|leaning|jhuk\w*|daraar)\b",
          negatable=True),
    _rule("about_to_fail", "high",
          r"\b(?:dam|embankment|bridge|building|wall|roof)\s+(?:is\s+)?(?:about\s+to|may|might|going\s+to)\s+"
          r"(?:burst|break|collapse|fall)\b", negatable=True),
    _rule("people_on_roof", "high",
          r"\b(?:people|persons?|log|bachch\w*)\s+on\s+(?:the\s+|a\s+)?(?:roof|terrace|chhatt?)\b"),
    _rule("overturned", "high",
          r"\b(?:overturned?|palat\w*|ulat\w*)\b.*\b(?:truck|bus|car|vehicle|gaadi)\b"
          r"|\b(?:truck|bus|car|vehicle|gaadi)\s+(?:\w+\s+)?(?:overturned?|palat\w*|ulat\w*)\b"),
    _rule("person_lying", "high",
          r"\b(?:person|people|man|woman|aadmi|aurat|banda)\s+(?:is\s+|are\s+)?(?:lying|pada|padi|gira|giri)\s+"
          r"(?:on\s+)?(?:the\s+)?(?:road|street|ground|sadak|zameen)\b"),
    _rule("hinglish_high_more", "high",
          r"\b(?:current\s+lag\w*|(?:ghar|chhatt?|makaan|makan|building|deewar|diwar)\s+gir\w*|bijli\s+ka\s+taar"
          r"|sa+n?p\s+ne\s+ka+t\w*|(?:seene|chhati)\s+(?:mein|me|main)\s+(?:\w+\s+){0,2}dard)"),
    _rule("hindi_high_more", "high",
          r"(?:सीने|छाती)\s*में.{0,12}दर्द|(?:सांप|साँप).{0,12}काट|बाढ़|करंट|आग|(?:मकान|घर|छत|दीवार|इमारत)\s*गिर"),
]

# "no", "not", "nobody"... directly before the match (at most 2 words between).
# A negation never reaches across "and", "but", "or"..., so "not breathing and
# bleeding" does not cancel the bleeding. "no" followed by a digit is an
# address ("house no 12"), not a negation.
_NEGATOR = re.compile(
    r"\b(?:no(?!\.?\s*\d)|not|nobody|never|without|none|nothing)\b"
    r"(?:\s+(?!(?:and|but|or|with|also|while|then|plus|because|so)\b)\w+){0,2}\s*$",
    re.IGNORECASE,
)


# "we put it out", "under control now", but not "not under control".
_CONTAINED = re.compile(
    r"(?<!not )(?<!n't )(?<!not yet )\b(?:put\s+(?:it\s+|the\s+fire\s+)?out|extinguished|under\s+control)\b"
    r"|\bbujh?a\s+di\w*|बुझा\s*द",
    re.IGNORECASE,
)


def _negated(text: str, start: int) -> bool:
    return bool(_NEGATOR.search(text[max(0, start - 40):start]))


def _clean(text: str) -> str:
    return unicodedata.normalize("NFKC", text).replace("\u2019", "'")


@dataclass
class SafetyResult:
    floor: Optional[str] = None
    red_flags: list[str] = field(default_factory=list)


def check_safety(text: str) -> SafetyResult:
    text = _clean(text)
    floor: Optional[str] = None
    flags: list[str] = []
    contained = bool(_CONTAINED.search(text))
    for rule in RULES:
        if rule.unless_contained and contained:
            continue   # no floor from this rule; the model still decides
        for match in rule.pattern.finditer(text):
            if rule.negatable and _negated(text, match.start()):
                continue
            floor = max_urgency(floor, rule.floor)
            flags.append(f"{rule.name}: {match.group(0)}")
            break
    return SafetyResult(floor=floor, red_flags=flags)