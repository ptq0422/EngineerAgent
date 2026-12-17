import test from "node:test";
import assert from "node:assert/strict";
import {templateArea} from "../cad-template-area.mjs";

function box(x,y,w,h) {
  const points = [[x,y],[x+w,y],[x+w,y+h],[x,y+h]].map(([x,y])=>({x,y}));
  return points.map((startPoint,i)=>({type:"LINE",startPoint,endPoint:points[(i+1)%4]}));
}
test("translated double frame reserves bottom title strip regardless of order",()=>{
  const frame=[...box(-120,80,600,450),...box(-100,90,570,430),...box(290,90,180,55)];
  for (const rows of [frame,frame.toReversed()]) {
    const [x,y,right,top]=templateArea(rows);
    assert.ok(x>-100 && y>145 && right<470 && top<520 && top-y>340);
  }
});
test("unknown block and central content cannot silently pass as a blank frame",()=>{
  assert.equal(templateArea([]),null);
  assert.throws(()=>templateArea([...box(0,0,300,200),{type:"INSERT"}]));
  assert.throws(()=>templateArea([...box(0,0,300,200),...box(120,80,60,40)]));
});
