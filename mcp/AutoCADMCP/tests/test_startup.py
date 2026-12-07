import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from autocad_mcp import activex as cad
from autocad_mcp.protocol import CadError


class StartupTests(unittest.TestCase):
    @patch.object(cad.pythoncom, "PumpWaitingMessages")
    @patch.object(cad.time, "sleep")
    @patch.object(cad, "launch_autocad")
    @patch.object(cad, "application")
    @patch.object(cad, "running_autocad_processes", return_value=[])
    def test_starts_once_and_waits_for_com(self, running_processes, application, launch, *mocks):
        app = Mock(Version="25.1", HWND=42)
        # pywin32 exposes the object before its IsQuiescent member is available.
        class LoadingState:
            @property
            def IsQuiescent(self):
                raise AttributeError("GetAcadState.IsQuiescent")

        app.GetAcadState.side_effect = [
            LoadingState(), SimpleNamespace(IsQuiescent=False), SimpleNamespace(IsQuiescent=True)
        ]
        application.side_effect = [None, None, app, app, app]
        launch.return_value.poll.return_value = None

        self.assertEqual({"version": "25.1", "hwnd": 42}, cad.start())
        launch.assert_called_once_with()

    @patch.object(cad, "application")
    @patch.object(cad, "running_autocad_processes", return_value=[])
    def test_probe_reports_starting_while_state_interface_loads(self, running_processes, application):
        app = application.return_value
        app.GetAcadState.side_effect = AttributeError("GetAcadState.IsQuiescent")
        self.assertEqual({"state": "starting"}, cad.start(probe=True))

    @patch.object(cad.pythoncom, "PumpWaitingMessages")
    @patch.object(cad.time, "sleep")
    @patch.object(cad, "launch_autocad")
    @patch.object(cad, "application", return_value=None)
    @patch.object(cad, "running_autocad_processes", return_value=[])
    def test_reports_early_process_exit(self, running_processes, application, launch, *mocks):
        launch.return_value.poll.return_value = 1

        with self.assertRaisesRegex(CadError, "0x00000001"):
            cad.start()

    @patch.object(cad, "launch_autocad")
    @patch.object(cad, "application", return_value=None)
    @patch.object(cad, "running_autocad_processes", return_value=[51900])
    def test_probe_distinguishes_running_process_without_com_registration(self, running_processes, application, launch):
        self.assertEqual({"state": "running_unavailable", "process_ids": [51900],
                          "executable": str(cad.DEFAULT_EXE)}, cad.start(probe=True))

    @patch.object(cad, "launch_autocad")
    @patch.object(cad, "application", return_value=None)
    @patch.object(cad, "running_autocad_processes", return_value=[51900])
    def test_does_not_launch_duplicate_when_existing_process_has_no_com_object(self, running_processes, application, launch):
        with self.assertRaisesRegex(CadError, "无法取得其 COM 自动化对象"):
            cad.start()
        launch.assert_not_called()

    @patch.object(cad.pythoncom, "PumpWaitingMessages")
    @patch.object(cad.time, "sleep")
    @patch.object(cad, "launch_autocad")
    @patch.object(cad, "application")
    @patch.object(cad, "running_autocad_processes", return_value=[51900])
    def test_waits_for_registration_after_backend_launch(self, running_processes, application, launch, sleep, _):
        app = Mock(Version="25.1", HWND=42)
        app.GetAcadState.side_effect = [SimpleNamespace(IsQuiescent=False), SimpleNamespace(IsQuiescent=True)]
        application.side_effect = [None, app, app]

        self.assertEqual({"version": "25.1", "hwnd": 42}, cad.start(launch=False))
        self.assertEqual(2, sleep.call_count)
        launch.assert_not_called()

    @patch.object(cad.pythoncom, "PumpWaitingMessages")
    @patch.object(cad.time, "sleep")
    @patch.object(cad, "document")
    @patch.object(cad, "application")
    def test_waits_for_document_proxy_after_autocad_reports_idle(self, application, document, sleep, _):
        app = application.return_value
        app.GetAcadState.side_effect = [
            SimpleNamespace(IsQuiescent=False),
            SimpleNamespace(IsQuiescent=True),
            SimpleNamespace(IsQuiescent=True),
            SimpleNamespace(IsQuiescent=True),
        ]
        drawing = object()
        document.side_effect = [AttributeError("<unknown>.Documents"), AttributeError("Item.FullName"), drawing]
        self.assertEqual((app, drawing), cad.ready_document("Drawing1.dwg"))
        self.assertEqual(3, sleep.call_count)

    def test_does_not_repeat_an_ambiguous_geometry_write(self):
        add = Mock(side_effect=AttributeError("<unknown>.Handle"))
        doc = SimpleNamespace(ModelSpace=SimpleNamespace(AddCircle=add))
        with self.assertRaises(AttributeError):
            cad.add_entity(doc, None, "AddCircle", (0, 0, 0), 10)
        add.assert_called_once()

    @patch.object(cad.pythoncom, "PumpWaitingMessages")
    @patch.object(cad.time, "sleep")
    def test_retries_a_rejected_geometry_write(self, *_):
        entity = SimpleNamespace(Handle="AA", ObjectName="AcDbCircle", Layer="0")
        add = Mock(side_effect=[cad.pywintypes.com_error(-2147418111, "rejected", None, None), entity])
        doc = SimpleNamespace(ModelSpace=SimpleNamespace(AddCircle=add))
        self.assertEqual("AA", cad.add_entity(doc, None, "AddCircle", (0, 0, 0), 10)["handle"])
        self.assertEqual(2, add.call_count)
