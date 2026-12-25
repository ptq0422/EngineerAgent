import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from solidworks_mcp.adapters.solidworks import io


class Adapter(io.SolidWorksIOMixin):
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
            loaded = SimpleNamespace(GetPathName=str(existing), GetTitle=existing.name)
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
            adapter.currentModel = SimpleNamespace(GetType=2, AddComponents3=Mock(side_effect=add),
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
            adapter.currentModel = SimpleNamespace(GetType=2, AddComponents3=Mock(side_effect=add),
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
            adapter.currentModel = SimpleNamespace(GetType=2, AddComponents3=Mock(side_effect=add),
                                                   GetComponents=lambda _: inserted)
            open_doc = SimpleNamespace(GetPathName=str(other))
            with (patch.object(io, "_open_documents", return_value=[open_doc]),
                  patch.object(io, "_load_document_by_path", return_value=(SimpleNamespace(), False)) as load,
                  patch.object(io._sw_type_info, "flagged", side_effect=lambda obj, *_: obj),
                  patch.object(io._dynamic, "Dispatch", side_effect=lambda obj: obj),
                  patch.object(io, "string_array", side_effect=lambda values: values),
                  patch.object(io, "double_array", side_effect=lambda values: values)):
                result = await adapter.insert_components([{"file_path": str(target), "x": 0, "y": 50, "z": -134}])

            load.assert_called_once_with(adapter, str(target), 1)
            self.assertEqual(1, result.data["components_after"])
            self.assertEqual("success", result.data["components"][0]["status"])
            self.assertTrue(result.data["components"][0]["position_verified"])
