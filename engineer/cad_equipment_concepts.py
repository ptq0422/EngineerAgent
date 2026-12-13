"""Plan rectangular equipment footprints and verify rectilinear maintenance access."""
from hashlib import sha256
from heapq import heappop, heappush
from typing import Annotated, Literal
import math

from pydantic import BaseModel, ConfigDict, Field
from cad_layout_concepts import LayoutChoice
from cad_candidate_ranking import rank

Size = Annotated[int, Field(gt=0, le=1000000)]
Coord = Annotated[int, Field(ge=0, le=1000000)]
Name = Annotated[str, Field(min_length=1, max_length=24, pattern=r"\S")]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Device(Record):
    name: Name
    width: Size
    depth: Size
    service: Size


class Site(Record):
    width: Size
    height: Size
    entry_x: Coord
    entry_width: Size
    aisle: Size
    devices: list[Device] = Field(min_length=1, max_length=12)


class Placement(Record):
    name: Name
    x: Coord
    y: Coord
    face: Literal["north","south","east","west"]


class Option(Record):
    name: Name
    placements: list[Placement] = Field(min_length=1, max_length=12)


class Preference(Record):
    objective: Literal["total","longest","device"]
    device: Name | None = None
    quote: str = Field(min_length=2,max_length=240,pattern=r"\S")


class EquipmentBatch(Record):
    preference: Preference | None = None
    site: Site
    options: list[Option] = Field(min_length=2, max_length=3)


def boxes(device, p):
    x,y,w,d,s = p.x,p.y,device.width,device.depth,device.service
    if p.face in ("east","west"):
        w,d = d,w
    service = {"south": (x,y-s,x+w,y), "north": (x,y+d,x+w,y+d+s),
               "west": (x-s,y,x,y+d), "east": (x+w,y,x+w+s,y+d)}
    return (x,y,x+w,y+d), service[p.face]


def routes(site, obstacles, goals):
    """Move a square envelope. Obstacle sides and terminals form a visibility grid."""
    r = site.aisle/2
    start = (site.entry_x,r)
    forbidden = [(a-r,b-r,c+r,d+r) for a,b,c,d in obstacles]
    xs = sorted({x for x,y in [start,*goals]} | {x for a,b,c,d in forbidden for x in (a,c)})
    ys = sorted({y for x,y in [start,*goals]} | {y for a,b,c,d in forbidden for y in (b,d)})

    def free(x,y):
        return (r <= x <= site.width-r and r <= y <= site.height-r
                and not any(a<x<c and b<y<d for a,b,c,d in forbidden))

    if not free(*start):
        return {}
    source = xs.index(start[0]),ys.index(start[1])
    queue = [(0,source)]
    best, parent = {source:0}, {source:None}
    while queue:
        dist,node = heappop(queue)
        if dist != best[node]:
            continue
        i,j = node
        for u,v in ((i-1,j),(i+1,j),(i,j-1),(i,j+1)):
            if not (0<=u<len(xs) and 0<=v<len(ys)):
                continue
            alt = dist + abs(xs[i]-xs[u]) + abs(ys[j]-ys[v])
            if alt >= best.get((u,v),math.inf):
                continue
            # Consecutive stations cannot contain an obstacle side in their interior.
            if free(xs[u],ys[v]) and free((xs[u]+xs[i])/2,(ys[v]+ys[j])/2):
                best[u,v],parent[u,v] = alt,node
                heappush(queue,(alt,(u,v)))
    result = {}
    for x,y in goals:
        node = xs.index(x),ys.index(y)
        if node not in parent:
            continue
        path = []
        while node is not None:
            path.append((xs[node[0]],ys[node[1]]))
            node = parent[node]
        result[x,y] = [(site.entry_x,0),*reversed(path)]
    return result


def evaluate(site, placements):
    by_name = {p.name:p for p in placements}
    devices = site.devices
    if len(by_name)!=len(placements) or set(by_name)!={d.name for d in devices}:
        return [], ["设备名称需与清单逐一对应"]
    occupied, rows, errors, goals = [], [], [], []
    for device in devices:
        p = by_name[device.name]
        footprint, service = boxes(device,p)
        for label,box in [("设备",footprint),("检修区",service)]:
            a,b,c,d = box
            if min(a,b)<0 or c>site.width or d>site.height:
                errors.append(f"{p.name} {label}越界")
            for name,(l,m,n,o) in occupied:
                if max(l,a)<min(n,c) and max(m,b)<min(o,d):
                    errors.append(f"{p.name} {label}与{name}重叠")
            occupied.append((p.name+label,box))
        if min(device.width,device.service)<site.aisle:
            errors.append(f"{p.name} 检修区容不下通道包络")
        a,b,c,d = service
        goals.append(((a+c)/2,(b+d)/2))
        rows.append(dict(name=p.name,face=p.face,body=list(footprint),service=list(service)))
    if not errors:
        paths = routes(site,[r["body"] for r in rows],goals)
        for goal,row in zip(goals,rows):
            if goal not in paths:
                errors.append(f"入口至{row['name']}检修区不可达")
                continue
            path = paths[goal]
            row.update(path=path,distance=sum(math.dist(a,b) for a,b in zip(path,path[1:])))
    return rows,errors


def assess(report, preference):
    # Compare every individual journey so that a good total cannot hide a longer trip.
    rows = report["candidates"]
    names = [d["name"] for d in report["site"]["devices"]]
    keys = list(range(len(names)))
    scores = [dict(token=r["token"],errors=r["errors"]) for r in rows]
    for r, score in zip(rows,scores):
        if not r["errors"]:
            score.update(enumerate(d["distance"] for d in r["devices"]))
    _, frontier = rank(scores,keys,dict.fromkeys(keys,1))
    for row in rows:
        row["nonDominated"] = row["token"] in frontier
    pool = [r for r in rows if r["nonDominated"]]
    if report["ready"]:
        # Highlight only differences, including trade-offs when no priority was supplied.
        for row in pool:
            advantages = []
            for i, name in enumerate(names):
                values = [r["devices"][i]["distance"] for r in pool]
                if row["devices"][i]["distance"]==min(values)<max(values):
                    advantages.append(name)
            row["shortestFor"] = advantages
    label = "未指定优先目标，逐台比较单程距离"
    if preference:
        obj = preference.objective
        if obj=="device":
            if preference.device not in names:
                raise ValueError("重点设备必须来自本次设备清单。")
            index = names.index(preference.device)
            label = f"优先缩短到{preference.device}的路线"
            metric = lambda row: row["devices"][index]["distance"]
        else:
            if preference.device is not None:
                raise ValueError("仅 device 目标可以指定重点设备。")
            label = "优先缩短各路线合计" if obj=="total" else "优先缩短最远路线"
            metric = lambda row: row[obj]
        report["preference"] = preference.model_dump()
        if pool:
            best = min(map(metric,pool))
            pool = [r for r in pool if metric(r)==best]
    winner = pool[0] if report["ready"] and len(pool)==1 else None
    report["recommended"] = winner["token"] if winner else None
    report["assessment"] = label + ("。推荐"+winner["name"] if winner else
        "。没有唯一推荐，选案时请说明取舍。" if report["ready"] else "。有效方案不足。")
    return report


def compare(site,options,preference=None,*,request_turns=()):
    batch = EquipmentBatch(site=site,options=options,preference=preference)
    pref = batch.preference
    if pref and not any(pref.quote in text for text in request_turns):
        raise ValueError("请引用用户明确偏好的原文，未指定时省略 preference。")
    site = batch.site
    if (site.entry_width < site.aisle or site.entry_width/2>=min(site.entry_x,site.width-site.entry_x)
            or site.height<site.aisle):
        raise ValueError("入口必须在下边界内且宽度足够。")
    for items in (site.devices,batch.options):
        if len({o.name.strip() for o in items})!=len(items):
            raise ValueError("设备名及方案名不能重复。")
    seen, candidates = set(), []
    for option in batch.options:
        rows,errors = evaluate(site,option.placements)
        key = tuple(sorted((p.name,p.x,p.y,p.face) for p in option.placements))
        if key in seen:
            errors.append("设备位置与朝向重复")
        if not errors:
            seen.add(key)
        token = sha256((site.model_dump_json()+option.model_dump_json()+(pref.model_dump_json() if pref else "")).encode()).hexdigest()[:16]
        candidates.append(dict(token=token,name=option.name,devices=rows,errors=errors[:8],
                               longest=None if errors else max(r["distance"] for r in rows),
                               total=None if errors else sum(r["distance"] for r in rows)))
    return assess(dict(site=site.model_dump(),candidates=candidates,ready=len(seen)>=2),pref)


def boundary(site):
    x,w,h,r = site.entry_x,site.width,site.height,site.entry_width/2
    return [[x-r,0],[0,0],[0,h],[w,h],[w,0],[x+r,0]]


def service_line(row):
    a,b,c,d = row["service"]
    pts = [[a,b],[c,b],[c,d],[a,d]]
    i = ["east","north","west","south"].index(row["face"])
    return pts[i:]+pts[:i]


def merge_edges(edges, terminals):
    """Keep branch junctions, discard unnecessary straight-line grid vertices."""
    neighbors = {}
    for p,q in edges:
        neighbors.setdefault(p,set()).add(q)
        neighbors.setdefault(q,set()).add(p)
    for p in sorted(neighbors):
        if p in terminals or len(neighbors[p]) != 2:
            continue
        a,b = neighbors[p]
        if a[0]!=b[0] and a[1]!=b[1]:
            continue
        for start,end in ((a,b),(b,a)):
            neighbors[start].remove(p)
            neighbors[start].add(end)
        del neighbors[p]
    return sorted((p,q) for p,links in neighbors.items() for q in links if p<q)


def select(report, choice):
    choice = LayoutChoice.model_validate(choice)
    if not report or not report["ready"]:
        raise ValueError("需要两份有效且不同的设备布置。")
    row = next((r for r in report["candidates"] if r["token"]==choice.token),None)
    if not row or row["errors"]:
        raise ValueError("设备选案已失效或未通过检查。")
    site = Site(**report["site"])
    features,ops = [],[]
    def add(key,kind,layer,**geometry):
        features.append(dict(id=key,kind=kind,view="site",geometry=dict(layer=layer,**geometry)))
    def text(key,kind,content,x,y,size):
        ops.append(dict(id=key,kind=kind,inputs=dict(view="site"),
                        parameters=dict(content=content,insertion_point=[x,y],height=size)))
    add("boundary","polyline","SITE",points=boundary(site),closed=False)
    size = min(site.width,site.height)/48
    edges = set()
    for i,item in enumerate(row["devices"]):
        a,b,c,d = item["body"]
        add(f"unit{i}","rectangle","EQUIPMENT",origin=[a,b],width=c-a,height=d-b)
        add(f"service{i}","polyline","SERVICE",points=service_line(item),closed=False)
        label = item["name"]
        font = min(size,(c-a)/(len(label)+2),(d-b)/5)
        text(f"code{i}","text",label,(a+c-len(label)*font)/2,(b+d)/2+font*.2,font)
        text(f"size{i}","text",f"{c-a}×{d-b}",(a+c)/2-font*2,(b+d)/2-font*1.4,min(font*.75,(c-a)/10))
        for p,q in zip(item["path"],item["path"][1:]):
            edges.add(tuple(sorted((tuple(p),tuple(q)))))
    for i,(p,q) in enumerate(merge_edges(edges,{tuple(r["path"][-1]) for r in row["devices"]})):
        add(f"path{i}","line","ACCESS",points=[list(p),list(q)])
    for axis,first,last in (("x",1,4),("y",1,2),("x",0,5)):
        ops.append(dict(id=f"span{last}",kind="anchored_dimension",
                        inputs=dict(anchors=[f"boundary:vertex.{first}",f"boundary:vertex.{last}"]),
                        parameters=dict(axis=axis)))
    text("title","view_label",row["name"]+"  ·  设备与检修通道",0,0,size)
    text("legend","technical_note",f"下侧开口为入口   SERVICE 检修区   ACCESS 路径中心线   净宽 {site.aisle} mm",0,0,size)
    plan = dict(unit="mm",views=[dict(id="site",kind="top")],features=features,operations=ops)
    return plan,dict(**report,selected=choice.token,reason=choice.reason)


def access_rule(selection,plan,frame):
    row = next(r for r in selection["candidates"] if r["token"]==selection["selected"])
    return dict(id="site:access",kind="equipment_access_relation",view="site",severity="error",
                expected=dict(site=selection["site"],distances=[d["distance"] for d in row["devices"]],
                              faces=[d["face"] for d in row["devices"]],
                              ids=[f["id"] for f in plan["features"]],frame=frame))


def verify(expected,facts):
    """Independently test the swept rectangles and connectivity of actual DWG lines."""
    frame,site = expected["frame"],Site(**expected["site"])
    def local(point):
        return tuple(round((a-b)/frame["scale"],6) for a,b in zip(point,frame["origin"]))
    def vertices(key,closed):
        entity = facts.get(key,{})
        if entity.get("closed")!=closed or any(entity.get("bulges") or []):
            return []
        return [list(local(p)) for p in entity.get("vertices",[])]
    if vertices("boundary",False)!=boundary(site):
        return False,"场地边界或入口不符"
    placements = []
    for i,device in enumerate(site.devices):
        pts = vertices(f"unit{i}",True)
        if len(pts)!=4:
            return False,f"{device.name} 缺少闭合轮廓"
        a,b = map(min,zip(*pts))
        if not a.is_integer() or not b.is_integer() or min(a,b)<0 or max(a,b)>1000000:
            return False,"设备坐标超出约定范围"
        p = Placement(name=device.name,x=int(a),y=int(b),face=expected["faces"][i])
        _,_,c,d = boxes(device,p)[0]
        if pts!=[[a,b],[c,b],[c,d],[a,d]]:
            return False,f"{device.name} 占地不符"
        placements.append(p)
    rows,errors = evaluate(site,placements)
    if errors:
        return False,errors[0]
    graph = {}
    r = site.aisle/2
    entry = (site.entry_x,0)
    for key in expected["ids"]:
        if not key.startswith("path"):
            continue
        line = facts.get(key,{})
        if not line.get("start") or not line.get("end"):
            return False,"缺少通道中心线"
        p,q = local(line["start"]),local(line["end"])
        if p==q or (p[0]!=q[0] and p[1]!=q[1]):
            return False,"通道方向无效"
        a,b = map(min,zip(p,q))
        c,d = map(max,zip(p,q))
        if a<r or c>site.width-r or d>site.height-r or (b<r and not (a==c==site.entry_x and entry in (p,q))):
            return False,"通道包络越界"
        for row in rows:
            x,y,u,v = row["body"]
            if a-r<u and c+r>x and b-r<v and d+r>y:
                return False,f"路径与 {row['name']} 净距不足"
        graph.setdefault(p,set()).add(q)
        graph.setdefault(q,set()).add(p)
    reached, queue = {entry:0}, [(0,entry)]
    while queue:
        distance,p = heappop(queue)
        if reached[p]!=distance:
            continue
        for q in graph.get(p,()):
            alt = distance + math.dist(p,q)
            if alt < reached.get(q,math.inf):
                reached[q] = alt
                heappush(queue,(alt,q))
    measured = []
    for i,row in enumerate(rows):
        if vertices(f"service{i}",False)!=service_line(row):
            return False,f"{row['name']} 检修区不符"
        a,b,c,d = row["service"]
        goal = ((a+c)/2,(b+d)/2)
        if goal not in reached:
            return False,f"{row['name']} 路径断开"
        measured.append(reached[goal])
    if "distances" in expected:
        if len(expected["distances"])!=len(rows):
            return False,"选案路线数量不符"
        for row,actual,target in zip(rows,measured,expected["distances"]):
            if abs(actual-target)>1e-6 or row["distance"]!=target:
                return False,f"{row['name']} 路线与选案不符，实测 {actual:g} mm，选案 {target:g} mm"
    details = "、".join(f"{row['name']} {d/1000:g} m" for row,d in zip(rows,measured))
    return True,(f"{len(rows)} 台设备及检修区已核对，入口至各检修中心连续，平面净宽 {site.aisle} mm。"
                 f"{details}。合计 {sum(measured)/1000:g} m，最远 {max(measured)/1000:g} m")
