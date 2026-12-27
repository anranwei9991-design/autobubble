"""CAD (DWG / DXF) loader, multi-plate segmenter, and hole-pattern recognizer."""
import collections
import csv
import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import ezdxf
import numpy as np
from ezdxf import units
from ezdxf.path import make_path
from rail_fit import hole_runs, rail_path

VIEWS = {"正视 XY": (0, 1, 2), "侧视 YZ": (2, 1, 0), "俯视 XZ": (0, 2, 1)}
TOL = 0.04  # mm tolerance for 2D CAD feature matching


def console_path():
    found = shutil.which("accoreconsole")
    if found:
        return Path(found)
    for drive in ("D:", "C:"):
        base = Path(drive + "/Program Files/Autodesk")
        found = sorted(base.glob("AutoCAD */accoreconsole.exe"), reverse=True)
        if found:
            return found[0]
    raise RuntimeError("读取 DWG 或实体边线需要本机 AutoCAD，也可以直接导入二维 DXF。")


def convert(source, folder, solids):
    """Run AutoCAD Core Console on a private copy to convert DWG / explode 3D solids."""
    drawing = folder / ("input" + source.suffix.lower())
    if not drawing.exists():
        shutil.copyfile(source, drawing)
    name = "edges" if solids else "plan"
    out = folder / (name + ".dxf")
    script = folder / (name + ".scr")
    command = '(setvar "CMDECHO" 0)\n'
    if solids:
        command += (
            '(defun cyexp (ty / ss i e) '
            '(if (setq ss (ssget "_X" (list (cons 0 ty) (cons 410 "Model")))) '
            '(progn (setq i (sslength ss)) '
            '(repeat i (setq i (1- i) e (ssname ss i)) '
            '(if (entget e) (command "_.EXPLODE" e))))))\n'
        )
        command += (
            '(repeat 8 (if (ssget "_X" (list (cons 0 "INSERT") (cons 410 "Model"))) '
            '(cyexp "INSERT")))\n(cyexp "3DSOLID")\n(cyexp "REGION")\n'
        )
    command += '_.DXFOUT\n"' + out.as_posix() + '"\n16\n'
    script.write_text(command, encoding="utf-8-sig")
    result = subprocess.run(
        [str(console_path()), "/i", str(drawing), "/s", str(script), "/l", "en-US"],
        cwd=folder,
        timeout=240,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode or not out.is_file():
        raise ValueError("AutoCAD 未能转换这份图纸，请确认文件未损坏。")
    return ezdxf.readfile(out)


def unpack(entities, level=0):
    if level > 24:
        raise ValueError("图块嵌套过深。")
    for e in entities:
        kind = e.dxftype()
        if kind == "INSERT":
            for insert in (e.multi_insert() if e.mcount > 1 else (e,)):
                yield from unpack(insert.virtual_entities(), level + 1)
        elif kind in ("LWPOLYLINE", "POLYLINE") and not getattr(e, "is_polygon_mesh", False):
            yield from unpack(e.virtual_entities(), level + 1)
        else:
            yield e


def _clean_mtext(raw):
    if not raw:
        return ""
    s = re.sub(r"\\[A-Za-z][^;]*;", "", str(raw))
    s = s.replace("\\P", " ").replace("{", "").replace("}", "")
    return " ".join(s.split()).strip()


def load_drawing(path, report=lambda _: None):
    path = Path(path).resolve()
    if path.suffix.lower() not in (".dwg", ".dxf") or not path.is_file():
        raise ValueError("请选择本机 DWG 或 DXF 文件。")
    with tempfile.TemporaryDirectory(prefix="cycad_") as tmp:
        folder = Path(tmp)
        report("正在读取 " + path.name)
        doc = convert(path, folder, False) if path.suffix.lower() == ".dwg" else ezdxf.readfile(path)
        entities = list(unpack(doc.modelspace()))
        if any(e.dxftype() == "3DSOLID" for e in entities):
            report("正在从三维实体提取边线：" + path.name)
            doc = convert(path, folder, True)
            entities = list(unpack(doc.modelspace()))
        factor = units.conversion_factor(doc.units, 4) if doc.units else 1.0
        strokes = []
        stroke_circles = []
        rings = []
        texts = []
        for e in entities:
            kind = e.dxftype()
            if kind in ("TEXT", "MTEXT"):
                try:
                    raw = e.plain_text() if kind == "MTEXT" else e.dxf.text
                    label = _clean_mtext(raw)
                    if label and len(label) <= 40:
                        pos = e.dxf.insert
                        texts.append((pos.x * factor, pos.y * factor, pos.z * factor, label))
                except Exception:
                    pass
                continue
            if kind not in ("LINE", "CIRCLE", "ARC", "ELLIPSE", "SPLINE"):
                continue
            if kind in ("ARC", "CIRCLE"):
                p = e.ocs().to_wcs(e.dxf.center)
                normal = np.asarray(tuple(e.dxf.extrusion), dtype=float)
                norm_len = np.linalg.norm(normal)
                if norm_len < 1e-12:
                    continue
                normal /= norm_len
                span = 360.0 if kind == "CIRCLE" else (e.dxf.end_angle - e.dxf.start_angle) % 360.0
                start = e.ocs().to_wcs(
                    e.dxf.center
                    + ezdxf.math.Vec3.from_deg_angle(
                        e.dxf.get("start_angle", 0) if kind == "ARC" else 0, e.dxf.radius
                    )
                )
                rings.append(
                    (
                        tuple(v * factor for v in p),
                        2.0 * e.dxf.radius * factor,
                        tuple(normal),
                        span,
                        tuple((v - q) * factor for v, q in zip(start, p)),
                    )
                )
            try:
                points = [
                    tuple(v * factor for v in pt)
                    for pt in make_path(e).flattening(0.18 / factor, segments=4)
                ]
            except (ValueError, TypeError, NotImplementedError):
                continue
            if len(points) > 1:
                strokes.append(points)
                stroke_circles.append(kind == "CIRCLE")
    if not strokes:
        raise ValueError(f"{path.name} 模型空间没有可显示的线、圆或实体边线。")
    return dict(
        path=str(path),
        name=path.name,
        strokes=strokes,
        stroke_circles=stroke_circles,
        rings=rings,
        texts=texts,
        unit_note="" if doc.units else "图纸未标注单位，按毫米读取",
    )


def plane_features(drawing, view):
    u, v, depth = VIEWS[view]
    groups = {}
    for pt, diam, normal, span, start in drawing["rings"]:
        if abs(normal[depth]) < 0.9999:
            continue
        key = tuple(round(pt[i], 3) for i in (u, v, depth)) + (round(diam, 3),)
        angle = math.degrees(math.atan2(start[v], start[u])) % 360.0
        sign = normal[depth] if (u, v, depth) in ((0, 1, 2), (1, 2, 0), (2, 0, 1)) else -normal[depth]
        if sign < 0:
            angle = (angle - span) % 360.0
        groups.setdefault(key, set()).add((round(angle, 4), round(span, 4)))
    features = []
    for key, arcs in groups.items():
        intervals = []
        for start, span in arcs:
            end = start + span
            intervals.append((start, min(end, 360.0)))
            if end > 360.0:
                intervals.append((0.0, end - 360.0))
        merged = []
        for start, end in sorted(intervals):
            if merged and start <= merged[-1][1] + 0.05:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        total = sum(end - start for start, end in merged)
        full = total > 359.9
        open_dir = None
        if not full and 175.0 <= total <= 355.0 and merged:
            gaps = []
            for idx in range(len(merged)):
                g_start = merged[idx][1]
                g_end = merged[(idx + 1) % len(merged)][0] + (360.0 if idx + 1 == len(merged) else 0.0)
                gaps.append((g_end - g_start, g_start, g_end))
            _, gs, ge = max(gaps, key=lambda item: item[0])
            mid_rad = math.radians(0.5 * (gs + ge))
            open_dir = (math.cos(mid_rad), math.sin(mid_rad))
        features.append((*key, full, open_dir))
    return features


def signatures(data):
    """Extract unique 2D hole-pattern signatures and metadata from learned bindings."""
    result = {}
    for b in data.get("bindings", []):
        if b.get("rail_run"):
            continue
        rule = b["rule"]
        if rule not in data.get("rules", {}):
            continue
        slot = "slot_pattern" in b
        open_arc = bool(b.get("open_arc"))
        if slot:
            pts = [(a["delta"], a["diameter"]) for group in b["slot_pattern"] for a in group["arcs"]]
        else:
            pts = [([0, 0, 0], b["diameter"]), *((n["delta"], n["diameter"]) for n in b["neighbors"])]
        if open_arc and b.get("open_dir"):
            pivot = np.asarray(b["open_dir"], dtype=float)
        else:
            pivot = next((np.asarray(p, dtype=float) for p, _ in pts if np.linalg.norm(p) > 1e-8), np.array([1.0, 0.0, 0.0]))
        ex = pivot / np.linalg.norm(pivot)
        ey = np.cross(np.asarray(b["normal"], dtype=float), ex)
        ey_norm = np.linalg.norm(ey)
        if ey_norm < 1e-9:
            continue
        ey = ey / ey_norm
        local = tuple(
            (
                round(float(np.dot(p, ex)) * 1000.0, 3),
                round(float(np.dot(p, ey)) * 1000.0, 3),
                round(float(d) * 1000.0, 3),
            )
            for p, d in pts
        )
        key = (rule, slot, open_arc, local)
        if key not in result:
            result[key] = dict(
                rule=rule,
                slot=slot,
                open_arc=open_arc,
                points=list(local),
                default_orientation=b.get("orientation", "反装" if slot else "正装"),
                has_reverse=("reverse_pose" in b) or (not slot),
                blocked=b.get("blocked_orientation", ""),
            )
    return result


def match(drawing, data, view, rail_series="HGH20"):
    """Match all learned hole patterns and linear rail runs in the specified 2D view."""
    features = plane_features(drawing, view)
    planes = collections.defaultdict(list)
    for f in features:
        planes[round(f[2], 2)].append(f)
    sigs = signatures(data)
    hits = {}
    raw_holes = []
    for depth, plane_feats in planes.items():
        for fx, fy, _, fd, full, _ in plane_feats:
            if full:
                raw_holes.append((fx, fy, depth, fd))
        if data.get("rules", {}).get(rail_series, {}).get("rail"):
            points = [(x, y) for x, y, _, d, full, _ in plane_feats if full and abs(d - 5.1) < TOL]
            for center, axis, count in hole_runs(points, 60.0, TOL):
                length = (count - 1) * 60 + 40
                x, y = float(center[0]), float(center[1])
                file = rail_path(data["library_root"], rail_series, count)
                key = (rail_series, round(x, 2), round(y, 2), depth)
                hits[key] = dict(
                    rule=rail_series,
                    x=x,
                    y=y,
                    depth=depth,
                    view=view,
                    axis=[float(axis[0]), float(axis[1])],
                    mirror=1,
                    orientation="正装",
                    has_reverse=True,
                    part=str(file) if file.exists() else data["rules"][rail_series]["part"],
                    rail_count=count,
                    rail_length=length,
                    segment=[(center + s * axis * length / 2.0).tolist() for s in (-1, 1)],
                )
        bins = collections.defaultdict(list)
        for f in plane_feats:
            bins[(math.floor(f[0]), math.floor(f[1]))].append(f)

        def near(x, y, d, full):
            for i in range(math.floor(x - TOL), math.floor(x + TOL) + 1):
                for j in range(math.floor(y - TOL), math.floor(y + TOL) + 1):
                    for p in bins[(i, j)]:
                        if p[4] == full and abs(p[3] - d) < TOL and math.hypot(x - p[0], y - p[1]) < TOL:
                            return True
            return False

        for sig in sigs.values():
            rule = sig["rule"]
            slot = sig["slot"]
            open_arc = sig.get("open_arc", False)
            points = sig["points"]
            x0, y0, d0 = points[0]
            if open_arc:
                for fx, fy, _, fd, full, odir in plane_feats:
                    if full or odir is None or abs(fd - d0) > TOL:
                        continue
                    c, s = odir
                    for sign in (1, -1):
                        if all(near(fx + c * x - s * sign * y, fy + s * x + c * sign * y, d, True) for x, y, d in points[1:]):
                            key = (rule, round(fx, 2), round(fy, 2), depth)
                            if key not in hits:
                                bolt_pts = [(fx + c * x - s * sign * y, fy + s * x + c * sign * y) for x, y, _ in points[1:]]
                                hits[key] = dict(
                                    rule=rule,
                                    open_arc=True,
                                    bolt_pts=bolt_pts,
                                    x=float(fx),
                                    y=float(fy),
                                    depth=depth,
                                    view=view,
                                    axis=[float(c), float(s)],
                                    mirror=int(sign),
                                    orientation=sig["default_orientation"],
                                    has_reverse=sig["has_reverse"],
                                    blocked=sig["blocked"],
                                    part=data["rules"][rule]["part"],
                                )
                            break
                continue
            for fx, fy, _, fd, full, _ in plane_feats:
                if full == slot or abs(fd - d0) > TOL:
                    continue
                angles = [(1.0, 0.0, 1)]
                if len(points) > 1:
                    x1, y1, d1 = points[1]
                    distance = math.hypot(x1 - x0, y1 - y0)
                    angles = []
                    for gx, gy, _, gd, gfull, _ in plane_feats:
                        if gfull != full or abs(gd - d1) > TOL or abs(math.hypot(gx - fx, gy - fy) - distance) > TOL:
                            continue
                        for sign in (1, -1):
                            angle = math.atan2(gy - fy, gx - fx) - math.atan2(sign * (y1 - y0), x1 - x0)
                            angles.append((math.cos(angle), math.sin(angle), sign))
                for c, s, sign in angles:
                    cx = fx - c * x0 + s * sign * y0
                    cy = fy - s * x0 - c * sign * y0
                    if all(near(cx + c * x - s * sign * y, cy + s * x + c * sign * y, d, full) for x, y, d in points):
                        key = (rule, round(cx, 2), round(cy, 2), depth)
                        if key not in hits:
                            hits[key] = dict(
                                rule=rule,
                                x=float(cx),
                                y=float(cy),
                                depth=depth,
                                view=view,
                                axis=[float(c), float(s)],
                                mirror=int(sign),
                                orientation=sig["default_orientation"],
                                has_reverse=sig["has_reverse"],
                                blocked=sig["blocked"],
                                part=data["rules"][rule]["part"],
                            )
                        break
    return list(hits.values()), raw_holes


# ---------------------------------------------------------------------------
# Multi-plate contour segmentation ("先识别所有板")
# ---------------------------------------------------------------------------

def _poly_area(pts):
    if len(pts) < 3:
        return 0.0
    s = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) * 0.5


def _point_in_poly(x, y, poly):
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi + 1e-18) + xi):
            inside = not inside
        j = i
    return inside


def _bbox(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _trace_component_loops(comp_ids, open_segs, adj, snap):
    """Extract one or more closed loops from a connected component of open strokes."""
    loops = []
    remaining = set(comp_ids)
    # 1) Trace simple chains / cycles
    while remaining:
        start_idx = next(iter(remaining))
        chain = list(open_segs[start_idx])
        used = {start_idx}
        cur_seg, cur_end = start_idx, 1
        while True:
            nxt = [x for x in adj[(cur_seg, cur_end)] if x[0] in remaining and x[0] not in used]
            if not nxt:
                break
            cur_pt = chain[-1]
            nxt_seg, nxt_end = min(
                nxt,
                key=lambda x: math.hypot(
                    cur_pt[0] - open_segs[x[0]][0 if x[1] == 0 else -1][0],
                    cur_pt[1] - open_segs[x[0]][0 if x[1] == 0 else -1][1],
                ),
            )
            used.add(nxt_seg)
            seg_pts = open_segs[nxt_seg]
            if nxt_end == 0:
                chain.extend(seg_pts[1:])
                cur_seg, cur_end = nxt_seg, 1
            else:
                chain.extend(reversed(seg_pts[:-1]))
                cur_seg, cur_end = nxt_seg, 0
        # Also try extending from the start end if not yet closed
        if math.hypot(chain[0][0] - chain[-1][0], chain[0][1] - chain[-1][1]) >= snap * 2.5:
            cur_seg, cur_end = start_idx, 0
            while True:
                nxt = [x for x in adj[(cur_seg, cur_end)] if x[0] in remaining and x[0] not in used]
                if not nxt:
                    break
                cur_pt = chain[0]
                nxt_seg, nxt_end = min(
                    nxt,
                    key=lambda x: math.hypot(
                        cur_pt[0] - open_segs[x[0]][0 if x[1] == 0 else -1][0],
                        cur_pt[1] - open_segs[x[0]][0 if x[1] == 0 else -1][1],
                    ),
                )
                used.add(nxt_seg)
                seg_pts = open_segs[nxt_seg]
                if nxt_end == 1:
                    chain = list(seg_pts[:-1]) + chain
                    cur_seg, cur_end = nxt_seg, 0
                else:
                    chain = list(reversed(seg_pts[1:])) + chain
                    cur_seg, cur_end = nxt_seg, 1
        remaining -= used
        if len(chain) >= 3 and math.hypot(chain[0][0] - chain[-1][0], chain[0][1] - chain[-1][1]) < snap * 3.0:
            loops.append(chain[:-1])
    if loops:
        return loops
    # Fallback: if the component has a small gap / unclosed contour, use its bounding rectangle
    all_pts = [pt for idx in comp_ids for pt in open_segs[idx]]
    bx0, by0, bx1, by1 = _bbox(all_pts)
    if (bx1 - bx0) >= 40.0 and (by1 - by0) >= 20.0:
        return [[(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)]]
    return []


def _infer_plate_label(bbox, poly, texts):
    """Optionally infer a short human label from CAD TEXT/MTEXT inside or right under the plate."""
    bx0, by0, bx1, by1 = bbox
    margin = max(25.0, min(80.0, (by1 - by0) * 0.15))
    candidates = []
    for tx, ty, _, label in texts:
        if len(label) < 2 or len(label) > 26:
            continue
        # Skip pure numeric dimensions like "1650", "Ø20", "R10", "M6"
        if re.fullmatch(r"[\d\.\-\+\s×xX\*\/,ΦφØøRrMmCc±°]+", label):
            continue
        inside = bx0 <= tx <= bx1 and by0 <= ty <= by1 and _point_in_poly(tx, ty, poly)
        below = bx0 <= tx <= bx1 and (by0 - margin) <= ty <= by0
        if inside or below:
            score = (0 if inside else 1, abs(tx - (bx0 + bx1) / 2.0) + abs(ty - by0))
            candidates.append((score, label))
    if not candidates:
        return ""
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def extract_plates(drawing, hits, raw_holes, view="正视 XY", file_id="", file_label=""):
    """Segment a 2D CAD view into individual plates and assign all holes & matched hits to them."""
    a, b, _ = VIEWS[view]
    strokes = drawing["strokes"]
    stroke_circles = drawing.get("stroke_circles") or [False] * len(strokes)
    texts_2d = [(t[a], t[b], t[2], t[3]) for t in drawing.get("texts", [])]

    SNAP = 0.40  # mm endpoint snap tolerance
    def snap_key(pt):
        return (round(pt[0] / SNAP), round(pt[1] / SNAP))

    closed_loops = []  # (poly, is_circle)
    open_segs = []
    for stroke, is_circ in zip(strokes, stroke_circles):
        pts = [(p[a], p[b]) for p in stroke]
        if len(pts) < 2:
            continue
        if is_circ:
            bx0, by0, bx1, by1 = _bbox(pts)
            # Only huge circular flanges (>= 120 mm) can be standalone round plates; skip mounting holes!
            if max(bx1 - bx0, by1 - by0) >= 120.0:
                closed_loops.append((pts[:-1], True))
            continue
        if len(pts) >= 4 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < SNAP:
            closed_loops.append((pts[:-1], False))
        else:
            open_segs.append(pts)

    # Chain connected open segments into closed contours
    grid = collections.defaultdict(list)
    for idx, pts in enumerate(open_segs):
        for end_i, pt in ((0, pts[0]), (1, pts[-1])):
            grid[snap_key(pt)].append((idx, end_i))

    adj = collections.defaultdict(list)
    for idx, pts in enumerate(open_segs):
        for end_i, pt in ((0, pts[0]), (1, pts[-1])):
            kx, ky = snap_key(pt)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for oidx, oend in grid.get((kx + dx, ky + dy), ()):
                        if oidx == idx:
                            continue
                        opt = open_segs[oidx][0 if oend == 0 else -1]
                        if math.hypot(pt[0] - opt[0], pt[1] - opt[1]) < SNAP:
                            adj[(idx, end_i)].append((oidx, oend))

    visited_seg = set()
    for start_idx in range(len(open_segs)):
        if start_idx in visited_seg:
            continue
        comp = set()
        q = collections.deque([start_idx])
        while q:
            u = q.popleft()
            if u in comp:
                continue
            comp.add(u)
            for ei in (0, 1):
                for v, _ in adj[(u, ei)]:
                    if v not in comp:
                        q.append(v)
        visited_seg.update(comp)
        for poly in _trace_component_loops(comp, open_segs, adj, SNAP):
            closed_loops.append((poly, False))

    # Filter plate-sized candidate contours
    cands = []
    for poly, is_circ in closed_loops:
        bx0, by0, bx1, by1 = _bbox(poly)
        w, h = bx1 - bx0, by1 - by0
        area = _poly_area(poly)
        if max(w, h) < 35.0 or min(w, h) < 12.0 or area < 500.0:
            continue
        cands.append(dict(poly=poly, bbox=(bx0, by0, bx1, by1), w=w, h=h, area=area, is_circ=is_circ))

    # Deduplicate overlapping identical contours (e.g. projected front/back of 3D solids)
    cands.sort(key=lambda c: -c["area"])
    unique = []
    for c in cands:
        if any(
            all(abs(x - y) < 1.0 for x, y in zip(c["bbox"], u["bbox"]))
            and abs(c["area"] - u["area"]) < max(60.0, u["area"] * 0.025)
            for u in unique
        ):
            continue
        unique.append(c)

    # Containment hierarchy (smallest enclosing contour is parent)
    parent = [-1] * len(unique)
    for i, ci in enumerate(unique):
        bx0, by0, bx1, by1 = ci["bbox"]
        sample_pt = ci["poly"][0]
        for j in range(i - 1, -1, -1):
            cj = unique[j]
            jx0, jy0, jx1, jy1 = cj["bbox"]
            if jx0 <= bx0 + 0.5 and jy0 <= by0 + 0.5 and jx1 >= bx1 - 0.5 and jy1 >= by1 - 0.5:
                if _point_in_poly(sample_pt[0], sample_pt[1], cj["poly"]):
                    parent[i] = j
                    break

    children = collections.defaultdict(list)
    for i, p in enumerate(parent):
        children[p].append(i)

    # Fast hole-in-contour counter for sheet-border peeling
    small_holes = [(h[0], h[1]) for h in raw_holes if h[3] < 110.0]
    hole_cache = {}

    def count_holes_in(idx):
        if idx not in hole_cache:
            bx0, by0, bx1, by1 = unique[idx]["bbox"]
            poly = unique[idx]["poly"]
            hole_cache[idx] = sum(
                1 for x, y in small_holes if bx0 <= x <= bx1 and by0 <= y <= by1 and _point_in_poly(x, y, poly)
            )
        return hole_cache[idx]

    # Peel steel-sheet nesting frames & drawing borders recursively
    plates_idx = []
    queue = collections.deque(children[-1])
    while queue:
        r = queue.popleft()
        kids = children[r]
        plate_kids = [
            k
            for k in kids
            if not unique[k]["is_circ"]
            and max(unique[k]["w"], unique[k]["h"]) >= 45.0
            and (count_holes_in(k) >= 1 or len(children[k]) > 0)
        ]
        r_holes = count_holes_in(r)
        kids_holes = sum(count_holes_in(k) for k in kids)
        kids_area = sum(unique[k]["area"] for k in kids)
        is_sheet_frame = (
            len(plate_kids) >= 2
            and kids_area < unique[r]["area"] * 0.92
            and (r_holes == 0 or (kids_holes / max(1, r_holes)) >= 0.70)
        )
        if is_sheet_frame:
            for k in kids:
                queue.append(k)
        else:
            plates_idx.append(r)

    # Assign hits & raw holes to detected plates
    assigned_hit_idx = set()
    plates = []
    for pi in plates_idx:
        c = unique[pi]
        bx0, by0, bx1, by1 = c["bbox"]
        poly = c["poly"]
        cutouts = [unique[k]["poly"] for k in children[pi]]
        plate_hits = []
        for hi, h in enumerate(hits):
            if hi in assigned_hit_idx:
                continue
            pad = 45.0 if h.get("open_arc") else 1.5
            if bx0 - pad <= h["x"] <= bx1 + pad and by0 - pad <= h["y"] <= by1 + pad:
                in_poly = _point_in_poly(h["x"], h["y"], poly) or any(
                    _point_in_poly(bpx, bpy, poly) for bpx, bpy in h.get("bolt_pts", ())
                )
                if in_poly:
                    assigned_hit_idx.add(hi)
                    plate_hits.append(dict(h))
        plate_holes = [
            (hx, hy, hd)
            for hx, hy, _, hd in raw_holes
            if bx0 - 0.5 <= hx <= bx1 + 0.5 and by0 - 0.5 <= hy <= by1 + 0.5 and _point_in_poly(hx, hy, poly)
        ]
        hint = _infer_plate_label(c["bbox"], poly, texts_2d)
        plates.append(
            dict(
                width=round(c["w"], 1),
                height=round(c["h"], 1),
                area=round(c["area"], 1),
                bbox=c["bbox"],
                contour=poly,
                cutouts=cutouts,
                hole_count=len(plate_holes),
                raw_holes=plate_holes,
                hits=plate_hits,
                text_hint=hint,
                fallback=False,
            )
        )

    # Fallback: cluster any hits that fell outside closed contours so zero hits are ever lost
    leftover = [dict(hits[i]) for i in range(len(hits)) if i not in assigned_hit_idx]
    if leftover:
        clusters = []
        for h in leftover:
            placed = False
            for cl in clusters:
                if any(math.hypot(h["x"] - o["x"], h["y"] - o["y"]) < 400.0 for o in cl):
                    cl.append(h)
                    placed = True
                    break
            if not placed:
                clusters.append([h])
        for ci, cl in enumerate(clusters, 1):
            xs = [h["x"] for h in cl]
            ys = [h["y"] for h in cl]
            pad = 60.0
            bx0, by0, bx1, by1 = min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad
            poly = [(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)]
            plate_holes = [
                (hx, hy, hd)
                for hx, hy, _, hd in raw_holes
                if bx0 <= hx <= bx1 and by0 <= hy <= by1
            ]
            plates.append(
                dict(
                    width=round(bx1 - bx0, 1),
                    height=round(by1 - by0, 1),
                    area=round((bx1 - bx0) * (by1 - by0), 1),
                    bbox=(bx0, by0, bx1, by1),
                    contour=poly,
                    cutouts=[],
                    hole_count=len(plate_holes),
                    raw_holes=plate_holes,
                    hits=cl,
                    text_hint=f"未封闭区 {ci}",
                    fallback=True,
                )
            )

    # Sort plates cleanly in reading order (top-to-bottom bands, then left-to-right)
    if plates:
        avg_h = max(80.0, sum(p["height"] for p in plates) / len(plates))
        band = max(120.0, avg_h * 0.6)
        plates.sort(key=lambda p: (-round(((p["bbox"][1] + p["bbox"][3]) * 0.5) / band), p["bbox"][0]))

    # Assign stable IDs, readable names, and plate-local coordinates
    stem = Path(file_label or drawing.get("name", "图纸")).stem
    single_plate = len(plates) == 1
    for idx, p in enumerate(plates, 1):
        pid = f"{file_id}|{view}|P{idx}"
        p["plate_id"] = pid
        p["index"] = idx
        p["source_file"] = drawing["path"]
        p["source_name"] = drawing.get("name", Path(drawing["path"]).name)
        p["view"] = view
        if p["text_hint"]:
            p["name"] = f"板 {idx} · {p['text_hint']}"
        elif single_plate:
            p["name"] = stem[:22]
        else:
            p["name"] = f"板 {idx}"
        bx0, by0, _, _ = p["bbox"]
        for h in p["hits"]:
            h["plate_id"] = pid
            h["plate_name"] = p["name"]
            h["lx"] = round(h["x"] - bx0, 1)
            h["ly"] = round(h["y"] - by0, 1)
            h["id"] = f"{pid}|{h['rule']}|{h['x']:.2f}|{h['y']:.2f}|{h['depth']:.2f}"
    return plates


def export_bom_csv(plates, selected_ids, output_path):
    """Export selected CAD accessories (summary + per-plate detail) as Excel-friendly CSV."""
    output_path = Path(output_path)
    summary = collections.Counter()
    part_files = {}
    details = []
    for p in plates:
        for h in p["hits"]:
            if h["id"] not in selected_ids:
                continue
            spec = f"L={h['rail_length']}mm ({h['rail_count']}孔)" if "rail_count" in h else "标准件"
            orient = h.get("orientation", "正装")
            key = (h["rule"], spec, orient)
            summary[key] += 1
            part_files[key] = Path(h["part"]).name
            details.append(
                [
                    p["source_name"],
                    p["name"],
                    f"{p['width']:.1f} × {p['height']:.1f}",
                    h["rule"],
                    spec,
                    orient,
                    f"{h['lx']:.1f}",
                    f"{h['ly']:.1f}",
                    f"{h['x']:.1f}",
                    f"{h['y']:.1f}",
                    Path(h["part"]).name,
                ]
            )
    with output_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["=== 配件采购/装配汇总 ==="])
        w.writerow(["配件型号", "规格 / 导轨长度", "安装朝向", "数量", "标准库文件"])
        for (rule, spec, orient), count in sorted(summary.items()):
            w.writerow([rule, spec, orient, count, part_files[(rule, spec, orient)]])
        w.writerow([])
        w.writerow(["=== 分板孔位明细 ==="])
        w.writerow(
            [
                "来源图纸",
                "板件名称",
                "板件尺寸 (mm)",
                "配件型号",
                "规格",
                "朝向",
                "板内 X (mm)",
                "板内 Y (mm)",
                "图面 X (mm)",
                "图面 Y (mm)",
                "标准库文件",
            ]
        )
        w.writerows(details)
    return len(details)
