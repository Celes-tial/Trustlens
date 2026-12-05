"""Search-based recovery of a post's wording, through the web provider the SearchRouter already registers.

The router builds its queries from a CLAIM (``build_search_context`` -> ``queries_for_route``), which is the right
thing for verification and the wrong thing here: recovery needs raw strings (the post's URL, its id). So this module
takes the SAME registered provider object (``router.registry.get("searxng")``, including the shared artifact-cache
wrapper and the SSRF filter on result URLs) and sends it recovery queries. It is not a second search system and
adds no provider.

These queries are about the POST, never about the claim. Whatever they find is a ``RecoverySource``; it is
never handed to verification as evidence.

Bounded: at most ``max_queries`` provider calls, one provider, no paging, stops as soon as a platform-quality
answer exists.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sourceroot.services.search import SearchError
from sourceroot.social.models import RecoveryConfidence, WordingStatus
from sourceroot.social.platform import SocialUrl, x_post_time_ms
from sourceroot.social.scoring import Hit, RecoveryScore, score_recovery

DEFAULT_MAX_QUERIES = 6
DEFAULT_PER_QUERY_LIMIT = 10


@dataclass
class SearchRecoveryOutcome:
    score: RecoveryScore
    queries: list[str] = field(default_factory=list)
    failed_queries: int = 0
    unavailable: bool = False             # no provider, or every query failed


def recovery_queries(target: SocialUrl) -> list[tuple[str, str]]:
    """``(query text, kind)`` in the order they are tried: the exact URL, the id, handle + id, the old host name."""
    if not target.post_id or not target.canonical_url:
        return []
    bare = target.canonical_url.split("://", 1)[-1].removeprefix("www.")
    queries: list[tuple[str, str]] = [(f'"{bare}"', "exact_url"), (f'"{target.post_id}"', "post_id")]
    if target.handle:
        queries.append((f"{target.handle} {target.post_id}", "handle_id"))
        if bare.startswith("x.com/"):
            queries.append((f'"twitter.com/{target.handle}/status/{target.post_id}"', "exact_url"))
    return queries


def expected_time_for(target: SocialUrl) -> datetime | None:
    millis = x_post_time_ms(target.post_id) if target.platform.value == "X" else None
    return datetime.fromtimestamp(millis / 1000, tz=timezone.utc) if millis else None


class SearchRecovery:
    def __init__(
        self,
        provider: Any | None,
        *,
        max_queries: int = DEFAULT_MAX_QUERIES,
        per_query_limit: int = DEFAULT_PER_QUERY_LIMIT,
    ) -> None:
        self.provider = provider
        self.max_queries = max(1, int(max_queries))
        self.per_query_limit = max(1, min(int(per_query_limit), 50))

    @property
    def available(self) -> bool:
        return self.provider is not None

    def recover(self, target: SocialUrl) -> SearchRecoveryOutcome:
        outcome = SearchRecoveryOutcome(score=RecoveryScore())
        planned = recovery_queries(target)
        if self.provider is None or not planned:
            outcome.unavailable = True
            return outcome
        expected = expected_time_for(target)
        hits: dict[str, Hit] = {}
        attempted = 0

        def run(text: str, kind: str) -> None:
            nonlocal attempted
            attempted += 1
            outcome.queries.append(text)
            try:
                result = self.provider.search(text, limit=self.per_query_limit)
            except SearchError:
                outcome.failed_queries += 1
                return
            except Exception:                                  # noqa: BLE001 - a provider bug is "no answer"
                outcome.failed_queries += 1
                return
            for candidate in result.candidates:
                url = candidate.document.url
                if url and url not in hits:
                    hits[url] = Hit(
                        url=url, title=candidate.document.title, snippet=candidate.abstract,
                        published=candidate.document.published_date, query_kind=kind,
                    )

        for text, kind in planned[: self.max_queries]:
            run(text, kind)
            outcome.score = score_recovery(target, list(hits.values()), expected)
            if outcome.score.confidence is RecoveryConfidence.HIGH and outcome.score.wording is WordingStatus.EXACT_TEXT:
                break
        # One more search, by a distinctive quoted fragment, when the answer rests on a single unchecked copy.
        fragment = outcome.score.fragment
        if fragment and attempted < self.max_queries:
            handle = f" {target.handle}" if target.handle else ""
            run(f'"{fragment}"{handle}', "fragment")
            outcome.score = score_recovery(target, list(hits.values()), expected)
        outcome.unavailable = attempted > 0 and outcome.failed_queries == attempted
        return outcome
