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


if __name__ == "__main__":
    unittest.main()
