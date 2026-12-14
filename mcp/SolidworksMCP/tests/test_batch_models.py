import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from solidworks_mcp.adapters.solidworks import io


class Adapter(io.SolidWorksIOMixin):
    _get_attr_or_call = staticmethod(getattr)
    _attempt = staticmethod(lambda callback, default=None: callback())
    _attempt_with_error = staticmethod(lambda callback: (callback(), None))
    _handle_com_operation = staticmethod(lambda _, callback: SimpleNamespace(data=callback()))
    _read_model_title = staticmethod(lambda obj: obj.GetTitle)

    def _sync_current_model_from_active(self):
        return self.currentModel


class BatchModelTests(unittest.IsolatedAsyncioTestCase):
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
                  patch.object(io._dynamic, "Dispatch", side_effect=lambda obj: obj),
                  patch.object(io, "string_array", side_effect=lambda values: values),
                  patch.object(io, "double_array", side_effect=lambda values: values)):
                result = await adapter.insert_components([{"file_path": str(part), "x": x, "y": 0, "z": 0} for x in (1, 20)])
            adapter.currentModel.AddComponents3.assert_called_once()
            self.assertEqual(["knob-1", "knob-2"], [row["component"] for row in result.data["components"]])
