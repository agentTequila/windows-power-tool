import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import tkinter as tk

try:
    import _winapi
except ImportError:  # non-Windows
    _winapi = None

from power_tool.core import theme, widgets
from power_tool.tools import space_analyzer

REAL_GUARD_ADMIN = widgets.guard_admin


class FormatTests(unittest.TestCase):
    def test_format_bytes(self):
        self.assertEqual(space_analyzer.format_bytes(0), "0 B")
        self.assertEqual(space_analyzer.format_bytes(512), "512 B")
        self.assertEqual(space_analyzer.format_bytes(1536), "1.5 KB")
        self.assertEqual(space_analyzer.format_bytes(1073741824), "1.0 GB")
        self.assertEqual(space_analyzer.format_bytes("abc"), "0 B")
        self.assertEqual(space_analyzer.format_bytes(-5), "0 B")

    def test_format_elapsed(self):
        self.assertEqual(space_analyzer.format_elapsed(0), "0:00")
        self.assertEqual(space_analyzer.format_elapsed(84), "1:24")
        self.assertEqual(space_analyzer.format_elapsed(3725), "1:02:05")

    def test_progress_line_basic(self):
        progress = space_analyzer.ScanProgress()
        progress.scanned_bytes = 1536
        progress.folders = 128431
        progress.current_path = r"C:\Users\sujon\AppData\Local"
        line = space_analyzer.progress_line(progress, 1073741824, 84)
        self.assertIsInstance(line, str)
        self.assertIn("folders", line)
        self.assertIn("%", line)
        self.assertIn("left", line)

    def test_progress_line_pct_capped_99(self):
        progress = space_analyzer.ScanProgress()
        progress.scanned_bytes = 4096
        line = space_analyzer.progress_line(progress, 4096, 30)
        self.assertIn("99%", line)
        self.assertNotIn("100%", line)

    def test_progress_line_left_never_negative(self):
        progress = space_analyzer.ScanProgress()
        progress.scanned_bytes = 2048
        line = space_analyzer.progress_line(progress, 1024, 30)
        self.assertIn("0 B left", line)

    def test_progress_line_zero_used_no_raise(self):
        progress = space_analyzer.ScanProgress()
        progress.scanned_bytes = 1024
        line = space_analyzer.progress_line(progress, 0, 30)
        self.assertIsInstance(line, str)
        self.assertIn("0%", line)
        garbage = space_analyzer.progress_line(progress, "abc", 30)
        self.assertIn("0%", garbage)

    def test_progress_line_eta_only_after_10s(self):
        progress = space_analyzer.ScanProgress()
        progress.scanned_bytes = 1000
        progress.current_path = r"C:\somewhere"
        early = space_analyzer.progress_line(progress, 10000, 5)
        self.assertIn("…", early)
        self.assertNotIn("≈", early)
        later = space_analyzer.progress_line(progress, 10000, 20)
        self.assertIn("≈", later)

    def test_progress_line_truncates_long_path(self):
        progress = space_analyzer.ScanProgress()
        long_path = "C:\\" + "x" * 197
        progress.current_path = long_path
        line = space_analyzer.progress_line(progress, 1024, 5)
        self.assertNotIn(long_path, line)
        self.assertIn("…" + long_path[-60:], line)


class ScanEngineTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name

    def mkdir(self, rel):
        path = os.path.join(self.root, rel)
        os.makedirs(path, exist_ok=True)
        return path

    def mkfile(self, rel, size):
        path = os.path.join(self.root, rel)
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(b"x" * size)
        return path

    def test_sizes_aggregate(self):
        self.mkfile(os.path.join("a", "1.txt"), 10)
        self.mkfile(os.path.join("a", "b", "2.txt"), 20)
        self.mkfile("root.txt", 5)
        result = space_analyzer.scan(self.root)
        self.assertEqual(result.root.size, 35)
        self.assertFalse(result.cancelled)
        node_a = next(c for c in result.root.children if c.name == "a")
        self.assertEqual(node_a.size, 30)
        node_b = next(c for c in node_a.children if c.name == "b")
        self.assertEqual(node_b.size, 20)
        self.assertEqual(result.root.full_path(), self.root)
        self.assertEqual(node_b.full_path(),
                         os.path.join(self.root, "a", "b"))

    def test_progress_tracks(self):
        self.mkfile(os.path.join("a", "1.txt"), 10)
        self.mkfile(os.path.join("a", "b", "2.txt"), 20)
        self.mkfile("root.txt", 5)
        progress = space_analyzer.ScanProgress()
        result = space_analyzer.scan(self.root, progress)
        self.assertGreaterEqual(progress.folders, 3)
        self.assertEqual(progress.scanned_bytes, 35)
        self.assertTrue(progress.current_path)
        self.assertIs(result.progress, progress)

    def test_top_files_largest_first(self):
        self.mkfile("five.txt", 5)
        self.mkfile("twenty.txt", 20)
        self.mkfile("ten.txt", 10)
        result = space_analyzer.scan(self.root, top_files=2)
        self.assertEqual(len(result.top_files), 2)
        self.assertEqual([item[0] for item in result.top_files], [20, 10])

    def test_skips_junction_and_symlink(self):
        target = os.path.join(self.root, "target")
        os.makedirs(target)
        with open(os.path.join(target, "big.bin"), "wb") as handle:
            handle.write(b"x" * 100)
        scan_root = os.path.join(self.root, "scanroot")
        os.makedirs(scan_root)
        with open(os.path.join(scan_root, "plain.txt"), "wb") as handle:
            handle.write(b"x" * 7)
        made = 0
        try:
            os.symlink(target, os.path.join(scan_root, "link"),
                       target_is_directory=True)
            made += 1
        except (OSError, NotImplementedError):
            pass  # no SeCreateSymbolicLinkPrivilege here
        if _winapi is not None and hasattr(_winapi, "CreateJunction"):
            try:
                _winapi.CreateJunction(target,
                                       os.path.join(scan_root, "jlink"))
                made += 1
            except OSError:
                pass
        if made == 0:
            self.skipTest("cannot create symlinks or junctions here")
        result = space_analyzer.scan(scan_root)
        self.assertEqual(result.progress.scanned_bytes, 7)
        self.assertEqual(result.root.size, 7)
        self.assertEqual(result.root.children, [])

    def test_cancel_returns_partial(self):
        self.mkfile("a.txt", 10)
        self.mkdir(os.path.join("d1", "d2"))
        cancel = threading.Event()
        cancel.set()
        started = time.monotonic()
        result = space_analyzer.scan(self.root, cancel=cancel)
        elapsed = time.monotonic() - started
        self.assertTrue(result.cancelled)
        self.assertEqual(result.root.size, 0)
        self.assertEqual(result.root.children, [])
        self.assertLess(elapsed, 2.0)

    def test_inaccessible_counted(self):
        self.mkfile("ok.txt", 3)
        locked = self.mkdir("locked")
        self.mkfile(os.path.join("locked", "hidden.txt"), 9)
        real_scandir = os.scandir

        def fake_scandir(path, *args, **kwargs):
            if os.path.normcase(str(path)) == os.path.normcase(locked):
                raise PermissionError(13, "Access is denied", path)
            return real_scandir(path, *args, **kwargs)

        progress = space_analyzer.ScanProgress()
        with patch("os.scandir", side_effect=fake_scandir):
            result = space_analyzer.scan(self.root, progress)
        self.assertGreaterEqual(progress.inaccessible, 1)
        self.assertEqual(progress.scanned_bytes, 3)
        self.assertFalse(result.cancelled)


class BlocklistTests(unittest.TestCase):
    def test_protected_subtrees_refused(self):
        for path in (r"C:\Windows\System32",
                     r"C:\Windows\WinSxS",
                     r"C:\Program Files\SomeApp",
                     r"C:\Program Files (x86)\SomeApp",
                     r"C:\ProgramData\X"):
            self.assertTrue(space_analyzer.is_protected(path), path)

    def test_allowlist_passes(self):
        for path in (r"C:\Windows\Temp",
                     r"C:\Windows\SoftwareDistribution\Download",
                     r"C:\Windows\Prefetch",
                     r"C:\Windows.old",
                     r"C:\Windows.old\Users"):
            self.assertFalse(space_analyzer.is_protected(path), path)
        # boundary: allowlist prefix must end at a separator
        self.assertTrue(space_analyzer.is_protected(r"C:\Windows\Temporary"))
        self.assertTrue(space_analyzer.is_protected(
            r"C:\Windows\SoftwareDistribution\DownloadOld"))

    def test_drive_root_refused(self):
        self.assertTrue(space_analyzer.is_protected("C:\\"))
        self.assertTrue(space_analyzer.is_protected("C:"))
        self.assertTrue(space_analyzer.is_protected("D:\\"))

    def test_prefix_boundary_negatives_allowed(self):
        # Near-miss prefixes must NOT be treated as protected subtrees.
        self.assertFalse(space_analyzer.is_protected(r"C:\WindowsX"))
        self.assertFalse(space_analyzer.is_protected(
            r"C:\ProgramDatafoobar"))
        self.assertFalse(space_analyzer.is_protected(r"C:\Program FilesX"))
        self.assertFalse(space_analyzer.is_protected(r"C:\Windows.oldX"))

    def test_driveless_paths_fail_closed(self):
        # splitdrive leaves these with a separator-less ``rest``; every
        # prefix check would miss, so they must be refused outright.
        self.assertTrue(space_analyzer.is_protected(
            r"Windows\System32"))
        self.assertTrue(space_analyzer.is_protected(r"foo\bar"))
        self.assertTrue(space_analyzer.is_protected(
            r"C:Windows\System32"))

    def test_pagefile_hiberfil_refused(self):
        self.assertTrue(space_analyzer.is_protected("C:\\pagefile.sys"))
        self.assertTrue(space_analyzer.is_protected("D:\\some\\hiberfil.sys"))

    def test_users_top_refused_child_allowed(self):
        self.assertTrue(space_analyzer.is_protected("C:\\Users"))
        self.assertFalse(space_analyzer.is_protected(
            r"C:\Users\Sujon\AppData\Local\npm-cache"))
        self.assertFalse(space_analyzer.is_protected(r"C:\UsersX"))

    def test_normalization(self):
        # trailing slash, mixed case, forward slashes
        self.assertFalse(space_analyzer.is_protected("c:\\windows\\temp\\"))
        self.assertTrue(space_analyzer.is_protected("C:/Windows/System32/"))
        self.assertTrue(space_analyzer.is_protected("C:\\WINDOWS\\system32"))
        self.assertFalse(space_analyzer.is_protected("d:/games/"))

    def test_ordinary_paths_allowed(self):
        self.assertFalse(space_analyzer.is_protected("D:\\Games"))
        self.assertFalse(space_analyzer.is_protected(
            r"C:\Users\Sujon\Downloads\x.zip"))

    def test_clean_selection_splits(self):
        paths = ["C:\\Windows\\System32", "D:\\Games",
                 "C:\\Windows\\Temp", "C:\\pagefile.sys",
                 r"C:\Users\Sujon\Downloads\x.zip"]
        allowed, blocked = space_analyzer.clean_selection(paths)
        self.assertEqual(allowed, ["D:\\Games", "C:\\Windows\\Temp",
                                   r"C:\Users\Sujon\Downloads\x.zip"])
        self.assertEqual(blocked, ["C:\\Windows\\System32",
                                   "C:\\pagefile.sys"])


class SpaceAnalyzerFrameTests(unittest.TestCase):
    FIXTURE = [
        {"drive": "C:", "label": "System", "total": 107374182400,
         "free": 26843545600, "filesystem": "NTFS", "type": 3},
        {"drive": "D:", "label": "Data", "total": 536870912000,
         "free": 536870912000, "filesystem": "exFAT", "type": 2},
    ]

    @classmethod
    def setUpClass(cls):
        cls.root = tk.Tk()
        cls.root.withdraw()
        theme.apply_theme(cls.root, "dark")

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()

    def setUp(self):
        task = patch.object(space_analyzer.tasks, "BackgroundTask")
        self.fake_task = task.start()
        self.addCleanup(task.stop)
        guard = patch.object(space_analyzer.widgets, "guard_admin",
                             return_value=True)
        self.fake_guard = guard.start()
        self.addCleanup(guard.stop)
        confirm = patch.object(space_analyzer.widgets, "confirm",
                               return_value=False)
        self.fake_confirm = confirm.start()
        self.addCleanup(confirm.stop)
        scan = patch.object(space_analyzer, "scan")
        self.fake_scan = scan.start()
        self.addCleanup(scan.stop)
        remove = patch.object(space_analyzer, "remove_target",
                              return_value=(False, 0))
        self.fake_remove = remove.start()
        self.addCleanup(remove.stop)
        record = patch.object(space_analyzer.audit, "record")
        self.fake_record = record.start()
        self.addCleanup(record.stop)
        # Every frame after-ticker is captured, never scheduled: tests
        # drive tickers by hand and never pump the event loop (a
        # root.update() would drain stale ``after`` callbacks left by
        # earlier test modules and print Tcl noise).
        after = patch.object(space_analyzer.SpaceAnalyzerFrame, "after")
        self.fake_after = after.start()
        self.addCleanup(after.stop)
        self.frame = space_analyzer.SpaceAnalyzerFrame(self.root)
        self.fake_task.reset_mock()

    def _load_drives(self, drives=None):
        items = self.FIXTURE if drives is None else drives
        self.frame._drives_done(list(items))

    def _start_scan(self):
        """Press Scan; returns the BackgroundTask kwargs."""
        self.frame._scan_button.invoke()
        return self.fake_task.call_args.kwargs

    def _make_result(self, cancelled=False, scanned=40):
        root = space_analyzer.Node("C:\\")
        games = space_analyzer.Node("Games", parent=root)
        games.size = 30
        root.children.append(games)
        windows = space_analyzer.Node("Windows", parent=root)
        windows.size = 10
        root.children.append(windows)
        cache = space_analyzer.Node("Cache", parent=games)
        cache.size = 25
        games.children.append(cache)
        root.size = 40
        self._made = {"root": root, "Games": games, "Windows": windows,
                      "Cache": cache}
        progress = space_analyzer.ScanProgress()
        progress.scanned_bytes = scanned
        progress.folders = 4
        return space_analyzer.ScanResult(
            root=root,
            top_files=[(30, "C:\\big.bin", 1700000000.0),
                       (10, "C:\\small.bin", 1700000500.0)],
            progress=progress, cancelled=cancelled)

    def _open_root(self):
        """Expand the drive node through the real <<TreeviewOpen>> path.

        ``when="now"`` dispatches the virtual event synchronously; a
        root.update() would also drain stale ``after`` callbacks left
        behind by earlier test modules and print Tcl noise.
        """
        tree = self.frame._folders_tree
        root_iid = tree.get_children("")[0]
        tree.focus(root_iid)
        tree.event_generate("<<TreeviewOpen>>", when="now")
        return root_iid

    def _select(self, tree, iids):
        """Select rows and dispatch <<TreeviewSelect>> through the bind."""
        tree.selection_set(iids)
        tree.event_generate("<<TreeviewSelect>>", when="now")

    def _scanned(self):
        """Drive loaded, scan done, drive node expanded.

        Returns a mapping of child name -> iid for selection tests.
        """
        self._load_drives()
        self._start_scan()
        self.frame._scan_done(self._make_result())
        self.fake_task.reset_mock()
        root_iid = self._open_root()
        children = self.frame._folders_tree.get_children(root_iid)
        return {self.frame._folders_tree.item(child, "text"): child
                for child in children}

    def test_scan_requires_drive(self):
        self._load_drives()
        self.assertIn("Ready — pick a drive and press Scan.",
                      self.frame.status.text())
        self.assertIn("C:", str(self.frame._drive_combo.cget("values")))
        self.assertEqual(self.frame._drive_combo.get(), "C:")
        self.frame._drive_combo.set("")
        self.frame._scan()
        self.fake_task.assert_not_called()
        self.assertIn("No drive selected", self.frame.status.text())
        self.assertEqual(str(self.frame.status._label.cget("style")),
                         "Warn.TLabel")

    def test_scan_starts_task_and_toggles_buttons(self):
        self._load_drives()
        self.assertEqual(self.frame._progress_frame.winfo_manager(), "")
        kwargs = self._start_scan()
        self.fake_task.assert_called_once()
        self.assertEqual(kwargs["on_done"], self.frame._scan_done)
        self.assertEqual(kwargs["on_error"], self.frame._scan_error)
        # the worker runs the patched scan with the frame's own objects
        kwargs["work"]()
        self.fake_scan.assert_called_once()
        args = self.fake_scan.call_args.args
        self.assertEqual(args[0], "C:\\")
        self.assertIs(args[1], self.frame._scan_progress)
        self.assertIs(args[2], self.frame._scan_cancel)
        self.assertIsInstance(args[1], space_analyzer.ScanProgress)
        self.assertIsInstance(args[2], threading.Event)
        self.assertEqual(self.frame._used, 80530636800)
        self.assertEqual(str(self.frame._scan_button.cget("state")),
                         "disabled")
        self.assertEqual(str(self.frame._cancel_button.cget("state")),
                         "normal")
        self.assertTrue(self.frame._scanning)
        self.assertIsInstance(self.frame._scan_started, float)
        self.assertEqual(self.frame._progress_frame.winfo_manager(), "pack")
        self.assertIn("Scanning C:", self.frame.status.text())
        self.fake_after.assert_any_call(200, self.frame._tick)
        # the ticker updates progress only while scanning, then stops
        self.frame._scan_progress.scanned_bytes = 402653184
        self.fake_after.reset_mock()
        self.frame._tick()
        self.assertGreater(float(self.frame._progressbar.cget("value")), 0)
        self.assertLess(float(self.frame._progressbar.cget("value")), 100)
        self.assertIn("of ~", str(self.frame._detail_label.cget("text")))
        self.fake_after.assert_any_call(200, self.frame._tick)
        self.frame._scanning = False
        self.fake_after.reset_mock()
        self.frame._tick()
        self.fake_after.assert_not_called()

    def test_cancel_sets_event(self):
        self._load_drives()
        self._start_scan()
        self.frame._cancel()
        self.assertTrue(self.frame._scan_cancel.is_set())
        # the status keeps "Scanning…" until the done callback arrives
        self.assertIn("Scanning", self.frame.status.text())
        self.assertTrue(self.frame._scanning)

    def test_scan_done_populates_tabs_and_status(self):
        self._load_drives()
        self._start_scan()
        result = self._make_result()
        self.frame._scan_done(result)
        self.assertIs(self.frame._scan_result, result)
        self.assertFalse(self.frame._scanning)
        self.assertEqual(str(self.frame._cancel_button.cget("state")),
                         "disabled")
        self.assertEqual(str(self.frame._scan_button.cget("state")),
                         "normal")
        self.assertEqual(float(self.frame._progressbar.cget("value")), 100.0)
        self.assertEqual(str(self.frame._detail_label.cget("text")),
                         "Scan complete")
        roots = self.frame._folders_tree.get_children("")
        self.assertEqual(len(roots), 1)
        self.assertEqual(self.frame._folders_tree.item(roots[0], "text"),
                         "C:\\")
        # children arrive lazily; the root row exists from the start
        self.assertEqual(self.frame._folders_tree.get_children(roots[0]), ())
        files = self.frame._files_tree.get_children("")
        self.assertEqual(len(files), 2)
        self.assertEqual(self.frame._files_tree.item(files[0], "values")[0],
                         "C:\\big.bin")
        self.assertEqual(str(self.frame._clean_button.cget("state")),
                         "disabled")
        self.assertTrue(self.frame._folders_tree.bind("<<TreeviewSelect>>"))
        self.assertTrue(self.frame._files_tree.bind("<<TreeviewSelect>>"))
        # selection flips the clean button through the real binding
        self._select(self.frame._folders_tree, [roots[0]])
        self.assertEqual(str(self.frame._clean_button.cget("state")),
                         "normal")
        text = self.frame.status.text()
        self.assertIn("Scanned 40 B", text)
        self.assertIn("4 folders", text)
        self.assertIn("0 inaccessible", text)

    def test_scan_done_cancelled_partial_message(self):
        self._load_drives()
        self._start_scan()
        self.frame._progressbar.configure(value=42)
        result = self._make_result(cancelled=True, scanned=1234)
        self.frame._scan_done(result)
        self.assertFalse(self.frame._scanning)
        self.assertEqual(str(self.frame._cancel_button.cget("state")),
                         "disabled")
        self.assertEqual(str(self.frame._scan_button.cget("state")),
                         "normal")
        # the progress block freezes at the stop point, never fakes 100
        self.assertEqual(float(self.frame._progressbar.cget("value")), 42.0)
        self.assertEqual(
            self.frame.status.text(),
            "Stopped early — 1.2 KB scanned so far. Results below are "
            "partial.")
        self.assertEqual(str(self.frame.status._label.cget("style")),
                         "Warn.TLabel")
        # results below are still usable
        self.assertEqual(len(self.frame._folders_tree.get_children("")), 1)
        self.assertEqual(len(self.frame._files_tree.get_children("")), 2)

    def test_scan_error_reenables(self):
        self._load_drives()
        kwargs = self._start_scan()
        kwargs["on_error"](RuntimeError("boom"))
        self.assertFalse(self.frame._scanning)
        self.assertEqual(str(self.frame._scan_button.cget("state")),
                         "normal")
        self.assertEqual(str(self.frame._cancel_button.cget("state")),
                         "disabled")
        self.assertEqual(self.frame._progress_frame.winfo_manager(), "")
        self.assertIn("Scan failed: boom", self.frame.status.text())
        self.assertEqual(str(self.frame.status._label.cget("style")),
                         "Error.TLabel")
        # the ticker is dead once scanning is over
        self.fake_after.reset_mock()
        self.frame._tick()
        self.fake_after.assert_not_called()

    def test_lazy_open_loads_children_sorted(self):
        self._load_drives()
        self._start_scan()
        self.frame._scan_done(self._make_result())
        tree = self.frame._folders_tree
        root_iid = tree.get_children("")[0]
        self.assertTrue(tree.bind("<<TreeviewOpen>>"))
        self.assertEqual(tree.get_children(root_iid), ())
        tree.focus(root_iid)
        tree.event_generate("<<TreeviewOpen>>", when="now")
        children = tree.get_children(root_iid)
        self.assertEqual([tree.item(c, "text") for c in children],
                         ["Games", "Windows"])  # size, largest first
        self.assertIs(self.frame._nodes[children[0]], self._made["Games"])
        # already populated: reopening inserts nothing twice
        tree.focus(root_iid)
        tree.event_generate("<<TreeviewOpen>>", when="now")
        self.assertEqual(len(tree.get_children(root_iid)), 2)
        # the next level loads on its own open, same ordering rule
        tree.focus(children[0])
        tree.event_generate("<<TreeviewOpen>>", when="now")
        grand = tree.get_children(children[0])
        self.assertEqual([tree.item(c, "text") for c in grand], ["Cache"])
        self.assertEqual(len(self.frame._populated), 2)

    def test_clean_requires_selection(self):
        self._scanned()
        self.frame._clean()
        self.fake_guard.assert_not_called()
        self.fake_confirm.assert_not_called()
        self.fake_task.assert_not_called()
        self.fake_remove.assert_not_called()
        self.assertIn("Select folders or files",
                      self.frame.status.text())
        self.assertEqual(str(self.frame.status._label.cget("style")),
                         "Warn.TLabel")

    def test_clean_blocked_paths_warn_and_skip_all(self):
        iids = self._scanned()
        self._select(self.frame._folders_tree, [iids["Windows"]])
        self.assertEqual(str(self.frame._clean_button.cget("state")),
                         "normal")
        self.frame._clean()
        self.assertIn("Skipped 1 protected paths.",
                      self.frame.status.text())
        self.assertEqual(str(self.frame.status._label.cget("style")),
                         "Warn.TLabel")
        # everything selected was blocked: no guard, no confirm, no delete
        self.fake_guard.assert_not_called()
        self.fake_confirm.assert_not_called()
        self.fake_task.assert_not_called()
        self.fake_remove.assert_not_called()

    def test_clean_blocked_mixed_proceeds_with_allowed(self):
        iids = self._scanned()
        self._select(self.frame._folders_tree, [iids["Games"],
                                               iids["Windows"]])
        seen = {}

        def note(status):
            seen["text"] = status.text()
            return True

        self.fake_guard.side_effect = note
        self.frame._clean()
        # the warning was already up when the guard ran: blocklist first
        self.assertIn("Skipped 1 protected paths.", seen["text"])
        self.fake_guard.assert_called_once()
        self.fake_confirm.assert_called_once()
        message = self.fake_confirm.call_args.args[2]
        self.assertIn("C:\\Games", message)
        self.assertNotIn("C:\\Windows", message)
        # confirm defaults to False here: nothing started, nothing deleted
        self.fake_task.assert_not_called()
        self.fake_remove.assert_not_called()
        self.assertIn("Cancelled", self.frame.status.text())

    def test_clean_not_admin_never_deletes(self):
        iids = self._scanned()
        self._select(self.frame._folders_tree, [iids["Games"]])
        with patch.object(space_analyzer.widgets, "guard_admin",
                          REAL_GUARD_ADMIN), \
             patch("power_tool.core.admin.is_admin", return_value=False), \
             patch.object(space_analyzer.widgets, "confirm") as fake_confirm:
            self.frame._clean()
        fake_confirm.assert_not_called()
        self.fake_task.assert_not_called()
        self.fake_remove.assert_not_called()
        self.fake_record.assert_not_called()
        self.assertIn("Run as administrator required",
                      self.frame.status.text())
        self.assertEqual(str(self.frame.status._label.cget("style")),
                         "Error.TLabel")

    def test_clean_confirm_cancelled_deletes_nothing(self):
        iids = self._scanned()
        self._select(self.frame._folders_tree, [iids["Games"]])
        with patch.object(space_analyzer.widgets, "confirm",
                          return_value=False):
            self.frame._clean()
        self.fake_guard.assert_called_once()
        self.fake_task.assert_not_called()
        self.fake_remove.assert_not_called()
        self.fake_record.assert_not_called()
        self.assertIn("Cancelled", self.frame.status.text())
        # the selection survives so the user can try again
        self.assertEqual(str(self.frame._clean_button.cget("state")),
                         "normal")

    def test_clean_confirm_message_lists_paths_and_warning(self):
        self._load_drives()
        self._start_scan()
        result = self._make_result()
        result.top_files = [(index + 1, f"C:\\f{index:02d}.bin",
                             1700000000.0 + index) for index in range(12)]
        self.frame._scan_done(result)
        self.fake_task.reset_mock()
        file_iids = list(self.frame._files_tree.get_children(""))
        self.assertEqual(len(file_iids), 12)
        self._select(self.frame._files_tree, file_iids)
        self.frame._clean()
        self.fake_guard.assert_called_once()
        self.fake_confirm.assert_called_once()
        args = self.fake_confirm.call_args.args
        self.assertEqual(args[0], self.frame)
        self.assertEqual(args[1], "Clean selected")
        message = args[2]
        for index in range(10):
            self.assertIn(f"C:\\f{index:02d}.bin", message)
        self.assertNotIn("C:\\f10.bin", message)
        self.assertNotIn("C:\\f11.bin", message)
        self.assertIn("…and 2 more", message)
        self.assertIn("Total: 78 B across 12 items.", message)
        self.assertIn("Deletion is permanent, no undo.", message)
        # confirm declined: no task, no deletion
        self.fake_task.assert_not_called()
        self.fake_remove.assert_not_called()

    def test_clean_runs_and_reports_freed_skipped(self):
        iids = self._scanned()
        self._select(self.frame._folders_tree, [iids["Games"]])
        files = self.frame._files_tree.get_children("")
        self._select(self.frame._files_tree, [files[0]])
        with patch.object(space_analyzer.widgets, "confirm",
                          return_value=True):
            self.frame._clean()
        self.fake_task.assert_called_once()
        self.assertEqual(str(self.frame._scan_button.cget("state")),
                         "disabled")
        self.assertEqual(str(self.frame._clean_button.cget("state")),
                         "disabled")
        kwargs = self.fake_task.call_args.kwargs
        # the worker deletes each path through speedup.remove_target
        self.fake_remove.side_effect = [(True, 100), (False, 0)]
        kwargs["work"]()
        self.fake_record.assert_called_once_with(
            "space_clean", "2 items", "ok")
        progress = self.frame._clean_progress
        self.assertEqual(progress.total, 2)
        self.assertEqual([call.args[0] for call in
                          self.fake_remove.call_args_list],
                         [Path("C:\\Games"), Path("C:\\big.bin")])
        self.assertEqual((progress.done, progress.removed, progress.freed,
                          progress.skipped), (2, 1, 100, 1))
        # the live ticker shows movement before the done callback lands
        self.fake_after.reset_mock()
        self.frame._clean_tick()
        self.assertIn("Cleaning 2 of 2 · 100 B freed · C:\\big.bin",
                      self.frame.status.text())
        self.fake_after.assert_any_call(200, self.frame._clean_tick)
        kwargs["on_done"](None)
        self.assertFalse(self.frame._cleaning)
        self.assertEqual(str(self.frame._scan_button.cget("state")),
                         "normal")
        self.assertEqual(str(self.frame._clean_button.cget("state")),
                         "normal")
        self.assertEqual(str(self.frame._drive_combo.cget("state")),
                         "readonly")
        self.assertIn(
            "Removed 1 items · 100 B freed · 1 skipped (locked or in "
            "use). Press Scan to refresh.", self.frame.status.text())
        self.assertEqual(str(self.frame.status._label.cget("style")),
                         "Success.TLabel")
        # the clean ticker stops at the terminal state
        self.fake_after.reset_mock()
        self.frame._clean_tick()
        self.fake_after.assert_not_called()

    def test_clean_failure_records_audit_failed(self):
        iids = self._scanned()
        self._select(self.frame._folders_tree, [iids["Games"]])
        with patch.object(space_analyzer.widgets, "confirm",
                          return_value=True):
            self.frame._clean()
        kwargs = self.fake_task.call_args.kwargs
        error = RuntimeError("disk on fire")
        with patch.object(space_analyzer, "clean_paths",
                          side_effect=error):
            with self.assertRaises(RuntimeError):
                kwargs["work"]()
        self.fake_record.assert_called_once_with(
            "space_clean", "1 items", "failed", error)

    def test_clean_error_reenables(self):
        iids = self._scanned()
        self._select(self.frame._folders_tree, [iids["Games"]])
        with patch.object(space_analyzer.widgets, "confirm",
                          return_value=True):
            self.frame._clean()
        kwargs = self.fake_task.call_args.kwargs
        kwargs["on_error"](RuntimeError("disk on fire"))
        self.assertFalse(self.frame._cleaning)
        self.assertEqual(str(self.frame._scan_button.cget("state")),
                         "normal")
        self.assertEqual(str(self.frame._clean_button.cget("state")),
                         "normal")
        self.assertEqual(str(self.frame._drive_combo.cget("state")),
                         "readonly")
        self.assertIn("Cleaning failed: disk on fire",
                      self.frame.status.text())
        self.assertEqual(str(self.frame.status._label.cget("style")),
                         "Error.TLabel")
        # re-enable FIRST: the ticker must be dead, not rescheduling
        self.fake_after.reset_mock()
        self.frame._clean_tick()
        self.fake_after.assert_not_called()

    def test_clean_button_disabled_while_cleaning(self):
        iids = self._scanned()
        self._select(self.frame._folders_tree, [iids["Games"]])
        self.assertEqual(str(self.frame._clean_button.cget("state")),
                         "normal")
        with patch.object(space_analyzer.widgets, "confirm",
                          return_value=True):
            self.frame._clean()
        self.assertTrue(self.frame._cleaning)
        self.assertEqual(str(self.frame._clean_button.cget("state")),
                         "disabled")
        self.assertEqual(str(self.frame._scan_button.cget("state")),
                         "disabled")
        self.assertEqual(str(self.frame._drive_combo.cget("state")),
                         "disabled")
        self.fake_after.assert_any_call(200, self.frame._clean_tick)
        # even a selection event can't re-enable mid-clean
        self.frame._update_clean_button()
        self.assertEqual(str(self.frame._clean_button.cget("state")),
                         "disabled")
        # spec §7.2: the progress block is hidden while cleaning
        self.assertEqual(self.frame._progress_frame.winfo_manager(), "")
        # and no scan can start mid-clean, whatever calls _scan
        self.frame._scan()
        self.fake_task.assert_called_once()

    def test_drives_load_failure_keeps_combo_empty(self):
        with patch.object(space_analyzer.tasks, "BackgroundTask") as task:
            failing = space_analyzer.SpaceAnalyzerFrame(self.root)
            self.assertIs(task.call_args.kwargs["work"],
                          space_analyzer.disk_cleanup.gather)
            task.call_args.kwargs["on_error"](
                RuntimeError("powershell failed"))
            self.assertIn("Reading drives failed: powershell failed",
                          failing.status.text())
            self.assertEqual(str(failing.status._label.cget("style")),
                             "Error.TLabel")
            self.assertFalse(failing._drive_combo.cget("values"))
            failing._scan()
            self.assertIn("No drive selected", failing.status.text())
            # constructor only; the empty combo never starts a scan
            task.assert_called_once()


if __name__ == "__main__":
    unittest.main()
