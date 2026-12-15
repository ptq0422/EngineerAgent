import asyncio, json, os, sys, time, traceback
from contextlib import asynccontextmanager
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "engineer"))
import agent_backend as backend
from solidworks_workflow import RadialPart, build_radial_part, part_template
out = Path(os.environ["SW_E2E_DIR"])
def log(**data):
    with (out / "stepped-retry-trace.jsonl").open("a", encoding="utf-8") as f:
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
import math
from collections import Counter

async def main():
    base = out / "flanged-hub.SLDPRT"
    staged = out / "stepped-hub-retry.SLDPRT"
    final = out / "stepped-hub.SLDPRT"
    async with service("solidworks") as client:
        async def call(name, **kwargs):
            response = await tool(client, name, **({"input_data": kwargs} if kwargs else {}))
            if response.get("status") == "error" or response.get("success") is False or response.get("error"):
                raise RuntimeError(f"{name}: {response}")
            return response

        active = None

        async def check_active():
            current = (await call("get_model_info"))["model_info"]
            if Path(current["path"]) != active:
                raise RuntimeError(f"Active document changed: {current}")

        try:
            await call("open_model", file_path=str(base))
            active = base
            await check_active()
            await call("save_file", file_path=str(staged))
            active = staged
            await check_active()
            await call("create_sketch", plane="Front", sketch_name="Hub boss profile")
            await call("add_circle", center_x=0, center_y=0, radius=40)
            await call("add_circle", center_x=0, center_y=0, radius=30)
            await call("exit_sketch")
            await call("create_extrusion", sketch_name="Hub boss profile", depth=12, reverse_direction=True)
            await check_active()
            await call("save_file", file_path=str(staged), overwrite=True)
            await check_active()
            await call("close_model", save=False)
            active = None
            await call("open_model", file_path=str(staged))
            active = staged
            await check_active()
            bodies = await call("list_bodies")
            mass = await call("get_mass_properties")
            features = await call("list_features", include_suppressed=False)
            faces = await call("list_faces")
            edges = await call("list_edges")
            volume = mass["mass_properties"]["volume"]["value"]
            nominal = math.pi * (20 * (75**2 - 30**2 - 5 * 6**2) + 12 * (40**2 - 30**2))
            if bodies.get("count") != 1 or not math.isclose(volume, nominal, rel_tol=0.001):
                raise RuntimeError(f"Geometry mismatch: {bodies.get('count')} bodies, {volume} vs {nominal} mm3")
            circles = [entry for entry in edges["edges"] if entry.get("curve") == "circle"]
            bolt_levels = Counter()
            for edge in circles:
                center = edge.get("center_mm")
                if center and math.isclose(edge.get("radius_mm", 0), 6, abs_tol=0.01):
                    if not math.isclose(math.hypot(*center[:2]), 50, abs_tol=0.01):
                        raise RuntimeError(f"Bolt hole off the pitch circle: {edge}")
                    bolt_levels[round(center[2], 2)] += 1
            if sorted(bolt_levels.values()) != [5, 5] or not math.isclose(max(bolt_levels)-min(bolt_levels), 20, abs_tol=0.01):
                raise RuntimeError(f"Could not verify five through holes: {bolt_levels}")
            kinds = [(f.get("name"), f.get("type")) for f in features.get("features", [])]
            log(verification={"volume_mm3": volume, "nominal_mm3": nominal, "bodies": bodies["count"],
                              "bolt_rims_by_z_mm": bolt_levels, "face_count": faces.get("count"), "features": kinds})
        finally:
            if active is not None:
                await check_active()
                await call("close_model", save=False)
    staged.rename(final)
    log(final=final)

try:
    asyncio.run(main())
except Exception:
    log(traceback=traceback.format_exc())
    raise

