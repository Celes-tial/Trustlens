"""The local OCR engine, as a standalone child process.

This file is run by an interpreter that has the OCR library (RapidOCR on onnxruntime), which is usually
not the interpreter that runs TrustLens. So it imports nothing from ``sourceroot``: standard library
first, the engine lazily.

``serve`` keeps the engine loaded between images. It speaks JSON lines on stdin/stdout, one request per
line, each reply carrying the request's ``id`` (the same protocol as ``whisper_worker.py serve``)::

    {"id": "1", "op": "ocr", "image_path": "...", "max_side_len": 1280, "min_score": 0.3}
    {"id": "1", "ok": true, "lines": [{"text", "confidence", "box", "words": [...]}], "ocr_ms": 812.4, ...}

Every failure is a reply with ``ok: false`` and a ``code``; nothing is raised out of the loop. The loop
ends on ``shutdown`` or when stdin closes, so a child can never outlive the process that started it.

A confidence or a box is reported only when the engine returned one. Nothing is estimated here.
"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any

MAX_LINE = 1_000_000
MAX_PIXELS = 25_000_000
_ENGINES: dict[tuple, Any] = {}


class WorkerError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _engine_version() -> str:
    try:
        from importlib import metadata

        return metadata.version("rapidocr")
    except Exception:
        return "unknown"


def _load_engine(req: dict) -> tuple[Any, float]:
    """The engine for these settings, and the milliseconds it took to load (0.0 when already resident)."""
    key = (int(req.get("max_side_len") or 1280), float(req.get("min_score") if req.get("min_score") is not None else 0.3))
    if key in _ENGINES:
        return _ENGINES[key], 0.0
    started = time.perf_counter()
    try:
        from rapidocr import RapidOCR
    except Exception as exc:
        raise WorkerError("library_missing", f"{type(exc).__name__}: {exc}"[:300]) from exc
    _ENGINES.clear()                                              # one resident engine, never a pile of them
    params = {
        "Global.max_side_len": key[0],
        "Global.text_score": key[1],
        "Global.use_cls": False,                                  # upright captions; saves a model pass
        "Global.return_word_box": True,                           # per-word scores: the number check reads them
        "Global.log_level": "error",
    }
    threads = req.get("cpu_threads")
    if isinstance(threads, int) and threads > 0:
        params["EngineConfig.onnxruntime.intra_op_num_threads"] = threads
    try:
        engine = RapidOCR(params=params)
    except Exception as exc:
        raise WorkerError("model_missing", f"OCR models could not be loaded: {type(exc).__name__}: {exc}"[:300]) from exc
    _ENGINES[key] = engine
    return engine, (time.perf_counter() - started) * 1000


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 5) if number == number else None       # NaN is "not reported"


def _box(points: Any) -> list[list[float]] | None:
    try:
        out = [[round(float(p[0]), 1), round(float(p[1]), 1)] for p in points]
    except (TypeError, ValueError, IndexError):
        return None
    return out if len(out) == 4 else None


def _lines(result: Any) -> list[dict]:
    texts = list(getattr(result, "txts", None) or [])
    scores = list(getattr(result, "scores", None) or [])
    boxes = getattr(result, "boxes", None)
    boxes = [] if boxes is None else list(boxes)
    words = list(getattr(result, "word_results", None) or [])
    lines: list[dict] = []
    for i, text in enumerate(texts):
        text = str(text or "").strip()
        if not text:
            continue
        line: dict = {
            "text": text,
            "confidence": _number(scores[i]) if i < len(scores) else None,
            "box": _box(boxes[i]) if i < len(boxes) else None,
            "words": [],
        }
        if i < len(words) and words[i]:
            for word in words[i]:
                try:
                    w_text, w_score, w_box = word[0], word[1], word[2]
                except (TypeError, IndexError):
                    continue
                if str(w_text or "").strip():
                    line["words"].append({"text": str(w_text), "confidence": _number(w_score), "box": _box(w_box)})
        lines.append(line)
    return lines


def run_request(req: dict) -> dict:
    """One image to lines. A reply dict, always."""
    path = req.get("image_path")
    if not isinstance(path, str) or not path or not os.path.isfile(path):
        return {"ok": False, "code": "bad_image", "message": "image_path is missing or not a file"}
    started = time.perf_counter()
    try:
        engine, load_ms = _load_engine(req)
        try:
            from PIL import Image

            Image.MAX_IMAGE_PIXELS = MAX_PIXELS
            with Image.open(path) as image:
                width, height = image.size
        except Exception as exc:
            return {"ok": False, "code": "bad_image", "message": f"{type(exc).__name__}: {exc}"[:300]}
        ocr_started = time.perf_counter()
        result = engine(path)
        ocr_ms = (time.perf_counter() - ocr_started) * 1000
        return {
            "ok": True,
            "lines": _lines(result),
            "width": width,
            "height": height,
            "ocr_ms": round(ocr_ms, 1),
            "load_ms": round(load_ms, 1),
            "warm": load_ms == 0.0,
            "wall_ms": round((time.perf_counter() - started) * 1000, 1),
            "pid": os.getpid(),
            "engine": {"name": "rapidocr", "version": _engine_version(), "max_side_len": req.get("max_side_len") or 1280},
        }
    except WorkerError as exc:
        return {"ok": False, "code": exc.code, "message": exc.message}
    except MemoryError:
        return {"ok": False, "code": "out_of_memory", "message": "OCR ran out of memory"}
    except Exception as exc:
        return {"ok": False, "code": "error", "message": f"{type(exc).__name__}: {exc}"[:400]}


def serve(stdin, stdout) -> int:
    """The request loop. Ends on ``shutdown``, on EOF, or when the reply pipe is gone."""
    served = 0

    def reply(obj: dict) -> bool:
        try:
            stdout.write(json.dumps(obj) + "\n")
            stdout.flush()
            return True
        except (OSError, ValueError):
            return False

    while True:
        line = stdin.readline(MAX_LINE)
        if not line:
            return 0
        if not line.strip():
            continue
        try:
            req = json.loads(line)
            if not isinstance(req, dict):
                raise ValueError("request must be an object")
        except ValueError as exc:
            if not reply({"ok": False, "id": None, "code": "error", "message": f"bad request: {exc}"}):
                return 0
            continue
        rid = req.get("id")
        op = req.get("op", "ocr")
        if op == "shutdown":
            reply({"ok": True, "id": rid, "pid": os.getpid(), "served": served})
            return 0
        if op == "ping":
            out = {"ok": True, "id": rid, "pid": os.getpid(), "served": served, "loaded": [list(k) for k in _ENGINES]}
        elif op == "load":
            try:
                _, load_ms = _load_engine(req)
                out = {"ok": True, "id": rid, "pid": os.getpid(), "load_ms": round(load_ms, 1), "warm": load_ms == 0.0}
            except WorkerError as exc:
                out = {"ok": False, "id": rid, "code": exc.code, "message": exc.message}
            except Exception as exc:
                out = {"ok": False, "id": rid, "code": "error", "message": f"{type(exc).__name__}: {exc}"[:400]}
        else:
            out = run_request(req)
            out["id"] = rid
            served += 1
        if not reply(out):
            return 0


def check() -> dict:
    out: dict = {"ok": True}
    try:
        import rapidocr  # noqa: F401
        import onnxruntime

        out["rapidocr"] = _engine_version()
        out["onnxruntime"] = onnxruntime.__version__
        out["python_bits"] = 64 if sys.maxsize > 2**32 else 32
    except Exception as exc:
        return {"ok": False, "code": "library_missing", "message": f"{type(exc).__name__}: {exc}"[:400]}
    return out


def _serve_main() -> int:
    """``serve``: keep the protocol channel private. Library and C-level output go to stderr, never into it."""
    protocol_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    try:
        sys.stdin.reconfigure(encoding="utf-8")                  # type: ignore[attr-defined]
    except Exception:
        pass
    channel = os.fdopen(protocol_fd, "w", encoding="utf-8", newline="\n")
    try:
        return serve(sys.stdin, channel)
    finally:
        try:
            channel.close()
        except OSError:
            pass


def _main(argv: list[str]) -> int:
    if argv and argv[0] == "serve":
        return _serve_main()
    real_stdout = sys.stdout
    sys.stdout = sys.stderr
    try:
        reply = check() if argv and argv[0] == "check" else {"ok": False, "code": "error", "message": "use `serve` or `check`"}
    finally:
        sys.stdout = real_stdout
    sys.stdout.write(json.dumps(reply))
    sys.stdout.flush()
    return 0 if reply.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
