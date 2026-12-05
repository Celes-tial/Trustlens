"""What TrustLens remembers about its own misses, kept as two small readable files.

    failures.jsonl   every time an investigation found nothing to check: the text it read, the question, and the
                     near-miss sentences with their scores. Written automatically when LEARN_FROM_FAILURES is on.
    lessons.json     what a person approved after reading those misses: phrases that mark a sentence as checkable.

The model itself is never retrained. The memory lives in these files, a person approves every lesson, and the
verdict rules, the stance prompt and the held-out sets are never touched by it. Delete the folder to forget everything.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl  # Mac and Linux only
except ImportError:  # Windows: no file lock; one worker writes at a time, and the write itself is atomic
    fcntl = None

MAX_FAILURES = 500
MAX_AGE_DAYS = 30        # a miss holds a piece of someone's text, so it is forgotten after this long
MAX_TEXT_CHARS = 800
MAX_CUES = 60
_CUE = re.compile(r"^[a-z][a-z' -]{1,38}[a-z]$")


def learning_dir() -> Path:
    """Where the files live: TRUSTLENS_LEARNING_DIR, else backend/data/learning."""
    override = os.environ.get("TRUSTLENS_LEARNING_DIR", "").strip()
    return Path(override) if override else Path(__file__).resolve().parents[2] / "data" / "learning"


@contextmanager
def _locked(directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    if fcntl is None:
        yield
        return
    with open(directory / ".lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _write_atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, path)


def failure_id(text: str, question: str | None) -> str:
    return hashlib.sha1(f"{(question or '').strip().lower()}\n{' '.join(text.split())}".encode("utf-8")).hexdigest()[:10]


def load_failures(directory: Path | None = None) -> list[dict]:
    path = (directory or learning_dir()) / "failures.jsonl"
    if not path.is_file():
        return []
    rows = []
    oldest = time.time() - MAX_AGE_DAYS * 86400
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("last_seen", 0) >= oldest:  # expired rows are hidden here and dropped at the next save
            rows.append(row)
    return rows


def _save_failures(directory: Path, rows: list[dict]) -> None:
    _write_atomic(directory / "failures.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def record_failure(
    *, kind: str, input_type: str, text: str, question: str | None, near_misses: list[dict], directory: Path | None = None,
) -> str:
    """Remember one miss. The same text and question seen again only raises its count. Returns the id."""
    directory = directory or learning_dir()
    text = " ".join((text or "").split())[:MAX_TEXT_CHARS]
    ident = failure_id(text, question)
    with _locked(directory):
        rows = load_failures(directory)
        for row in rows:
            if row.get("id") == ident:
                row["count"] = int(row.get("count", 1)) + 1
                row["last_seen"] = int(time.time())
                break
        else:
            rows.append({
                "id": ident, "kind": kind, "input_type": input_type, "question": (question or "")[:200], "text": text,
                "near_misses": [{"text": str(n.get("text", ""))[:240], "score": n.get("score")} for n in near_misses[:5]],
                "count": 1, "first_seen": int(time.time()), "last_seen": int(time.time()), "status": "new",
            })
            if len(rows) > MAX_FAILURES:
                rows = rows[-MAX_FAILURES:]
        _save_failures(directory, rows)
    return ident


def set_status(ident: str, status: str, directory: Path | None = None) -> bool:
    directory = directory or learning_dir()
    with _locked(directory):
        rows = load_failures(directory)
        hit = False
        for row in rows:
            if row.get("id") == ident:
                row["status"], hit = status, True
        if hit:
            _save_failures(directory, rows)
    return hit


def clear(directory: Path | None = None) -> None:
    directory = directory or learning_dir()
    for name in ("failures.jsonl", "lessons.json"):
        (directory / name).unlink(missing_ok=True)


# ---- lessons --------------------------------------------------------------------------------------------------

def load_lessons(directory: Path | None = None) -> dict:
    path = (directory or learning_dir()) / "lessons.json"
    if not path.is_file():
        return {"version": 1, "cues": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and isinstance(data.get("cues"), list) else {"version": 1, "cues": []}
    except json.JSONDecodeError:
        return {"version": 1, "cues": []}


def valid_cue(phrase: str) -> str | None:
    """A cue is a short lowercase phrase of letters, spaces, hyphens or apostrophes. Anything else is refused."""
    phrase = " ".join(str(phrase).lower().split())
    return phrase if _CUE.match(phrase) else None


def add_cue(phrase: str, *, note: str = "", source: str = "", directory: Path | None = None) -> str:
    directory = directory or learning_dir()
    clean = valid_cue(phrase)
    if clean is None:
        raise ValueError("a cue is 3 to 40 letters, spaces, hyphens or apostrophes (for example: comes from)")
    with _locked(directory):
        lessons = load_lessons(directory)
        if any(c.get("phrase") == clean for c in lessons["cues"]):
            return clean
        if len(lessons["cues"]) >= MAX_CUES:
            raise ValueError(f"there are already {MAX_CUES} learned cues; remove one first")
        lessons["cues"].append({"phrase": clean, "note": note[:200], "from": source, "approved_at": int(time.time())})
        _write_atomic(directory / "lessons.json", json.dumps(lessons, indent=2, ensure_ascii=False) + "\n")
    return clean


def remove_cue(phrase: str, directory: Path | None = None) -> bool:
    directory = directory or learning_dir()
    with _locked(directory):
        lessons = load_lessons(directory)
        kept = [c for c in lessons["cues"] if c.get("phrase") != phrase.lower().strip()]
        changed = len(kept) != len(lessons["cues"])
        if changed:
            lessons["cues"] = kept
            _write_atomic(directory / "lessons.json", json.dumps(lessons, indent=2, ensure_ascii=False) + "\n")
    return changed


_cache: dict[str, tuple[int, re.Pattern | None]] = {}


def learned_cue_pattern() -> re.Pattern | None:
    """One regex over every approved cue phrase, or None. Re-read only when lessons.json changes."""
    path = learning_dir() / "lessons.json"
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return None
    hit = _cache.get(str(path))
    if hit and hit[0] == stamp:
        return hit[1]
    phrases = [c["phrase"] for c in load_lessons().get("cues", []) if isinstance(c, dict) and valid_cue(str(c.get("phrase", "")))]
    pattern = re.compile(r"\b(?:" + "|".join(re.escape(p) for p in sorted(set(phrases), key=len, reverse=True)) + r")\b", re.IGNORECASE) if phrases else None
    _cache[str(path)] = (stamp, pattern)
    return pattern
