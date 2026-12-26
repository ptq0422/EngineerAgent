import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from solidworks_mcp.adapters.solidworks import io


class Adapter(io.SolidWorksIOMixin):
    def __init__(self):
        self.swApp = SimpleNamespace(ActiveDoc=None)

    @property
    def currentModel(self):
        return self.swApp.ActiveDoc

    @currentModel.setter
    def currentModel(self, model):
        self.swApp.ActiveDoc = model

    _get_attr_or_call = staticmethod(getattr)
    _attempt = staticmethod(lambda callback, default=None: callback())

    @staticmethod
    def _attempt_with_error(callback):
        try:
            return callback(), None
        except Exception as exc:
            return None, exc

    _handle_com_operation = staticmethod(lambda _, callback: SimpleNamespace(data=callback()))
    _read_model_title = staticmethod(lambda obj: obj.GetTitle)

    def _sync_current_model_from_active(self):
        return self.currentModel


class BatchModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_unreadable_path_is_not_treated_as_an_unsaved_conflict(self):
        with TemporaryDirectory() as folder:
            target = Path(folder) / "Bed.SLDPRT"
            target.touch()
            unknown = SimpleNamespace(GetTitle=target.name, GetPathName=None, GetType=1)
            adapter = Adapter()
            adapter.swApp = SimpleNamespace(ActiveDoc=unknown, GetDocuments=lambda: [unknown],
                                            CloseDoc=Mock(), OpenDoc6=Mock())
            result = await adapter.open_models([str(target)])
            self.assertIn("Cannot verify the path", result.data["models"][0]["error"])
            adapter.swApp.CloseDoc.assert_not_called()
            adapter.swApp.OpenDoc6.assert_not_called()

    async def test_batch_open_rejects_two_distinct_targets_before_closing_anything(self):
        with TemporaryDirectory() as folder:
            paths = [Path(folder) / project / "Bed.SLDPRT" for project in ("old", "new")]
            for path in paths:
                path.parent.mkdir()
                path.touch()
            adapter = Adapter()
            adapter.swApp = SimpleNamespace(CloseDoc=Mock(), OpenDoc6=Mock())
            with self.assertRaisesRegex(ValueError, "Conflicting same-named"):
                await adapter.open_models([str(path) for path in paths])
            adapter.swApp.CloseDoc.assert_not_called()
            adapter.swApp.OpenDoc6.assert_not_called()

    async def test_batch_open_discards_unsaved_conflict_only_and_reuses_exact_path(self):
        with TemporaryDirectory() as folder:
            target = Path(folder) / "Bed.SLDPRT"
            target.touch()
            old = SimpleNamespace(GetTitle="Bed", GetPathName="", GetType=1, Save=Mock())
            other = SimpleNamespace(GetTitle="Bed.SLDDRW", GetPathName="", GetType=3)
            new = SimpleNamespace(GetTitle=target.name, GetPathName=str(target), GetType=1)
            docs = [old, other]

            def load(*args):
                self.assertEqual([other], docs)
                docs.append(new)
                return new

            adapter = Adapter()
            adapter.swApp = SimpleNamespace(
                ActiveDoc=other, GetDocuments=lambda: docs, GetOpenDocumentByName=Mock(return_value=None),
                CloseDoc=Mock(side_effect=lambda title: docs.remove(old)), OpenDoc6=Mock(side_effect=load),
            )
            result = await adapter.open_models([str(target)] * 2)
            self.assertEqual([False, True], [row["reused"] for row in result.data["models"]])
            adapter.swApp.CloseDoc.assert_called_once_with("Bed")
            adapter.swApp.OpenDoc6.assert_called_once()
            old.Save.assert_not_called()

    async def test_failed_close_blocks_batch_before_loading(self):
        with TemporaryDirectory() as folder:
            target = Path(folder) / "Bed.SLDPRT"
            target.touch()
            old = SimpleNamespace(GetTitle=target.name, GetPathName=str(target.parent / "old" / target.name), GetType=1)
            assembly = SimpleNamespace(GetTitle="Assembly1", GetPathName="", GetType=2, AddComponents3=Mock())
            adapter = Adapter()
            adapter.swApp = SimpleNamespace(ActiveDoc=assembly, GetDocuments=lambda: [old, assembly],
                                            CloseDoc=Mock(), OpenDoc6=Mock())
            with (patch.object(io._sw_type_info, "flagged", side_effect=lambda obj, *_: obj),
                  self.assertRaisesRegex(RuntimeError, "Conflict still open")):
                await adapter.insert_components([{"file_path": str(target), "x": 0, "y": 0, "z": 0}])
            adapter.swApp.CloseDoc.assert_called_once_with(target.name)
            adapter.swApp.OpenDoc6.assert_not_called()
            assembly.AddComponents3.assert_not_called()

    def test_never_discard_target_assembly_or_ambiguous_title(self):
        assembly = SimpleNamespace(GetTitle="Main.SLDASM", GetPathName="old/Main.SLDASM", GetType=2)
        adapter = Adapter()
        adapter.swApp = SimpleNamespace(GetDocuments=lambda: [assembly], CloseDoc=Mock())
        with self.assertRaisesRegex(RuntimeError, "target assembly"):
            io._discard_conflicts(adapter, {"main.sldasm": "new/Main.SLDASM"}, assembly)
        adapter.swApp.GetDocuments = lambda: [assembly, assembly]
        with self.assertRaisesRegex(RuntimeError, "uniquely"):
            io._discard_conflicts(adapter, {"main.sldasm": "new/Main.SLDASM"})
        adapter.swApp.CloseDoc.assert_not_called()

    def test_empty_assembly_none_component_array_is_confirmed_by_zero_count(self):
        assembly = SimpleNamespace(GetComponents=Mock(return_value=None), GetComponentCount=Mock(return_value=0))

        self.assertEqual([], io._component_pairs(Adapter(), assembly, require_readable=True))
        assembly.GetComponents.assert_called_once_with(True)
        assembly.GetComponentCount.assert_called_once_with(True)

    def test_component_inventory_failure_reports_com_error_and_count(self):
        def fail_inventory(_):
            raise RuntimeError("dispatch disconnected")

        assembly = SimpleNamespace(GetComponents=Mock(side_effect=fail_inventory),
                                   GetComponentCount=Mock(return_value=3))

        with self.assertRaisesRegex(ValueError, "dispatch disconnected.*GetComponentCount\\(True\\) returned 3"):
            io._component_pairs(Adapter(), assembly, require_readable=True)

    def test_none_component_array_with_nonzero_count_is_not_treated_as_empty(self):
        assembly = SimpleNamespace(GetComponents=Mock(return_value=None), GetComponentCount=Mock(return_value=2))

        with self.assertRaisesRegex(ValueError, "GetComponents\\(True\\) returned None.*returned 2"):
            io._component_pairs(Adapter(), assembly, require_readable=True)

    async def test_batch_open_reuses_exact_path_and_loads_only_missing_part(self):
        with TemporaryDirectory() as folder:
            existing, missing = (Path(folder) / name for name in ("loaded.sldprt", "missing.sldprt"))
            for path in (existing, missing):
                path.touch()
            loaded = SimpleNamespace(GetPathName=str(existing), GetTitle=existing.name, GetType=1)
            new = SimpleNamespace(GetPathName=str(missing), GetTitle=missing.name)
            app = SimpleNamespace(GetOpenDocumentByName=Mock(return_value=loaded),
                                  GetDocuments=Mock(return_value=[loaded]), OpenDoc6=Mock(return_value=new))
            adapter = Adapter()
            adapter.swApp, adapter.currentModel = app, loaded
            result = await adapter.open_models([str(existing), str(missing)])
            self.assertEqual([True, False], [row["reused"] for row in result.data["models"]])
            app.OpenDoc6.assert_called_once()
            self.assertEqual(str(missing), app.OpenDoc6.call_args.args[0])

    async def test_one_native_batch_matches_repeated_paths_by_position(self):
        with TemporaryDirectory() as folder:
            part = Path(folder) / "knob.sldprt"
            part.touch()
            inserted = []

            def add(paths, transforms, coordinate_systems):
                self.assertEqual([str(part), str(part)], paths)
                self.assertEqual(["", ""], coordinate_systems)
                for index in (1, 0):
                    inserted.append(SimpleNamespace(Name2=f"knob-{index + 1}", GetPathName=paths[index],
                                                    Transform2=SimpleNamespace(ArrayData=transforms[index*16:(index+1)*16])))
                return inserted

            adapter = Adapter()
            adapter.currentModel = SimpleNamespace(GetType=2, GetPathName="", GetTitle="Assembly1", AddComponents3=Mock(side_effect=add),
                                                   GetComponents=lambda _: inserted)
            with (patch.object(io._sw_type_info, "flagged", side_effect=lambda obj, *_: obj),
                  patch.object(io, "_open_documents", return_value=[]),
                  patch.object(io._dynamic, "Dispatch", side_effect=lambda obj: obj),
                  patch.object(io, "string_array", side_effect=lambda values: values),
                  patch.object(io, "double_array", side_effect=lambda values: values)):
                result = await adapter.insert_components([{"file_path": str(part), "x": x, "y": 0, "z": 0} for x in (1, 20)])
            adapter.currentModel.AddComponents3.assert_called_once()
            self.assertEqual(["knob-1", "knob-2"], [row["component"] for row in result.data["components"]])

    async def test_batch_reports_inserted_when_exact_paths_and_count_match_but_transforms_are_unavailable(self):
        with TemporaryDirectory() as folder:
            part = Path(folder) / "knob.sldprt"
            part.touch()
            inserted = []

            def add(paths, transforms, coordinate_systems):
                for index, path in enumerate(paths):
                    inserted.append(SimpleNamespace(Name2=f"knob-{index + 1}", GetPathName=path,
                                                    Transform2=SimpleNamespace(ArrayData=None)))
                return inserted

            adapter = Adapter()
            adapter.currentModel = SimpleNamespace(GetType=2, GetPathName="", GetTitle="Assembly1", AddComponents3=Mock(side_effect=add),
                                                   GetComponents=lambda _: inserted)
            with (patch.object(io._sw_type_info, "flagged", side_effect=lambda obj, *_: obj),
                  patch.object(io, "_open_documents", return_value=[]),
                  patch.object(io._dynamic, "Dispatch", side_effect=lambda obj: obj),
                  patch.object(io, "string_array", side_effect=lambda values: values),
                  patch.object(io, "double_array", side_effect=lambda values: values)):
                result = await adapter.insert_components([{"file_path": str(part), "x": x, "y": 0, "z": 0}
                                                          for x in (1, 20)])

            self.assertEqual(2, result.data["components_after"])
            self.assertEqual(2, result.data["position_unverified_count"])
            self.assertEqual(["success", "success"], [row["status"] for row in result.data["components"]])
            self.assertTrue(all(row["position_verified"] is False for row in result.data["components"]))
            self.assertEqual([], result.data["unmatched_components"])

    async def test_batch_opens_exact_path_when_same_named_document_is_already_open(self):
        with TemporaryDirectory() as folder:
            target = Path(folder) / "Bed.SLDPRT"
            other = Path(folder) / "older-project" / "Bed.SLDPRT"
            target.parent.mkdir(parents=True, exist_ok=True)
            other.parent.mkdir(parents=True)
            target.touch()
            other.touch()
            inserted = []

            def add(paths, transforms, coordinate_systems):
                inserted.append(SimpleNamespace(Name2="Bed-1", GetPathName=str(target),
                                                Transform2=SimpleNamespace(ArrayData=transforms)))
                return inserted

            adapter = Adapter()
            adapter.currentModel = SimpleNamespace(GetType=2, GetPathName="", GetTitle="Assembly1", AddComponents3=Mock(side_effect=add),
                                                   GetComponents=lambda _: inserted)
            # Exercise the real _open_documents dictionary conversion and path validation.
            old = SimpleNamespace(GetPathName=str(other), GetTitle=other.name, GetType=1)
            assembly = adapter.currentModel
            docs = [old, assembly]
            old.GetSaveFlag = True
            old.Save = Mock()
            part = SimpleNamespace(GetPathName=str(target), GetTitle=target.name, GetType=1)

            def open_target(*args):
                self.assertNotIn(old, docs)
                adapter.swApp.ActiveDoc = part
                docs.append(part)
                return part

            adapter.swApp = SimpleNamespace(
                ActiveDoc=assembly, GetDocuments=Mock(return_value=docs),
                CloseDoc=Mock(side_effect=lambda title: docs.remove(old)),
                GetOpenDocumentByName=Mock(return_value=None), OpenDoc6=Mock(side_effect=open_target),
                ActivateDoc3=Mock(side_effect=lambda *args: setattr(adapter.swApp, "ActiveDoc", assembly)),
            )
            with (patch.object(io._sw_type_info, "flagged", side_effect=lambda obj, *_: obj),
                  patch.object(io._dynamic, "Dispatch", side_effect=lambda obj: obj),
                  patch.object(io, "string_array", side_effect=lambda values: values),
                  patch.object(io, "double_array", side_effect=lambda values: values)):
                result = await adapter.insert_components([{"file_path": str(target), "x": 0, "y": 50, "z": -134}])

            adapter.swApp.CloseDoc.assert_called_once_with(other.name)
            old.Save.assert_not_called()
            adapter.swApp.ActivateDoc3.assert_called_once()
            self.assertIs(adapter.swApp.ActiveDoc, assembly)
            adapter.swApp.OpenDoc6.assert_called_once()
            self.assertEqual((str(target), 1), adapter.swApp.OpenDoc6.call_args.args[:2])
            self.assertEqual(1, result.data["components_after"])
            self.assertEqual("success", result.data["components"][0]["status"])
            self.assertTrue(result.data["components"][0]["position_verified"])

    async def test_wrong_or_failed_preload_blocks_entire_batch(self):
        with TemporaryDirectory() as folder:
            target = Path(folder) / "Bed.SLDPRT"
            other = Path(folder) / "old" / "bed.sldprt"
            other.parent.mkdir()
            knob = Path(folder) / "knob.sldprt"
            for path in (target, other, knob):
                path.touch()
            old = SimpleNamespace(GetPathName=str(other))
            docs = [{"title": other.name, "path": str(other), "type": "Part", "is_active": False},
                    {"title": "Assembly1", "path": "", "type": "Assembly", "is_active": True}]
            adapter = Adapter()
            adapter.currentModel = SimpleNamespace(GetType=2, GetPathName="", GetTitle="Assembly1", AddComponents3=Mock(), GetComponents=lambda _: [])
            for opened in (old, None):
                adapter.swApp = SimpleNamespace(ActiveDoc=adapter.currentModel, CloseDoc=Mock(), GetDocuments=Mock(return_value=[old]),
                                                GetOpenDocumentByName=Mock(return_value=old),
                                                OpenDoc6=Mock(return_value=opened))
                with self.subTest(opened=opened):
                    with (patch.object(io, "_open_documents", side_effect=[docs, docs[1:]]),
                          patch.object(io._sw_type_info, "flagged", side_effect=lambda obj, *_: obj),
                          self.assertRaises(RuntimeError) as error):
                        await adapter.insert_components([{"file_path": str(path), "x": 0, "y": 0, "z": 0}
                                                         for path in (knob, target)])
                    self.assertIn(repr(str(target)), str(error.exception))
                    self.assertIn(repr(str(other)), str(error.exception))
                    adapter.currentModel.AddComponents3.assert_not_called()

    async def test_same_name_different_paths_in_one_batch_rejected_before_insert(self):
        with TemporaryDirectory() as folder:
            paths = [Path(folder) / project / "Bed.SLDPRT" for project in ("old", "new")]
            for path in paths:
                path.parent.mkdir()
                path.touch()
            adapter = Adapter()
            adapter.currentModel = SimpleNamespace(GetType=2, GetPathName="", GetTitle="Assembly1", AddComponents3=Mock())
            with (patch.object(io, "_open_documents", return_value=[]),
                  patch.object(io._sw_type_info, "flagged", side_effect=lambda obj, *_: obj),
                  self.assertRaisesRegex(ValueError, "Conflicting same-named")):
                await adapter.insert_components([{"file_path": str(path), "x": 0, "y": 0, "z": 0}
                                                 for path in paths])
            adapter.currentModel.AddComponents3.assert_not_called()
