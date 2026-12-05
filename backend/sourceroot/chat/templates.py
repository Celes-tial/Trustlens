"""Fixed assistant wording. Every refusal, prompt and status line the backend itself speaks comes from here.

None of these strings is produced by a model. The out-of-scope reply in particular is one template, returned before any
tool runs and before any generation, so a message the gate refuses can never be answered "just this once".
"""

from __future__ import annotations

from sourceroot.config import Settings

OUT_OF_SCOPE = (
    "I'm the TrustLens investigation assistant. I can investigate claims, explain evidence and reports, "
    "analyze security and media results, and find your previous investigations."
)
DEGRADED = (
    "I'm unable to interpret conversational requests right now. "
    "You can still start an investigation from the standard TrustLens form."
)
UNINTERPRETABLE = (
    "I couldn't work out what you want from that. I can investigate a claim, explain a report, or find your "
    "earlier investigations. Try rephrasing, or use the standard TrustLens form."
)
NOT_CHECKABLE = (
    "I couldn't turn that into a claim TrustLens can check. State the claim as a full sentence, for example "
    "\u201cThe Nepal flood killed more than 200 people\u201d, or paste a link to check."
)
CLARIFY_WHICH = (
    "Which investigation do you mean? Start one by describing a claim or pasting a link, or pick one of your recent "
    "investigations below."
)
CLARIFY_WHICH_EMPTY = (
    "Which investigation do you mean? You don't have any investigations yet. Describe a claim or paste a link and I'll "
    "start one."
)
NOT_FOUND = "I couldn't find that investigation among yours."
NO_MATCH = "I didn't find any of your investigations matching that."
AMBIGUOUS = "I found more than one match. Which one do you mean?"
DATE_UNCLEAR = (
    "I couldn't work out that date range. Try \u201clast week\u201d, \u201clast month\u201d, or dates such as "
    "2026-09-01 to 2026-09-30."
)
RATE_LIMITED = "You're sending messages faster than I can handle. Wait a moment, then try again."
CREATE_RATE_LIMITED = (
    "You've started several investigations in the last minute. Please wait a moment before starting another."
)
QUEUE_DOWN = (
    "I couldn't start that investigation because the job queue is unavailable right now. "
    "Try again in a moment, or use the standard TrustLens form."
)
UNANSWERABLE = (
    "I can only answer from this investigation's stored results, and that question isn't covered by them. "
    "I can explain the verdict, the evidence, the source trail, the security result or the media result, or open the "
    "full report."
)
NEED_TWO = (
    "I need two investigations to compare. Tell me which ones, for example \u201ccompare my two Nepal flood "
    "investigations\u201d, or \u201ccompare the first and the second\u201d after I list them."
)
COMPARE_CHOOSE = (
    "I found more than two matches. Tell me which two to compare, for example \u201ccompare the first and the third\u201d."
)
SELF_COMPARE = "That's the same investigation twice. Tell me two different ones to compare."

STARTED = "I started the investigation. I'll show the result here when it finishes."
STARTED_RESTATED = (
    "I turned that into a claim TrustLens can check: \u201c{claim}\u201d TrustLens verifies claims against sources "
    "and never answers from memory, so the verdict will be about that statement. I'll show the result here when it "
    "finishes."
)
REUSED = "You already investigated this recently, so I'm showing that result instead of running it again."
ALREADY_RUNNING = "That investigation is already in progress. I'll show the result here when it finishes."
FINISHED = "That investigation has finished."
SECURITY_BLOCKED = (
    "TrustLens stopped this investigation for safety before checking any claim. Nothing was fetched or processed from "
    "the blocked content."
)
FAILED = "That investigation did not complete."
OPENING = "Here's the full report."
SET_ACTIVE = "Okay. I'll answer questions about this investigation."
EXPLANATION_UNAVAILABLE = ""

VERDICT_GLOSSARY = (
    "Verdicts: Supported (the evidence supports the claim); Contradicted (independent evidence contradicts it); "
    "Partially supported (part is supported, part could not be confirmed); Context changed (the figure appears but the "
    "claim changes its context); Figure mismatch (the figure doesn't match the evidence); Insufficient evidence (not "
    "enough was found to decide, which is not the same as false)."
)


def help_text(settings: Settings) -> str:
    lines = [
        "I'm the TrustLens investigation assistant. I turn what you ask into a TrustLens investigation and explain the "
        "stored results; I don't answer questions from memory.",
        "I can: investigate a claim or a link; show progress; explain a verdict, the evidence and the source trail; "
        "explain the security result" + (" and media authenticity result" if settings.media_authenticity_enabled else "")
        + "; find your earlier investigations by topic, date or status; compare two investigations; and open the full report.",
        VERDICT_GLOSSARY,
    ]
    if not settings.security_enabled:
        lines.append("The security check is turned off on this server.")
    return "\n\n".join(lines)
