import asyncio
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from types import SimpleNamespace

from pydantic import ValidationError
from starlette.exceptions import HTTPException

from desktop_apps import desktop_apps
from solidworks_background import LAST_USED, SolidWorksWorkers, instance_limit, remember_worker, launch_worker
from solidworks_instances import SolidWorksInstanceRequest, SolidWorksInstances, _close_application


def process(pid, created=100, visible=False):
    return {"pid": pid, "created": created, "visible": visible}


class SolidWorksInstanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.pool = SolidWorksWorkers(3)
        self.manager = SolidWorksInstances()
        self.connections = {i: asyncio.Lock() for i in range(1, 5)}
        self.enterContext(patch.dict(LAST_USED, {}, clear=True))

    def test_manual_close_and_reclaim_are_not_actions(self):
        for action in ("close", "reclaim"):
            with self.assertRaises(ValidationError):
                SolidWorksInstanceRequest(action=action, pid=11, created=100)

    async def test_desktop_and_task_share_one_launch_even_before_window_is_visible(self):
        live = []

        def launch(directory, worker, exe):
            item = process(10 + worker)
            live.append(item)
            remember_worker(directory, worker, item["pid"], item["created"])
            return item["pid"]

        async def start():
            return await self.manager.ensure(self.directory, 1, None, self.pool)

        with (patch("solidworks_instances._processes", side_effect=lambda: list(live)),
              patch("solidworks_instances.launch_worker", side_effect=launch) as spawn,
              patch("desktop_apps.inspect_all", return_value={"solidworks": {"canStart": True}})):
            _, one, two = await asyncio.gather(desktop_apps(SimpleNamespace(app="solidworks"), start), start(), start())
            self.assertEqual((11, 11), (one, two))
            spawn.assert_called_once()
            with self.assertRaises(HTTPException):
                await self.manager.ensure(self.directory, 2, None, self.pool)
            async with self.pool.lease("并行建模", exclude=(1,)) as worker:
                self.assertEqual(12, await self.manager.ensure(self.directory, worker, None, self.pool))
                self.assertEqual(12, await self.manager.ensure(self.directory, worker, None, self.pool))
                self.assertEqual(11, await start())
            self.assertEqual(2, spawn.call_count)

    def test_launch_has_no_hidden_window_flags(self):
        exe = self.directory / "SLDWORKS.exe"
        exe.touch()
        with (patch("solidworks_background._created", return_value=100),
              patch("solidworks_background.subprocess.CREATE_NEW_PROCESS_GROUP", 512, create=True),
              patch("solidworks_background.subprocess.Popen", return_value=SimpleNamespace(pid=24)) as spawn):
            self.assertEqual(24, launch_worker(self.directory, 2, exe))
            self.assertNotIn("startupinfo", spawn.call_args.kwargs)
            self.assertEqual(512, spawn.call_args.kwargs["creationflags"])

    async def test_reuses_visible_external_and_only_reclaims_idle_owned_extras(self):
        live = [process(11), process(22, visible=True), process(23, visible=True), process(33), process(44, created=200)]
        remember_worker(self.directory, 2, 22, 100)
        remember_worker(self.directory, 3, 33, 100)
        remember_worker(self.directory, 4, 44, 100)  # reused PID
        (self.directory / "background-worker-2.json").write_text('{"pid":11,"created":100}')
        with (patch("solidworks_instances._processes", return_value=live),
              patch("solidworks_instances.launch_worker") as spawn,
              patch("solidworks_instances._close_in_helper", return_value="unsaved") as close):
            self.assertEqual(23, await self.manager.ensure(self.directory, 1, None, self.pool))
            spawn.assert_not_called()
            async with self.pool.lease("建模", preferred=3):
                data = await self.manager.list(self.directory, self.pool)
                self.assertEqual([(23, "idle"), (22, "idle"), (33, "busy"), (11, "external"), (44, "external")],
                                 [(row["pid"], row["state"]) for row in data["instances"]])
                await self.manager.reclaim(self.directory, data["instances"], self.pool, self.connections)
                close.assert_called_once_with(self.directory, 2, 22, 100)
            data = await self.manager.list(self.directory, self.pool)
            await self.manager.reclaim(self.directory, data["instances"], self.pool, self.connections)
            close.assert_called_once()  # Newly idle 3 and recently attempted 2 are retained.

    @unittest.skipUnless(sys.platform == "win32", "Windows COM")
    def test_close_helper_checks_ownership_and_unsaved_documents(self):
        remember_worker(self.directory, 1, 11, 100)
        remember_worker(self.directory, 2, 22, 100)
        app, doc, moniker = Mock(), Mock(), Mock()
        app.GetProcessID.return_value = 22
        app.GetDocumentCount.return_value = 1
        app.GetDocuments.return_value = [doc]
        doc.GetPathName.return_value = "saved.sldprt"
        doc.GetSaveFlag.return_value = True
        moniker.GetDisplayName.return_value = "SolidWorks_PID_22"
        rot = Mock()
        rot.__iter__ = Mock(side_effect=lambda: iter([moniker]))
        with (patch("solidworks_instances._processes", return_value=[process(11), process(22), process(33)]),
              patch("win32api.OpenProcess", return_value=Mock()) as opened,
              patch("pythoncom.GetRunningObjectTable", return_value=rot),
              patch("solidworks_instances._created", return_value=100),
              patch("win32event.WaitForSingleObject", return_value=0),
              patch("win32com.client.dynamic.Dispatch", side_effect=[app, doc, app, doc])):
            for worker, pid, created in [(1, 11, 100), (2, 33, 100), (2, 22, 200)]:
                self.assertEqual("gone", _close_application(self.directory, worker, pid, created))
            opened.assert_not_called()
            self.assertEqual("unsaved", _close_application(self.directory, 2, 22, 100))
            app.ExitApp.assert_not_called()
            doc.GetSaveFlag.return_value = False
            self.assertEqual("closed", _close_application(self.directory, 2, 22, 100))
            app.ExitApp.assert_called_once()

    async def test_lower_limit_persists_without_interrupting_active_worker(self):
        pool = SolidWorksWorkers(2)
        manager = SolidWorksInstances()
        with (TemporaryDirectory() as folder,
              patch("solidworks_instances._processes", return_value=[process(11), process(22)]),
              patch("solidworks_instances._close_in_helper", return_value="closed") as close,
              patch.dict(LAST_USED, {}, clear=True)):
            directory = Path(folder)
            remember_worker(directory, 1, 11, 100)
            remember_worker(directory, 2, 22, 100)
            acquired = asyncio.Event()

            async def queued():
                async with pool.lease("下一件") as worker:
                    self.assertEqual(1, worker)
                    acquired.set()

            async with pool.lease("第一件"):
                async with pool.lease("第二件"):
                    await manager.request(SolidWorksInstanceRequest(action="limit", limit=1), directory, pool, {})
                    self.assertEqual(1, instance_limit(directory))
                    self.assertEqual("第二件", pool.active[2])
                    waiter = asyncio.create_task(queued())
                await asyncio.sleep(0)
                self.assertFalse(acquired.is_set())
                close.assert_not_called()
            await asyncio.wait_for(waiter, 2)
            self.assertTrue(acquired.is_set())
            snapshot = await manager.list(directory, pool)
            await manager.reclaim(directory, snapshot["instances"], pool, self.connections)
            close.assert_called_once_with(directory, 2, 22, 100)
