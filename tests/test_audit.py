import json
import os
import re
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from power_tool.core import audit

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$")


class AuditTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {"LOCALAPPDATA": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.log_dir = audit.log_dir()
        self.log_file = audit.log_file()

    def read_lines(self, path=None):
        path = path or self.log_file
        if not path.exists():
            return []
        return path.read_text(encoding="utf-8").splitlines()


class RecordTests(AuditTestCase):
    def test_writes_one_json_line_with_all_fields(self):
        with patch.object(audit.getpass, "getuser", return_value="tester"):
            audit.record("service_start", "Spooler", "ok", "started")
        lines = self.read_lines()
        self.assertEqual(len(lines), 1)
        entry = json.loads(lines[0])
        self.assertRegex(entry["ts"], TS_RE)
        self.assertEqual(entry["user"], "tester")
        self.assertEqual(entry["action"], "service_start")
        self.assertEqual(entry["target"], "Spooler")
        self.assertEqual(entry["result"], "ok")
        self.assertEqual(entry["detail"], "started")

    def test_appends_in_order(self):
        audit.record("service_start", "Spooler", "ok")
        audit.record("service_stop", "Spooler", "ok")
        lines = self.read_lines()
        self.assertEqual(len(lines), 2)
        self.assertEqual([json.loads(line)["action"] for line in lines],
                         ["service_start", "service_stop"])

    def test_creates_directory_chain(self):
        audit.record("space_clean", "1 item", "ok")
        self.assertTrue(self.log_dir.is_dir())
        self.assertTrue(self.log_file.exists())

    def test_unicode_target_round_trips(self):
        target = "D:\\données\\café"
        audit.record("space_clean", target, "ok")
        entry = json.loads(self.read_lines()[0])
        self.assertEqual(entry["target"], target)

    def test_never_raises_when_open_fails(self):
        with patch("builtins.open", side_effect=OSError("denied")):
            result = audit.record("service_start", "Spooler", "ok")
        self.assertIsNone(result)

    def test_never_raises_on_weird_types(self):
        audit.record(None, object(), 5)
        entry = json.loads(self.read_lines()[0])
        self.assertEqual(entry["action"], "None")
        self.assertEqual(entry["result"], "5")

    def test_user_falls_back(self):
        with patch.object(audit.getpass, "getuser",
                          side_effect=OSError("no user")):
            audit.record("service_start", "Spooler", "ok")
        entry = json.loads(self.read_lines()[0])
        self.assertEqual(entry["user"], "unknown")

    def test_record_never_raises_on_base_exception(self):
        class BadStr:
            def __str__(self):
                raise SystemExit(1)

        result = audit.record("service_start", BadStr(), "ok")
        self.assertIsNone(result)


class LogDirTests(AuditTestCase):
    def test_falls_back_to_home_without_localappdata(self):
        with patch.dict(os.environ):
            os.environ.pop("LOCALAPPDATA", None)
            self.assertEqual(audit.log_dir(),
                             Path.home() / "WindowsPowerTool" / "logs")


class RotationTests(AuditTestCase):
    def test_rotation_shifts_and_bounds(self):
        with patch.object(audit, "MAX_BYTES", 300):
            for i in range(10):
                audit.record("space_clean", "item", "ok", f"entry-{i}")
        self.assertTrue(self.log_file.exists())
        lines = self.read_lines()
        incoming = max(len(line.encode("utf-8")) for line in lines)
        self.assertLess(self.log_file.stat().st_size, 300 + incoming)
        rotated = self.log_file.with_name("audit.log.1")
        self.assertTrue(rotated.exists())
        self.assertFalse(self.log_file.with_name("audit.log.3").exists())
        kept = lines + self.read_lines(rotated)
        self.assertTrue(any("entry-9" in line for line in kept))

    def test_no_rotation_below_cap(self):
        with patch.object(audit, "MAX_BYTES", 10 * 1024 * 1024):
            audit.record("service_start", "Spooler", "ok")
            audit.record("service_stop", "Spooler", "ok")
        self.assertTrue(self.log_file.exists())
        self.assertFalse(self.log_file.with_name("audit.log.1").exists())
        self.assertEqual(len(self.read_lines()), 2)

    def test_rotation_failure_still_appends(self):
        with patch.object(audit, "_rotate", side_effect=OSError("locked")):
            audit.record("service_start", "Spooler", "ok")
        lines = self.read_lines()
        self.assertEqual(len(lines), 1)
        entry = json.loads(lines[0])
        self.assertEqual(entry["action"], "service_start")

    def test_rotation_keeps_two_copies(self):
        with patch.object(audit, "MAX_BYTES", 300):
            for i in range(30):
                audit.record("space_clean", "item", "ok", f"entry-{i}")
        first = self.log_file.with_name("audit.log.1")
        second = self.log_file.with_name("audit.log.2")
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())
        self.assertFalse(self.log_file.with_name("audit.log.3").exists())
        self.assertTrue(any("entry-" in line
                            for line in self.read_lines(second)))


class AuditedTests(AuditTestCase):
    def test_logs_ok_and_returns_value(self):
        with patch.object(audit, "record") as fake:
            run = audit.audited("service_start", "Spooler", lambda: 42)
            value = run()
        self.assertEqual(value, 42)
        fake.assert_called_once_with("service_start", "Spooler", "ok")

    def test_logs_failure_and_reraises(self):
        def boom():
            raise RuntimeError("boom")

        run = audit.audited("process_end", "explorer (1234)", boom)
        with self.assertRaises(RuntimeError) as ctx:
            run()
        self.assertEqual(str(ctx.exception), "boom")
        lines = self.read_lines()
        self.assertEqual(len(lines), 1)
        entry = json.loads(lines[0])
        self.assertEqual(entry["action"], "process_end")
        self.assertEqual(entry["target"], "explorer (1234)")
        self.assertEqual(entry["result"], "failed")
        self.assertEqual(entry["detail"], "boom")

    def test_audited_survives_log_failure(self):
        with patch.object(audit, "record", side_effect=Exception("broken")):
            run = audit.audited("service_start", "Spooler", lambda: 42)
            self.assertEqual(run(), 42)

    def test_audited_survives_base_exception_from_record(self):
        with patch.object(audit, "record", side_effect=SystemExit(1)):
            run = audit.audited("service_start", "Spooler", lambda: 42)
            self.assertEqual(run(), 42)

    def test_audited_failed_path_keeps_original_error_when_record_raises(self):
        def boom():
            raise RuntimeError("boom")

        with patch.object(audit, "record", side_effect=SystemExit(1)):
            run = audit.audited("process_end", "explorer", boom)
            with self.assertRaises(RuntimeError) as ctx:
                run()
        self.assertEqual(str(ctx.exception), "boom")

    def test_logs_once_only(self):
        with patch.object(audit, "record") as fake:
            audit.audited("a", "b", lambda: 1)()
            self.assertEqual(fake.call_count, 1)

        def boom():
            raise RuntimeError("x")

        with patch.object(audit, "record") as fake:
            run = audit.audited("a", "b", boom)
            with self.assertRaises(RuntimeError):
                run()
            self.assertEqual(fake.call_count, 1)


class ThreadingTests(AuditTestCase):
    def test_threaded_appends_are_valid_lines(self):
        def worker(n):
            for i in range(100):
                audit.record("space_clean", f"item-{n}-{i}", "ok", "t")

        threads = [threading.Thread(target=worker, args=(n,))
                   for n in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        lines = self.read_lines()
        self.assertEqual(len(lines), 200)
        for line in lines:
            json.loads(line)


if __name__ == "__main__":
    unittest.main()
