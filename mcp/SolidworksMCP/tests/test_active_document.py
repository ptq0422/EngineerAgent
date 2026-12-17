import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock

from solidworks_mcp.adapters.solidworks.io import SolidWorksIOMixin, _describe_open_document


class ActiveDocumentTests(unittest.TestCase):
    def test_matches_full_path_before_falling_back_to_unsaved_title(self):
        adapter = SimpleNamespace(
            _attempt=lambda callback, default=None: callback(),
            _get_attr_or_call=getattr,
        )
        title = "FrontShell.SLDPRT"
        old = SimpleNamespace(GetTitle=title, GetPathName=r"C:\old\FrontShell.SLDPRT", GetType=1)
        new = SimpleNamespace(GetTitle=title, GetPathName=r"C:\new\FrontShell.SLDPRT", GetType=1)
        unsaved = SimpleNamespace(GetTitle=title, GetPathName="", GetType=1)

        def flags(active_path):
            return [_describe_open_document(adapter, doc, title, active_path)["is_active"]
                    for doc in (old, new, unsaved)]

        self.assertEqual([False, True, False], flags("c:/new/frontshell.sldprt"))
        self.assertEqual([False, False, True], flags(None))


class SaveDocumentTests(unittest.IsolatedAsyncioTestCase):
    async def test_save_as_preserves_other_same_named_documents_and_checks_source(self):
        class Adapter(SolidWorksIOMixin):
            _get_attr_or_call = staticmethod(getattr)
            _attempt = staticmethod(lambda callback, default=None: callback())
            _handle_com_operation = staticmethod(lambda name, callback: SimpleNamespace(data=callback()))

            def _sync_current_model_from_active(self):
                return self.swApp.ActiveDoc

        with TemporaryDirectory() as directory:
            target = Path(directory) / "new" / "FrontShell.sldprt"
            old = SimpleNamespace(GetPathName=str(Path(directory) / "old" / target.name), GetTitle=target.name, GetType=1)
            source = SimpleNamespace(GetPathName="", GetTitle="零件5", GetType=1)

            def save_as(path, *_):
                Path(path).write_bytes(b"model")
                source.GetPathName = path
                adapter.swApp.ActiveDoc = old
                return True

            source.SaveAs3 = Mock(side_effect=save_as)
            adapter = Adapter()
            adapter.swApp = SimpleNamespace(ActiveDoc=source, GetDocuments=lambda: (old, source), CloseDoc=Mock())
            with self.assertRaisesRegex(ValueError, "expected source"):
                await adapter.save_file(str(target), expected_document=old.GetPathName)
            with self.assertRaisesRegex(ValueError, "already uses the target path"):
                await adapter.save_file(old.GetPathName, expected_document=source.GetTitle)
            source.SaveAs3.assert_not_called()
            saved = await adapter.save_file(str(target), expected_document=source.GetTitle)
            self.assertEqual({"source_document": "零件5", "saved_document_path": str(target)}, saved.data)
            self.assertEqual(b"model", target.read_bytes())
            adapter.swApp.CloseDoc.assert_not_called()

    async def test_close_exact_clean_part_preserves_other_models_and_last_session(self):
        class Adapter(SolidWorksIOMixin):
            _get_attr_or_call = staticmethod(getattr)
            _handle_com_operation = staticmethod(lambda name, callback: SimpleNamespace(data=callback()))

            def _sync_current_model_from_active(self):
                self.currentModel = self.swApp.ActiveDoc

        with TemporaryDirectory() as directory:
            part = Path(directory) / "part.sldprt"
            part.write_bytes(b"saved part")
            old = SimpleNamespace(GetPathName=str(part.with_name("other.sldprt")), GetType=1, Visible=True)
            target = SimpleNamespace(GetPathName=str(part), GetType=1, GetSaveFlag=True, Visible=True)
            docs = [old, target]
            adapter = Adapter()
            adapter.swApp = SimpleNamespace(
                ActiveDoc=old, GetDocuments=lambda: tuple(docs), UserControl=True,
                CloseDoc=Mock(side_effect=lambda _: docs.remove(target)), ExitApp=Mock(),
            )

            result = await adapter.close_model(file_path=str(part))
            self.assertEqual("skipped", result.data["window"])
            adapter.swApp.CloseDoc.assert_not_called()

            target.GetSaveFlag = False
            result = await adapter.close_model(file_path=str(part))
            self.assertEqual("closed", result.data["window"])
            adapter.swApp.CloseDoc.assert_called_once_with(str(part))
            self.assertEqual([old], docs)
            self.assertIs(old, adapter.currentModel)

            docs[:] = [target]
            adapter.swApp.ActiveDoc = target
            adapter.swApp.UserControl = False
            adapter.swApp.CloseDoc.reset_mock()
            result = await adapter.close_model(file_path=str(part))
            self.assertEqual("hidden", result.data["window"])
            self.assertFalse(target.Visible)
            self.assertEqual([target], docs)
            adapter.swApp.CloseDoc.assert_not_called()
            adapter.swApp.ExitApp.assert_not_called()
