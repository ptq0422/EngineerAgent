import test from "node:test";
import assert from "node:assert/strict";
import { keepMeasurements } from "../app/lib/engineering-measures.mjs";

test("engineering measurements stay together and preserve copyable source text", () => {
  const value = "左侧 Ø50 mm，右侧 Φ60.5mm，偏差 ±0.02 毫米，额定 12 MPa。";
  const p = {tagName:"p",children:[{type:"text",value}]};
  keepMeasurements()(p);
  const spans = p.children.filter(n=>n.tagName==="span");
  assert.deepEqual(spans.map(n=>n.children[0].value),["Ø50 mm","Φ60.5mm","±0.02 毫米","12 MPa"]);
  assert.equal(p.children.map(n=>n.value ?? n.children[0].value).join(""),value);
});

test("links, code, math and model identifiers retain their original nodes", () => {
  const p = {tagName:"p",children:["a","pre","code","math"].map(tagName=>({
    tagName,children:[{type:"text",value:"10 mm"}]
  })).concat({type:"text",value:"AB2mm12  20mmx"})};
  const original = structuredClone(p);
  keepMeasurements()(p);
  assert.deepEqual(p,original);
});
