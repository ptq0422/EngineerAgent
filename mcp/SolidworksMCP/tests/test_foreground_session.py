"""Managed connections must never fall back to a different SolidWorks instance."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

from solidworks_mcp.adapters.pywin32_adapter import _ComSessionCoordinator


class ForegroundTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_environment_does_not_hide_the_requested_instance(self):
        app = Mock()
        adapter = SimpleNamespace(_attempt=Mock())
        session = _ComSessionCoordinator(adapter)
        binding = SimpleNamespace(acquire=AsyncMock(return_value=app))
        with (patch.dict(os.environ, {"ENGINEER_SW_INSTANCE": "456", "SOLIDWORKS_MCP_HEADLESS": "1"}),
              patch.dict("sys.modules", {"solidworks_mcp.adapters.background": binding}),
              patch.object(session, "initialize_com_apartment"),
              patch.object(session, "wait_for_server_ready", AsyncMock())):
            await session.connect()
        binding.acquire.assert_awaited_once()
        self.assertIs(adapter.swApp, app)
        self.assertIs(app.UserControl, True)
        self.assertIs(app.Visible, True)
        self.assertEqual(app.DocumentVisible.call_args_list, [call(True, kind) for kind in (1, 2, 3)])
