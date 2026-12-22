import test from "node:test";
import assert from "node:assert/strict";
import { annotationReview } from "../app/lib/cad-audit.mjs";

const plan = {callOutputs:["width"], calls:[["dimension_create", {
  kind:"aligned", points:[[0,0],[40,0],[20,90]], annotation_scale:1
}]]};
const result = {geometryHandles:[["width","A1"]]};
test("historical hints require a mapped handle and are not saved verdicts", () => {
  const task = {kind:"create",plan,result};
  assert.equal(annotationReview(task)[0].label, "历史方案提示");
  assert.deepEqual(annotationReview({...task,result:{}}), []);
  assert.deepEqual(annotationReview({...task,result:{...result,laneAuditVersion:1}}), []);
});
test("saved warnings and known collisions retain their target and severity", () => {
  const requirements = [{kind:"annotation_check",passed:null,target:"width",actual:"检查穿越"},
    {kind:"annotation_check",passed:false,actual:["width 与文字重叠","未绑定"]}];
  const rows = annotationReview({kind:"create",plan,result:{...result,requirements,laneAuditVersion:1}});
  assert.deepEqual(rows.map(r => r.handle),["A1","A1",undefined]);
  assert.deepEqual(rows.map(r => r.label),["待核对","冲突","冲突"]);
});
