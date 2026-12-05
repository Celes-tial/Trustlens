"""A persistent local Whisper process and the client that talks to it.

Shape::

    TrustLens worker -> WhisperProcess (this module) -> `whisper_worker.py serve` (child)
                                                         model loaded once, kept between requests

Why a child process and not an in-process model: the speech model is large (hundreds of MB), can run
out of memory, and runs native code that can crash. In a child, any of that takes down the child and
the next request starts a fresh one; the API and the investigation worker keep running.

Protocol: JSON lines. Each request is ``{"id", "op", ...}`` and each reply carries the same ``id``.
Requests are serialised (one at a time, in order) by a lock, so replies can never interleave, and a
reply whose id does not match the request in flight (a late answer to a request we gave up on) is
discarded. A bounded number of requests may wait; beyond that the caller gets a typed ``busy`` reply.

Nothing here raises to the caller: every failure is a ``{"ok": False, "code": ...}`` reply.
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import queue
import subprocess
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

WORKER_PATH = Path(__file__).with_name("whisper_worker.py")
_MAX_REPLY_BYTES = 5_000_000
_STDERR_TAIL = 20
_COOLDOWN_AFTER = 3            # consecutive failed requests that put the process on cooldown
_COOLDOWN_S = 15.0             # ... and how long new requests are refused before it is tried again
_CREATE_NO_WINDOW = 0x08000000
_LOG = logging.getLogger("sourceroot.whisper")


class WhisperProcess:
    """One persistent child. Thread-safe; ``request`` never raises."""

    def __init__(
        self,
        python: str,
        *,
        worker_path: Path | str = WORKER_PATH,
        env: dict[str, str] | None = None,
        max_pending: int = 8,
        popen: Callable[..., subprocess.Popen] = subprocess.Popen,
        clock: Callable[[], float] = time.monotonic,
        label: str = "transcription",
    ):
        self.label = label                       # what the child does, for messages and logs
        self.python = python
        self.worker_path = str(worker_path)
        self._env = dict(env or {})
        self.max_pending = max(1, int(max_pending))
        self._popen = popen
        self._clock = clock
        self._io = threading.Lock()              # one request on the pipe at a time
        self._state = threading.Lock()           # guards the counters below and the handle swap
        self._pending = 0
        self._proc: subprocess.Popen | None = None
        self._generation = 0
        self._lines: queue.Queue = queue.Queue()
        self._stderr: deque[str] = deque(maxlen=_STDERR_TAIL)
        self._spawn_count = 0
        self._requests = 0
        self._stale_replies = 0
        self._consecutive_failures = 0
        self._cooldown_until = 0.0
        self._last_failure: dict[str, Any] | None = None
        self._last_exit_code: int | None = None
        self._last_spawn_ms: float | None = None
        self._closed = False

    # --- public --------------------------------------------------------------------------------

    def request(self, payload: dict[str, Any], *, timeout_s: float, queue_wait_s: float | None = None) -> dict[str, Any]:
        """Send one request and wait for its reply. A reply dict, always; failures are typed."""
        with self._state:
            if self._closed:
                return _fail("error", f"the {self.label} process has been shut down")
            if self._pending >= self.max_pending:
                return _fail("busy", f"{self._pending} {self.label} requests are already waiting")
            self._pending += 1
        waited = time.perf_counter()
        try:
            if not self._io.acquire(timeout=queue_wait_s if queue_wait_s is not None else max(timeout_s * 2, 1.0)):
                return _fail("busy", f"timed out waiting for the {self.label} process")
            queue_wait_ms = round((time.perf_counter() - waited) * 1000, 1)
            try:
                reply = self._exchange(payload, timeout_s)
            finally:
                self._io.release()
        finally:
            with self._state:
                self._pending -= 1
        reply["queue_wait_ms"] = queue_wait_ms
        return reply

    def warm(self, payload: dict[str, Any], *, timeout_s: float) -> dict[str, Any]:
        """Start the child if needed and load the model now (``op: load``)."""
        return self.request({**payload, "op": "load"}, timeout_s=timeout_s)

    def health(self) -> dict[str, Any]:
        """Internal diagnostics. Never exposed through the API."""
        with self._state:
            proc = self._proc
            return {
                "pid": proc.pid if proc is not None else None,
                "alive": proc is not None and proc.poll() is None,
                "spawn_count": self._spawn_count,
                "restart_count": max(self._spawn_count - 1, 0),
                "requests": self._requests,
                "stale_replies_discarded": self._stale_replies,
                "consecutive_failures": self._consecutive_failures,
                "cooling_down": self._clock() < self._cooldown_until,
                "last_failure": dict(self._last_failure) if self._last_failure else None,
                "last_exit_code": self._last_exit_code,
                "last_spawn_ms": self._last_spawn_ms,
                "pending": self._pending,
            }

    def close(self, *, grace_s: float = 3.0) -> None:
        """Stop the child and release the pipes. Safe to call more than once, and on a dead child."""
        with self._state:
            self._closed = True
        # Do not wait forever for an in-flight request: take the io lock briefly, then stop regardless.
        got = self._io.acquire(timeout=0.2)
        try:
            self._stop(grace_s=grace_s, polite=got)
        finally:
            if got:
                self._io.release()

    # --- internals -----------------------------------------------------------------------------

    def _exchange(self, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        now = self._clock()
        if now < self._cooldown_until:
            return _fail("error", f"{self.label} process is cooling down after repeated failures", cooldown=True)
        started = time.perf_counter()
        spawned = False
        if self._proc is None or self._proc.poll() is not None:
            error = self._spawn()
            if error is not None:
                self._note_failure(error["code"], error["message"], count=False)
                return error
            spawned = True
        proc = self._proc
        assert proc is not None
        generation = self._generation
        sink = self._lines
        rid = uuid.uuid4().hex
        message = {**payload, "id": rid}
        try:
            proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))          # type: ignore[union-attr]
            proc.stdin.flush()                                                       # type: ignore[union-attr]
        except (OSError, ValueError) as exc:
            return self._crashed(f"could not write to the {self.label} process: {exc}")

        deadline = time.monotonic() + timeout_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._stop(grace_s=0.0, polite=False)
                return self._failed("timeout", f"{self.label} exceeded {timeout_s:.0f}s; the process was restarted")
            try:
                gen, line = sink.get(timeout=min(remaining, 0.5))
            except queue.Empty:
                if proc.poll() is not None and sink.empty():
                    return self._crashed(f"the {self.label} process exited with code {proc.returncode}")
                continue
            if gen != generation:
                continue                                                             # a line from an older child
            if line is None:                                                         # EOF: the child is gone
                return self._crashed(f"the {self.label} process closed its output")
            try:
                reply = json.loads(line)
                if not isinstance(reply, dict):
                    raise ValueError("reply is not an object")
            except ValueError:
                self._stop(grace_s=0.0, polite=False)                                 # the stream can no longer be trusted
                return self._failed("error", f"the {self.label} process sent an invalid reply; it was restarted")
            if reply.get("id") != rid:
                with self._state:
                    self._stale_replies += 1
                continue                                                             # a late answer to an earlier request
            with self._state:
                self._requests += 1
                if reply.get("ok"):
                    self._consecutive_failures = 0
            reply["process"] = {"pid": proc.pid, "spawned": spawned, "restart_count": max(self._spawn_count - 1, 0)}
            reply["exchange_ms"] = round((time.perf_counter() - started) * 1000, 1)
            if not reply.get("ok"):
                code = str(reply.get("code") or "error")
                oom = code == "out_of_memory"
                if oom:
                    # The child may be in a bad state after an OOM: start clean next time.
                    self._stop(grace_s=0.0, polite=False)
                # A reply is the child working as designed (a bad file, a missing model); only an
                # out-of-memory counts toward the restart cooldown.
                self._note_failure(code, str(reply.get("message") or code), count=oom)
            return reply

    def _spawn(self) -> dict[str, Any] | None:
        env = dict(os.environ)
        env.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "HF_HUB_DISABLE_TELEMETRY": "1",
                    "HF_HUB_DISABLE_SYMLINKS_WARNING": "1"})
        env.update(self._env)
        argv = [self.python, self.worker_path, "serve"]
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = _CREATE_NO_WINDOW
        started = time.perf_counter()
        try:
            proc = self._popen(
                argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                shell=False, env=env, bufsize=0, **kwargs,
            )
        except (OSError, ValueError) as exc:
            return _fail("library_missing", f"cannot start the {self.label} process: {exc}"[:300])
        with self._state:
            self._generation += 1
            generation = self._generation
            self._proc = proc
            self._spawn_count += 1
            self._lines = queue.Queue()
            self._stderr.clear()
        threading.Thread(target=self._read_stdout, args=(proc, generation, self._lines), daemon=True).start()
        threading.Thread(target=self._read_stderr, args=(proc,), daemon=True).start()
        self._last_spawn_ms = round((time.perf_counter() - started) * 1000, 1)
        _LOG.info("%s process started pid=%s spawn_count=%d", self.label, proc.pid, self._spawn_count)
        return None

    def _read_stdout(self, proc: subprocess.Popen, generation: int, sink: queue.Queue) -> None:
        try:
            for raw in iter(proc.stdout.readline, b""):                               # type: ignore[union-attr]
                if len(raw) > _MAX_REPLY_BYTES:
                    continue
                sink.put((generation, raw.decode("utf-8", "replace")))
        except (OSError, ValueError):
            pass
        finally:
            sink.put((generation, None))

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        try:
            for raw in iter(proc.stderr.readline, b""):                               # type: ignore[union-attr]
                text = raw.decode("utf-8", "replace").rstrip()
                if text:
                    self._stderr.append(text[:300])
        except (OSError, ValueError):
            pass

    def _crashed(self, message: str) -> dict[str, Any]:
        proc = self._proc
        code = None
        if proc is not None:
            try:
                code = proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                code = None
        tail = " | ".join(list(self._stderr)[-3:])
        self._stop(grace_s=0.0, polite=False)
        self._last_exit_code = code
        detail = f"{message}" + (f" (stderr: {tail})" if tail else "")
        return self._failed("error", detail[:400])

    def _failed(self, code: str, message: str) -> dict[str, Any]:
        self._note_failure(code, message)
        return _fail(code, message)

    def _note_failure(self, code: str, message: str, *, count: bool = True) -> None:
        _LOG.warning("%s process failure code=%s counted=%s: %s", self.label, code, count, message[:200])
        with self._state:
            self._last_failure = {"code": code, "message": message[:300], "at": time.time()}
            if count:
                self._consecutive_failures += 1
                if self._consecutive_failures >= _COOLDOWN_AFTER:
                    self._cooldown_until = self._clock() + _COOLDOWN_S
                    self._consecutive_failures = 0

    def _stop(self, *, grace_s: float, polite: bool) -> None:
        with self._state:
            proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if polite and proc.poll() is None:
                try:
                    proc.stdin.write((json.dumps({"id": "bye", "op": "shutdown"}) + "\n").encode("utf-8"))   # type: ignore[union-attr]
                    proc.stdin.flush()                                                                       # type: ignore[union-attr]
                except (OSError, ValueError):
                    pass
            for stream in (proc.stdin,):
                try:
                    stream.close()                                                                           # type: ignore[union-attr]
                except (OSError, ValueError, AttributeError):
                    pass
            if proc.poll() is None and grace_s > 0:
                try:
                    proc.wait(timeout=grace_s)
                except subprocess.TimeoutExpired:
                    pass
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5.0)
        except OSError:
            pass
        finally:
            self._last_exit_code = proc.returncode if proc.returncode is not None else self._last_exit_code
            for stream in (proc.stdout, proc.stderr):
                try:
                    stream.close()                                                                           # type: ignore[union-attr]
                except (OSError, ValueError, AttributeError):
                    pass


def _fail(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "code": code, "message": message, **extra}


# --- one process per interpreter, shared by every runner built in this worker -------------------------

_REGISTRY: dict[tuple, WhisperProcess] = {}
_REGISTRY_LOCK = threading.Lock()
_ATEXIT_REGISTERED = False


def shared_process(
    python: str, *, max_pending: int = 8, worker_path: Path | str = WORKER_PATH, env: dict[str, str] | None = None,
    label: str = "transcription",
) -> WhisperProcess:
    """The process for this interpreter. ``build_runner`` runs once per job; the model must not."""
    global _ATEXIT_REGISTERED
    key = (python, str(worker_path))
    with _REGISTRY_LOCK:
        existing = _REGISTRY.get(key)
        if existing is not None and not existing._closed:
            return existing
        created = WhisperProcess(python, worker_path=worker_path, env=env, max_pending=max_pending, label=label)
        _REGISTRY[key] = created
        if not _ATEXIT_REGISTERED:
            atexit.register(shutdown_all)
            _ATEXIT_REGISTERED = True
        return created


def shutdown_all() -> None:
    """Stop every persistent child. Called at worker shutdown and at interpreter exit."""
    with _REGISTRY_LOCK:
        processes = list(_REGISTRY.values())
        _REGISTRY.clear()
    for process in processes:
        try:
            process.close()
        except Exception:
            pass
