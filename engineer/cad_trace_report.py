"""Offline, script-free CAD evidence report."""
from html import escape

from cad_revision_checks import revision_summary
from cad_request_evidence import assess_request
from cad_request_trace import trace_rows


def _text(value):
    return escape(str(value if value is not None else "未记录"))


def _opening_symbols(row, spec):
    detail = row["detail"]
    layout = row["layout"]
    height = layout["height"]
    t = spec["thickness"]
    rooms = {z["name"]:z for z in layout["zones"]}
    parts = []
    for o in detail["openings"]:
        wall = detail["walls"][o["wall"]]
        axis,pos = wall["axis"],wall["pos"]
        if len(wall["rooms"])==1:
            pos += t/2 if pos==0 else -t/2
        d = o["width"]
        start = o["center"]-d/2
        x,y = (pos,height-start) if axis else (start,height-pos)
        room = rooms[o["target"]]
        sign = 1 if (room["x"]+room["width"]/2 if axis else room["y"]+room["height"]/2)>pos else -1
        parts.append(f'<g transform="translate({x} {y}) rotate({-90 if axis else 0}) scale(1 {sign if axis else -sign})">')
        parts.append(f'<path d="M0 0 H{d}" stroke="white" stroke-width="{2*t}"/>')
        if o["kind"]=="door":
            parts.append(f'<path d="M0 0 V{d} A{d} {d} 0 0 0 {d} 0" fill="none" stroke="#964b15" stroke-width="44"/>')
        else:
            parts.append(f'<path d="M0 -50 H{d} M0 50 H{d}" stroke="#007a99" stroke-width="48"/>')
        parts.append("</g>")
    return "".join(parts)


def _concepts(report, historical):
    title = "原稿分区比较" if historical else "候选分区比较"
    spec = report.get("refinement")
    description = ("棕色为门扇，蓝色为窗。按从入口房间出发的室内过门数比较，未验证家具和通道净宽。"
                   if spec else "示意按候选坐标绘制，未扣墙厚。相邻分区未验证通行。")
    parts = [f"<h3>{title} · 外轮廓目标 {_text(report['target'])} m²</h3>",
             f"<p>{description}</p><div class='concepts'>"]
    for row in report["candidates"]:
        selected = row["token"] == report["selected"]
        parts.append(f"<div><strong>{_text(row['name'])}{' · 已选' if selected else ''}</strong>")
        if row["errors"]:
            parts.append(f"<p class='failed'>{_text('、'.join(row['errors']))}</p></div>")
            continue
        layout = row["layout"]
        w,h = layout["width"],layout["height"]
        parts.append(f'<svg width="100%" viewBox="0 0 {w} {h}" role="img" aria-label="{_text(row["name"])}">')
        if spec:
            from cad_layout_concepts import Layout
            from cad_layout_refinement import drawing
            ops = drawing(Layout.model_validate(layout),dict(report,selected=row["token"]))["operations"]
            labels = {op["id"]:op["parameters"] for op in ops}
        for i,z in enumerate(layout["zones"]):
            x,y,a,b = z["x"],h-z["y"]-z["height"],z["width"],z["height"]
            color = ("#d7ede5","#e3ebf6","#f1e6d0","#e8e3f1")[i%4]
            size = min(w/31,b/4,a/(len(z["name"])+1),a/5)
            parts.append(f'<rect x="{x}" y="{y}" width="{a}" height="{b}" fill="{color}" stroke="#36586a" stroke-width="{w/500}"/>')
            if spec:
                for k in (f"name{i}",f"area{i}"):
                    p = labels[k]
                    lx,ly = p["insertion_point"]
                    parts.append(f'<text x="{lx}" y="{h-ly}" fill="#18384a" style="font-size:{p["height"]}px">{_text(p["content"])}</text>')
                continue
            for offset,text in ((-.2,z["name"]),(1.1,f"{a*b/1e6:g} m²")):
                parts.append(f'<text x="{x+a/2}" y="{y+b/2+offset*size}" text-anchor="middle" fill="#18384a" font-size="{size}" style="font-size:{size}px">{_text(text)}</text>')
        if spec:
            detail = row["detail"]
            parts.append(_opening_symbols(row,spec))
        parts.append(f"</svg><p>外周长 {_text(row['perimeter'])} m · 内部分隔线 {_text(row['partitionLength'])} m</p>")
        if spec:
            before,after = detail["before"],detail["after"]
            through = "、".join(before["through"]) or "无"
            parts.append(f"<p>原需借道的非公共空间 · {_text(through)}<br>优化后借道 · 无<br>"
                         f"最远过门数 {before['worst']} → {after['worst']}　合计 {before['total']} → {after['total']}</p>")
            links = "、".join(f"{d['source']} → {d['target']}" for d in after["doors"])
            parts.append(f"<p>入户至 {_text(spec['entry'])} · {_text(links)}</p>")
            if row["token"]==report.get("recommended"):
                parts.append("<strong>按过门数与分隔线长度排序推荐</strong>")
        parts.append("</div>")
    parts.append(f"</div><p>选择理由 · {_text(report['reason'])}</p>")
    return "".join(parts)


def _plates(report, historical):
    base = report["interface"]
    w,h = base["width"],base["height"]
    title = "原稿开窗方案" if historical else "安装板开窗方案"
    parts = [f"<h3>{title} · {w:g} × {h:g} × {base['thickness']:g} mm</h3>",
             "<p>虚线表示需要留空的通道。净距按平面几何计算，体积按理想贯通开口计算，未校核强度。</p><div class='concepts'>"]
    if policy := report.get("optimization"):
        parts.insert(1,f"<p>依次比较 · {_text(' → '.join(report['order']))}。窗口中心固定，横纵每边步长 {policy['step_mm']:g} mm，最多 {policy['steps']} 步。橙线为原窗口。</p>")
    for row in report["candidates"]:
        selected = not row["errors"] and report["selected"] == row["token"]
        parts.append(f"<div><strong>{_text(row['name'])}{' · 已选' if selected else ''}</strong>")
        if row["errors"]:
            parts.append(f"<p>{_text('、'.join(row['errors']))}</p></div>")
            continue
        parts.append(f'<svg width="100%" viewBox="0 0 {w} {h}" stroke="#264d63" stroke-width="{w/250}"><rect width="{w}" height="{h}" fill="#d6e4ea"/>')
        for x in (base["inset_x"],w-base["inset_x"]):
            for y in (base["inset_y"],h-base["inset_y"]):
                parts.append(f'<circle cx="{x}" cy="{y}" r="{base["diameter"]/2}" fill="white"/>')
        for items, style in [(row["windows"],'fill="white"'),(base["passages"],'fill="none" stroke="#19846a" stroke-dasharray="4 3"')]:
            for win in items:
                parts.append(f'<rect x="{win["x"]}" y="{h-win["y"]-win["height"]}" width="{win["width"]}" height="{win["height"]}" {style}/>')
        if original := row.get("before"):
            for win in original["windows"]:
                parts.append(f'<rect x="{win["x"]}" y="{h-win["y"]-win["height"]}" width="{win["width"]}" height="{win["height"]}" fill="none" stroke="#c06622" stroke-dasharray="2 2"/>')
            parts.append("</svg>")
            if report.get("recommended")==row["token"]:
                parts.append("<strong>按本轮目标推荐</strong>")
            parts.append(f'<p>满足约束 {row["feasible"]} / {row["tried"]} 组<br>'
                         f'最小净距 {original["gap"]:g} → {row["gap"]:g} mm<br>'
                         f'窗口总周长 {original["windowPerimeter"]:g} → {row["windowPerimeter"]:g} mm<br>'
                         f'剩余体积 {original["volume"]:.2f} → {row["volume"]:.2f} cm³</p></div>')
        else:
            parts.append(f'</svg><p>最小净距 {row["gap"]:g} mm · 开窗面积 {row["openArea"]:g} mm²<br>窗口总周长 {row["windowPerimeter"]:g} mm · 剩余体积 {row["volume"]:.2f} cm³</p></div>')
    parts.append(f"</div><p>选择理由 · {_text(report['reason'])}</p>")
    return "".join(parts)


def _equipment(report, historical):
    site = report["site"]
    w,h = site["width"],site["height"]
    title = "原稿设备布置" if historical else "检修通道方案对照"
    x,r = site["entry_x"],site["entry_width"]/2
    parts = [f"<h3>{title} · {w/1000:g} × {h/1000:g} m</h3>",
             f"<p>深蓝为设备，浅绿为检修区，橙线为入口至各检修中心的路线。浅橙带宽 {site['aisle']} mm。</p>",
             "<div class='concepts'>"]
    if report.get("assessment"):
        parts.insert(-1,f"<p>{_text(report['assessment'])}</p>")
    if pref := report.get("preference"):
        parts.insert(-1,f"<p>偏好原文 · {_text(pref['quote'])}</p>")
    for row in report["candidates"]:
        selected = not row["errors"] and row["token"] == report["selected"]
        parts.append(f"<div><strong>{_text(row['name'])}{' · 已选' if selected else ''}</strong>")
        if row["errors"]:
            parts.append(f"<p>{_text('、'.join(row['errors']))}</p></div>")
            continue
        parts.append(f'<svg width="100%" viewBox="-100 -100 {w+200} {h+900}" role="img" aria-label="{_text(row["name"])}">')
        parts.append(f'<path d="M{x-r} {h} H0 V0 H{w} V{h} H{x+r}" fill="#f3f7fa" stroke="#274657" stroke-width="{w/220}"/>')
        for item in row["devices"]:
            for key,color in (("service","#b1dfce"),("body","#1f4358")):
                a,b,c,d = item[key]
                parts.append(f'<rect x="{a}" y="{h-d}" width="{c-a}" height="{d-b}" fill="{color}" />')
            size = min(w/34,(c-a)/(len(item["name"])+1),(d-b)*.5)
            parts.append(f'<text x="{(a+c)/2}" y="{h-(b+d)/2+size*.33}" text-anchor="middle" fill="white" style="font-size:{size}px">{_text(item["name"])}</text>')
        for width,color in ((site["aisle"],"#f3cc9866"),(w/145,"#b95519")):
            for item in row["devices"]:
                coords = " ".join(f"{u},{h-v}" for u,v in item["path"])
                parts.append(f'<polyline points="{coords}" fill="none" stroke="{color}" stroke-width="{width}" />')
                if color=="#b95519":
                    u,v=item["path"][-1]
                    parts.append(f'<circle cx="{u}" cy="{h-v}" r="{w/85}" fill="{color}" />')
        parts.append(f'<text x="{x}" y="{h+510}" text-anchor="middle" fill="#994018" style="font-size:{w/34}px">入口</text></svg>')
        if row.get("shortestFor"):
            parts.append("<p>路线最短的设备 · "+_text("、".join(row["shortestFor"]))+"</p>")
        parts.append(f"<p>最远 {row['longest']/1000:g} m · 各路线合计 {row['total']/1000:g} m</p>")
        parts.append("<p>"+" · ".join(f"{_text(d['name'])} {d['distance']/1000:g} m" for d in row["devices"])+"</p></div>")
    parts.append(f"</div><p>选择理由 · {_text(report['reason'])}</p>")
    parts.append("<small>各路线均从入口起算，共用路段分别计入。假定检修区空闲可通行，按正方形包络做二维检查。</small>")
    return "".join(parts)


def task_section(task, current):
    plan = task["plan"]
    result = task.get("result") or {}
    trace = plan.get("requestTrace")
    handles = dict(result.get("geometryHandles", []))
    criteria = {row["id"]: row for row in plan.get("coverage", [])}
    rows = list(trace_rows(task))
    labels = {"request": "原始要求", "document": "资料要求", "model": "模型关联", "manual": "人工核对"}
    title = _text(plan.get("outputTitle") or task["id"])
    parts = [f"<section><h2>{title}</h2>"]
    if current:
        state = {"passed": "通过", "failed": "未通过", "unavailable": "无法复核"}[current[0]]
        parts.append(f'<p class="{current[0]}">当前 DWG · {state}　{_text(current[1])}</p>')
    for comparison in ("layoutComparison", "plateComparison", "equipmentComparison"):
        report = plan.get(comparison) or {}
        if search := report.get("swapSearch"):
            parts.append(f"<h3>重点设备换位搜索 · {_text(search['target'])}</h3>"
                         f"<p>尝试 {search['tried']} 次，几何可行 {search['feasible']} 次。"
                         f"最佳单程 {search['before']/1000:g} → {search['after']/1000:g} m。</p>")
            if search.get("generated"):
                parts.append(f"<p>从{_text(search['source'])}出发，与{_text(search['other'])}交换位置。"
                             "两份初案均保留。优化范围仅限单次换位。</p>")
        if review := report.get("requestReview"):
            parts.append("<h3>原方案选案前核对</h3><p>" + _text(review["guidance"]) + "</p>")
            for check in review["checks"]:
                parts.append("<strong>" + _text(check["source"]) + "</strong><ul>")
                for row in check["results"]:
                    state = "满足" if row["passed"] else "不满足"
                    parts.append(f"<li>{_text(row['name'])} · {state} · {_text(row['detail'])}</li>")
                parts.append("</ul>")
    if report := plan.get("equipmentComparison"):
        parts.append(_equipment(report,bool(plan.get("revisionBase"))))
        for check in result.get("requirements") or []:
            if check["kind"]=="equipment_access_relation":
                parts.append(f"<p>保存时复核 · {_text(check.get('actual'))}</p>")
    if report := plan.get("plateComparison"):
        parts.append(_plates(report, bool(plan.get("revisionBase"))))
        for check in result.get("requirements") or []:
            if check["kind"]=="plate_metrics_relation":
                parts.append(f"<p>保存时复核 · {_text(check.get('actual'))}</p>")
    if report := plan.get("layoutComparison"):
        parts.append(_concepts(report, bool(plan.get("revisionBase"))))
        for check in result.get("requirements") or []:
            if check["kind"] in {"outline_area_relation","room_access_relation"}:
                parts.append(f"<p>保存时复核 · {_text(check.get('actual'))}</p>")
    if basis := plan.get("designBasis"):
        title_basis = "原始方案依据（不代表本次修订值）" if plan.get("revisionBase") is not None else "方案依据"
        parts.append(f"<h3>{title_basis}</h3>")
        if basis["grant"]:
            parts.append(f"<p>整体设计授权 · {_text(basis['grant'])}</p>")
        for assumption in basis["assumptions"]:
            parts.append(f"<p>方案假设 · {_text(assumption)}</p>")
        for row in basis["inputs"]:
            refs = "、".join(filter(None, [row["parameter"], *row["clauses"]]))
            parts.append(f"<p>{_text(row['object'])} · {_text(row['label'])} {_text(row['value'])} · "
                         f"{_text(row['origin'])} {_text(refs)}</p>")
    if parameters := plan.get("drawingParameters"):
        parts.append("<h3>资料参数与取值依据</h3><ul>")
        for fact in parameters:
            value = f"{fact['value']} {fact['unit']}" if fact.get("value") is not None else "无采用值"
            parts.append(f"<li>{_text(fact['label'])} · {_text(value)} · "
                         f"{_text(fact.get('originLabel') or fact.get('status'))} {_text(fact.get('reason', ''))}</li>")
        parts.append("</ul>")
    if plan.get("semanticReview") and not plan.get("revisionBase"):
        names = {"width":"宽度", "height":"高度", "thickness":"厚度", "grid":"孔阵列",
                 "entry":"入户首达", "route":"检修路线最短", "compare":"方案数量"}
        original = {r["id"]:r["text"] for r in plan["requestContract"]["requests"][0]["clauses"]}
        parts.append("<h3>语义候选核对</h3><p>已绑定表示生成了验收规则。保存实测结果见逐条需求核对。</p><ul>")
        for item in plan["semanticReview"]:
            source = original.get(item["clause"], "条目不存在")
            attr = names.get(item["attribute"], item["attribute"])
            parts.append(f"<li>{_text(item.get('origin', '候选'))} · {_text(source)} · {_text(item['subject'])} / {_text(attr)} · "
                         f"{_text(item['status'])}　{_text(item.get('reason') or item.get('rule'))}</li>")
        parts.append("</ul>")
    if evidence := assess_request(plan, result):
        parts.append("<h3>逐条需求核对</h3><p>仅按独立规则和保存记录判断。未找到证据的要求仍需核对。</p>")
        parts.append("<table><thead><tr><th>来源与内容</th><th>状态</th><th>规则</th></tr></thead><tbody>")
        for item in evidence["rows"]:
            proof = [_text('、'.join(item['rules']))]
            proof.extend(_text(note) for note in item.get("records", []))
            for part in item.get("parts", []):
                if part["rules"]:
                    proof.append(_text(f"{part['status']} · {part['text']}"))
            if item.get("uncovered"):
                proof.append(_text("尚待核对 · " + item["uncovered"]))
            label = "设计依据与图纸复核" if item.get("decision") else "DWG 实测"
            proof.extend(_text(label + " · " + value) for value in item.get("readings", []))
            for field in item.get("measurements", []):
                values = "缺少读数"
                if field["passed"] is not None:
                    values = " → ".join(" / ".join(f"{x:.9g}" for x in field[k]) for k in ("before","after"))
                    values += " " + field["unit"]
                    if field["kind"] == "balance":
                        values = "左右孔心边距 " + values
                label = "实测" if item["measured"] else "计划"
                proof.append(_text(f"{field['name']} · {label} {values}（{'、'.join(field['ids'])}）"))
            parts.append(f"<tr><td>{_text(item['id'])} · {_text(item['category'])} · {_text(item['text'])}</td>"
                         f"<td>{_text(item['status'])}</td><td>{'<br>'.join(filter(None, proof))}</td></tr>")
        parts.append("</tbody></table>")
        if evidence["assumptions"]:
            parts.append("<h4>设计假设（模型提出）</h4><ul>")
            parts.extend(f"<li>{_text(a)}</li>" for a in evidence["assumptions"])
            parts.append("</ul>")
    if contract := plan.get("requestContract"):
        parts.append("<h3>规划前需求契约</h3><p>分类只供核对原意，历史要求以最新修订为准。</p>")
        if contract["inheritedMissing"]:
            parts.append("<p>早期版本未记录需求契约。</p>")
        for i, request in enumerate(contract["requests"], 1):
            parts.append(f"<h4>请求 {i} · 资料规则 {len(request['documents'])} 项</h4><ul>")
            for row in request["clauses"]:
                kind = "已撤销" if row.get("withdrawnBy") else "撤销对象待确认" if row.get("needsReview") else row["kind"]
                parts.append(f"<li>第 {row['turn']} 轮 · {_text(kind)} · {_text(row['text'])}</li>")
            parts.append("</ul>")
    for check in result.get("requirements") or []:
        if check["kind"] == "dimension_chain_relation":
            status = "通过" if check.get("passed") is True else "未通过"
            parts.append(f"<p>图内尺寸链 · {_text(check['id'])} · {status} · {_text(check.get('actual'))}</p>")
        if check["kind"] == "axis_layout_relation":
            status = "通过" if check.get("passed") is True else "未通过"
            parts.append(f"<p>保存时定位复核 · {_text(check['id'])} · {status} · {_text(check.get('actual'))}"
                         f" {_text(plan.get('unit'))}</p>")
    if comparison := result.get("revisionComparison"):
        parts.append("<h3>保存时两版 DWG 实测</h3><p>" + _text(revision_summary(comparison)) + "</p>")
        for key, fields in comparison["changed"].items():
            detail = "、".join(f"{field} {a} → {b}" for field, (a,b) in fields.items())
            parts.append(f"<p>{_text(key)} · {_text(detail)}</p>")
        for key, label in (("kept", "保持"), ("added", "新增"), ("missing", "旧版缺证据"), ("removed", "移除待核对")):
            if ids := comparison[key]:
                parts.append(f"<p>{label} · {_text('、'.join(ids))}</p>")
    if impact := plan.get("revisionImpact"):
        parts.append("<h3>修订影响</h3>")
        for label, delta in (("计划对象", impact["objects"]), ("编译输出（含排版）", impact["outputs"])):
            if delta is None:
                parts.append(f"<p>{label}缺少可比记录</p>")
                continue
            for key, action in (("changed", "修改"), ("added", "新增"), ("removed", "移除")):
                if ids := delta[key]:
                    parts.append(f"<p>{label} · {action} {_text('、'.join(ids))}</p>")
        links = [f"{source} → {key}" for key, source in impact["parents"].items() if source]
        if links:
            parts.append(f"<p>引用关系 · {_text('、'.join(links))}</p>")
        parts.append("<p>以上比较基于计划与编译记录，实测结果请查看 DWG 复核。</p>")
    if revision := plan.get("excelRevision"):
        parts.append(f'<h3>验收表变更 · {_text(revision["path"])}</h3>'
                     f'<p>SHA-256 · <code>{_text(revision["previousSha256"])}</code><br>'
                     f'更新为 <code>{_text(revision["sha256"])}</code></p>')
        parts.append("<table><thead><tr><th>参数来源</th><th>图纸尺寸</th><th>关联图元</th></tr></thead><tbody>")
        for change in revision["changes"]:
            position = ""
            if change.get("datum"):
                xs = "、".join(f"{x:g}" for x in change["columnsAfter"])
                position = f'<br>{_text(change["datum"])}，孔心 X 为 {xs}'
            parts.append(f'<tr><td>{_text(change["label"])} · {_text(change["cell"])}</td>'
                         f'<td>{_text(change["before"])} → {_text(change["after"])} {_text(change["unit"])}{position}</td>'
                         f'<td>{_text("、".join(change["members"]))}</td></tr>')
        parts.append("</tbody></table><p>历史请求保留原文。请人工核对自由文字中的旧尺寸。</p>")
    if not trace or trace["inheritedMissing"]:
        parts.append('<p class="notice">历史版本缺少完整请求原文，无法判断是否遗漏要求。</p>')
    if trace and trace["review"]:
        parts.append("<h3>未独立核对的原文</h3><ul>")
        for item in trace["review"]:
            parts.append(f'<li>请求 {_text(item["message"])} · {_text(item["text"])}</li>')
        parts.append("</ul>")
    if rows:
        parts.append("<h3>保存时的需求与证据</h3><table><thead><tr><th>依据与规则</th><th>对象与句柄</th>"
                     "<th>规则结果与实测</th></tr></thead><tbody>")
        for row in rows:
            objects = "<br>".join(_text(key) + (f" <code>#{_text(handles[key])}</code>" if key in handles else "")
                                  for key in row["outputs"])
            criterion = criteria.get(row["id"]) if row["origin"] == "request" else None
            expected = ""
            if criterion:
                prefix = "至少 " if criterion.get("minimum") else ""
                expected = f'<br>预期 · {prefix}{_text(criterion["expected"])}'
            state, label = {True: ("passed", "通过"), False: ("failed", "未通过")}.get(row["passed"], ("pending", "未核实"))
            parts.append(f'<tr><td><small>{labels[row["origin"]]} · {_text(row["id"] or row["kind"])}</small>'
                         f'<br>{_text(row["source"])}{expected}</td><td>{objects or "未绑定具体图元"}</td>'
                         f'<td><b class="{state}">{label}</b><br>{_text(row["actual"])}</td></tr>')
        parts.append("</tbody></table>")
    else:
        parts.append("<p>没有可追踪的来源规则。</p>")
    parts.append("</section>")
    return "".join(parts)


def write_report(path, sections):
    html = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>CAD 需求追踪与复核</title>
<style>
body{max-width:1000px;margin:3em auto;background:#f2f5f7;color:#173449;font:15px/1.65 system-ui,sans-serif;padding:0 4%}
section{padding:1.5em 2em;margin:1.5em 0;border:1px solid #d5dfe6;background:white;border-radius:12px}
h1,h2,h3,p{margin:0 0 .5em}h3{font-size:1em;margin-top:1.4em}
table{width:100%;border-collapse:collapse;table-layout:fixed}th,td{padding:.7em;text-align:left;vertical-align:top;border-bottom:1px solid #d5dfe6}
th{background:#edf3f6}th:first-child{width:39%}small,code{color:#4b6678}
.passed{color:#096855}.failed{color:#ac251e}.pending,.notice,.unavailable{color:#865100}
.concepts{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));gap:1.5em}.concepts svg{display:block;margin:.7em 0}
body{overflow-wrap:anywhere}tr{break-inside:avoid}@media(max-width:600px){section{padding:1em}td,th{padding:.3em;font-size:13px}}
</style><body><h1>CAD 需求追踪与复核</h1>
<p>表格记录保存时的规则结果。模型关联仍需人工核对。当前文件复核仅覆盖可回读的几何关系与原始几何要求。</p>"""
    with path.open("x", encoding="utf-8") as stream:
        stream.write(html + ("".join(sections) or "<p>没有匹配任务。</p>") + "</body></html>")
