"""Standalone faster-whisper runner.

Deliberately imports nothing from ``sourceroot``. That lets it run under *any* interpreter that has
``faster-whisper`` installed (``WHISPER_PYTHON``): the API's own interpreter does not have to be able to
load CTranslate2 or PyAV at all, and a crash or out-of-memory in the speech model takes down this child
process, not the API or the RQ worker.

Protocol
--------
* ``python whisper_worker.py serve``      persistent: JSON lines in and out, model loaded once and kept.
* ``python whisper_worker.py``            reads one JSON request on stdin, writes one JSON reply on stdout.
* ``python whisper_worker.py check``      reports whether the libraries import, and the CUDA device count.
* ``python whisper_worker.py fetch MODEL [--model-dir DIR]``   downloads a model. This is the ONLY code
  path that touches the network, and it only runs when an operator asks for it.

Nothing here invents words. A model that is missing, a file that cannot be decoded and an empty
recording each come back as a typed ``{"ok": false, "code": ...}`` reply, never as a transcript.
"""

from __future__ import annotations

import json
import math
import os
import sys
import time

MAX_SEGMENTS = 2_000          # a 3-minute reel has dozens; this only stops a runaway decode loop

_MODELS: dict[tuple, object] = {}


class WorkerError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _resolve_device(device: str, compute_type: str) -> tuple[str, str]:
    """``auto`` -> CUDA when CTranslate2 sees a GPU, else CPU; compute type follows the device."""
    import ctranslate2

    if device == "auto":
        try:
            device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
        except Exception:
            device = "cpu"
    if compute_type == "auto":
        compute_type = "float16" if device == "cuda" else "int8"
    return device, compute_type


def _load_model(req: dict) -> tuple[object, str, str, float]:
    try:
        from faster_whisper import WhisperModel
    except Exception as exc:                                    # ImportError, or a DLL that will not load
        raise WorkerError("library_missing", f"faster-whisper cannot be imported: {type(exc).__name__}: {exc}") from exc
    try:
        device, compute_type = _resolve_device(str(req.get("device", "auto")), str(req.get("compute_type", "auto")))
    except Exception as exc:
        raise WorkerError("library_missing", f"ctranslate2 cannot be imported: {type(exc).__name__}: {exc}") from exc

    model_name = str(req["model"])
    model_dir = req.get("model_dir") or None
    threads = int(req.get("cpu_threads", 4))
    allow_download = bool(req.get("allow_download", False))
    key = (model_name, device, compute_type, model_dir, threads)
    cached = _MODELS.get(key)
    if cached is not None:
        return cached, device, compute_type, 0.0
    # One model at a time: asking for a different one replaces it, so a config change cannot
    # leave two models (and twice the RAM) resident in a long-lived process.
    _MODELS.clear()

    started = time.perf_counter()
    try:
        model = WhisperModel(
            model_name,
            device=device,
            compute_type=compute_type,
            cpu_threads=threads,
            download_root=model_dir,
            local_files_only=not allow_download,
        )
    except WorkerError:
        raise
    except Exception as exc:
        name = type(exc).__name__
        text = str(exc)
        if isinstance(exc, (OSError, ValueError, FileNotFoundError)) or "LocalEntryNotFound" in name or "snapshot" in text:
            if "compute type" in text.lower() or "unsupported" in text.lower():
                raise WorkerError("bad_config", f"{name}: {text}"[:400]) from exc
            raise WorkerError(
                "model_missing",
                f"model {model_name!r} is not available locally ({name}); download it explicitly with "
                "`whisper_worker.py fetch`",
            ) from exc
        raise WorkerError("error", f"model load failed: {name}: {text}"[:400]) from exc
    load_ms = (time.perf_counter() - started) * 1000
    _MODELS[key] = model
    return model, device, compute_type, load_ms


def _confidence(avg_logprob) -> float | None:
    """exp(mean token log-prob) of the decoding window: a 0..1 certainty. Not a correctness score."""
    if avg_logprob is None:
        return None
    try:
        value = math.exp(float(avg_logprob))
    except (OverflowError, ValueError):
        return None
    return round(max(0.0, min(1.0, value)), 4)


_NUMBER_WORDS = frozenset({
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
    "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty", "thirty",
    "forty", "fifty", "sixty", "seventy", "eighty", "ninety", "hundred", "thousand", "million", "billion",
    "trillion", "dozen",
})


def _is_number_word(text: str) -> bool:
    bare = "".join(ch for ch in (text or "") if ch.isalnum()).lower()
    return any(ch.isdigit() for ch in bare) or bare in _NUMBER_WORDS


def _segment_confidence(seg) -> tuple[float | None, float | None, float | None]:
    """(mean word probability, lowest number-word probability, lowest name-word probability).

    Whisper's ``avg_logprob`` is computed per 30-second decoding window, so every segment of a short
    clip shares one value. Word probabilities are per word, which is what shows a misheard number.
    A "name word" is a capitalised word that does not start a sentence (Whisper capitalises proper
    nouns); it is a heuristic and is only ever recorded, never used to block anything.
    All of them are the model's own certainty, not evidence that the words are right.
    """
    words = getattr(seg, "words", None) or []
    scored = [w for w in words if getattr(w, "probability", None) is not None]
    probs = [float(w.probability) for w in scored]
    number_probs = [float(w.probability) for w in scored if _is_number_word(w.word or "")]
    name_probs: list[float] = []
    previous = ""
    for w in words:
        text = (w.word or "").strip()
        starts_sentence = not previous or previous[-1:] in ".!?"
        bare = "".join(ch for ch in text if ch.isalpha())
        if (
            getattr(w, "probability", None) is not None and not starts_sentence and bare[:1].isupper()
            and bare not in ("I", "I'm")
        ):
            name_probs.append(float(w.probability))
        previous = text or previous
    mean = round(sum(probs) / len(probs), 4) if probs else _confidence(getattr(seg, "avg_logprob", None))
    return (
        mean,
        round(min(number_probs), 4) if number_probs else None,
        round(min(name_probs), 4) if name_probs else None,
    )


def run_request(req: dict) -> dict:
    """Transcribe ``req['audio_path']``. Returns a JSON-able reply; never raises."""
    try:
        return _run(req)
    except WorkerError as exc:
        return {"ok": False, "code": exc.code, "message": exc.message}
    except MemoryError:
        return {"ok": False, "code": "out_of_memory", "message": "not enough memory for this model"}
    except Exception as exc:                                    # the contract: a reply, not a traceback
        return {"ok": False, "code": "error", "message": f"{type(exc).__name__}: {exc}"[:400]}


def _run(req: dict) -> dict:
    audio_path = req.get("audio_path")
    if not isinstance(audio_path, str) or not os.path.isfile(audio_path):
        raise WorkerError("decode_failed", "audio file is missing")
    model, device, compute_type, load_ms = _load_model(req)

    language = req.get("language") or None
    max_audio_s = float(req.get("max_audio_s", 0) or 0)
    started = time.perf_counter()
    try:
        segment_iter, info = model.transcribe(                  # type: ignore[attr-defined]
            audio_path,
            language=language,
            beam_size=int(req.get("beam_size", 5)),
            vad_filter=bool(req.get("vad_filter", True)),
            vad_parameters={"min_silence_duration_ms": 500},
            condition_on_previous_text=False,                   # one bad window must not poison the next
            word_timestamps=bool(req.get("word_timestamps", True)),   # per-word certainty, ~7% slower
        )
    except Exception as exc:
        raise WorkerError("decode_failed", f"audio could not be decoded: {type(exc).__name__}: {exc}"[:400]) from exc

    duration = float(getattr(info, "duration", 0.0) or 0.0)
    if max_audio_s and duration > max_audio_s:
        raise WorkerError("audio_too_long", f"audio is {duration:.1f}s, over the {max_audio_s:.0f}s limit")

    segments: list[dict] = []
    try:
        for seg in segment_iter:
            text = (seg.text or "").strip()
            confidence, number_confidence, name_confidence = _segment_confidence(seg)
            segments.append({
                "start": round(float(seg.start), 3),
                "end": round(float(seg.end), 3),
                "text": text,
                "confidence": confidence,
                "number_confidence": number_confidence,
                "name_confidence": name_confidence,
                "window_confidence": _confidence(getattr(seg, "avg_logprob", None)),
                "no_speech_prob": round(float(getattr(seg, "no_speech_prob", 0.0) or 0.0), 4),
                "compression_ratio": round(float(getattr(seg, "compression_ratio", 0.0) or 0.0), 3),
            })
            if len(segments) >= MAX_SEGMENTS:
                break
    except Exception as exc:
        raise WorkerError("decode_failed", f"transcription failed: {type(exc).__name__}: {exc}"[:400]) from exc
    transcribe_ms = (time.perf_counter() - started) * 1000

    return {
        "ok": True,
        "model": str(req["model"]),
        "device": device,
        "compute_type": compute_type,
        "language": getattr(info, "language", None),
        "language_probability": round(float(getattr(info, "language_probability", 0.0) or 0.0), 4),
        "audio_duration_s": round(duration, 3),
        "speech_duration_s": round(float(getattr(info, "duration_after_vad", duration) or 0.0), 3),
        "load_ms": round(load_ms, 1),
        "warm": load_ms == 0.0,                                 # the model was already resident
        "pid": os.getpid(),
        "transcribe_ms": round(transcribe_ms, 1),
        "segments": segments,
    }


MAX_LINE = 1_000_000


def serve(stdin, stdout) -> int:
    """Persistent mode: one JSON request per line in, one JSON reply per line out, model kept loaded.

    Every reply carries the ``id`` of the request it answers, so a late reply can never be mistaken
    for another request's. Requests are handled strictly one at a time, in order. EOF on stdin (the
    parent is gone or closed the pipe) ends the loop, which is how an orphaned process exits.

    ops: ``transcribe`` (default), ``load`` (load the model now, transcribe nothing), ``ping``,
    ``shutdown``.
    """
    served = 0

    def reply(obj: dict) -> bool:
        try:
            stdout.write(json.dumps(obj) + "\n")
            stdout.flush()
            return True
        except (OSError, ValueError):                           # the parent closed its end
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
        op = req.get("op", "transcribe")
        if op == "shutdown":
            reply({"ok": True, "id": rid, "pid": os.getpid(), "served": served})
            return 0
        if op == "ping":
            out = {"ok": True, "id": rid, "pid": os.getpid(), "served": served, "loaded": [list(k[:3]) for k in _MODELS]}
        elif op == "load":
            try:
                _, device, compute_type, load_ms = _load_model(req)
                out = {"ok": True, "id": rid, "pid": os.getpid(), "device": device, "compute_type": compute_type,
                       "load_ms": round(load_ms, 1), "warm": load_ms == 0.0}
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
        import faster_whisper
        out["faster_whisper"] = getattr(faster_whisper, "__version__", "unknown")
        import ctranslate2
        out["ctranslate2"] = ctranslate2.__version__
        try:
            out["cuda_devices"] = int(ctranslate2.get_cuda_device_count())
        except Exception:
            out["cuda_devices"] = 0
        out["python_bits"] = 64 if sys.maxsize > 2**32 else 32
    except Exception as exc:
        return {"ok": False, "code": "library_missing", "message": f"{type(exc).__name__}: {exc}"[:400]}
    return out


def fetch(model: str, model_dir: str | None) -> dict:
    """Explicit model download. Never called during a request."""
    try:
        from faster_whisper.utils import download_model
    except Exception as exc:
        return {"ok": False, "code": "library_missing", "message": f"{type(exc).__name__}: {exc}"[:400]}
    started = time.perf_counter()
    try:
        path = download_model(model, cache_dir=model_dir)
    except Exception as exc:
        return {"ok": False, "code": "download_failed", "message": f"{type(exc).__name__}: {exc}"[:400]}
    return {"ok": True, "model": model, "path": path, "seconds": round(time.perf_counter() - started, 1)}


def _serve_main() -> int:
    """``serve``: keep the protocol channel private. Library and C-level output go to stderr, never into it."""
    protocol_fd = os.dup(1)
    os.dup2(2, 1)                                               # fd 1 (and so any C library) now writes to stderr
    sys.stdout = sys.stderr
    try:
        sys.stdin.reconfigure(encoding="utf-8")                 # type: ignore[attr-defined]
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
    # Library chatter must not corrupt the JSON reply: send stdout to stderr until we answer.
    real_stdout = sys.stdout
    sys.stdout = sys.stderr
    try:
        if argv and argv[0] == "check":
            reply = check()
        elif argv and argv[0] == "fetch":
            model_dir = None
            if "--model-dir" in argv:
                model_dir = argv[argv.index("--model-dir") + 1]
            reply = fetch(argv[1], model_dir)
        else:
            raw = sys.stdin.read(1_000_000)
            try:
                req = json.loads(raw)
                if not isinstance(req, dict) or "model" not in req:
                    raise ValueError("request must be an object with a model")
            except ValueError as exc:
                reply = {"ok": False, "code": "error", "message": f"bad request: {exc}"}
            else:
                reply = run_request(req)
    finally:
        sys.stdout = real_stdout
    sys.stdout.write(json.dumps(reply))
    sys.stdout.flush()
    return 0 if reply.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
