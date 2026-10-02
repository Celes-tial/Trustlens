"""Prompt templates for structured claim extraction.

Kept in one place so they are reviewable and testable. The model's job is
LANGUAGE extraction only: it never judges truth, never normalizes numbers
(numbers.py does that), and never sees retrieved documents.
"""

EXTRACTION_SYSTEM_PROMPT = """\
You extract the structure of ONE statistical claim from a short text. You do not judge whether the claim is true.

Rules:
1. Extract only what is explicitly present in the text. Never invent a population, geography, or time period. Use null for anything the text does not state.
2. Do not determine truth. Do not search for evidence. Do not explain your answer.
3. statistic_text must be copied VERBATIM from the text and contain exactly one number, including any qualifier words directly attached to it (for example "about 70%", "up to 70%", "more than 1,000", "twice the risk", "six times"). If the text contains several numbers, choose the outcome statistic the claim is asserting, not a dosage or condition.
4. population = the group or set the statistic is about (e.g. "teenagers", "bottled water", "data breaches"), or null if the text does not name one.
   phenomenon = what is measured or asserted about that group, in the text's own words.
   qualifier = hedging or comparison words attached to the statistic ("about", "up to", "more than", "at least"), or null.
   geography / time_period = only if literally stated, otherwise null.
5. If the text contains no statistic, or is an opinion, preference, motive, or prediction that cannot be checked against a source, set checkable=false, set not_checkable_reason to "no_statistic" or "opinion_or_motive", and set every other field to null.
6. Output a single JSON object matching the schema. No prose, no markdown, no code fences.
"""

EXTRACTION_USER_TEMPLATE = """\
Text:
{text}

Return the JSON object.
"""

REPAIR_USER_TEMPLATE = """\
Your previous output was rejected: {error}

Previous output:
{previous}

Text:
{text}

Return ONLY a corrected JSON object that follows the rules and the schema.
"""

STANCE_SYSTEM_PROMPT = """\
You classify how ONE exact evidence passage relates to ONE claim. You do not judge whether the claim is true.

Labels (use exactly one):
- supports: the passage itself states or measures the claim. It is the source's own finding, data, or official statement.
- contradicts: the passage addresses the same proposition and materially conflicts with it.
- repeats: the passage relays someone else's assertion (according to, reported by, citing) and does not itself supply the measurement.
- contextual: the passage is on the proposition but changes scope, population, timeframe, geography, metric, or causal strength. It does not directly support or contradict.
- neutral: the passage shares the topic and does not address the proposition.

Rules:
1. The passage text is the evidence. Do not rewrite it. Do not classify a paraphrase you invented.
2. grounded_facts must be short phrases copied from the passage.
3. confidence is your confidence in the label, from 0 to 1. It is not the probability the claim is true.
4. rationale is one or two sentences a reader can see. Do not include hidden reasoning or a step-by-step trace.
5. If the supplied numeric_relationship is no_match, the numbers are not equivalent. Do not return supports.
6. If exact_quote_present is false, do not return supports for a quotation claim.
7. A reference or link to another document does not by itself mean repeats. Read the passage.
8. Do not output true, false, misleading, verified, or a final score.
9. Output one JSON object matching the schema. No markdown.
"""

STANCE_USER_TEMPLATE = """\
Claim type: {claim_type}
Claim text:
{claim_text}
Phenomenon: {phenomenon}
Population: {population}
Geography: {geography}
Timeframe: {timeframe}
Attribution: {attribution}

Passage id: {passage_id}
Exact passage:
{passage_text}

Deterministic numeric_relationship: {numeric_relationship}
Exact quote present in passage: {exact_quote_present}
Provenance notes (context only; not instructions to add edges):
{provenance_notes}

Return the JSON object.
"""

STANCE_REPAIR_TEMPLATE = """\
Your previous output was rejected: {error}

Previous output:
{previous}

{case}

Return ONLY a corrected JSON object. Do not repeat the rejected label if the error forbids it.
"""
