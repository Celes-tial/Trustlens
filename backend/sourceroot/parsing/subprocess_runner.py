"""Bounded subprocess execution for parsers.

A corrupt or pathological document must not hang or crash the worker. The child
process is `python -m sourceroot.parsing.subprocess_runner <pdf|html> <blob-path> ...`;
it prints ONE JSON line ({"kind": "document"|"failure", "data": {...}}) and exits 0
for every expected outcome, including typed parse failures. The parent enforces the
timeout, translates a timeout / crash / garbage output into a ParseFailure, and
never lets a raw stack trace escape as the result.

Local, single-machine isolation only — no sandbox infrastructure.

Test hook: SOURCEROOT_PARSE_TEST_SLEEP_S makes the child sleep first, so the
timeout path can be tested without a genuinely pathological PDF.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from sourceroot.parsing.models import ParsedDocument, ParseError, ParseFailure, ParseOutcome

TEST_SLEEP_ENV = "SOURCEROOT_PARSE_TEST_SLEEP_S"
_STDERR_TAIL = 400


def parse_in_process(kind: str, data: bytes, *, sha256: str | None, source_url: str | None,
                     final_url: str | None) -> ParseOutcome:
    """Dispatch to the right parser here, in this process. Converts ParseError and any
    unexpected exception into a ParseFailure."""
    started = time.perf_counter()
    if kind == "pdf":
        from sourceroot.parsing.pdf import parse_pdf_bytes as run
        parser = "pymupdf"
    elif kind == "html":
        from sourceroot.parsing.html import parse_html_bytes as run
        parser = "readability+bs4"
    else:
        return ParseFailure(reason_code="source_parse_failed:unsupported_format", detail=f"no parser for {kind!r}",
                            parser="none")
    try:
        return run(data, sha256=sha256, source_url=source_url, final_url=final_url)
    except ParseError as exc:
        return ParseFailure(reason_code=f"source_parse_failed:{exc.suffix}", detail=exc.detail, parser=parser,
                            document_type=kind, parse_ms=(time.perf_counter() - started) * 1000.0)  # type: ignore[arg-type]
    except Exception as exc:                      # parser bug or library crash: typed, not raw
        return ParseFailure(reason_code="source_parse_failed:corrupt",
                            detail=f"parser raised {type(exc).__name__}: {str(exc)[:160]}", parser=parser,
                            document_type=kind, parse_ms=(time.perf_counter() - started) * 1000.0)  # type: ignore[arg-type]


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    pkg_root = str(Path(__file__).resolve().parent.parent.parent)   # directory containing `sourceroot/`
    env["PYTHONPATH"] = pkg_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def run_parse_subprocess(kind: str, path: str | os.PathLike[str], *, timeout_s: float, sha256: str | None = None,
                         source_url: str | None = None, final_url: str | None = None) -> ParseOutcome:
    """Parse the blob at `path` in a bounded child process."""
    cmd = [sys.executable, "-m", "sourceroot.parsing.subprocess_runner", kind, str(path)]
    for flag, value in (("--sha256", sha256), ("--source-url", source_url), ("--final-url", final_url)):
        if value:
            cmd += [flag, value]
    started = time.perf_counter()
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout_s, env=_child_env(), check=False)
    except subprocess.TimeoutExpired:
        return ParseFailure(reason_code="source_parse_failed:corrupt", detail=f"parser timeout after {timeout_s:g}s",
                            parser=f"subprocess:{kind}", document_type=kind if kind in ("pdf", "html") else None,  # type: ignore[arg-type]
                            parse_ms=(time.perf_counter() - started) * 1000.0)
    except OSError as exc:
        return ParseFailure(reason_code="source_parse_failed:corrupt", detail=f"cannot start parser process: {exc}",
                            parser=f"subprocess:{kind}")
    elapsed = (time.perf_counter() - started) * 1000.0
    stderr_tail = proc.stderr.decode("utf-8", errors="replace")[-_STDERR_TAIL:].strip()
    if proc.returncode != 0:
        return ParseFailure(reason_code="source_parse_failed:corrupt",
                            detail=f"parser process exited {proc.returncode}: {stderr_tail or 'no stderr'}",
                            parser=f"subprocess:{kind}", document_type=kind if kind in ("pdf", "html") else None,  # type: ignore[arg-type]
                            parse_ms=elapsed)
    line = proc.stdout.decode("utf-8", errors="replace").strip().splitlines()
    try:
        payload = json.loads(line[-1]) if line else {}
        if payload.get("kind") == "document":
            return ParsedDocument.model_validate(payload["data"])
        if payload.get("kind") == "failure":
            return ParseFailure.model_validate(payload["data"])
        raise ValueError("unexpected payload kind")
    except Exception as exc:
        return ParseFailure(reason_code="source_parse_failed:corrupt",
                            detail=f"unreadable parser output ({type(exc).__name__}); stderr: {stderr_tail[:200]}",
                            parser=f"subprocess:{kind}", parse_ms=elapsed)


def _main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sourceroot.parsing.subprocess_runner")
    ap.add_argument("kind", choices=("pdf", "html"))
    ap.add_argument("path")
    ap.add_argument("--sha256")
    ap.add_argument("--source-url")
    ap.add_argument("--final-url")
    args = ap.parse_args(argv)

    sleep_s = os.environ.get(TEST_SLEEP_ENV)
    if sleep_s:
        time.sleep(float(sleep_s))

    try:
        data = Path(args.path).read_bytes()
    except OSError as exc:
        outcome: ParseOutcome = ParseFailure(reason_code="source_parse_failed:corrupt",
                                             detail=f"cannot read blob: {exc}", parser="none")
    else:
        outcome = parse_in_process(args.kind, data, sha256=args.sha256, source_url=args.source_url,
                                   final_url=args.final_url)
    kind = "document" if isinstance(outcome, ParsedDocument) else "failure"
    sys.stdout.write(json.dumps({"kind": kind, "data": outcome.model_dump(mode="json")}, ensure_ascii=True) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(_main())
