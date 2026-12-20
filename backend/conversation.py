"""Shared conversation facts; playback exposure is not proof of comprehension."""

import re


def exposed(turn):
    return bool(turn.get("heard_text") or turn.get("metadata", {}).get("playback_ms", 0) >= 160)


def question_context(turn):
    if turn.get("heard_text") == turn["text"]:
        return turn["heard_text"]
    if exposed(turn):
        return "[Playback interrupted; wording generated, not fully confirmed heard] " + turn["text"]
    return ""


# Match only unambiguous conversation-management meta-clauses; never match technical
# networking terms such as "the connection dropped because TCP timed out".
RECOVERY = re.compile(
    r"(?:"
    r"\b(?:i\s+(?:think\s+(?:i\s+)?)?(?:have\s+)?already\s+answered|"
    r"(?:this|that)\s+question\s+i\s+already\s+answered|"
    r"you(?:'re|\s+are)?\s+(?:re[ -]?asking|repeating)|"
    r"i\s+(?:don'?t|do\s+not)\s+know\s+what\s+(?:was|is)\s+(?:lost|missing)|"
    r"what\s+(?:did\s+i\s+miss|was\s+lost|is\s+missing)|"
    r"i\s+(?:think\s+)?i\s+(?:spoke|said)\s+everything)\b"
    r")[^.!?;,]*[.!?;,]?",
    re.IGNORECASE,
)

# Narrower filler tokens allowed around pure recovery statements.
_META_FILLER = re.compile(
    r"\b(?:ok(?:ay)?|so|well|ah|um|uh|and|but|yes|yeah|sure|please|like|just|now|again|"
    r"actually|honestly|though|although|sorry|me|you|my|your|it|that|this|the|a|an|to|do|"
    r"did|asked|ask|part|missing|lost|continue|repeat|where|how|what)\b|[\W_]+",
    re.IGNORECASE,
)


def recovery_only(text, *, after_recovery=False):
    if not text or not text.strip():
        return False
    if not RECOVERY.search(text):
        return False
    remainder = RECOVERY.sub("", text)
    if not re.sub(r"\b(?:ok(?:ay)?|so|well|ah|um|uh|and|but|yes|yeah|sure|please)\b|[\W_]+", "", remainder, flags=re.I):
        return True
    # Only allow looser meta-reply absorption directly following an explicit recovery prompt.
    return bool(after_recovery and not _META_FILLER.sub("", remainder))
