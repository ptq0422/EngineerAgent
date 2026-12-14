"""Refine a rectangular partition with a common entrance and transit policy."""
from collections import defaultdict
from typing import Annotated
import math

from pydantic import BaseModel, ConfigDict, Field

Size = Annotated[int, Field(gt=0,le=100000)]
Room = Annotated[str, Field(min_length=1,max_length=20)]


class Refinement(BaseModel):
    model_config = ConfigDict(extra="forbid",strict=True)
    entry: Room
    transit: list[Room] = Field(max_length=32)
    windows: list[Room] = Field(max_length=32)
    thickness: Size
    door_width: Size
    window_width: Size


def boundaries(layout):
    """Split each wall at room junctions. Axis 0 runs east, axis 1 north."""
    lines = defaultdict(list)
    for z in layout.zones:
        for x in (z.x,z.x+z.width):
            lines[1,x].append((z.y,z.y+z.height,z.name))
        for y in (z.y,z.y+z.height):
            lines[0,y].append((z.x,z.x+z.width,z.name))
    walls = []
    for (axis,pos),spans in sorted(lines.items()):
        cuts = sorted({v for a,b,_ in spans for v in (a,b)})
        for a,b in zip(cuts,cuts[1:]):
            owners = sorted(name for l,h,name in spans if l<=a and b<=h)
            if owners:
                walls.append(dict(axis=axis,pos=pos,start=a,end=b,rooms=owners))
    return walls


def tree(walls,spec,rooms,optimize):
    """Compare longest available common wall first with shortest permitted door paths."""
    reached = {spec.entry:0}
    doors = []
    public = set(spec.transit+[spec.entry])
    while len(reached)<len(rooms):
        choices = []
        for i,wall in enumerate(walls):
            if len(wall["rooms"])!=2:
                continue
            a,b = wall["rooms"]
            if b in reached:
                a,b = b,a
            span = wall["end"]-wall["start"]
            if (a not in reached or b in reached or (optimize and a not in public)
                    or span<spec.door_width+3*spec.thickness):
                continue
            choices.append((reached[a] if optimize else 0,-span,i,a,b))
        if not choices:
            break
        _,_,i,a,b = min(choices)
        reached[b] = reached[a]+1
        doors.append(dict(wall=i,source=a,target=b))
    return dict(doors=doors,unreachable=sorted(rooms-reached.keys()),
                through=sorted({d["source"] for d in doors}-public),depth=reached,
                total=sum(reached.values()),worst=max(reached.values()))


def refine(layout,spec):
    rooms = {z.name for z in layout.zones}
    unknown = set([spec.entry,*spec.transit,*spec.windows])-rooms
    if unknown:
        raise ValueError("缺少指定空间 " + "、".join(sorted(unknown)))
    if any(min(z.width,z.height)<=spec.door_width+2*spec.thickness for z in layout.zones):
        raise ValueError("存在无法保证门扇展开空间的狭窄分区")
    walls = boundaries(layout)
    before,after = [tree(walls,spec,rooms,opt) for opt in (False,True)]
    if after["unreachable"]:
        raise ValueError("限制穿行后无法到达 " + "、".join(after["unreachable"]))
    openings = []
    for name in [spec.entry,*dict.fromkeys(spec.windows)]:
        entry = not openings
        width = spec.door_width if entry else spec.window_width
        choices = [(wall["end"]-wall["start"],i) for i,wall in enumerate(walls)
                   if wall["rooms"]==[name] and wall["end"]-wall["start"]>=width+3*spec.thickness
                   and not any(o["wall"]==i for o in openings)]
        if not choices:
            raise ValueError(f"{name} 缺少足够长的外墙开口位置")
        # Prefer a south entrance, otherwise use the longest free exterior wall.
        _,i = max(choices,key=lambda pair:(entry and walls[pair[1]]["axis"]==0
                                           and walls[pair[1]]["pos"]==0,pair[0]))
        openings.append(dict(wall=i,kind="door" if entry else "window",target=name,width=width))
    openings.extend(dict(**door,kind="door",width=spec.door_width) for door in after["doors"])
    for i,o in enumerate(openings):
        wall = walls[o["wall"]]
        o.update(id=f"opening{i}",center=(wall["start"]+wall["end"])/2)
    return dict(before=before,after=after,walls=walls,openings=openings)


def point(axis,station,pos):
    return [station,pos] if not axis else [pos,station]


def place_labels(layout, detail, ops, thickness):
    """Each room has one inward door. Reserve its entire swept square."""
    from cad_presentation import _label_size
    doors = {o["target"]:o for o in detail["openings"] if o["kind"]=="door"}
    params = {op["id"]:op["parameters"] for op in ops}
    for i,z in enumerate(layout.zones):
        door = doors[z.name]
        wall = detail["walls"][door["wall"]]
        x,y,r,u = z.x+thickness,z.y+thickness,z.x+z.width-thickness,z.y+z.height-thickness
        a,b = door["center"]-door["width"]/2,door["center"]+door["width"]/2
        d = door["width"]
        if wall["axis"]:
            options = [(x,y,r,a),(x,b,r,u),(x+d,y,r,u) if wall["pos"]==z.x else (x,y,r-d,u)]
        else:
            options = [(x,y,a,u),(b,y,r,u),(x,y+d,r,u) if wall["pos"]==z.y else (x,y,r,u-d)]
        name,area = params[f"name{i}"],params[f"area{i}"]
        widths = [_label_size(p["content"],s)[0] for p,s in ((name,1),(area,.8))]
        def score(rect):
            left,low,right,high = rect
            size = min(min(layout.width,layout.height)/48,(right-left)/(max(widths)+2),(high-low)/4)
            return size,(right-left)*(high-low)
        rect = max(options,key=score)
        left,low,right,high = rect
        size = score(rect)[0]
        if size<=0:
            raise ValueError(f"{z.name} 无法避开门扇标注")
        for p,width,scale,dy in ((name,widths[0],1,.2),(area,widths[1],.8,-1.2)):
            p.update(height=size*scale,insertion_point=[(left+right-width*size)/2,(low+high)/2+dy*size])


def drawing(layout,selection):
    from cad_layout_concepts import drawing as zoning
    draft = zoning(layout)
    detail = chosen(selection)
    t = selection["refinement"]["thickness"]
    w,h = layout.width,layout.height
    features = draft["features"] = []
    def add(key,kind,**geometry):
        features.append(dict(id=key,kind=kind,view="layout",geometry=geometry))
    regions = {}
    for i,z in enumerate(layout.zones):
        x,y,r,u = z.x,z.y,z.x+z.width,z.y+z.height
        regions[z.name] = f"room{i}"
        add(f"room{i}","region",points=[[x,y],[r,y],[r,u],[x,u]])
    starts = {}
    for i,wall in enumerate(detail["walls"]):
        axis,pos,a,b = [wall[k] for k in ("axis","pos","start","end")]
        outer = len(wall["rooms"])==1
        if outer:
            pos += t/2 if pos==0 else -t/2
        if axis or not outer:
            if a==0:
                a+=t
            if b==(h if axis else w):
                b-=t
        if b<=a:
            raise ValueError("墙段短于端部收口")
        starts[i]=a
        add(f"wall{i}","wall",points=[point(axis,s,pos) for s in (a,b)],thickness=t)
    for o in detail["openings"]:
        i = o["wall"]
        args = dict(wall=f"wall{i}",offset=o["center"]-starts[i]-o["width"]/2,width=o["width"],dimension=False)
        if o["kind"]=="door":
            args.update(hinge="start",opens_into=regions[o["target"]])
        add(o["id"],o["kind"]+"_opening",**args)
    ops = draft["operations"]
    place_labels(layout,detail,ops,t)
    south = [i for i,x in enumerate(detail["walls"]) if not x["axis"] and x["pos"]==0]
    north = [i for i,x in enumerate(detail["walls"]) if not x["axis"] and x["pos"]==h]
    for op in ops:
        key = op["id"]
        if key=="heading":
            op["parameters"]["content"]=f"{layout.name}  |  门窗方案  ·  外轮廓 {w*h/1e6:g} m²"
        if key=="legend":
            op["parameters"]["content"]=f"墙厚 {t} mm   门洞 {selection['refinement']['door_width']} mm   房间标注为分区面积，非净面积。"
        if key in ("spanx","spany"):
            op["inputs"].update(view="layout",anchors=[f"wall{south[0]}.start_cap:start",
                f"wall{south[-1]}.end_cap:start" if key=="spanx" else f"wall{north[0]}.start_cap:end"])
    return draft


def chosen(selection):
    return next(r["detail"] for r in selection["candidates"] if r["token"]==selection["selected"])


def rule(selection,frame):
    detail = chosen(selection)
    ids = [o["id"]+suffix for o in detail["openings"] for suffix in (".start_jamb",".end_jamb")]
    outside = [f"wall{i}.{cap}" for i,w in enumerate(detail["walls"])
               if len(w["rooms"])==1 for cap in ("start_cap","end_cap")]
    return dict(id="layout:access",kind="room_access_relation",severity="error",view="layout",
                expected=dict(ids=ids+outside,outer=outside,frame=frame,target=selection["target"],
                              walls=detail["walls"],openings=detail["openings"],spec=selection["refinement"]))


def verify(expected,facts):
    """Reconstruct room links from jamb stations in the saved drawing."""
    frame = expected["frame"]
    def ends(key):
        item = facts[key]
        return [[(p[i]-frame["origin"][i])/frame["scale"] for i in (0,1)]
                for p in (item["start"],item["end"])]
    if any(not {"start","end"}<=facts.get(key,{}).keys() for key in expected["ids"]):
        return False,"缺少墙端或门窗洞边线"
    xs,ys = zip(*(p for key in expected["outer"] for p in ends(key)))
    area = (max(xs)-min(xs))*(max(ys)-min(ys))/1e6
    if not math.isclose(area,expected["target"],abs_tol=1e-7,rel_tol=0):
        return False,"外轮廓面积不符"
    spec = expected["spec"]
    t = spec["thickness"]
    graph = defaultdict(set)
    windows,entry = set(),set()
    for o in expected["openings"]:
        wall = expected["walls"][o["wall"]]
        axis,pos = wall["axis"],wall["pos"]
        if len(wall["rooms"])==1:
            pos += t/2 if pos==0 else -t/2
        for suffix,sign in ((".start_jamb",-1),(".end_jamb",1)):
            a,b = ends(o["id"]+suffix)
            station = o["center"]+sign*o["width"]/2
            if (max(abs(p[axis]-station) for p in (a,b))>1e-6 or
                    abs((a[1-axis]+b[1-axis])/2-pos)>1e-6 or abs(math.dist(a,b)-t)>1e-6 or
                    not wall["start"]<station<wall["end"]):
                return False,f"{o['id']} 洞口位置或宽度不符"
        if len(wall["rooms"])==1:
            (windows if o["kind"]=="window" else entry).update(wall["rooms"])
        elif o["kind"]=="door":
            a,b=wall["rooms"]
            graph[a].add(b)
            graph[b].add(a)
    if entry!={spec["entry"]} or windows!=set(spec["windows"]):
        return False,"入口或指定外窗缺失"
    reached,front = set(entry),list(entry)
    public = entry.union(spec["transit"])
    while front:
        name = front.pop()
        for neighbor in graph[name]-reached:
            reached.add(neighbor)
            if neighbor in public:
                front.append(neighbor)
    if reached!={name for w in expected["walls"] for name in w["rooms"]}:
        return False,"存在无法通过公共空间到达的房间"
    return True,f"外轮廓 {area:g} m²，入口连通 {len(reached)} 个分区，{len(windows)} 个分区有指定外窗"
