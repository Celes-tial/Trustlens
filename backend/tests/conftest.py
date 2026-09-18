"""Shared test config + the frozen v1 acceptance contract.

The four post-review acceptance corrections are recorded here as executable
intent, not prose, so they cannot drift:

  1. END-TO-END GATE (5/5, not 4/5)
     All five curated MVP fixtures must produce BOTH the expected verdict AND
     the expected reason codes. A fixture whose expected verdict is
     `could_not_verify` still counts as a pass. If one genuinely fails, v1 is not
     done: fix it, or formally redefine that fixture BEFORE freezing the
     benchmark. See E2E_REQUIRED_PASSES / E2E_TOTAL_FIXTURES.

  2. WORKER LEASES (implemented in contracts.Investigation)
     status/queued_at/started_at/finished_at/locked_at/locked_by/attempt_count/
     last_error_code. A row with status=running and locked_at older than
     STALE_LEASE_SECONDS is recoverable as reason_code "stale_worker".

  3. ADVERSARIAL INPUTS (~40 purposeful, not 200 junk)
     Curated in tests/adversarial_inputs.py. Gate = no bare 500s, all classified.

  4. PERFORMANCE (statistically meaningful p95)
     Latency percentiles are computed over >= PERF_MIN_RUNS runs
     (5 fixtures x 5 runs), never a single pass over 5 fixtures.
"""

from __future__ import annotations

import pytest

# --- frozen acceptance constants ---------------------------------------------

E2E_TOTAL_FIXTURES = 5
E2E_REQUIRED_PASSES = 5           # correction #1: 5/5

STALE_LEASE_SECONDS = 300         # correction #2: 5-minute lease

PERF_MIN_RUNS = 25                # correction #4: 5 fixtures x 5 runs
PERF_P50_SECONDS = 90
PERF_P95_SECONDS = 180
PERF_CACHE_WARM_SECONDS = 20


@pytest.fixture(scope="session")
def acceptance():
    return {
        "e2e_total": E2E_TOTAL_FIXTURES,
        "e2e_required": E2E_REQUIRED_PASSES,
        "stale_lease_s": STALE_LEASE_SECONDS,
        "perf_min_runs": PERF_MIN_RUNS,
        "perf_p50_s": PERF_P50_SECONDS,
        "perf_p95_s": PERF_P95_SECONDS,
        "perf_cache_warm_s": PERF_CACHE_WARM_SECONDS,
    }
