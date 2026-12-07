const fields = {
  title: "档案名称", page_size: "图幅", unit: "档案单位", layers: "图层",
  layouts: "布局", title_block: "标题栏", plot: "打印设置",
};

export function templateProfileLabel(key) {
  return fields[key] || key;
}

export function templateProfileSummary(profile) {
  return ["title", "page_size", "unit"].flatMap(key => {
    const value = profile?.[key];
    return typeof value === "string" && value.trim() ? [[fields[key], value.trim()]] : [];
  });
}
