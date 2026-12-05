"""A seam for external URL reputation services, with NONE enabled.

Later phases may consult Google Safe Browsing, VirusTotal, PhishTank or URLhaus. None of them is called now, none is
required, and nothing in this phase imports a client for any of them (they are paid or rate-limited services and the
deterministic, local analysis comes first). This module only fixes the shape such a provider would have, so adding one
later is a registration and not a redesign:

    provider.check(url) -> ReputationVerdict(listed, source, category, detail)

A provider would be asked only about the URL's host and path text (never the page, never user content), and a
``listed`` answer would become a ``SecuritySignal`` in the EXTERNAL_EVIDENCE category through the same aggregation as
every other signal. An unavailable provider is simply absent from the result, never a failure of the assessment.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ReputationVerdict:
    listed: bool
    source: str
    category: str | None = None
    detail: str | None = None


class URLReputationProvider(Protocol):
    name: str

    def check(self, url: str) -> ReputationVerdict | None:
        """The provider's answer for this URL, or None when it has none. Must not fetch the URL itself."""


class NoReputationProvider:
    """The default: no external reputation service is configured."""

    name = "none"

    def check(self, url: str) -> ReputationVerdict | None:
        return None
