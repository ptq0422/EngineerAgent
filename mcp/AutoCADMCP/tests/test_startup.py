import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from autocad_mcp import activex as cad
from autocad_mcp.protocol import CadError
from autocad_mcp.server import drawing_close, drawing_new


class DocumentCloseTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "stage.dwg"
        self.path.touch()
        self.doc = Mock(Name=self.path.name, Path=folder.name, FullName=str(self.path),
                        ReadOnly=False, Saved=False)
        self.enterContext(patch.object(cad, "ready_document", return_value=(None, self.doc)))

    def test_default_never_saves_and_opt_in_verifies_save(self):
        close = drawing_close.__wrapped__
        with self.assertRaises(CadError):
            close(str(self.path))
        self.doc.Save.assert_not_called()
        with self.assertRaises(CadError):
            close(str(self.path), save_if_dirty=True)
        self.doc.Close.assert_not_called()
        self.doc.Save.side_effect = lambda: setattr(self.doc, "Saved", True)
        self.assertTrue(close(str(self.path), save_if_dirty=True)["saved_on_close"])
        self.doc.Close.assert_called_once_with(False)

    def test_rejects_unrelated_document_and_conflicting_options(self):
        for args in ({"drawing": self.path.name}, {"drawing": str(self.path), "discard_changes": True}):
            with self.assertRaises(CadError):
                drawing_close.__wrapped__(**args, save_if_dirty=True)
        self.doc.FullName = str(self.path.with_name("other.dwg"))
        with self.assertRaises(CadError):
            drawing_close.__wrapped__(str(self.path), save_if_dirty=True)
        self.doc.Save.assert_not_called()
        self.doc.Close.assert_not_called()


class DocumentStartupTests(unittest.TestCase):
    def setUp(self):
        self.app = Mock()
        self.old = SimpleNamespace(Name="old.dwg")
        self.new = SimpleNamespace(Name="new.dwg", Path="", Saved=False, ReadOnly=False,
                                   GetVariable=Mock(return_value=0))
        self.app.ActiveDocument = self.new
        self.docs = self.app.Documents
        self.docs.Add.return_value = self.new
        self.app.GetAcadState.return_value.IsQuiescent = True
        self.documents = [self.old]
        self.now = 0

    def run_new(self, advance):
        def sleep(seconds):
            self.now += seconds
            advance()
        with (patch.object(cad, "ready_application", return_value=self.app),
              patch.object(cad, "open_documents", side_effect=lambda _: self.documents),
              patch.object(cad.pythoncom, "PumpWaitingMessages"),
              patch.object(cad.time, "monotonic", side_effect=lambda: self.now),
              patch.object(cad.time, "sleep", side_effect=sleep)):
            return drawing_new.__wrapped__()

    def test_slow_new_document_reordered_and_command_busy(self):
        def advance():
            if self.now > 7:
                self.documents = [self.new, self.old]
                self.new.GetVariable.return_value = int(self.now < 10)
        self.assertEqual("new.dwg", self.run_new(advance)["name"])
        self.assertGreaterEqual(self.now, 10)
        self.docs.Add.assert_called_once_with("")

    def test_missing_proxy_waits_for_unique_new_active_document(self):
        self.docs.Add.return_value = None
        def advance():
            self.documents = [self.new, self.old]
            self.app.ActiveDocument = self.old if self.now < 6 else self.new
        self.assertEqual("new.dwg", self.run_new(advance)["name"])
        self.assertGreaterEqual(self.now, 6)
        self.docs.Add.assert_called_once()

    def test_ambiguous_add_never_guesses(self):
        def advance():
            self.documents = [self.new, self.old, SimpleNamespace(Name="other.dwg")]
        with self.assertRaisesRegex(CadError, "多份"):
            self.run_new(advance)
        self.docs.Add.assert_called_once()

    def test_read_only_document_never_accepted_or_recreated(self):
        self.new.ReadOnly = True
        def advance():
            self.documents = [self.old, self.new]
        with self.assertRaisesRegex(CadError, "不可写"):
            self.run_new(advance)
        self.docs.Add.assert_called_once()


class StartupTests(unittest.TestCase):
    def test_lookup_retries_missing_com_member_before_invocation(self):
        method = Mock(return_value=7)
        class Document:
            attempts = 0
            @property
            def GetVariable(self):
                self.attempts += 1
                if self.attempts == 1:
                    raise AttributeError("Item.GetVariable")
                return method
        self.assertEqual(7, cad.lookup_member(Document(), "GetVariable")("USERI5"))
        method.assert_called_once_with("USERI5")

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

    @patch.object(cad.pythoncom, "PumpWaitingMessages")
    @patch.object(cad.time, "sleep")
    def test_transient_model_space_lookup_does_not_duplicate_write(self, *_):
        add = Mock(return_value=SimpleNamespace(Handle="AA", ObjectName="AcDbCircle", Layer="0"))
        lookup = Mock(side_effect=[AttributeError("Item.ModelSpace"), SimpleNamespace(AddCircle=add)])
        class LoadingDocument:
            ModelSpace = property(lambda self: lookup())
        cad.add_entity(LoadingDocument(), None, "AddCircle", (0, 0, 0), 10)
        self.assertEqual(2, lookup.call_count)
        add.assert_called_once()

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
