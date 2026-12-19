import test from "node:test";
import assert from "node:assert/strict";
import { dimensionFit, dimensionObstacles } from "../app/lib/dwg-dimension-fit.mjs";

const label = { x:0, y:0, angle:0, size:1, width:2 };
const horizontal = [{x:-10,y:-.75}, {x:10,y:-.75}, 0, true];

test("enhancement clears a parallel dimension line and resets at native scale", () => {
  const fit = dimensionFit(label,[horizontal]);
  const { font, dx, dy } = fit(3);
  assert.equal(font, 3);
  assert.equal(Math.abs(dx), 0);
  assert.ok(dy > 0 && dy+.75 >= .61*font);
  assert.equal(fit(1), null);
});

test("vertical text fits between the dimension and a closed plate edge", () => {
  const edges = dimensionObstacles([{type:"LWPOLYLINE", flag:512,
    vertices:[{x:-1.25,y:-5},{x:-8,y:-5},{x:-8,y:5},{x:-1.25,y:5}]}]);
  edges.push([{x:.75,y:-5},{x:.75,y:5},0,true]);
  const fit = dimensionFit({...label, angle:Math.PI/2},edges)(4);
  assert.ok(fit.font > 1 && fit.font < 2);
  assert.ok(fit.dx-.61*fit.font >= -1.25 && fit.dx+.61*fit.font <= .750001);
});

test("rotated leader keeps its original side and respects page bounds", () => {
  const angle = Math.PI/6;
  const point = u => ({x:u*Math.cos(angle)+.375, y:u*.5-.75*Math.cos(angle)});
  const edges = [[point(-10),point(10),0,true]];
  const fit = dimensionFit({...label,angle}, edges, { x:-3, y:-4, width:6, height:8 })(4);
  assert.ok(fit.dx < 0 && fit.dy > 0 && fit.font < 3);
});

test("model lines and circular edges block enlargement without relocating the source", () => {
  for (const entity of [
    {type:"LINE",startPoint:{x:-2,y:.59},endPoint:{x:2,y:.59}},
    {type:"CIRCLE",center:{x:4,y:0},radius:3},
  ]) assert.equal(dimensionFit(label,dimensionObstacles([entity]))(4),null);
  const ring = dimensionObstacles([{type:"CIRCLE",center:{x:0,y:0},radius:8}]);
  assert.equal(dimensionFit(label, ring)(3).font, 3);
});
