import os
import socket
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openjiuwen.harness.tools.web import WebFreeSearchTool, WebPaidSearchTool, _http
import web_tools


class WebToolsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=False))
        for key in ("FREE_SEARCH_BING_ENABLED", "FREE_SEARCH_DDG_ENABLED", "BOCHA_API_KEY",
                    "PERPLEXITY_API_KEY", "SERPER_API_KEY", "JINA_API_KEY", "PAID_SEARCH_PROVIDER"):
            os.environ.pop(key, None)
        web_tools.configured_tools.cache_clear()
        self.addCleanup(web_tools.configured_tools.cache_clear)

    async def test_paid_failure_uses_bing_and_preserves_source_metadata(self):
        os.environ["BOCHA_API_KEY"] = "test"
        rows = [
            {"url": "https://www.iso.org/standard", "title": "Standard", "snippet": "ISO", "date": "2025"},
            {"url": "https://www.iso.org/standard"},
            {"url": "http://example.org/"},
        ]
        with patch.object(WebPaidSearchTool, "_bocha_search", side_effect=TimeoutError) as paid, \
             patch.object(WebFreeSearchTool, "_search_free", return_value=("bing", rows)) as free:
            result = await web_tools.search_web("ISO")
        paid.assert_awaited_once()
        self.assertEqual(frozenset({"bing"}), free.await_args.args[0].enabled_engines)
        self.assertEqual("bing", result["provider"])
        hit, = result["hits"]
        self.assertTrue(hit["official"])
        self.assertEqual(("Standard", "ISO", "2025"), (hit["title"], hit["summary"], hit["date"]))

    async def test_paid_source_uses_its_own_snippet(self):
        os.environ["SERPER_API_KEY"] = "test"
        body = b'{"organic":[{"link":"https://example.org/","title":"Example","snippet":"Page text"}]}'
        with patch.object(_http, "request", return_value=(200, {}, body, "", False)):
            result = await web_tools.search_web("example")
        self.assertEqual("serper", result["provider"])
        self.assertEqual("Page text", result["hits"][0]["summary"])

    async def test_explicit_disable_and_private_inputs_do_not_search(self):
        os.environ["FREE_SEARCH_BING_ENABLED"] = "false"
        self.assertIn("未启用", (await web_tools.search_web("example"))["error"])
        with patch.object(web_tools, "configured_tools") as tools:
            self.assertIn("error", await web_tools.search_web(r"C:\drawing.dwg"))
            tools.assert_not_called()

    async def test_fetch_rejects_local_connections_and_http_redirects(self):
        for address in ("127.0.0.1", "169.254.169.254", "::1"):
            with self.assertRaises(ValueError):
                web_tools.public_socket((socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, 443)))
        handler = AsyncMock()
        request = unittest.mock.Mock(proxy=None, url="http://example.org/")
        with self.assertRaises(ValueError):
            await web_tools.public_request(request, handler)
        handler.assert_not_awaited()
