"""Process entry point that wires PostgreSQL and Redis. Importing it does not connect."""

from __future__ import annotations


def main() -> None:
    import uvicorn

    from sourceroot.api.app import create_app
    from sourceroot.cache.redis_coord import RedisCoordinator
    from sourceroot.config import load_settings
    from sourceroot.persistence.chat_postgres import PostgresChatStore
    from sourceroot.persistence.postgres import PostgresInvestigationStore
    from sourceroot.queue.redis_queue import RedisJobQueue

    settings = load_settings()
    application = create_app(
        store=PostgresInvestigationStore(settings.database_url),
        chat_store=PostgresChatStore(settings.database_url),
        queue=RedisJobQueue(
            settings.redis_url, settings.redis_queue_name, settings.worker_max_retries,
            settings.job_timeout_seconds,
        ),
        coordinator=RedisCoordinator(settings.redis_url),
        settings=settings,
    )
    uvicorn.run(application, host=settings.api_host, port=settings.api_port)


if __name__ == "__main__":
    main()
