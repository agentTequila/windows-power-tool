import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

try:
    import _winapi
except ImportError:  # non-Windows
    _winapi = None

from power_tool.tools import space_analyzer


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


if __name__ == "__main__":
    unittest.main()
