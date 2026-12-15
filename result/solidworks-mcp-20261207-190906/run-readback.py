import asyncio, json, os, sys, time, traceback
from contextlib import asynccontextmanager
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "engineer"))
import agent_backend as backend
from solidworks_workflow import RadialPart, build_radial_part, part_template
out = Path(os.environ["SW_E2E_DIR"])
def log(**data):
    with (out / "final-readback.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False, default=str) + "\n")
@asynccontextmanager
async def service(name):
    start = time.perf_counter()
    log(step="connect", status="started")
    async with backend.service(name) as client:
        log(step="connect", seconds=round(time.perf_counter()-start,3))
        yield client
async def tool(client, name, **kwargs):
    start = time.perf_counter()
    log(step=name, status="started", arguments=kwargs)
    try:
        result = await backend.tool(client, name, **kwargs)
    except Exception as error:
        log(step=name, exception=repr(error), seconds=round(time.perf_counter()-start,3))
        raise
    log(step=name, result=result, seconds=round(time.perf_counter()-start,3))
    return result
async def main():
    file = out / "stepped-hub.SLDPRT"
    async with service("solidworks") as client:
        await tool(client, "open_model", input_data={"file_path":str(file)})
        try:
            async def info():
                state = (await tool(client, "get_model_info"))["model_info"]
                if Path(state["path"]) != file:
                    raise RuntimeError(f"Not the test model: {state}")
                return state["is_dirty"]
            states = {"on_open": await info()}
            bodies = await tool(client, "list_bodies")
            states["after_list_bodies"] = await info()
            properties = await tool(client, "get_mass_properties")
            states["after_get_mass_properties"] = await info()
            assert bodies["count"] == 1
            assert abs(properties["mass_properties"]["volume"]["value"] - 311960.1505) < .001
            log(verified=states)
        finally:
            if Path((await tool(client, "get_model_info"))["model_info"]["path"]) == file:
                await tool(client, "close_model", input_data={"save":False})
asyncio.run(main())
