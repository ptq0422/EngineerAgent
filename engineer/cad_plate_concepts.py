"""Compare through-window patterns on a common rectangular mounting interface."""
from hashlib import sha256
from itertools import combinations
import math
from typing import Annotated, Literal
from cad_candidate_ranking import rank
from pydantic import BaseModel, ConfigDict, Field

from cad_layout_concepts import LayoutChoice

Length = Annotated[float, Field(gt=0, le=100000, allow_inf_nan=False)]


class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Window(Spec):
    x: Length
    y: Length
    width: Length
    height: Length

    def contains(self, other):
        return (self.x <= other.x and self.y <= other.y and
                self.x+self.width >= other.x+other.width and self.y+self.height >= other.y+other.height)


class Interface(Spec):
    width: Length
    height: Length
    thickness: Length
    inset_x: Length
    inset_y: Length
    diameter: Length
    min_gap: Length
    passages: list[Window] = Field(min_length=1,max_length=8)

    def centers(self):
        return [(x,y) for y in (self.inset_y,self.height-self.inset_y)
                for x in (self.inset_x,self.width-self.inset_x)]


class Option(Spec):
    name: str = Field(min_length=1,max_length=32,pattern=r"\S")
    windows: list[Window] = Field(min_length=1,max_length=8)


DIRECTIONS = {"volume":1, "windowPerimeter":1, "gap":-1}
LABELS = {"volume":"剩余体积最小", "windowPerimeter":"窗口总周长最短", "gap":"最小净距最大"}


class Optimization(Spec):
    priorities: list[Literal["volume","windowPerimeter","gap"]] = Field(min_length=3,max_length=3)
    step_mm: Length
    steps: int = Field(ge=1,le=12)


class PlateBatch(Spec):
    optimization: Optimization | None = None
    interface: Interface
    options: list[Option] = Field(min_length=2,max_length=3)


def inspect(base, option):
    w,h,d = base.width,base.height,base.diameter
    errors = []
    holes = base.centers()
    gaps = [base.inset_x-d/2,base.inset_y-d/2,w-2*base.inset_x-d,h-2*base.inset_y-d]
    for a in option.windows:
        gaps.extend([a.x,a.y,w-a.x-a.width,h-a.y-a.height])
        for x,y in holes:
            gaps.append(math.hypot(max(a.x-x,0,x-a.x-a.width),max(a.y-y,0,y-a.y-a.height))-d/2)
    for a,b in combinations(option.windows,2):
        gaps.append(math.hypot(max(a.x-b.x-b.width,b.x-a.x-a.width,0),
                               max(a.y-b.y-b.height,b.y-a.y-a.height,0)))
    if min(gaps) < base.min_gap:
        errors.append("孔、窗或板边间净距不足")
    if not all(any(win.contains(p) for win in option.windows) for p in base.passages):
        errors.append("必要通道被遮挡")
    area = sum(win.width*win.height for win in option.windows)
    return dict(name=option.name, windows=[r.model_dump() for r in option.windows], errors=errors,
                gap=min(gaps), openArea=area, windowPerimeter=sum(2*(r.width+r.height) for r in option.windows),
                volume=(w*h-math.pi*d*d-area)*base.thickness/1000 if not errors else None)


def _optimize(base, option, original, policy):
    # Preserve window count, centers and symmetry. Both axes include zero change.
    valid = []
    for i in range(-policy.steps,policy.steps+1):
        for j in range(-policy.steps,policy.steps+1):
            dx,dy = i*policy.step_mm,j*policy.step_mm
            if any(w.x<=dx or w.y<=dy or w.width<=-2*dx or w.height<=-2*dy
                   or w.x+w.width+dx>=base.width or w.y+w.height+dy>=base.height for w in option.windows):
                continue
            adjusted = Option(name=option.name,windows=[
                Window(x=w.x-dx,y=w.y-dy,width=w.width+2*dx,height=w.height+2*dy)
                for w in option.windows])
            row = inspect(base,adjusted)
            if not row["errors"]:
                score = tuple(row[k]*DIRECTIONS[k] for k in policy.priorities)
                valid.append((score,abs(i)+abs(j),i,j,row))
    _,_,i,j,best = min(valid,key=lambda item:item[:4])
    best.update(before=original,delta=[i*policy.step_mm,j*policy.step_mm],feasible=len(valid),
                tried=(2*policy.steps+1)**2)
    return best


def compare(interface,options,optimization=None):
    spec = PlateBatch(interface=interface,options=options,optimization=optimization)
    policy = spec.optimization
    if len(set(o.name.strip() for o in spec.options)) != len(spec.options):
        raise ValueError("方案名称重复。")
    seen, rows = set(), []
    for option in spec.options:
        row = inspect(spec.interface,option)
        if policy and not row["errors"]:
            row = _optimize(spec.interface,option,row,policy)
        signature = tuple(sorted((w["x"],w["y"],w["width"],w["height"]) for w in row["windows"]))
        if signature in seen:
            row["errors"].append("开窗几何重复")
        if not row["errors"]:
            seen.add(signature)
        row["token"] = sha256((spec.interface.model_dump_json()+option.model_dump_json()+(policy.model_dump_json() if policy else "")).encode()).hexdigest()[:16]
        rows.append(row)
    report = dict(interface=spec.interface.model_dump(),candidates=rows,ready=len(seen)>=2)
    if policy:
        winner,frontier = rank(rows,policy.priorities,DIRECTIONS)
        for row in rows:
            row["nonDominated"] = row["token"] in frontier
        report.update(optimization=policy.model_dump(),recommended=winner,
                      order=[LABELS[k] for k in policy.priorities])
    return report


def select(report,choice):
    choice = LayoutChoice.model_validate(choice)
    if not report or not report["ready"]:
        raise ValueError("请先提交至少两个不同且满足接口约束的开窗方案。")
    row = next((r for r in report["candidates"] if r["token"]==choice.token),None)
    if not row or row["errors"]:
        raise ValueError("所选方案失效或未通过检查。")
    return drawing(Interface(**report["interface"]),row),dict(**report,selected=choice.token,reason=choice.reason)


def drawing(base,row):
    w,h = base.width,base.height
    station = base.passages[0].y+base.passages[0].height/2
    features = [dict(id="plate",kind="rectangle",view="front",geometry=dict(width=w,height=h)),
                dict(id="mount",kind="hole_pattern",view="front",
                     geometry=dict(diameter=base.diameter,centers=[list(c) for c in base.centers()])),
                dict(id="bore",kind="circle",view="detail",geometry=dict(center=[0,0],radius_from="mount_1"))]
    refs = ["mount"]
    notes = [dict(id="axes",kind="centerline",inputs=dict(feature_refs=["mount"])),
             dict(id="detail_axes",kind="centerline",inputs=dict(feature_refs=["bore"])),
             dict(id="diameter",kind="hole_diameter_dimension",inputs=dict(feature_refs=["bore"])),
             dict(id="detail_name",kind="view_label",inputs=dict(view="detail"),
                  parameters=dict(content="安装孔  3:1",height=2.5,insertion_point=[0,-base.diameter]))]
    def dim(key,a,b,axis):
        notes.append(dict(id=key,kind="anchored_dimension",inputs=dict(anchors=[a,b]),parameters=dict(axis=axis)))
    for axis,end,neighbor in [("x",1,2),("y",3,3)]:
        dim("outer_"+axis,"plate:vertex.0",f"plate:vertex.{end}",axis)
        dim("pitch_"+axis,"mount_1:center",f"mount_{neighbor}:center",axis)
        dim("inset_"+axis,"plate:vertex.0","mount_1:center",axis)
    for i,win in enumerate(row["windows"]):
        key = f"window{i}"
        refs.append(key)
        features.append(dict(id=key,kind="rectangle",view="front",geometry=dict(
            origin=[win["x"],win["y"]],width=win["width"],height=win["height"])))
        for axis,end in [("x",1),("y",3)]:
            dim(key+axis,key+":vertex.0",f"{key}:vertex.{end}",axis)
            dim(key+"offset"+axis,"plate:vertex.0",key+":vertex.0",axis)
    return dict(unit="mm",presentation=dict(title=row["name"],technical_notes=[
                f"4 个安装通孔  Ø{base.diameter:g}   板厚 {base.thickness:g} mm",
                "矩形窗口贯通。概念方案，未校核强度。"]),
        views=[dict(id="front",kind="front",name="主视图"),
               dict(id="top",kind="top",parent_view="front",name="边视图"),
               dict(id="section",kind="section",parent_view="front",section=dict(
                   label="A-A",cutting_line=[[0,station],[w,station]],viewing_direction="up")),
               dict(id="detail",kind="detail",parent_view="front",scale=3)],
        features=features,annotations=notes,
        operations=[dict(id="edge",kind="plate_edge_view",inputs=dict(view="top",outline="plate",feature_refs=refs),
                         parameters=dict(thickness=base.thickness)),
                    dict(id="cut",kind="plate_section_view",inputs=dict(view="section",source="edge"))],
        hole_patterns=[dict(id="grid",outline="plate",holes=["mount"],count=4,
                            pitch_x=w-2*base.inset_x,pitch_y=h-2*base.inset_y)])


def metrics_rule(selection,frames):
    row = next(item for item in selection["candidates"] if item["token"]==selection["selected"])
    ids = ["plate","edge.outline",*(f"mount_{i}" for i in range(1,5)),
           *(f"window{i}" for i in range(len(row["windows"])))]
    return dict(id="plate:metrics",kind="plate_metrics_relation",severity="error",view="front",
                expected=dict(ids=ids,interface=selection["interface"],windows=row["windows"],
                              frames={k:frames[k] for k in ("front","top")}))


def verify_metrics(expected,facts):
    """Rebuild the interface and voids from view-local DWG measurements."""
    def local(pt,view):
        f=expected["frames"][view]
        return tuple(round((x-y)/f["scale"],6) for x,y in zip(pt,f["origin"]))

    def box(key,view="front"):
        shape=facts.get(key,{})
        pts=[local(p,view) for p in shape.get("vertices",[])]
        if len(pts)!=4 or not shape.get("closed") or any(shape.get("bulges") or []):
            raise ValueError(f"{key} 缺少闭合矩形")
        a,b=map(min,zip(*pts))
        c,d=map(max,zip(*pts))
        if (set(pts)!={(a,b),(a,d),(c,b),(c,d)} or c<=a or d<=b or
                any(x!=u and y!=v for (x,y),(u,v) in zip(pts,pts[1:]+pts[:1]))):
            raise ValueError(f"{key} 外形有变化")
        return a,b,round(c-a,6),round(d-b,6)

    def check(actual,target,key):
        if len(actual)!=len(target) or any(not math.isfinite(a) or abs(a-b)>1e-6 for a,b in zip(actual,target)):
            raise ValueError(f"{key} 实测尺寸与选案不一致")

    try:
        base=Interface(**expected["interface"])
        x,y,w,h=box("plate")
        check([x,y,w,h],[0,0,base.width,base.height],"plate")
        x,y,width,t=box("edge.outline","top")
        check([x,y,width,t],[0,0,w,base.thickness],"edge.outline")
        for i,center in enumerate(base.centers(),1):
            hole=facts[f"mount_{i}"]
            check(local(hole["center"],"front"),center,f"mount_{i}")
            check([2*hole["radius"]/expected["frames"]["front"]["scale"]],[base.diameter],f"mount_{i}")
        windows=[]
        for i,target in enumerate(expected["windows"]):
            values=box(f"window{i}")
            check(values,[target[k] for k in ("x","y","width","height")],f"window{i}")
            windows.append(Window(**dict(zip(("x","y","width","height"),values))))
        measured=inspect(base.model_copy(update=dict(width=w,height=h,thickness=t)),
                         Option(name="回读",windows=windows))
        if measured["errors"]:
            return False,"、".join(measured["errors"])
        return True,(f"四孔接口和通道通过，最小净距 {measured['gap']:g} mm，"
                     f"窗口总周长 {measured['windowPerimeter']:g} mm，折算剩余体积 {measured['volume']:.2f} cm³")
    except (ValueError,KeyError,TypeError) as exc:
        return False,f"安装板复核失败，{exc}"
