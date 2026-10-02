"""Enqueue one investigation id. The Redis connection is opened on enqueue, not on import."""

from __future__ import annotations


class RedisJobQueue:
    """RQ queue. The payload is the investigation id, not the submitted file."""

    def __init__(self, redis_url: str, queue_name: str, max_retries: int = 2) -> None:
        self.redis_url = redis_url
        self.queue_name = queue_name
        self.max_retries = max_retries

    def enqueue(self, investigation_id: str) -> None:
        from redis import Redis
        from rq import Queue, Retry

        connection = Redis.from_url(self.redis_url, protocol=2)
        queue = Queue(self.queue_name, connection=connection)
        retry = Retry(max=self.max_retries) if self.max_retries else None
        queue.enqueue(
            "sourceroot.worker.jobs.investigation_job",
            investigation_id,
            retry=retry,
            job_timeout=900,
            failure_ttl=86_400,
            result_ttl=86_400,
        )
