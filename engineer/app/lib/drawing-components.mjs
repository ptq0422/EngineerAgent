const catalogName = /^ACM_([a-f0-9]{24})$/i;
const libraryNames = { components: "内置组件", project: "项目组件", custom: "用户组件", designcenter: "设计中心" };

export function drawingComponentGroups(entities, resources = []) {
  const catalog = new Map(resources.filter(item => item.component_id)
    .map(item => [item.component_id.toLowerCase(), item]));
  const groups = new Map();
  for (const [index, entity] of (entities ?? []).entries()) {
    if (entity.type !== "INSERT") continue;
    const blockName = entity.blockName || entity.name || "";
    const key = blockName ? blockName.toLowerCase() : `#${entity.handle || index}`;
    let group = groups.get(key);
    if (!group) {
      const componentId = catalogName.exec(blockName)?.[1].toLowerCase();
      const component = catalog.get(componentId);
      group = { key, label: component?.name || blockName || "未命名图块", blockName,
        unresolvedId: component ? undefined : componentId,
        origin: libraryNames[component?.library] || (component ? "目录组件" : "DWG 图块"), instances: [] };
      groups.set(key, group);
    }
    group.instances.push(entity);
  }
  return [...groups.values()].sort((a, b) => b.instances.length - a.instances.length || a.label.localeCompare(b.label, "zh-CN"));
}

export function drawingSourceTask(tasks, cadId, filePath) {
  const path = value => value?.replaceAll("\\", "/").toLowerCase();
  return tasks.find(task => task.status === "completed" && (filePath
    ? Boolean(task.result?.savedPath && path(task.result.savedPath) === path(filePath))
    : Boolean(cadId && task.result?.cadId === cadId)));
}
