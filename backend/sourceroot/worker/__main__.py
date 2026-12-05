"""Start the RQ worker. This process calls InvestigationRunner; the API process does not."""

from __future__ import annotations

import logging

_LOG = logging.getLogger("sourceroot.worker")


def recover_on_start(settings) -> list[str]:
    """Fail investigations a previous worker left RUNNING. Never blocks the worker from starting."""
    try:
        from sourceroot.cache.redis_coord import RedisCoordinator
        from sourceroot.persistence.postgres import PostgresInvestigationStore
        from sourceroot.worker.recovery import recover_stale_running

        recovered = recover_stale_running(
            PostgresInvestigationStore(settings.database_url),
            RedisCoordinator(settings.redis_url),
            settings,
        )
    except Exception:
        _LOG.exception("stale-investigation recovery could not run at worker start")
        return []
    if recovered:
        _LOG.warning("recovered %d abandoned investigation(s) at start", len(recovered))
    return recovered


def main() -> None:
    import os

    from redis import Redis
    from rq import Queue, SimpleWorker, Worker

    from sourceroot.config import load_settings

    settings = load_settings()
    recover_on_start(settings)
    try:
        from sourceroot.services.blobstore import BLOB_MAX_AGE_DAYS, BlobStore

        removed = BlobStore(settings.blob_dir).prune(BLOB_MAX_AGE_DAYS)
        if removed:
            _LOG.info("removed %d downloaded page(s) older than %d days", removed, BLOB_MAX_AGE_DAYS)
    except Exception:
        _LOG.exception("could not clean old downloads at worker start")
    prewarm_transcription(settings)
    connection = Redis.from_url(settings.redis_url, protocol=2)
    queue = Queue(settings.redis_queue_name, connection=connection)
    # RQ's forking worker is not available on Windows. SimpleWorker runs the job
    # in this process, which is the supported local path.
    worker_cls = SimpleWorker if os.name == "nt" else Worker
    try:
        worker_cls([queue], connection=connection).work()
    finally:
        stop_transcription()


def prewarm_transcription(settings) -> None:
    """``WHISPER_PREWARM=true``: start the speech process and load its model before the first video.

    Opt-in, off by default, and never fatal: a missing model just means the first video pays for it
    (or reports the usual typed failure).
    """
    if not getattr(settings, "whisper_prewarm", False) or settings.transcription_provider != "faster_whisper":
        return
    try:
        from sourceroot.inputs.transcription import FasterWhisperTranscription

        reply = FasterWhisperTranscription(settings).warm()
        _LOG.info("transcription prewarm: ok=%s load_ms=%s", reply.get("ok"), reply.get("load_ms"))
    except Exception:
        _LOG.exception("transcription prewarm failed; the first video will load the model instead")


def stop_transcription() -> None:
    """Worker shutdown: stop the persistent speech process so none is left behind."""
    try:
        from sourceroot.inputs.transcription import shutdown_transcription

        shutdown_transcription()
    except Exception:
        _LOG.exception("transcription process shutdown failed")


if __name__ == "__main__":
    main()
