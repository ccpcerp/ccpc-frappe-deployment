"""Offline stage launcher tests: no host, mount, or restore execution."""
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
import restore_stage_launcher as stage


class StageLauncherTests(unittest.TestCase):
    def test_embedded_source_exact(self):
        data = Path(__file__).with_name("restore_input.py").read_bytes()
        self.assertEqual(stage.INPUT_SOURCE.encode(), data)
        self.assertEqual(stage.blob(data), stage.INPUT_BLOB)
        stage.check_source()

    def test_wrong_approval_before_host_or_mount(self):
        with patch.object(stage,"load") as load, patch("sys.argv", ["stage","stage","--approval-ref","wrong"]):
            with self.assertRaisesRegex(RuntimeError, "Separate"):
                stage.main()
            load.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "Separate"):
            stage.stage({}, Mock(), Mock(), "wrong")

    def test_check_no_host_access(self):
        with patch.object(stage,"load") as load, patch("sys.argv", ["stage","check"]):
            stage.main()
            load.assert_not_called()


if __name__ == "__main__":
    unittest.main()
