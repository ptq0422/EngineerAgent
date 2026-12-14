import unittest

from solidworks_mcp.adapters.component_identity import ComponentReference, resolve_component
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.tools.assembly import ReplaceComponentInput
from solidworks_mcp.tools.modeling import AddMateInput, SetComponentStateInput


class ComponentIdentityTests(unittest.IsolatedAsyncioTestCase):
    async def test_operations_resolve_current_paths_and_require_unique_matches(self):
        adapter = MockSolidWorksAdapter()
        await adapter.connect()
        try:
            await adapter.create_assembly("Assembly")
            upper = r"C:\parts\upper.sldprt"
            revised = r"C:\parts\revised.sldprt"
            await adapter.insert_component(upper)
            await adapter.insert_component(upper)

            ambiguous = await adapter.set_component_appearance(upper, False)
            self.assertIn("2 exact match(es)", ambiguous.error)
            self.assertIn("component-1", ambiguous.error)
            self.assertIn("component-2", ambiguous.error)

            edit = ReplaceComponentInput(component={"file_path": upper, "name": "component-1"}, file_path=revised)
            replaced = await adapter.replace_component(edit.component, edit.file_path)
            self.assertEqual("component-1", replaced.data["instances"][0]["name"])
            hide = SetComponentStateInput(component=revised, visible=False)
            self.assertEqual(revised, (await adapter.set_component_appearance(hide.component, hide.visible)).data["file_path"])

            spec = AddMateInput(component_a=replaced.data["instances"][0], component_b=upper)
            mate = await adapter.add_mate(spec.component_a, spec.component_b)
            self.assertEqual(["component-1", "component-2"], mate.data["components"])
            self.assertEqual([revised, upper], mate.data["component_paths"])
            wrong_path = ComponentReference(file_path=upper, name="component-1")
            self.assertIn("0 exact match(es)", (await adapter.set_component_state(wrong_path, True)).error)
        finally:
            await adapter.disconnect()

    def test_reading_a_new_inventory_does_not_reuse_an_old_instance_name(self):
        path = r"C:\parts\upper.sldprt"
        assembly = r"C:\project\assembly.sldasm"
        self.assertEqual("old-1", resolve_component(path, [("old-1", path, None)], assembly)[0])
        rows = [("new-1", path, None)]
        self.assertEqual("new-1", resolve_component(path, rows, assembly)[0])
        with self.assertRaisesRegex(ValueError, r"0 exact match\(es\).*new-1"):
            resolve_component("old-1", rows, assembly)
