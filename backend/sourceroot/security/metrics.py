"""Internal counters for the security layer. Never part of the public API; they hold counts and milliseconds only,
never a URL, a message, a credential or a payload.

Per-process and thread-safe; ``snapshot()`` reads them. Each assessment also writes one structured line through the
existing ``log_timing`` convention (event ``security_assessment``) with codes and counts, no text.
"""

from __future__ import annotations

import threading
from typing import Any

COUNTERS = (
    "security_checks",
    "security_blocked",
    "security_review_recommended",
    "security_high_risk",
    "security_ssrf_blocks",
    "security_redirect_blocks",
    "security_qr_detected",
    "security_lookalike_domains",
    "security_impersonation_signals",
    "security_crypto_scam_signals",
    "security_credential_requests",
    "security_prompt_injection_signals",
    "security_file_mismatches",
    "security_evidence_searches",
    "security_total_ms",
)


class SecurityMetrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._values: dict[str, float] = {name: 0 for name in COUNTERS}

    def add(self, name: str, amount: float = 1) -> None:
        if name not in self._values:
            raise KeyError(name)
        with self._lock:
            self._values[name] += amount

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {name: (round(v, 1) if isinstance(v, float) else v) for name, v in self._values.items()}

    def reset(self) -> None:
        with self._lock:
            self._values = {name: 0 for name in COUNTERS}


METRICS = SecurityMetrics()
