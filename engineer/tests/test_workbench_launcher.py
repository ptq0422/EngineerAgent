import unittest
from unittest.mock import Mock, patch

from workbench_launcher import stop_children


class WorkbenchShutdownTests(unittest.TestCase):
    @patch("workbench_launcher.subprocess.run")
    def test_agent_shutdown_does_not_target_desktop_descendants(self, run):
        agent = Mock(pid=123)
        agent.poll.return_value = None
        stop_children({"agent": agent})
        agent.terminate.assert_called_once_with()
        run.assert_called_once()
        argv = run.call_args.args[0]
        self.assertNotIn("/T", argv)
        self.assertIn("ParentProcessId=123", argv[-1])
        self.assertIn(" -m uvicorn agent_backend:app ", argv[-1])
        self.assertIn("python.exe", argv[-1])
