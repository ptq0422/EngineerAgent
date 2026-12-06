// 模型选项推导：纯函数，供工作台与聊天适配器共用。
export function modelChoices(settings) {
  return [
    ...(settings.presets ?? []).map(name => ({ value: `model:preset/${name}`, name })),
    ...(settings.defaultModel ? [{ value: "model:default", name: settings.defaultModel.name }] : []),
    ...settings.models.filter(model => model.keySet).map(model => ({ value: `model:${model.id}`, name: model.name })),
  ];
}

export function defaultSelection(settings) {
  const choices = modelChoices(settings);
  return (choices.find(item => item.value === `model:preset/${settings.preferredPreset}`) ?? choices[0])?.value || "";
}
