import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from starlette.exceptions import HTTPException

from solidworks_background import LAST_USED, SolidWorksWorkers, instance_limit
from solidworks_instances import SolidWorksInstanceRequest, SolidWorksInstances


def process(pid, created=100, visible=False):
    return {"pid": pid, "created": created, "visible": visible}


class SolidWorksInstanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_list_and_reclaim_distinguish_idle_busy_and_unmanaged(self):
        pool = SolidWorksWorkers(2)
        connections = {index: asyncio.Lock() for index in range(3)}
        manager = SolidWorksInstances()
        with (patch("solidworks_instances._processes", return_value=[process(11), process(22), process(23, visible=True)]),
              patch("solidworks_instances.managed_workers", return_value={1: process(11), 2: process(22)}),
              patch("solidworks_instances._close_in_helper", return_value="closed") as close,
              patch.dict(LAST_USED, {}, clear=True)):
            async with pool.lease("支架 · 安装板"):
                data = await manager.request(SolidWorksInstanceRequest(action="reclaim"), Path("unused"), pool, connections)
                self.assertEqual([(11, "busy"), (22, "idle"), (23, "external")],
                                 [(row["pid"], row["state"]) for row in data["instances"]])
                self.assertEqual("支架 · 安装板", data["instances"][0]["task"])
                close.assert_called_once_with(22, 100, False)
                with self.assertRaisesRegex(HTTPException, "正在执行"):
                    await manager.request(SolidWorksInstanceRequest(action="close", pid=11, created=100),
                                          Path("unused"), pool, connections)
                close.assert_called_once()

    async def test_manual_close_checks_process_identity_and_reports_unsaved_documents(self):
        pool = SolidWorksWorkers(1)
        manager = SolidWorksInstances()
        with (patch("solidworks_instances._processes", return_value=[process(11, created=200, visible=True)]),
              patch("solidworks_instances.managed_workers", return_value={}),
              patch("solidworks_instances._close_in_helper", return_value="unsaved") as close):
            with self.assertRaisesRegex(HTTPException, "已退出或发生变化"):
                await manager.request(SolidWorksInstanceRequest(action="close", pid=11, created=100),
                                      Path("unused"), pool, {0: asyncio.Lock()})
            close.assert_not_called()
            with self.assertRaisesRegex(HTTPException, "未保存"):
                await manager.request(SolidWorksInstanceRequest(action="close", pid=11, created=200),
                                      Path("unused"), pool, {0: asyncio.Lock()})
            close.assert_called_once_with(11, 200, True)

    async def test_lower_limit_persists_without_interrupting_active_worker(self):
        pool = SolidWorksWorkers(2)
        manager = SolidWorksInstances()
        with (TemporaryDirectory() as folder,
              patch("solidworks_instances._processes", return_value=[process(11), process(22)]),
              patch("solidworks_instances.managed_workers", return_value={1: process(11), 2: process(22)}),
              patch("solidworks_instances._close_in_helper", return_value="closed") as close,
              patch.dict(LAST_USED, {}, clear=True)):
            directory = Path(folder)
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
