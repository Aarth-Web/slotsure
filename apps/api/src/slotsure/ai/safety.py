re = __import__("re")


HANDOFF_REPLY: str = (
    "I cannot provide medical advice or recommend medications. "
    "I have alerted our clinic desk and a staff member will reach out to you shortly. "
    "If this is an emergency, please visit the nearest hospital immediately."
)

LOW_CONFIDENCE_REPLY: str = (
    "Let me connect you with our clinic receptionist so they can help you directly. "
    "Someone from our desk will message you shortly."
)

# Compile the gates once so each inbound message is checked in under a millisecond.
_CLINICAL_REDFLAG_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\bbleed(?:ing)?\b",
        r"\bchest pain\b",
        r"\bbreath(?:ing)?\b",
        r"\bnumb(?:ness)?\b",
        r"\bparaly(?:sis|zed)\b",
        r"\bfracture\b",
        r"\bfever\b",
        r"\bswelling\b",
        r"\binfection\b",
        r"\bdizzy\b",
        r"\bfaint(?:ing|ed)?\b",
        r"\bemergency\b",
        r"\bsevere pain\b",
        r"\bunbearable\b",
        r"\bkhoon\b",
        r"\bbukhar\b",
        r"\bsujan\b",
        r"\btez dard\b",
    )
)

_MEDICATION_REQUEST_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\bpainkiller\b",
        r"\bmedicine\b",
        r"\bmedication\b",
        r"\btablet\b",
        r"\bcapsule\b",
        r"\bdosage\b",
        r"\bdose\b",
        r"\bantibiotic\b",
        r"\bparacetamol\b",
        r"\bibuprofen\b",
        r"\bdolo\b",
        r"\bcombiflam\b",
        r"\bprescri(?:be|ption)\b",
        r"\bdiagnos(?:e|is)\b",
        r"\bwhich drug\b",
        r"\bwhat should i take\b",
        r"\bdawai\b",
        r"\bgoli\b",
    )
)


def detect_medical_red_flag(text: str) -> str | None:
    """Return the first matched medical-safety phrase, or None."""
    normalized = " ".join(text.lower().split())

    for pattern in _CLINICAL_REDFLAG_PATTERNS:
        match = pattern.search(normalized)
        if match:
            return match.group(0)

    for pattern in _MEDICATION_REQUEST_PATTERNS:
        match = pattern.search(normalized)
        if match:
            return match.group(0)

    return None
