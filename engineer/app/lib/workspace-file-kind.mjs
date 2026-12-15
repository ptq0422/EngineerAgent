export const fileTypes = {
  folder: "文件夹", drawing: "图纸", component: "模型", table: "表格", image: "图片", file: "其他文件",
};

export function workspaceFileKind(entry) {
  if (entry.kind === "folder") return "folder";
  const name = entry.name;
  if (/\.(dwg|dxf|slddrw)$/i.test(name)) return "drawing";
  if (/\.(sldprt|sldasm|step|stp|stl|obj|3dm|iges|igs|glb|gltf)$/i.test(name)) return "component";
  if (/\.(xlsx?|csv|tsv)$/i.test(name)) return "table";
  if (/\.(png|jpe?g|webp|gif|bmp|avif|svg)$/i.test(name)) return "image";
  return "file";
}
