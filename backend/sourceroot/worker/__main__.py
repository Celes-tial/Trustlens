"""Start the RQ worker. This process calls InvestigationRunner; the API process does not."""

from __future__ import annotations


def main() -> None:
    from redis import Redis
    from rq import Queue, Worker

    from sourceroot.config import load_settings

    settings = load_settings()
    connection = Redis.from_url(settings.redis_url)
    queue = Queue(settings.redis_queue_name, connection=connection)
    Worker([queue], connection=connection).work()


if __name__ == "__main__":
    main()
