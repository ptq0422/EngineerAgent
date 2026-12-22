import test from "node:test";
import assert from "node:assert/strict";
import { inspectDrawing } from "../app/lib/cad-inspection.mjs";
import { paperInk } from "../app/lib/dwg-svg.mjs";
import { replayHandles } from "../app/lib/cad-sequence.mjs";

test("paper colour preserves layers and only emits safe inks", () => {
  assert.equal(paperInk("rgb(0, 255, 255)"),"#006d75");
  assert.equal(paperInk("rgb(255,255,255)"),"var(--dwg-default-stroke)");
  assert.equal(paperInk("rgb(24,56,89)"),"rgb(24,56,89)");
  assert.equal(paperInk("url(https://example.invalid)"),"var(--dwg-default-stroke)");
  assert.notEqual(paperInk("rgb(255,255,0)"),paperInk("rgb(255,0,0)"));
});

test("template replay retains only matched handles and uses aligned text coordinates", () => {
  const task = {
    plan: { calls:[["component_insert",{}],["text_create",{content:"A",alignment:"center",insertion_point:[8,4]}]],
      callOutputs:["part","name"] },
    result:{ template:"A3",geometryHandles:[["part","ab"]] }
  };
  const sheet = [{type:"LINE",handle:"AA"}, {type:"TEXT",handle:"AC",text:"A",startPoint:{x:7,y:4},endPoint:{x:8,y:4}},
    {type:"INSERT",handle:"AB"},{type:"TEXT",handle:"AD",text:"A",endPoint:{x:8,y:3}}];
  assert.deepEqual(replayHandles(task,sheet),["AB","AC"]);
  assert.equal(replayHandles(task,[...sheet,{...sheet[1],handle:"AE"}]),null);
  assert.equal(replayHandles(task,sheet.filter(e=>e.handle!=="AB")),null);
});

test("diameter selection follows explicit relations and parameter bindings only", () => {
  const source = {id:"size",value:32,bindings:[{path:"features.hole.geometry.diameter"}]};
  const task = {plan:{
    drawingParameters:[source,{id:"unrelated",value:32,bindings:[]}],
    parameterTargets:{"features.hole.geometry.diameter":["hole"]},
    requirements:[{id:"dimCheck",kind:"diameter_relation",target:"label",expected:{circle:"hole"}}]
  },result:{geometryHandles:[["hole","1A"],["label","1B"]],
    requirements:[{id:"dimCheck",kind:"diameter_relation",passed:true},{id:"other",passed:false}]}};
  const info = inspectDrawing(task,{handle:"1b"});
  assert.deepEqual(info.related,["1A"]);
  assert.deepEqual(info.rows,[source]);
  assert.equal(info.checks.length,1);
  assert.equal(inspectDrawing(task,{handle:"11"}),null);
  task.result.geometryHandles.push(["duplicate","1B"]);
  assert.equal(inspectDrawing(task,{handle:"1B"}),null);
});
