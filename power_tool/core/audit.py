"""Structured JSONL audit log: append-only, size-capped, never raises."""

import getpass
import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

MAX_BYTES = 5 * 1024 * 1024
KEEP = 2

_lock = threading.Lock()


def log_dir() -> Path:
    return (Path(os.environ.get("LOCALAPPDATA") or Path.home())
            / "WindowsPowerTool" / "logs")


def log_file() -> Path:
    return log_dir() / "audit.log"


def _user() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return "unknown"


def _rotate(path: Path, incoming: int) -> None:
    """Shift audit.log.{i} down one slot; caller holds _lock."""
    if not path.exists():
        return
    if path.stat().st_size + incoming <= MAX_BYTES:
        return
    for i in range(KEEP - 1, 0, -1):
        src = path.with_name(f"{path.name}.{i}")
        if src.exists():
            os.replace(src, path.with_name(f"{path.name}.{i + 1}"))
    os.replace(path, path.with_name(f"{path.name}.1"))


def record(action: str, target: str, result: str, detail: str = "") -> None:
    """Append one JSONL entry; every failure is swallowed, never raises."""
    try:
        entry = {"ts": datetime.now().astimezone().isoformat(timespec="seconds"),
                 "user": _user(), "action": str(action), "target": str(target),
                 "result": str(result), "detail": str(detail)}
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with _lock:
            path = log_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                _rotate(path, len(line.encode("utf-8")))
            except OSError:
                pass  # size cap degrades; never lose the entry
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line)
    except BaseException:
        # Logging must never break an action (SystemExit included).
        pass


def audited(action: str, target: str,
            work: Callable[[], Any]) -> Callable[[], Any]:
    """Return a runner that logs one ok/failed entry around work()."""

    def run() -> Any:
        try:
            value = work()
        except BaseException as exc:
            try:
                record(action, target, "failed", exc)
            except BaseException:
                pass
            raise
        try:
            record(action, target, "ok")
        except BaseException:
            pass
        return value

    return run
