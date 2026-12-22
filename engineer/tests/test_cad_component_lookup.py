import unittest
from unittest.mock import AsyncMock, patch

from starlette.exceptions import HTTPException
from agent_workflows import prepare_components, verify_component_resources


def insert(key):
    return ("component_insert", {"component_id": key})


def page(key, offset=None):
    return {"components": [{"component_id": key, "name": "同名图块"}], "next_offset": offset}


class ComponentLookupTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_does_not_open_samples(self):
        tool = AsyncMock(return_value=page("custom"))
        await prepare_components(None, tool, [insert("custom"), insert("custom")])
        tool.assert_awaited_once_with(None, "component_list", offset=0, limit=100)

    async def test_workbench_pages_keep_exact_ids(self):
        tool = AsyncMock(side_effect=[page("b", 100), page("d")])
        await prepare_components(None, tool, [insert("b"), insert("d")])
        self.assertEqual([(call.kwargs.get("library"), call.kwargs["offset"]) for call in tool.await_args_list],
                         [(None, 0), (None, 100)])

    def test_legacy_sample_requires_replan_before_file_access(self):
        with self.assertRaises(HTTPException) as error:
            verify_component_resources([{"library": "designcenter"}])
        self.assertEqual(error.exception.status_code, 409)

    async def test_unavailable_id_never_substituted_by_name(self):
        tool = AsyncMock(return_value=page("another-id"))
        with patch("agent_workflows.asyncio.sleep", new_callable=AsyncMock), self.assertRaises(HTTPException) as error:
            await prepare_components(None, tool, [insert("missing-id")])
        self.assertEqual(error.exception.status_code, 422)
        self.assertIn("missing-id", error.exception.detail)
        self.assertTrue(all("library" not in call.kwargs for call in tool.await_args_list))
