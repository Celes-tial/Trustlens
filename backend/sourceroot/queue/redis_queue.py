"""Enqueue one investigation id. The Redis connection is opened on enqueue, not on import."""

from __future__ import annotations

# RQ's hard stop for one job. The worker enforces a shorter cooperative deadline
# (``Settings.investigation_timeout_seconds``); this is only the backstop, so it
# is passed in from settings as that deadline plus a grace period.
DEFAULT_JOB_TIMEOUT_SECONDS = 1_860


class RedisJobQueue:
    """RQ queue. The payload is the investigation id, not the submitted file."""

    def __init__(
        self,
        redis_url: str,
        queue_name: str,
        max_retries: int = 2,
        job_timeout: int = DEFAULT_JOB_TIMEOUT_SECONDS,
    ) -> None:
        self.redis_url = redis_url
        self.queue_name = queue_name
        self.max_retries = max_retries
        self.job_timeout = job_timeout

    def enqueue(self, investigation_id: str) -> None:
        from redis import Redis
        from rq import Callback, Queue, Retry

        connection = Redis.from_url(self.redis_url, protocol=2)
        queue = Queue(self.queue_name, connection=connection)
        retry = Retry(max=self.max_retries) if self.max_retries else None
        queue.enqueue(
            "sourceroot.worker.jobs.investigation_job",
            investigation_id,
            retry=retry,
            job_timeout=self.job_timeout,
            failure_ttl=86_400,
            result_ttl=86_400,
            # RQ-level failures (an abandoned job, a crash before the runner) end in PostgreSQL too.
            on_failure=Callback("sourceroot.worker.jobs.on_investigation_failure"),
        )
