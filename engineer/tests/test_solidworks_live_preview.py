import asyncio
import struct
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import patch

import pytest
from starlette.exceptions import HTTPException

from engineering_tasks import TaskStore
from solidworks_live_preview import LivePartPreview, live_mesh_path


def test_mesh_uses_the_current_worker_and_refreshes_after_solid_features(tmp_path):
    async def check():
        client = object()
        model = "Part1"
        operations = []
        published = []
        clock = [10]
        snapshot = tmp_path / "part.preview.stl"

        async def tool(current, name, **arguments):
            assert current is client
            operations.append(name)
            if name == "list_open_documents":
                return {"documents": [{"title": model, "is_active": True}]}
            assert name == "export_stl"
            Path(arguments["input_data"]["file_path"]).write_bytes(bytes(80) + struct.pack("<I", 1) + bytes(50))
            return {"status": "success"}

        preview = LivePartPreview(snapshot, tool, published.append)
        catalog = {"export_stl": {}}
        with patch("solidworks_live_preview.monotonic", side_effect=lambda: clock[0]):
            await preview.snapshot(client, catalog, "create_sketch", "sketch", "Part1")
            await preview.snapshot(client, catalog, "add_rectangle", "rectangle", "Part1")
            assert not operations
            await preview.snapshot(client, catalog, "exit_sketch", "exit", "Part1")
            await preview.snapshot(client, catalog, "create_extrusion", "extrude", "Part1")
            assert snapshot.stat().st_size == 134
            assert published[0]["step"] == "extrude"
            clock[0] += 1
            await preview.snapshot(client, catalog, "create_hole", "hole", "Part1")
            assert operations.count("export_stl") == 1
            model = "DifferentPart"
            await preview.snapshot(client, catalog, "save_file", "save", "Part1")
            assert len(published) == 1
            assert snapshot.is_file()
            model = "Part1"
            await preview.snapshot(client, catalog, "save_file", "save", "Part1")
            assert published[-1]["step"] == "save"
            assert operations.count("export_stl") == 2
            assert list(tmp_path.iterdir()) == [snapshot]

    asyncio.run(check())


def test_live_mesh_endpoint_is_scoped_to_task_owner_thread_and_part(tmp_path):
    import agent_backend as app
    import engineering_runtime as runtime

    async def check():
        store = TaskStore(tmp_path / "store")
        owner = str(uuid4())
        thread = "modeling"
        task = store.create(owner, thread, "parts", "solidworks_mcp", {"parallelBuild": {"parts": [{"id": "base"}]}})
        artifact = runtime.task_artifact(task, tmp_path)
        mesh = live_mesh_path(artifact, "base")
        mesh.parent.mkdir(parents=True)
        mesh.write_bytes(bytes(134))

        def request(**overrides):
            async def body():
                return {"user_id": owner, "thread_id": thread, "task_id": task["id"],
                        "action": "live_model", "preview_part": "base", **overrides}
            return SimpleNamespace(headers={}, json=body)

        with (patch.object(runtime, "STORE", store), patch.object(app, "DATA", tmp_path),
              patch.object(app, "authorize") as authorize, patch.object(app, "service") as service):
            response = await runtime.file_request(request())
            assert response.media_type == "model/stl"
            assert response.path == mesh
            authorize.assert_called_once()
            service.assert_not_called()
            for overrides in ({"user_id": str(uuid4())}, {"thread_id": "another"}, {"preview_part": "other"}):
                with pytest.raises(HTTPException) as error:
                    await runtime.file_request(request(**overrides))
                assert error.value.status_code == 404

    asyncio.run(check())
