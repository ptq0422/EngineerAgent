import assert from "node:assert/strict";
import test from "node:test";
import { fileTypes, workspaceFileKind } from "../app/lib/workspace-file-kind.mjs";

test("project file filters recognize engineering formats regardless of case or earlier dots", () => {
  const examples = {
    drawing: ["底板.v2.DWG", "轴.dxf", "图纸.SLDDRW"],
    component: ["轴.sldprt", "装配.SLDASM", "shaft.StEp", "housing.stp", "模型.glb", "轮廓.igs"],
    table: ["费用.XLSX", "清单.xls", "参数.CSV", "数据.tsv"],
    image: ["材料.JPEG", "标记.svg", "截图.PNG", "preview.webp"],
    file: ["report.docx", "说明.pdf", "drawing.dwg.bak", "README"],
  };
  for (const [kind, names] of Object.entries(examples)) {
    assert.ok(fileTypes[kind]);
    for (const name of names) assert.equal(workspaceFileKind({ name }), kind, name);
  }
});

test("directories with file-like names stay in the folder filter", () => {
  assert.equal(workspaceFileKind({ kind: "folder", name: "图纸.dwg" }), "folder");
  assert.equal(fileTypes.folder, "文件夹");
});
