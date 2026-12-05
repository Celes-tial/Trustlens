"""Media authenticity: does an image, a video or a voice carry an AI-generation signal?

This is a separate question from "is the claim true". Nothing here reads a claim, evidence or a verdict,
and nothing here changes them. The rest of TrustLens depends on ``MediaAuthenticityProvider`` and
``MediaAuthenticityResult``; the vendor (AI or Not) is confined to ``aiornot.py``.
"""

from sourceroot.authenticity.models import MediaAuthenticityResult, ProviderReport
from sourceroot.authenticity.provider import MediaAuthenticityProvider

__all__ = ["MediaAuthenticityProvider", "MediaAuthenticityResult", "ProviderReport"]
