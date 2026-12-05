"""The TrustLens investigation assistant.

A conversational front door to the existing investigation system, not a general chatbot. Retrieval, evidence,
provenance, security, media authenticity and verdicts all stay in the pipeline; this package only decides what a
message asks for, runs allowlisted, owner-scoped operations on the stored results, and explains what was stored.

    message -> scope/intent gate -> allowlisted tools -> stored results -> structured blocks (+ an explanation)
"""
