"""Shared conversation facts; playback exposure is not proof of comprehension."""

import re


def voice_question(text):
    """Adapt a generated task to the available input modality, never frozen verbatim text."""
    text = re.sub(
        r"\bwrite\s+(?:me\s+)?(?:a\s+)?(?:(?:quick|short|small|simple|brief)\s+)?(?:code\s+snippet|snippet\s+of\s+code)\s+(?:showing\s+)?how\b",
        "explain verbally how",
        text,
        flags=re.I,
    )
    text = re.sub(
        r"\b(?:write|type|paste|submit|run|execute)\b(?=[^.!?]{0,60}\b(?:code|script|function|program|snippet)\b)",
        "describe verbally",
        text,
        flags=re.I,
    )
    return text


INTERVIEW_META = re.compile(
    r"(?:^|(?<=[.!?])\s+)(?:\b(?:could|can) you (?:please )?(?:tell me|clarify|explain|rephrase)\b[^.!?]*[.!?]?"
    r"|\bwhat (?:do you mean|are you (?:asking|talking about))\b[^.!?]*[.!?]?"
    r"|\b(?:again,? )?(?:the|this|that|same|current) (?:same )?error (?:came|is (?:currently )?popping up|appeared)\b[^.!?]*[.!?]?"
    r"|\b(?:please[ ,]+)?(?:proceed|move|pass)(?: (?:us|me|on|ahead|to|with|the|next|question|interview)){1,8}[.!?]?"
    r"|\b(?:it|you) (?:asked|is asking) me (?:a |to write )?(?:coding question|code|snippet)\b[^.!?]*[.!?]?"
    r"|\b(?:this|it) is (?:just |a )*(?:voice interview|voice-only interview)\b[^.!?]*[.!?]?)",
    re.I,
)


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


_MOVE_ON = re.compile(
    r"(?:^|[,.;!?]\s+)"
    r"(?:(?:ok(?:ay)?|sure|please|um+|uh+|can you|could you|let'?s|just)\s+)*"
    r"(?:(?:move|proceed)\s+(?:on|ahead|with)(?:\s+to)?(?:\s+(?:the\s+)?next\s+question)?|"
    r"(?:go|continue)\s+to\s+(?:the\s+)?next\s+question|"
    r"next\s+question|"
    r"ask\s+(?:me\s+)?(?:another|the\s+next)\s+question|"
    r"skip\s+(?:this|that)(?:\s+question)?)"
    r"(?:\s+please)?[.!\s?]*$",
    re.IGNORECASE,
)


def requested_move_on(text):
    """True for standalone move-on requests or explicit trailing imperative clauses, not mid-sentence technical prose."""
    if not text or not text.strip():
        return False
    return bool(_MOVE_ON.search(text.strip()))


def recovery_only(text, *, after_recovery=False):
    if not text or not text.strip():
        return False
    if after_recovery and re.fullmatch(
        r"(?:okay|ok|yeah|yes|sure|please|thanks|thank you|[,!.?\s])+|"
        r"(?:okay[, ]*|yeah[, ]*)?(?:please )?(?:continue|proceed|move on|"
        r"move to (?:the )?next question|ask (?:the )?next question|"
        r"i (?:am|'m) ready|i (?:don't|do not) want to repeat)[.!?\s]*",
        text.strip(),
        re.I,
    ):
        return True
    if not RECOVERY.search(text):
        return False
    remainder = RECOVERY.sub("", text)
    if not re.sub(
        r"\b(?:ok(?:ay)?|so|well|ah|um|uh|and|but|yes|yeah|sure|please)\b|[\W_]+", "", remainder, flags=re.I
    ):
        return True
    # Only allow looser meta-reply absorption directly following an explicit recovery prompt.
    return bool(after_recovery and not _META_FILLER.sub("", remainder))
