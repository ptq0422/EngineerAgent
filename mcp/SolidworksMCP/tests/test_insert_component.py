import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from solidworks_mcp.adapters.solidworks import io


class InsertComponentTests(unittest.IsolatedAsyncioTestCase):
    async def test_loads_only_when_exact_path_is_missing(self):
        with TemporaryDirectory() as folder:
            target = Path(folder) / "FrontShell.sldprt"
            target.touch()
            part = SimpleNamespace(GetPathName=str(target), GetTitle=target.name, GetType=1)
            old = SimpleNamespace(GetPathName=str(target.parent / "old" / target.name), GetTitle=target.name, GetType=1)
            assembly = SimpleNamespace(GetPathName="", GetTitle="Assembly", GetType=2, EditRebuild3=Mock())
            for scenario in ("exact", "inventory", "load", "load_error", "wrong_insert"):
                with self.subTest(scenario=scenario):
                    inserted = []
                    chosen = old if scenario == "wrong_insert" else part
                    lookup = part if scenario in {"exact", "wrong_insert"} else old
                    docs = [old, assembly] if scenario in {"load", "load_error"} else [part, assembly]
                    app = SimpleNamespace(
                        ActiveDoc=assembly, GetDocuments=Mock(return_value=docs),
                        CloseDoc=Mock(side_effect=lambda title: docs.remove(old)),
                        GetOpenDocumentByName=Mock(return_value=lookup), OpenDoc6=Mock(return_value=part),
                    )
                    if scenario == "load_error":
                        def fail_open(path, doc_type, options, config, errors, warnings):
                            errors.value = 65536
                            warnings.value = 4
                            return None

                        app.OpenDoc6.side_effect = fail_open
                    assembly.GetComponents = lambda _: tuple(inserted)

                    def add(path, *_):
                        self.assertEqual(str(target), path)
                        instance = SimpleNamespace(Name2="FrontShell-1", GetPathName=chosen.GetPathName)
                        inserted.append(instance)
                        return instance

                    assembly.AddComponent4 = Mock(side_effect=add)
                    adapter = io.SolidWorksIOMixin()
                    adapter.currentModel, adapter.swApp = assembly, app
                    adapter._get_attr_or_call = getattr
                    adapter._attempt = lambda callback, default=None: callback()
                    adapter._attempt_with_error = lambda callback: (callback(), None)
                    adapter._handle_com_operation = lambda name, callback: SimpleNamespace(data=callback())
                    with (patch.object(io._sw_type_info, "flagged", side_effect=lambda obj, *_: obj),
                          patch.object(io._dynamic, "Dispatch", side_effect=lambda obj: obj)):
                        if scenario == "wrong_insert":
                            with self.assertRaisesRegex(RuntimeError, "references .* expected"):
                                await adapter.insert_component(str(target))
                        elif scenario == "load_error":
                            with self.assertRaisesRegex(RuntimeError, "errors=65536, warnings=4"):
                                await adapter.insert_component(str(target))
                            assembly.AddComponent4.assert_not_called()
                        else:
                            result = await adapter.insert_component(str(target))
                            self.assertEqual(str(target), result.data["file_path"])
                    self.assertEqual(int(scenario in {"load", "load_error"}), app.CloseDoc.call_count)
                    app.GetOpenDocumentByName.assert_called_once_with(str(target))
                    self.assertEqual(int(scenario in {"load", "load_error"}), app.OpenDoc6.call_count)
