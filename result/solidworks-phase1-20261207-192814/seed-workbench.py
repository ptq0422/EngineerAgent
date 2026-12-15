import json, os, sys
from pathlib import Path
from uuid import uuid4
root = Path.cwd()
engineer = root / "engineer"
sys.path.insert(0, str(engineer))
from engineering_tasks import TaskStore
from solidworks_workflow import RadialPart, part_template
folder = Path(os.environ["SW_TEST_DIR"])
workspace = folder / "workbench-models"
workspace.mkdir(exist_ok=True)
owner, binding = str(uuid4()), str(uuid4())
thread = "solidworks-phase1-e2e"
binding_file = engineer / ".data" / "workspace-bindings" / owner / binding
binding_file.parent.mkdir(parents=True, exist_ok=True)
binding_file.write_text(str(workspace), encoding="utf-8")
store = TaskStore(engineer / ".data" / "engineering")
part = RadialPart(output_title="轮毂实机复测", outer_diameter=150, thickness=20, bore_diameter=60,
                  bolt_pattern={"count":5,"pitch_diameter":100,"hole_diameter":12})
task = store.create(owner, thread, str(uuid4()), "solidworks", {
    "outputTitle": part.output_title, "template": store.pin(part_template()),
    "radialPart": part.model_dump(), "outputFolder": str(workspace),
})
state = {"current":thread,"list":[{"id":thread,"name":"SolidWorks 实机复测","binding":{"id":binding,"path":str(workspace)}}],"projects":[]}
bootstrap = engineer / "public" / ("solidworks-test-" + uuid4().hex + ".html")
bootstrap.write_text(
    "<!doctype html><meta charset=utf-8><title>SolidWorks test</title><script>"
    f'document.cookie="engineering-local-user={owner}; Path=/; SameSite=Strict";'
    f'localStorage.setItem("engineering-chat:conversations",JSON.stringify({json.dumps(state)}));'
    'location.replace("/")</script>', encoding="utf-8",
)
metadata = {"task":task["id"], "owner":owner, "thread":thread, "binding":binding, "bootstrap":bootstrap.name}
(folder/"workbench-test.json").write_text(json.dumps(metadata), encoding="utf-8")
print(json.dumps(metadata))
