import asyncio, json, os, sys, time, traceback
from contextlib import asynccontextmanager
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "engineer"))
import agent_backend as backend
from solidworks_workflow import RadialPart, build_radial_part, part_template
out = Path(os.environ["SW_E2E_DIR"])
def log(**data):
    with (out / "mcp-trace.jsonl").open("a", encoding="utf-8") as f:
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
async def phase(name):
    log(phase=name)
async def main():
    part = RadialPart(output_title="轮毂", outer_diameter=150, thickness=20, bore_diameter=60,
                      bolt_pattern={"count":5,"pitch_diameter":100,"hole_diameter":12})
    log(template=part_template(), expected=part.volume())
    start = time.perf_counter()
    result = await build_radial_part(service, tool, out / "flanged-hub.SLDPRT", part, part_template(), phase)
    log(final=result, wall_seconds=round(time.perf_counter()-start,3))
    print(result)
try:
    asyncio.run(main())
except Exception:
    log(traceback=traceback.format_exc())
    raise

