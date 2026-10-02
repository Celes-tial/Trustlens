"""Start the RQ worker. This process calls InvestigationRunner; the API process does not."""

from __future__ import annotations


def main() -> None:
    import os

    from redis import Redis
    from rq import Queue, SimpleWorker, Worker

    from sourceroot.config import load_settings

    settings = load_settings()
    connection = Redis.from_url(settings.redis_url, protocol=2)
    queue = Queue(settings.redis_queue_name, connection=connection)
    # RQ's forking worker is not available on Windows. SimpleWorker runs the job
    # in this process, which is the supported local path.
    worker_cls = SimpleWorker if os.name == "nt" else Worker
    worker_cls([queue], connection=connection).work()


if __name__ == "__main__":
    main()
