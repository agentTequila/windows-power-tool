"""Space Analyzer: drive scanner, protected-path blocklist, frame UI."""

import heapq
import os
import threading
import time
from pathlib import Path
from tkinter import ttk

from power_tool.core import audit, tasks, widgets
from power_tool.tools import disk_cleanup
from power_tool.tools.speedup import remove_target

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


def _modified(timestamp) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(timestamp))
    except (OSError, OverflowError, ValueError):
        return ""


class CleanProgress:
    __slots__ = ("done", "total", "freed", "current", "removed", "skipped")

    def __init__(self, total: int = 0):
        self.done = 0
        self.total = int(total or 0)
        self.freed = 0
        self.current = ""
        self.removed = 0
        self.skipped = 0


def clean_paths(paths: list[str], progress: CleanProgress) -> None:
    """Delete *paths* one at a time, reporting into *progress*.

    Worker-thread code: touches plain data only, never tkinter. A locked
    target comes back as ``ok == False`` and is counted skipped — never
    force-deleted.
    """
    for raw in paths:
        progress.current = str(raw)
        ok, size = remove_target(Path(str(raw)))
        if ok:
            progress.removed += 1
            progress.freed += _as_int(size)
        else:
            progress.skipped += 1
        progress.done += 1


class SpaceAnalyzerFrame(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, padding=16)
        # Reserve the bottom status bar first so the notebook can never
        # push it off the page.
        self.status = widgets.StatusPane(self)
        self.status.pack(side="bottom", fill="x", pady=(10, 0))

        ttk.Label(self, text="Space Analyzer",
                  style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            self, wraplength=660, style="Dim.TLabel",
            text="Deep-scans the selected drive, ranks every folder and "
                 "file by size, and deletes exactly what you pick.",
        ).pack(anchor="w", pady=(6, 12))

        controls = ttk.Frame(self)
        controls.pack(fill="x", pady=(0, 10))
        ttk.Label(controls, text="Drive:").pack(side="left")
        self._drive_combo = ttk.Combobox(controls, state="readonly",
                                         width=12)
        self._drive_combo.pack(side="left", padx=(6, 8))
        self._scan_button = ttk.Button(
            controls, text="Scan", style="Accent.TButton",
            command=self._scan)
        self._scan_button.pack(side="left", padx=(0, 8))
        self._cancel_button = ttk.Button(
            controls, text="Cancel", state="disabled",
            command=self._cancel)
        self._cancel_button.pack(side="left")

        # Progress block: stays unpacked until a scan starts, then slots
        # in between the controls and the notebook (pack -before).
        self._progress_frame = ttk.Frame(self)
        self._progressbar = ttk.Progressbar(self._progress_frame,
                                             maximum=100)
        self._progressbar.pack(fill="x")
        self._detail_label = ttk.Label(self._progress_frame, text="")
        self._detail_label.pack(anchor="w", pady=(4, 0))

        self._notebook = ttk.Notebook(self)
        self._notebook.pack(fill="both", expand=True)

        folders_tab = ttk.Frame(self._notebook)
        self._folders_tree = ttk.Treeview(
            folders_tab, show="tree headings", columns=("size", "pct"),
            selectmode="extended")
        self._folders_tree.heading("#0", text="Name")
        self._folders_tree.heading("size", text="Size")
        self._folders_tree.heading("pct", text="% of drive")
        self._folders_tree.column("#0", width=340, anchor="w")
        self._folders_tree.column("size", width=110, anchor="e")
        self._folders_tree.column("pct", width=90, anchor="e")
        folders_scroll = ttk.Scrollbar(folders_tab, orient="vertical",
                                       command=self._folders_tree.yview)
        self._folders_tree.configure(yscrollcommand=folders_scroll.set)
        self._folders_tree.pack(side="left", fill="both", expand=True)
        folders_scroll.pack(side="right", fill="y")
        self._notebook.add(folders_tab, text="Folders")

        files_tab = ttk.Frame(self._notebook)
        self._files_tree = ttk.Treeview(
            files_tab, columns=("path", "size", "modified"),
            show="headings", selectmode="extended")
        for key, label, width in (("path", "Path", 420),
                                  ("size", "Size", 110),
                                  ("modified", "Modified", 150)):
            self._files_tree.heading(key, text=label)
            self._files_tree.column(key, width=width,
                                    anchor="e" if key == "size" else "w")
        files_scroll = ttk.Scrollbar(files_tab, orient="vertical",
                                     command=self._files_tree.yview)
        self._files_tree.configure(yscrollcommand=files_scroll.set)
        self._files_tree.pack(side="left", fill="both", expand=True)
        files_scroll.pack(side="right", fill="y")
        self._notebook.add(files_tab, text="Biggest files")

        clean_row = ttk.Frame(self)
        clean_row.pack(anchor="w", pady=(10, 0))
        self._clean_button = ttk.Button(
            clean_row, text="Clean selected", style="Danger.TButton",
            state="disabled", command=self._clean)
        self._clean_button.pack()

        self._folders_tree.bind("<<TreeviewOpen>>", self._on_open)
        self._folders_tree.bind("<<TreeviewSelect>>",
                                self._update_clean_button)
        self._files_tree.bind("<<TreeviewSelect>>",
                              self._update_clean_button)

        self._drives: list[dict] = []
        self._scanning = False
        self._cleaning = False
        self._scan_started = 0.0
        self._scan_progress: ScanProgress | None = None
        self._scan_cancel: threading.Event | None = None
        self._scan_result: ScanResult | None = None
        self._clean_progress: CleanProgress | None = None
        self._used = 0
        self._drive_total = 0
        self._nodes: dict[str, Node] = {}
        self._file_items: dict[str, tuple[str, int]] = {}
        self._populated: set[str] = set()
        self._next_iid = 0

        self.status.set_working("Reading drives...")
        tasks.BackgroundTask(
            self, work=disk_cleanup.gather, on_done=self._drives_done,
            on_error=self._drives_error).start()

    # ---------------------------------------------------------- drives

    def _drives_done(self, drives: list[dict]) -> None:
        self._drives = list(drives or [])
        names = [str(item.get("drive", "")).strip()
                 for item in self._drives]
        names = [name for name in names if name]
        self._drive_combo.configure(values=names)
        if not names:
            self.status.set_warn("No drives found.")
            return
        default = next((name for name in names
                        if name.upper().startswith("C:")), names[0])
        self._drive_combo.set(default)
        self.status.set_idle("Ready — pick a drive and press Scan.")

    def _drives_error(self, exc: BaseException) -> None:
        # The combo stays empty; Scan then warns "No drive selected."
        self.status.set_error(f"Reading drives failed: {exc}")

    # ----------------------------------------------------------- scan

    def _selected_drive(self) -> str:
        return str(self._drive_combo.get()).strip()

    def _drive_entry(self, drive: str) -> dict | None:
        for item in self._drives:
            if str(item.get("drive", "")).strip() == drive:
                return item
        return None

    def _scan(self) -> None:
        if self._scanning or self._cleaning:
            return
        drive = self._selected_drive()
        if not drive:
            self.status.set_warn("No drive selected.")
            return
        entry = self._drive_entry(drive) or {}
        try:
            total = int(entry.get("total") or 0)
            free = int(entry.get("free") or 0)
        except (TypeError, ValueError):
            total = free = 0
        self._drive_total = max(total, 0)
        self._used = max(total - free, 0)
        # "C:" would resolve to the per-drive cwd; the scan needs the root.
        root = drive if drive.endswith(("\\", "/")) else drive + "\\"
        self._scan_progress = ScanProgress()
        self._scan_cancel = threading.Event()
        self._scanning = True
        self._scan_started = time.monotonic()
        self._scan_button.configure(state="disabled")
        self._cancel_button.configure(state="normal")
        self._clean_button.configure(state="disabled")
        self._drive_combo.configure(state="disabled")
        self._progress_frame.pack(fill="x", pady=(0, 10),
                                  before=self._notebook)
        self._progressbar.configure(value=0)
        self._detail_label.configure(text="")
        self.status.set_working(
            f"Scanning {drive} … (Cancel stops safely)")
        tasks.BackgroundTask(
            self,
            work=lambda: scan(root, self._scan_progress,
                              self._scan_cancel),
            on_done=self._scan_done,
            on_error=self._scan_error).start()
        self.after(200, self._tick)

    def _cancel(self) -> None:
        # Status keeps "Scanning…" until the done callback arrives with
        # the stopped-early message.
        if self._scanning and self._scan_cancel is not None:
            self._scan_cancel.set()

    def _tick(self) -> None:
        if not self._scanning:
            return
        progress = self._scan_progress
        if progress is not None:
            if self._used > 0:
                try:
                    pct = min(progress.scanned_bytes / self._used * 100,
                              99)
                except OverflowError:
                    pct = 99
            else:
                pct = 0
            self._progressbar.configure(value=pct)
            elapsed = max(time.monotonic() - self._scan_started, 0.0)
            self._detail_label.configure(
                text=progress_line(progress, self._used, elapsed))
        if self._scanning:  # reschedule only while work is outstanding
            self.after(200, self._tick)

    def _scan_done(self, result: ScanResult) -> None:
        self._scanning = False  # stops the progress ticker
        self._scan_result = result
        self._cancel_button.configure(state="disabled")
        self._scan_button.configure(state="normal")
        self._drive_combo.configure(state="readonly")
        if not result.cancelled:
            self._progressbar.configure(value=100)
            self._detail_label.configure(text="Scan complete")
        # A cancelled scan freezes at the stop point — never fakes 100%.
        self._populate(result)
        self._update_clean_button()
        progress = result.progress
        if result.cancelled:
            self.status.set_warn(
                f"Stopped early — {format_bytes(progress.scanned_bytes)} "
                "scanned so far. Results below are partial.")
            return
        elapsed = (max(time.monotonic() - self._scan_started, 0.0)
                   if self._scan_started else 0.0)
        self.status.set_success(
            f"Scanned {format_bytes(progress.scanned_bytes)} in "
            f"{format_elapsed(elapsed)} — {progress.folders:,} folders, "
            f"{progress.inaccessible:,} inaccessible.")

    def _scan_error(self, exc: BaseException) -> None:
        self._scanning = False  # stops the progress ticker
        self._cancel_button.configure(state="disabled")
        self._scan_button.configure(state="normal")
        self._drive_combo.configure(state="readonly")
        self._progress_frame.pack_forget()
        self._update_clean_button()
        self.status.set_error(f"Scan failed: {exc}")

    # ------------------------------------------------------------ tabs

    def _populate(self, result: ScanResult) -> None:
        for iid in self._folders_tree.get_children(""):
            self._folders_tree.delete(iid)
        self._nodes = {}
        self._populated = set()
        self._next_iid = 0
        self._insert_node("", result.root)
        for iid in self._files_tree.get_children(""):
            self._files_tree.delete(iid)
        self._file_items = {}
        for index, (size, path, mtime) in enumerate(result.top_files):
            iid = f"f{index}"
            self._file_items[iid] = (str(path), _as_int(size))
            self._files_tree.insert("", "end", iid=iid, values=(
                str(path), format_bytes(size), _modified(mtime)))

    def _insert_node(self, parent_iid: str, node: Node) -> str:
        iid = str(self._next_iid)
        self._next_iid += 1
        self._nodes[iid] = node
        self._folders_tree.insert(
            parent_iid, "end", iid=iid, text=node.name,
            values=(format_bytes(node.size), self._pct(node.size)))
        return iid

    def _pct(self, size: int) -> str:
        if self._drive_total <= 0:
            return "0%"
        share = min(size / self._drive_total * 100, 100)
        return f"{share:.1f}%"

    def _on_open(self, event=None) -> None:
        """Lazy-load children of the folder row being opened."""
        tree = self._folders_tree if event is None else event.widget
        iid = tree.focus()
        if not iid or iid in self._populated or iid not in self._nodes:
            return
        node = self._nodes[iid]
        for child in sorted(node.children,
                            key=lambda item: item.size, reverse=True):
            self._insert_node(iid, child)
        self._populated.add(iid)

    def _update_clean_button(self, event=None) -> None:
        selected = (self._folders_tree.selection()
                    or self._files_tree.selection())
        state = ("normal"
                 if selected and not self._scanning and not self._cleaning
                 else "disabled")
        self._clean_button.configure(state=state)

    # ----------------------------------------------------------- clean

    def _selected_items(self) -> list[tuple[str, int]]:
        """Merge both tabs' selections as ``(path, size)`` pairs."""
        items: list[tuple[str, int]] = []
        for iid in self._folders_tree.selection():
            node = self._nodes.get(iid)
            if node is not None:
                items.append((node.full_path(), node.size))
        for iid in self._files_tree.selection():
            entry = self._file_items.get(iid)
            if entry is not None:
                items.append(entry)
        return items

    @staticmethod
    def _confirm_message(items: list[tuple[str, int]]) -> str:
        lines = [path for path, _ in items[:10]]
        if len(items) > 10:
            lines.append(f"…and {len(items) - 10} more")
        total = sum(size for _, size in items)
        return ("\n".join(lines)
                + f"\n\nTotal: {format_bytes(total)} across "
                f"{len(items)} items. Deletion is permanent, no undo.")

    @staticmethod
    def _clean_line(progress: CleanProgress) -> str:
        current = progress.current or "…"
        return (f"Cleaning {progress.done} of {progress.total} · "
                f"{format_bytes(progress.freed)} freed · {current}")

    def _clean(self) -> None:
        if self._scanning or self._cleaning:
            return
        items = self._selected_items()
        if not items:
            self.status.set_warn(
                "Select folders or files to clean first.")
            return
        # Blocklist first: protected paths are skipped silently with a
        # status warning, never a confirm dialog (spec §9).
        allowed_paths, blocked = clean_selection(
            [path for path, _ in items])
        if blocked:
            self.status.set_warn(
                f"Skipped {len(blocked)} protected paths.")
        if not allowed_paths:
            return
        sizes = dict(items)
        allowed = [(path, sizes.get(path, 0)) for path in allowed_paths]
        if not widgets.guard_admin(self.status):
            return
        if not widgets.confirm(self, "Clean selected",
                               self._confirm_message(allowed)):
            self.status.set_idle("Cancelled.")
            return
        self._start_clean(allowed)

    def _start_clean(self, allowed: list[tuple[str, int]]) -> None:
        self._cleaning = True
        self._progress_frame.pack_forget()  # spec §7.2: hidden while cleaning
        self._scan_button.configure(state="disabled")
        self._cancel_button.configure(state="disabled")
        self._clean_button.configure(state="disabled")
        self._drive_combo.configure(state="disabled")
        self._clean_progress = CleanProgress(total=len(allowed))
        self.status.set_working(self._clean_line(self._clean_progress))
        self.after(200, self._clean_tick)
        tasks.BackgroundTask(
            self,
            work=audit.audited(
                "space_clean", f"{len(allowed)} items",
                lambda: clean_paths([path for path, _ in allowed],
                                    self._clean_progress)),
            on_done=self._clean_done,
            on_error=self._clean_error).start()

    def _clean_tick(self) -> None:
        if not self._cleaning:
            return
        if self._clean_progress is not None:
            self.status.set_working(
                self._clean_line(self._clean_progress))
        if self._cleaning:  # reschedule only while work is outstanding
            self.after(200, self._clean_tick)

    def _clean_done(self, _result=None) -> None:
        self._cleaning = False  # re-enable FIRST so the UI never wedges
        self._scan_button.configure(state="normal")
        self._cancel_button.configure(state="disabled")
        self._drive_combo.configure(state="readonly")
        self._update_clean_button()
        progress = self._clean_progress or CleanProgress()
        self.status.set_success(
            f"Removed {progress.removed} items · "
            f"{format_bytes(progress.freed)} freed · "
            f"{progress.skipped} skipped (locked or in use). "
            "Press Scan to refresh.")

    def _clean_error(self, exc: BaseException) -> None:
        self._cleaning = False  # re-enable FIRST so the UI never wedges
        self._scan_button.configure(state="normal")
        self._cancel_button.configure(state="disabled")
        self._drive_combo.configure(state="readonly")
        self._update_clean_button()
        self.status.set_error(f"Cleaning failed: {exc}")


def create(parent: ttk.Frame) -> ttk.Frame:
    return SpaceAnalyzerFrame(parent)
