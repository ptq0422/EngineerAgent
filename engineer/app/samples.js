export const samples = {
  cad: { kind: "CAD", title: "DWG 图纸", prompt: "打开 CAD 图纸" },
  wps: { kind: "WPS", title: "装配检验记录", filename: "inspection-record.pdf", prompt: "打开 WPS 装配检验记录" },
  solidworks: { kind: "SOLIDWORKS", title: "法兰组件", filename: "flange.json", prompt: "打开 SOLIDWORKS 法兰组件" },
};

export function hasSample(id) {
  return typeof id === "string" && Object.hasOwn(samples, id);
}
