"""Space Analyzer: scan engine and progress math (pure layer)."""

import heapq
import os
import threading

TOP_FILES = 500

PROTECTED = ("\\Windows", "\\Program Files", "\\Program Files (x86)",
             "\\ProgramData")
ALLOWED = ("\\Windows\\Temp", "\\Windows\\SoftwareDistribution\\Download",
           "\\Windows\\Prefetch", "\\Windows.old")
BLOCKED_FILES = ("pagefile.sys", "hiberfil.sys")


def _under(path: str, prefix: str) -> bool:
    """True when normalized path equals prefix or sits inside it.

    Boundary-aware: the prefix must be followed by a path separator (or
    be the whole path), so ``\\Windows\\Temp`` does not match
    ``\\Windows\\Temporary`` and ``\\Program Files`` does not match
    ``\\Program Files (x86)``.
    """
    prefix = os.path.normcase(prefix)
    return path.startswith(prefix) and (
        len(path) == len(prefix) or path[len(prefix)] == "\\")


def is_protected(path: str) -> bool:
    """True when *path* must never be deleted by the cleaner."""
    normalized = os.path.normcase(os.path.normpath(str(path)))
    _, rest = os.path.splitdrive(normalized)
    if not rest or rest == "\\" or not rest.startswith("\\"):
        # Drive root, empty/current path, or a drive-less/drive-relative
        # path (e.g. ``Windows\System32``, ``C:Windows``) whose ``rest``
        # has no leading separator: fail closed rather than fall through.
        return True
    if (any(_under(rest, prefix) for prefix in PROTECTED)
            and not any(_under(rest, prefix) for prefix in ALLOWED)):
        return True
    if os.path.basename(rest) in BLOCKED_FILES:
        return True
    return rest == "\\users"  # top level only; children stay cleanable


def clean_selection(paths: list[str]) -> tuple[list[str], list[str]]:
    """Split *paths* into ``(allowed, blocked)``, preserving order."""
    allowed: list[str] = []
    blocked: list[str] = []
    for path in paths:
        (blocked if is_protected(path) else allowed).append(path)
    return allowed, blocked


class Node:
    __slots__ = ("name", "size", "children", "parent")

    def __init__(self, name, parent=None):
        self.name = name
        self.size = 0
        self.children = []
        self.parent = parent

    def full_path(self) -> str:
        parts = []
        node = self
        while node is not None:
            parts.append(node.name)
            node = node.parent
        path = parts[-1]
        for part in reversed(parts[:-1]):
            if path.endswith(("/", "\\")):
                path += part
            else:
                path = os.path.join(path, part)
        return path


class ScanProgress:
    __slots__ = ("scanned_bytes", "folders", "inaccessible",
                 "current_path")

    def __init__(self):
        self.scanned_bytes = 0
        self.folders = 0
        self.inaccessible = 0
        self.current_path = ""


class ScanResult:
    __slots__ = ("root", "top_files", "progress", "cancelled")

    def __init__(self, root, top_files, progress, cancelled):
        self.root = root
        self.top_files = top_files
        self.progress = progress
        self.cancelled = cancelled


def scan(root_path: str, progress: ScanProgress | None = None,
         cancel: threading.Event | None = None,
         top_files: int = TOP_FILES) -> ScanResult:
    if progress is None:
        progress = ScanProgress()
    if top_files < 0:
        top_files = 0
    heap = []
    root = Node(root_path)
    completed = _scan_dir(root_path, root, progress, cancel, heap,
                          top_files)
    biggest = sorted(heap, reverse=True)
    return ScanResult(root=root, top_files=biggest, progress=progress,
                      cancelled=not completed)


def _scan_dir(path, node, progress, cancel, heap, top_files) -> bool:
    """Scan one directory; returns False only when cancelled."""
    progress.current_path = path
    if cancel is not None and cancel.is_set():
        return False
    progress.folders += 1
    try:
        with os.scandir(path) as scanner:
            entries = list(scanner)
    except OSError:
        progress.inaccessible += 1
        return True
    for entry in entries:
        try:
            if entry.is_junction() or entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                child = Node(entry.name, parent=node)
                node.children.append(child)
                completed = _scan_dir(entry.path, child, progress, cancel,
                                      heap, top_files)
                node.size += child.size
                if not completed:
                    return False
                continue
            stat = entry.stat(follow_symlinks=False)
        except OSError:
            progress.inaccessible += 1
            continue
        progress.scanned_bytes += stat.st_size
        node.size += stat.st_size
        heapq.heappush(heap, (stat.st_size, entry.path, stat.st_mtime))
        if len(heap) > top_files:
            heapq.heappop(heap)
    return True


def _as_int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def format_bytes(num_bytes) -> str:
    total = _as_int(num_bytes)
    if total < 0:
        return "0 B"
    if total < 1024:
        return f"{total} B"
    units = ("KB", "MB", "GB", "TB", "PB")
    try:
        value = float(total)
    except OverflowError:
        return "0 B"
    for unit in units:
        value /= 1024
        if value < 1024 or unit == units[-1]:
            return f"{value:.1f} {unit}"
    return "0 B"


def format_elapsed(seconds) -> str:
    total = _as_int(seconds)
    if total < 0:
        total = 0
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def progress_line(p: ScanProgress, used: int, elapsed: float) -> str:
    scanned = _as_int(getattr(p, "scanned_bytes", 0))
    folders = _as_int(getattr(p, "folders", 0))
    used_bytes = _as_int(used)
    if used_bytes > 0:
        try:
            pct = min(max(scanned / used_bytes * 100, 0), 99)
        except OverflowError:
            pct = 99
    else:
        pct = 0
    left = max(used_bytes - scanned, 0)
    path = str(getattr(p, "current_path", "") or "")
    if len(path) > 60:
        path = "…" + path[-60:]
    try:
        seconds = float(elapsed or 0)
    except (TypeError, ValueError, OverflowError):
        seconds = 0.0
    if seconds < 0:
        seconds = 0.0
    try:
        rate = scanned / seconds if seconds > 0 else 0.0
    except OverflowError:
        rate = 0.0
    if seconds >= 10 and rate > 0:
        try:
            eta = left / rate
        except OverflowError:
            tail = " · …"
        else:
            tail = f" · ≈{format_elapsed(eta)} left"
    else:
        tail = " · …"
    return (
        f"{format_bytes(scanned)} of ~{format_bytes(used_bytes)} used "
        f"({pct:.0f}%) · {format_bytes(left)} left · {folders:,} folders · "
        f"{path} · elapsed {format_elapsed(seconds)}{tail}"
    )
