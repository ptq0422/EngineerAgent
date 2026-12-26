"""Compile approved SolidWorks operations into a serially dispatched DAG."""
from graphlib import CycleError, TopologicalSorter
from heapq import heappop, heappush

from starlette.exceptions import HTTPException


def result_dependencies(value):
    if isinstance(value, list):
        for item in value:
            yield from result_dependencies(item)
    elif isinstance(value, dict):
        if set(value) == {"$result"} and isinstance(value["$result"], str):
            yield value["$result"].partition("#")[0]
        else:
            for item in value.values():
                yield from result_dependencies(item)


def compile_graph(operations, *, completed=0):
    nodes = {op["id"]: op for op in operations}
    if len(nodes) != len(operations):
        raise HTTPException(422, "SolidWorks 任务图存在重复节点 ID。")
    dependencies = {}
    previous = None
    saved = [op["id"] for op in operations[:completed]]
    for index, op in enumerate(operations):
        step = op["id"]
        declared = op.get("depends_on")
        implicit = [previous] if previous and (declared is None or index < completed) else []
        boundary = saved[-1:] if index >= completed else []
        edges = list(dict.fromkeys([*implicit, *(declared or ()), *result_dependencies(op["arguments"]), *boundary]))
        missing = [parent for parent in edges if parent not in nodes]
        if missing:
            raise HTTPException(422, f"SolidWorks 节点 {step} 引用了不存在的依赖 {missing}。"
                                f"请核对 depends_on 和 $result，可用节点为 {list(nodes)[:40]}。")
        dependencies[step] = edges
        previous = step
    try:
        sorter = TopologicalSorter(dependencies)
        sorter.prepare()
    except CycleError as exc:
        raise HTTPException(422, "SolidWorks 任务图存在循环依赖。") from exc
    priority = {step: index for index, step in enumerate(nodes)}
    ready, order = [], []
    while sorter.is_active():
        for step in sorter.get_ready():
            heappush(ready, (priority[step], step))
        _, step = heappop(ready)
        order.append(step)
        sorter.done(step)
    if order[:completed] != saved:
        raise HTTPException(422, "不能重新排序已保存的 SolidWorks 节点。")
    return [nodes[step] for step in order], dependencies


def group_native_calls(operations, catalog):
    """Only fuse contiguous, implicit, unreferenced nodes. Never redirect a DAG reference."""
    protected = {step for op in operations for step in
                 [*result_dependencies(op["arguments"]), *(op.get("depends_on") or [])]}
    result = []
    pending = []
    sketch = False
    target = None

    def flush():
        if len(pending) < 2:
            result.extend(pending)
        else:
            rays = target == "list_ray_hits_batch"
            items = [{**op["arguments"]["input_data"], "node": op["id"]} if rays else
                     {"node": op["id"], "tool": op["tool"], "params": op["arguments"]["input_data"]}
                     for op in pending]
            label = "检测射线" if rays else "绘制草图元素"
            result.append({"id": pending[0]["id"], "tool": target,
                           **({"phase": pending[0]["phase"]} if pending[0].get("phase") else {}),
                           "description": f"{label}（{len(items)} 项）",
                           "arguments": {"input_data": {"rays" if rays else "entities": items}}})
        pending.clear()

    for op in operations:
        name = op["tool"]
        candidate = None
        if name == "create_sketch":
            sketch = True
        elif name == "exit_sketch" or name.startswith(("create_", "open_", "close_", "activate_")):
            sketch = False
        if name == "list_ray_hits":
            candidate = "list_ray_hits_batch"
        elif sketch and name in {"add_line", "add_circle", "add_rectangle", "add_arc", "add_slot"}:
            candidate = "add_sketch_entities"
        if (candidate not in catalog or catalog[candidate].get("blocked") or op["id"] in protected
                or op.get("depends_on") is not None or set(op["arguments"]) != {"input_data"}
                or any(result_dependencies(op["arguments"]))):
            candidate = None
        if candidate != target or not candidate or pending and pending[0].get("phase") != op.get("phase"):
            flush()
        target = candidate
        (pending if target else result).append(op)
    flush()
    return result
