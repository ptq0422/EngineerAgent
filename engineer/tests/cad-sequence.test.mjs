import assert from "node:assert/strict";
import test from "node:test";
import { cadSequence, sketch, replayHandles, fitLabels } from "../app/lib/cad-sequence.mjs";
import { taskState, unresolvedRequirements } from "../app/lib/task-progress.mjs";
import { cadDelivery } from "../app/components/cad-delivery.mjs";

test("a review closes only this file's reminder, not the machine failure", () => {
  const task = {status:"completed",kind:"create",revision:1,plan:{},
    result:{cadId:"a",verified:true,requirements:[{kind:"annotation_check",passed:false}]},
    cadReviewReceipt:{revision:1,cadId:"a"}};
  assert.equal(unresolvedRequirements(task).length,0);
  assert.equal(taskState(task).label,"已知悉问题");
  assert.equal(cadDelivery(task,[{status:"failed"}]).title,"已知悉问题，仍需修订");
  assert.equal(taskState({...task,revision:2}).label,"验收待处理");
  task.result.cadId="b";
  assert.equal(unresolvedRequirements(task).length,1);
});

test("sequence ignores preparation, incomplete calls and previous attempts", () => {
  const run = {id:"r",status:"running",events:[]};
  const task = {kind:"create",status:"executing",activityRuns:{r:run},
    plan:{calls:[["draw_circle",{center:[0,0],radius:2}]],callOutputs:["outer"],
      runtimeOperations:[{kind:"hatch",boundary_refs:["outer"]}]}};
  const push = (name,kind="mcp",status="done") => run.events.push({name,kind,status});
  push("draw_circle"); push("draw_1","step"); push("draw_circle","mcp","running");
  assert.equal(cadSequence(task).count,0);
  run.events.at(-1).status="done";
  push("entity_style"); push("operations","step"); push("boundary_create");
  assert.equal(cadSequence(task).count,2);
  const drawing=sketch(task.plan);
  assert.equal(drawing.shapes[1].d,drawing.shapes[0].d);
  task.activityRuns.next={id:"next",status:"running",events:[]};
  assert.equal(cadSequence(task).count,0);
  assert.equal(cadSequence({...task,status:"completed"}),null);
  assert.equal(cadSequence({...task,kind:"modify"}),null);
});

test("bulges and projected witness lines use world coordinates",()=>{
  const {shapes}=sketch({calls:[
    ["draw_polyline",{vertices:[[0,0],[4,0],[4,4]],bulges:[1,-1],closed:true}],
    ["dimension_create",{kind:"rotated",points:[[0,0],[4,4],[1,-2]],rotation:0}]
  ]});
  assert.match(shapes[0].d,/A2 2 0 0 1 4,0 A2 2 0 0 0 4,4/);
  assert.equal(shapes[1].d,"M0,0 L0,-2 M4,-2 L4,4");
  assert.equal(shapes[1].dimension.value,"4");
});

test("dimension previews respect magnification and radius / diameter conventions",()=>{
  const {shapes}=sketch({calls:["diametric","radial","aligned"].map(kind=>
    ["dimension_create",{kind,points:[[1,2],[7,10]],measurement_scale:0.5}])});
  assert.deepEqual(shapes.map(x=>x.dimension.value),["Ø5","R5","5"]);
});

test("temporary diameter labels move along the chord without shifting explicit positions",()=>{
  const {shapes}=sketch({calls:[{}, {text_position:[81,0]}].map(args=>
    ["dimension_create",{kind:"diametric",points:[[0,0],[100,0]],...args}])});
  const [auto,fixed]=fitLabels(shapes,4);
  assert.deepEqual(fixed.dimension.mid,[81,0]);
  assert.deepEqual(auto.dimension.mid,[19,0]);
  assert.deepEqual(shapes[0].dimension.mid,[81,0]);
});

test("angular preview follows the sector selected by the fourth point",()=>{
  const {shapes}=sketch({calls:[[2,2],[-2,-2]].map(anchor=>
    ["dimension_create",{kind:"angular",points:[[0,0],[3,0],[0,3],anchor]}])});
  assert.deepEqual(shapes.map(item=>item.dimension.value),["90°","270°"]);
});

test("native frames require matching order, unique handles and geometry evidence",()=>{
  const task={plan:{calls:[["draw_circle"],["dimension_create"]],callOutputs:["a","b"]},
    result:{geometryHandles:[["a","AB"]]}};
  const entities=[{type:"CIRCLE",handle:"ab"},{type:"DIMENSION",handle:"ac"}];
  assert.deepEqual(replayHandles(task,entities),["AB","AC"]);
  assert.equal(replayHandles(task,entities.toReversed()),null);
  assert.equal(replayHandles(task,[entities[0],{...entities[1],handle:"ab"}]),null);
  assert.equal(replayHandles(task,[{...entities[0],handle:"cc"},entities[1]]),null);
});
