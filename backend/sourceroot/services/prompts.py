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
