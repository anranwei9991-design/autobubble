"""Persistent hole-pattern recipes, universal SOLIDWORKS plate scanner, and CAD-to-SW bridge."""
import collections
import contextlib
import hashlib
import json
import math
import msvcrt
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pythoncom
import win32com.client as com
from rail_fit import hole_runs, make_rail, rail_path

ASSETS = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
DATA = Path(os.environ.get("CHUANGYUAN_HOLE_DATA_DIR") or
            Path(os.environ["LOCALAPPDATA"]) / "Chuangyuan" / "HoleAssistant").expanduser()
STORE = DATA / "孔位记忆.json"
TOL = 0.00002  # 0.02 mm in SOLIDWORKS internal units (meters)
AUTO_TOL = 0.00005  # 0.05 mm for universal auto-recognition

_SKIP_PART_KEYWORDS = (
    "bearing",
    "gb_t",
    "gb/t",
    "滑块",
    "螺钉",
    "螺栓",
    "螺母",
    "垫圈",
    "平垫",
    "弹垫",
    "挡圈",
    "dummy",
    "shf20",
    "shf30",
    "cfc6005",
    "chc6904",
    "线性滑轨",
    "hgh20",
    "hgh25",
    "同步轮",
    "同步带",
    "皮带",
    "输送带",
    "电机",
    "减速机",
    "气缸",
    "联轴器",
    "光轴",
    "通轴",
    "光轴支撑",
    "sk20",
    "sk30",
    "rv50",
    "rv050",
    "nmrv",
    "链轮",
    "齿轮",
    "拉手",
    "脚杯",
    "脚轮",
    "传感器",
    "拖链",
    "导轮",
    "端轮",
    "滚筒",
)


def _is_plate_like_body(dims):
    """Fast O(1) bounding-box filter: true only for sheet/plate-shaped bodies."""
    s = sorted(float(d) for d in dims)
    d_min, d_mid, d_max = s[0], s[1], s[2]
    if d_max < 0.050 or d_mid < 0.025:
        return False
    if d_min > 0.050:
        return False
    if d_min > 1e-5 and (d_mid / d_min) < 1.5:
        return False
    return True


def load_memory():
    src = STORE if STORE.exists() else ASSETS / "initial.json"
    data = json.loads(src.read_text(encoding="utf-8"))
    if data.get("version") != 1:
        raise ValueError("孔位库版本无法识别。")
    return data


def save_memory(data):
    DATA.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=DATA, encoding="utf-8", delete=False) as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, STORE)


@contextlib.contextmanager
def operation(lock_name="operation.lock"):
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / lock_name).open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError("另一个装配任务正在进行。") from None
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def val(value):
    return value() if type(value).__name__ == "method" else value


def pose(component):
    v = np.asarray(val(component.Transform2.ArrayData), dtype=float)
    h = np.eye(4)
    h[:3, :3] = v[:9].reshape(3, 3) * v[12]
    h[3, :3] = v[9:12]
    return h


def point(v, h):
    return (np.r_[v, 1.0] @ h)[:3]


def ref():
    return com.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)


def normpath(s):
    return os.path.normcase(os.path.normpath(s))


def component_key(c):
    path = val(c.GetPathName)
    return Path(path).name if val(c.IsVirtual) else path


def pretty_plate_name(raw_name):
    """Turn verbose SOLIDWORKS instance names like 'Copy of Copy of 复件 (2) 零件7^xxx-7' into readable labels."""
    if not raw_name:
        return ""
    parts = [p.strip() for p in str(raw_name).split("/") if p.strip()]
    leaf = parts[-1]
    sub = parts[-2] if len(parts) >= 2 else ""
    # Strip repeated "Copy of" / "复件 (n)" prefixes
    cleaned = re.sub(r"^(?:Copy of\s+|复件\s*(?:\(\d+\)\s*)?)+", "", leaf, flags=re.IGNORECASE).strip()
    # Simplify virtual part suffix "^AssemblyName-Instance"
    m = re.match(r"^(.+?)\^.+?-(\d+)$", cleaned)
    if m:
        cleaned = f"{m.group(1)} #{m.group(2)}"
    else:
        m2 = re.match(r"^(.+?)-(\d+)$", cleaned)
        if m2:
            cleaned = f"{m2.group(1)} #{m2.group(2)}"
    if sub:
        sub_clean = re.sub(r"^(?:Copy of\s+|复件\s*(?:\(\d+\)\s*)?)+", "", sub, flags=re.IGNORECASE).strip()
        sub_clean = re.sub(r"-\d+$", "", sub_clean)
        sub_clean = re.sub(r"^\d{4}款【[^】]+】", "", sub_clean).strip() or sub_clean
        if len(sub_clean) > 12:
            sub_clean = sub_clean[:12] + "…"
        return f"{sub_clean} / {cleaned}"
    return cleaned or raw_name


def outward(face):
    normal = np.array(val(val(face.GetSurface).PlaneParams)[:3], dtype=float)
    n_len = np.linalg.norm(normal)
    if n_len > 1e-12:
        normal /= n_len
    return -normal if val(face.FaceInSurfaceSense) else normal


def oriented_basis(normal, direction=None):
    n = np.asarray(normal, dtype=float)
    n = n / np.linalg.norm(n)
    if direction is None:
        direction = np.eye(3)[np.argmin(np.abs(n))]
    u = np.array(direction, dtype=float) - n * np.dot(n, direction)
    if np.linalg.norm(u) < 1e-9:
        raise ValueError("定位孔和辅助孔的中心必须不同。")
    u /= np.linalg.norm(u)
    return np.array([u, np.cross(n, u), n])


def snapshot_imported_assembly(sw, source_doc, folder, prefix):
    """Store the resolved bodies of STEP-interconnect components as native components."""
    null = com.VARIANT(pythoncom.VT_DISPATCH, None)
    docs = []

    def save(doc, path):
        e, w = ref(), ref()
        if not doc.Extension.SaveAs(str(path), 0, 1, null, e, w) or e.value:
            raise RuntimeError(f"写入库件失败：{path.name} ({e.value})")

    try:
        parts = {}
        placements = []
        for c in source_doc.GetComponents(False) or ():
            model = val(c.GetModelDoc2)
            if not model or val(model.GetType) != 1 or val(c.GetSuppression) == 0:
                continue
            key = (val(model.GetPathName), c.ReferencedConfiguration)
            if key not in parts:
                part = sw.NewDocument(sw.GetUserPreferenceStringValue(8), 0, 0, 0)
                docs.append(part)
                bodies = model.GetBodies2(0, False) or ()
                if not bodies and "dummy" not in Path(key[0]).stem.lower():
                    raise RuntimeError("导入子件没有可归档的实体。")
                for body in bodies:
                    feature = part.CreateFeatureFromBody3(val(body.Copy), False, 0)
                    if not feature:
                        raise RuntimeError("导入子件实体复制失败。")
                if len(part.GetBodies2(0, False) or ()) != len(bodies):
                    raise RuntimeError("复制后的实体数量不同。")
                path = folder / (prefix + Path(key[0]).stem + ".SLDPRT")
                save(part, path)
                parts[key] = path
            placements.append((parts[key], tuple(val(c.Transform2.ArrayData))))
        if not placements:
            raise RuntimeError("导入总成没有可归档的零件。")
        assembly = sw.NewDocument(sw.GetUserPreferenceStringValue(9), 0, 0, 0)
        docs.append(assembly)
        math_util = val(sw.GetMathUtility)
        math_util._FlagAsMethod("CreateTransform")
        for file, transform in placements:
            c = assembly.AddComponent5(str(file), 0, "", False, "", *transform[9:12])
            if not c:
                raise RuntimeError("归档零件插入失败。")
            c.Transform2 = math_util.CreateTransform(com.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, transform))
            assembly.ClearSelection2(True)
            if not c.Select4(False, null, False):
                raise RuntimeError("归档零件无法定位。")
            val(assembly.FixComponent)
            if np.max(np.abs(np.asarray(val(c.Transform2.ArrayData)) - transform)) > TOL:
                raise RuntimeError("归档零件位置不符。")
        save(assembly, folder / (prefix + Path(val(source_doc.GetPathName)).name))
    finally:
        for doc in reversed(docs):
            sw.CloseDoc(val(doc.GetTitle))


def library_part(sw, source, label, root):
    source, root = Path(source).resolve(), Path(root).resolve()
    if source.is_relative_to(root):
        if not source.is_file():
            raise FileNotFoundError(source)
        return str(source)
    root.mkdir(parents=True, exist_ok=True)
    label = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", label).strip(" .")[:60] or "配件"
    folder = root / label
    if folder.exists():
        manifest = folder / "配件来源.json"
        if not manifest.is_file() or normpath(json.loads(manifest.read_text(encoding="utf8"))["source"]) != normpath(str(source)):
            folder = root / (label + "-" + hashlib.sha256(str(source).encode()).hexdigest()[:8])
    manifest = folder / "配件来源.json"
    if manifest.is_file():
        record = json.loads(manifest.read_text(encoding="utf8"))
        if normpath(record["source"]) != normpath(str(source)) or not all((folder / n).is_file() for n in record["files"]):
            raise ValueError("配件库文件不完整或来源不同：" + str(folder))
        return str(folder / record["main"])
    folder.mkdir(exist_ok=True)
    if any(folder.iterdir()):
        raise ValueError("目标目录已有未登记的文件：" + str(folder))
    original = sw.ActiveDoc
    source_doc = sw.GetOpenDocumentByName(str(source))
    opened_source = not source_doc
    receiver = None
    try:
        kind = 2 if source.suffix.lower() == ".sldasm" else 1
        source_doc = sw.OpenDoc6(str(source), kind, 1, "", ref(), ref())
        if not source_doc:
            raise ValueError("无法打开配件源文件：" + str(source))
        sw.ActivateDoc3(val(source_doc.GetTitle), False, 2, ref())
        if normpath(val(sw.ActiveDoc.GetPathName)) != normpath(str(source)):
            raise RuntimeError("无法激活配件源文件。")
        prefix = "CY_" + folder.name + "_"
        main = folder / (prefix + source.name)
        deps = sw.GetDocumentDependencies2(str(source), True, True, False) or ()
        if kind == 2 and any("IC~~" in path for path in deps[1::2]):
            snapshot_imported_assembly(sw, source_doc, folder, prefix)
        else:
            result = subprocess.run(
                [str(ASSETS / "PackModel.exe"), str(source), str(folder), prefix],
                capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=150,
            )
            if result.returncode or not main.is_file():
                raise RuntimeError("SOLIDWORKS 打包失败：" + result.stderr.decode("mbcs", "replace"))
        receiver = sw.OpenDoc6(str(main), kind, 1, "", ref(), ref())
        if not receiver or normpath(val(receiver.GetPathName)) != normpath(str(main)):
            raise RuntimeError("库内模型无法独立打开。")
        if kind == 2:
            children = receiver.GetComponents(False) or ()
            if not children:
                raise RuntimeError("库内总成没有子零件。")
            for child in children:
                if val(child.IsVirtual):
                    continue
                file = Path(val(child.GetPathName)).resolve()
                if not file.is_relative_to(folder) or not file.is_file():
                    raise RuntimeError("子零件未正确指向配件库：" + str(file))
        files = sorted(p.name for p in folder.iterdir() if p.is_file() and not p.name.startswith("~"))
        manifest.write_text(
            json.dumps(dict(source=str(source), main=main.name, files=files), ensure_ascii=False, indent=2),
            encoding="utf8",
        )
        return str(main)
    finally:
        if receiver:
            sw.CloseDoc(val(receiver.GetTitle))
        if opened_source and source_doc:
            sw.CloseDoc(val(source_doc.GetTitle))
        if original:
            sw.ActivateDoc3(val(original.GetTitle), False, 2, ref())


def planar_holes(face):
    """Only complete circular inner loops on the actual mounting face."""
    result = []
    for loop in val(face.GetLoops) or ():
        if val(loop.IsOuter):
            continue
        center = None
        radius = length = 0.0
        for edge in val(loop.GetEdges) or ():
            curve = val(edge.GetCurve)
            if not val(curve.IsCircle):
                break
            p = np.array(val(curve.CircleParams), dtype=float)
            if center is None:
                center, radius = p[:3], p[6]
            if np.linalg.norm(center - p[:3]) > TOL or abs(radius - p[6]) > TOL:
                break
            params = val(edge.GetCurveParams2)
            length += abs(curve.GetLength3(params[6], params[7]))
        else:
            if center is not None and abs(length - 2 * np.pi * radius) < TOL:
                result.append((center, 2 * radius))
    return result


def planar_open_arcs(face, min_dia=0.030, min_sweep_deg=175.0):
    """Extract large open U-slot circular arcs (175°..355°) on planar face perimeters."""
    n = outward(face)
    result = []
    for loop in val(face.GetLoops) or ():
        edges = val(loop.GetEdges) or ()
        if len(edges) < 2:
            continue
        for edge in edges:
            curve = val(edge.GetCurve)
            if not val(curve.IsCircle):
                continue
            p = np.asarray(val(curve.CircleParams), dtype=float)
            center, radius = p[:3], float(p[6])
            dia = 2.0 * radius
            if dia < min_dia:
                continue
            params = val(edge.GetCurveParams2)
            length = abs(curve.GetLength3(params[6], params[7]))
            sweep_deg = math.degrees(length / radius) if radius > 1e-9 else 0.0
            if sweep_deg < min_sweep_deg or sweep_deg > 355.0:
                continue
            p0 = np.asarray(params[:3], dtype=float)
            p1 = np.asarray(params[3:6], dtype=float)
            mid = 0.5 * (p0 + p1) - center
            mid = mid - np.dot(mid, n) * n
            m_len = float(np.linalg.norm(mid))
            if m_len > 1e-6:
                open_dir = mid / m_len
                if sweep_deg < 180.0:
                    open_dir = -open_dir
            else:
                arc_mid = np.asarray(curve.Evaluate2(0.5 * (params[6] + params[7]), 0)[:3], dtype=float) - center
                arc_mid = arc_mid - np.dot(arc_mid, n) * n
                am_len = float(np.linalg.norm(arc_mid))
                if am_len < 1e-6:
                    continue
                open_dir = -arc_mid / am_len
            if not any(np.linalg.norm(center - prev[0]) < TOL and abs(dia - prev[1]) < TOL for prev in result):
                result.append((center, dia, open_dir, sweep_deg))
    return result


def planar_inner_loops(face):
    """Extract both full circular holes and non-circular inner loops (for slot patterns)."""
    holes = []
    slot_loops = []
    for loop in val(face.GetLoops) or ():
        if val(loop.IsOuter):
            continue
        edges = val(loop.GetEdges) or ()
        if not edges:
            continue
        center = None
        radius = length = 0.0
        is_full_circle = True
        arcs = []
        for edge in edges:
            curve = val(edge.GetCurve)
            if val(curve.IsCircle):
                p = np.asarray(val(curve.CircleParams), dtype=float)
                arcs.append((p[:3], 2.0 * p[6]))
                if is_full_circle:
                    if center is None:
                        center, radius = p[:3], p[6]
                    if np.linalg.norm(center - p[:3]) > TOL or abs(radius - p[6]) > TOL:
                        is_full_circle = False
                    else:
                        params = val(edge.GetCurveParams2)
                        length += abs(curve.GetLength3(params[6], params[7]))
            else:
                is_full_circle = False
        if is_full_circle and center is not None and abs(length - 2 * np.pi * radius) < TOL:
            holes.append((center, 2.0 * radius))
        elif arcs:
            slot_loops.append((len(edges), arcs))
    return holes, slot_loops


def hole_groups(holes, binding):
    for center, dia in holes:
        if abs(dia - binding["diameter"]) > TOL:
            continue
        if all(
            any(
                abs(d - n["diameter"]) < TOL and np.linalg.norm(p - center - n["delta"]) < TOL
                for p, d in holes
            )
            for n in binding["neighbors"]
        ):
            yield center


def slot_centers(face, pattern):
    """Match the central opening and each neighboring slot as distinct inner loops."""
    _, loops = planar_inner_loops(face)
    wanted_counts = {group["edges"] for group in pattern}
    loops = [(ec, arcs) for ec, arcs in loops if ec in wanted_counts]
    if not loops:
        return []
    anchor = pattern[0]["arcs"][0]
    centers = []
    for edge_count, arcs in loops:
        if edge_count != pattern[0]["edges"]:
            continue
        for point_on_arc, diameter in arcs:
            if abs(diameter - anchor["diameter"]) > TOL:
                continue
            center = point_on_arc - anchor["delta"]
            if any(np.linalg.norm(c - center) < TOL for c in centers):
                continue
            used = set()
            for group in pattern:
                for i, (count, candidates) in enumerate(loops):
                    if i in used or count != group["edges"]:
                        continue
                    if all(
                        any(
                            abs(d - expected["diameter"]) < TOL
                            and np.linalg.norm(p - center - expected["delta"]) < TOL
                            for p, d in candidates
                        )
                        for expected in group["arcs"]
                    ):
                        used.add(i)
                        break
                else:
                    break
            else:
                centers.append(center)
    return centers


def on_plane(model, b):
    normal = np.array(b["normal"], dtype=float)
    results = []
    for body in model.GetBodies2(0, False) or ():
        for face in val(body.GetFaces) or ():
            surface = val(face.GetSurface)
            if not val(surface.IsPlane):
                continue
            pr = np.asarray(val(surface.PlaneParams), dtype=float)
            if abs(abs(pr[:3] @ normal) - 1) > 1e-6 or abs(pr[3:6] @ normal - b["level"]) > TOL:
                continue
            if b.get("rail_run"):
                pts = [p for p, d in planar_holes(face) if abs(d - b["diameter"]) < TOL]
                for center, axis, count in hole_runs(pts, 0.06, TOL):
                    if abs(axis @ np.array(b["rail_axis"], dtype=float)) < 0.99999:
                        continue
                    if not any(np.linalg.norm(row[0] - center) < TOL for row in results):
                        results.append((center, axis, count))
                continue
            if b.get("open_arc"):
                holes = planar_holes(face)
                open_arcs = planar_open_arcs(face)
                exp_dir = np.asarray(b["open_dir"], dtype=float) if b.get("open_dir") else None
                centers = []
                for center, dia, odir, _ in open_arcs:
                    if abs(dia - b["diameter"]) > TOL:
                        continue
                    if exp_dir is not None and float(np.dot(odir, exp_dir)) < 0.99:
                        continue
                    if all(
                        any(
                            abs(d - n["diameter"]) < TOL and np.linalg.norm(p - center - n["delta"]) < TOL
                            for p, d in holes
                        )
                        for n in b["neighbors"]
                    ):
                        centers.append(center)
            else:
                centers = (
                    slot_centers(face, b["slot_pattern"])
                    if "slot_pattern" in b
                    else hole_groups(planar_holes(face), b)
                )
            for pt in centers:
                if all(np.linalg.norm(prev - pt) > TOL for prev in results):
                    results.append(pt)
    return results


# ---------------------------------------------------------------------------
# Universal canonical rule templates & rotation-invariant SW plate analyzer
# ---------------------------------------------------------------------------

def canonical_templates(data):
    """Build rotation-invariant geometric templates for every learned non-rail rule."""
    templates = []
    seen_keys = set()
    for b in data.get("bindings", []):
        if b.get("rail_run"):
            continue
        rule_name = b["rule"]
        if rule_name not in data.get("rules", {}):
            continue
        is_slot = "slot_pattern" in b
        is_open_arc = bool(b.get("open_arc"))
        n_vec = np.asarray(b["normal"], dtype=float)
        n_vec = n_vec / np.linalg.norm(n_vec)
        if is_slot:
            all_arcs = [(np.asarray(a["delta"], dtype=float), float(a["diameter"])) for g in b["slot_pattern"] for a in g["arcs"]]
            pivot = next((p for p, _ in all_arcs if np.linalg.norm(p) > 1e-7), None)
            basis = oriented_basis(n_vec, pivot)
            sig = tuple(
                (
                    g["edges"],
                    tuple(
                        sorted(
                            (
                                round(float(np.dot(a["delta"], basis[0])), 4),
                                round(abs(float(np.dot(a["delta"], basis[1]))), 4),
                                round(float(a["diameter"]), 4),
                            )
                            for a in g["arcs"]
                        )
                    ),
                )
                for g in b["slot_pattern"]
            )
        elif is_open_arc:
            ns = b.get("neighbors", [])
            pivot = np.asarray(b["open_dir"], dtype=float) if b.get("open_dir") else (np.asarray(ns[0]["delta"], dtype=float) if ns else None)
            basis = oriented_basis(n_vec, pivot)
            sig = (
                round(float(b["diameter"]), 4),
                tuple(
                    sorted(
                        (
                            round(float(np.dot(n["delta"], basis[0])), 4),
                            round(float(np.dot(n["delta"], basis[1])), 4),
                            round(float(n["diameter"]), 4),
                        )
                        for n in ns
                    )
                ),
            )
        else:
            ns = b.get("neighbors", [])
            pivot = np.asarray(ns[0]["delta"], dtype=float) if ns else None
            basis = oriented_basis(n_vec, pivot)
            sig = (
                round(float(b["diameter"]), 4),
                tuple(
                    sorted(
                        (
                            round(float(np.dot(n["delta"], basis[0])), 4),
                            round(abs(float(np.dot(n["delta"], basis[1]))), 4),
                            round(float(n["diameter"]), 4),
                        )
                        for n in ns
                    )
                ),
            )
        key = (rule_name, is_slot, is_open_arc, sig)
        if key in seen_keys:
            # Prefer a binding that has reverse_pose if earlier one didn't
            for t in templates:
                if t["_key"] == key and "reverse_pose" in b and not t["reverse_pose"]:
                    t["reverse_pose"] = b["reverse_pose"]
                    t["basis"] = basis
                    t["rotation"] = np.asarray(b["rotation"], dtype=float)
                    t["translation"] = np.asarray(b["translation"], dtype=float)
                    t["orientation"] = b.get("orientation", "正装")
            continue
        seen_keys.add(key)
        templates.append(
            dict(
                _key=key,
                rule=rule_name,
                slot=is_slot,
                open_arc=is_open_arc,
                diameter=float(b["diameter"]),
                neighbors=[dict(delta=np.asarray(n["delta"], dtype=float), diameter=float(n["diameter"])) for n in b.get("neighbors", [])],
                slot_pattern=b.get("slot_pattern"),
                basis=basis,
                rotation=np.asarray(b["rotation"], dtype=float),
                translation=np.asarray(b["translation"], dtype=float),
                orientation=b.get("orientation", "反装" if is_slot else "正装"),
                reverse_pose=b.get("reverse_pose"),
                blocked_orientation=b.get("blocked_orientation", ""),
            )
        )
    return templates


def _match_slot_rotated(slot_loops, normal, tpl, tol=AUTO_TOL):
    """Match a slot_pattern template in ANY in-plane rotation on a planar face."""
    pattern = tpl["slot_pattern"]
    wanted_counts = {g["edges"] for g in pattern}
    loops = [(ec, arcs) for ec, arcs in slot_loops if ec in wanted_counts]
    if len(loops) < len(pattern):
        return []
    g0 = pattern[0]
    a0 = g0["arcs"][0]
    d0 = float(a0["diameter"])
    delta0 = np.asarray(a0["delta"], dtype=float)
    # Find a second distinct arc in the pattern to resolve rotation
    a1 = None
    for g in pattern:
        for cand in g["arcs"]:
            if np.linalg.norm(np.asarray(cand["delta"], dtype=float) - delta0) > 0.002:
                a1 = cand
                break
        if a1:
            break
    if a1 is None:
        return []
    d1 = float(a1["diameter"])
    delta1 = np.asarray(a1["delta"], dtype=float)
    sep = float(np.linalg.norm(delta1 - delta0))
    src_basis = oriented_basis(tpl["basis"][2], delta1 - delta0)

    all_arcs = [(p, d) for _, arcs in loops for p, d in arcs]
    found = []
    for ec, arcs in loops:
        if ec != g0["edges"]:
            continue
        for p0, pd0 in arcs:
            if abs(pd0 - d0) > tol:
                continue
            for p1, pd1 in all_arcs:
                if abs(pd1 - d1) > tol:
                    continue
                if abs(float(np.linalg.norm(p1 - p0)) - sep) > tol:
                    continue
                try:
                    dst_basis = oriented_basis(normal, p1 - p0)
                except ValueError:
                    continue
                rot = src_basis.T @ dst_basis
                center = p0 - delta0 @ rot
                if any(np.linalg.norm(c - center) < tol * 2 for c, _ in found):
                    continue
                used = set()
                ok = True
                for group in pattern:
                    matched_group = False
                    for li, (lec, larcs) in enumerate(loops):
                        if li in used or lec != group["edges"]:
                            continue
                        if all(
                            any(
                                abs(ad - float(exp["diameter"])) < tol
                                and np.linalg.norm(ap - (center + np.asarray(exp["delta"], dtype=float) @ rot)) < tol
                                for ap, ad in larcs
                            )
                            for exp in group["arcs"]
                        ):
                            used.add(li)
                            matched_group = True
                            break
                    if not matched_group:
                        ok = False
                        break
                if ok:
                    found.append((center, rot))
                    break
    return found


def _match_face_templates(holes, slot_loops, open_arcs, normal, templates, has_rail, tol=AUTO_TOL):
    """Match all learned templates + rail runs on one planar face in ANY rotation."""
    hits = []
    if has_rail:
        pts = [p for p, d in holes if abs(d - 0.0051) < tol]
        if len(pts) >= 3:
            for center, axis, count in hole_runs(pts, 0.060, tol):
                hits.append(
                    dict(
                        rule="HGH20",
                        rail_run=True,
                        center=np.asarray(center, dtype=float),
                        axis=np.asarray(axis, dtype=float),
                        count=int(count),
                        normal=normal,
                    )
                )

    for tpl in templates:
        if tpl["slot"]:
            if not slot_loops:
                continue
            for center, rot in _match_slot_rotated(slot_loops, normal, tpl, tol):
                # Re-express rot relative to tpl["basis"]
                hits.append(
                    dict(
                        rule=tpl["rule"],
                        rail_run=False,
                        slot=True,
                        open_arc=False,
                        center=center,
                        normal=normal,
                        rotation=tpl["rotation"] @ rot,
                        translation=tpl["translation"] @ rot,
                        orientation=tpl["orientation"],
                        reverse_pose=None,
                        blocked=tpl["blocked_orientation"],
                        diameter=tpl["diameter"],
                    )
                )
            continue

        if tpl.get("open_arc"):
            if not open_arcs:
                continue
            ns = tpl["neighbors"]
            matched_centers = []
            for p0, d0, odir, _ in open_arcs:
                if abs(d0 - tpl["diameter"]) > tol:
                    continue
                if any(np.linalg.norm(p0 - mc) < tol * 2 for mc in matched_centers):
                    continue
                try:
                    dst_basis = oriented_basis(normal, odir)
                except ValueError:
                    continue
                rot = tpl["basis"].T @ dst_basis
                if all(
                    any(
                        abs(hd - nb["diameter"]) < tol and np.linalg.norm(hp - (p0 + nb["delta"] @ rot)) < tol
                        for hp, hd in holes
                    )
                    for nb in ns
                ):
                    matched_centers.append(p0)
                    rev = None
                    if tpl["reverse_pose"]:
                        rp = tpl["reverse_pose"]
                        rev = dict(
                            rotation=np.asarray(rp["rotation"], dtype=float) @ rot,
                            translation=np.asarray(rp["translation"], dtype=float) @ rot,
                        )
                    hits.append(
                        dict(
                            rule=tpl["rule"],
                            rail_run=False,
                            slot=False,
                            open_arc=True,
                            center=p0,
                            normal=normal,
                            rotation=tpl["rotation"] @ rot,
                            translation=tpl["translation"] @ rot,
                            orientation=tpl["orientation"],
                            reverse_pose=rev,
                            blocked=tpl["blocked_orientation"],
                            diameter=tpl["diameter"],
                        )
                    )
            continue

        # Circular hole pattern
        ns = tpl["neighbors"]
        matched_centers = []
        for p0, d0 in holes:
            if abs(d0 - tpl["diameter"]) > tol:
                continue
            if any(np.linalg.norm(p0 - mc) < tol * 2 for mc in matched_centers):
                continue
            if not ns:
                dst_basis = oriented_basis(normal)
                rot = tpl["basis"].T @ dst_basis
                matched_centers.append(p0)
                rev = None
                if tpl["reverse_pose"]:
                    rp = tpl["reverse_pose"]
                    rev = dict(
                        rotation=np.asarray(rp["rotation"], dtype=float) @ rot,
                        translation=np.asarray(rp["translation"], dtype=float) @ rot,
                    )
                hits.append(
                    dict(
                        rule=tpl["rule"],
                        rail_run=False,
                        slot=False,
                        center=p0,
                        normal=normal,
                        rotation=tpl["rotation"] @ rot,
                        translation=tpl["translation"] @ rot,
                        orientation=tpl["orientation"],
                        reverse_pose=rev,
                        blocked=tpl["blocked_orientation"],
                        diameter=tpl["diameter"],
                    )
                )
                continue

            n0 = ns[0]
            dist0 = float(np.linalg.norm(n0["delta"]))
            for p1, d1 in holes:
                if abs(d1 - n0["diameter"]) > tol:
                    continue
                if abs(float(np.linalg.norm(p1 - p0)) - dist0) > tol:
                    continue
                try:
                    dst_basis = oriented_basis(normal, p1 - p0)
                except ValueError:
                    continue
                rot = tpl["basis"].T @ dst_basis
                if all(
                    any(
                        abs(hd - nb["diameter"]) < tol and np.linalg.norm(hp - (p0 + nb["delta"] @ rot)) < tol
                        for hp, hd in holes
                    )
                    for nb in ns
                ):
                    matched_centers.append(p0)
                    rev = None
                    if tpl["reverse_pose"]:
                        rp = tpl["reverse_pose"]
                        rev = dict(
                            rotation=np.asarray(rp["rotation"], dtype=float) @ rot,
                            translation=np.asarray(rp["translation"], dtype=float) @ rot,
                        )
                    hits.append(
                        dict(
                            rule=tpl["rule"],
                            rail_run=False,
                            slot=False,
                            center=p0,
                            normal=normal,
                            rotation=tpl["rotation"] @ rot,
                            translation=tpl["translation"] @ rot,
                            orientation=tpl["orientation"],
                            reverse_pose=rev,
                            blocked=tpl["blocked_orientation"],
                            diameter=tpl["diameter"],
                        )
                    )
                    break
    return hits


def _body_plate_quad(body):
    """Build a representative 3D plate rectangle (4 corners in meters) from a thin-plate body's bbox."""
    bb = np.asarray(val(body.GetBodyBox), dtype=float)
    lo, hi = bb[:3], bb[3:6]
    dims = hi - lo
    if np.max(dims) < 0.04:
        return None
    thin_axis = int(np.argmin(dims))
    mid = 0.5 * (lo[thin_axis] + hi[thin_axis])
    axes = [i for i in range(3) if i != thin_axis]
    corners = []
    for a_val, b_val in ((lo[axes[0]], lo[axes[1]]), (hi[axes[0]], lo[axes[1]]), (hi[axes[0]], hi[axes[1]]), (lo[axes[0]], hi[axes[1]])):
        pt = [0.0, 0.0, 0.0]
        pt[thin_axis] = mid
        pt[axes[0]] = a_val
        pt[axes[1]] = b_val
        corners.append(pt)
    return corners


def analyze_part_plates(model, templates, has_rail):
    """Inspect a SOLIDWORKS PartDoc once: find all hole patterns, plate thicknesses, and guide quads."""
    entries = []
    quads = []
    raw_faces = []  # Also collected for CAD-to-SW matching
    for body in model.GetBodies2(0, False) or ():
        bb = np.asarray(val(body.GetBodyBox), dtype=float)
        dims = bb[3:6] - bb[:3]
        if not _is_plate_like_body(dims):
            continue
        quad = _body_plate_quad(body)
        if quad:
            quads.append(quad)

        # Collect major planar mounting faces (area >= 10 cm^2) to skip tiny edges/fillets/teeth instantly
        face_infos = []
        for face in val(body.GetFaces) or ():
            if float(val(face.GetArea)) < 0.001:
                continue
            surf = val(face.GetSurface)
            if not val(surf.IsPlane):
                continue
            loops = val(face.GetLoops) or ()
            if len(loops) < 2:  # Needs at least outer loop + 1 inner loop
                continue
            holes, slot_loops = planar_inner_loops(face)
            open_arcs = planar_open_arcs(face)
            if len(holes) + len(slot_loops) + len(open_arcs) < 2:
                continue
            n = outward(face)
            pr = np.asarray(val(surf.PlaneParams), dtype=float)
            level = float(pr[3:6] @ n)
            face_infos.append(dict(face=face, normal=n, level=level, holes=holes, slot_loops=slot_loops, open_arcs=open_arcs))
            raw_faces.append(dict(normal=n, level=level, holes=holes, dims=dims.tolist()))

        # Estimate plate thickness for each face from opposing parallel face on same body
        for fi in face_infos:
            thickness = 0.0
            for other in face_infos:
                if other is fi:
                    continue
                if np.dot(fi["normal"], other["normal"]) < -0.999:
                    dist = abs(fi["level"] + other["level"])
                    if 0.002 <= dist <= 0.060 and (thickness == 0.0 or dist < thickness):
                        thickness = dist
            fi["thickness"] = thickness

        # Match rules on each face
        body_hits = []
        for fi in face_infos:
            for h in _match_face_templates(fi["holes"], fi["slot_loops"], fi["open_arcs"], fi["normal"], templates, has_rail):
                h["thickness"] = fi["thickness"]
                body_hits.append(h)

        # Deduplicate opposite faces of the SAME through-hole on a plate!
        used = [False] * len(body_hits)
        for i, h in enumerate(body_hits):
            if used[i]:
                continue
            used[i] = True
            paired = None
            for j in range(i + 1, len(body_hits)):
                if used[j]:
                    continue
                o = body_hits[j]
                if o["rule"] != h["rule"] or o["rail_run"] != h["rail_run"]:
                    continue
                if np.dot(h["normal"], o["normal"]) > -0.999:
                    continue
                diff = o["center"] - h["center"]
                along = abs(float(np.dot(diff, h["normal"])))
                perp = float(np.linalg.norm(diff - np.dot(diff, h["normal"]) * h["normal"]))
                max_t = max(h["thickness"], o["thickness"], 0.025) + 0.001
                if perp < AUTO_TOL * 2 and along <= max_t:
                    used[j] = True
                    paired = o
                    break
            # Pick deterministic primary face (prefer +Z/+Y/+X outward normal for consistency)
            primary, opposite = h, paired
            if opposite is not None:
                score_p = (round(float(primary["normal"][2]), 3), round(float(primary["normal"][1]), 3), round(float(primary["normal"][0]), 3))
                score_o = (round(float(opposite["normal"][2]), 3), round(float(opposite["normal"][1]), 3), round(float(opposite["normal"][0]), 3))
                if score_o > score_p:
                    primary, opposite = opposite, primary
            primary["opposite"] = opposite
            entries.append(primary)
    return dict(entries=entries, quads=quads, raw_faces=raw_faces)


def _should_skip_component(comp, library_root, rule_paths):
    path = val(comp.GetPathName)
    name = comp.Name2
    low = (Path(path).name + " " + name).lower()
    if any(kw in low for kw in _SKIP_PART_KEYWORDS):
        return True
    if library_root:
        try:
            if Path(path).resolve().is_relative_to(Path(library_root).resolve()):
                return True
        except Exception:
            pass
    if normpath(path) in rule_paths or Path(path).name.lower() in rule_paths:
        return True
    return False


class Assembly:
    def __init__(self):
        try:
            self.sw = com.GetActiveObject("SldWorks.Application")
        except pythoncom.com_error:
            raise RuntimeError("请先启动 SOLIDWORKS，打开一个已保存的装配体。") from None
        self.doc = self.sw.ActiveDoc
        if not self.doc or val(self.doc.GetType) != 2 or not val(self.doc.GetPathName):
            raise RuntimeError("当前文档需要是已保存的 SLDASM 装配体。")
        self.path = val(self.doc.GetPathName)
        self.config = self.doc.ConfigurationManager.ActiveConfiguration.Name

    def check_active(self):
        active = self.sw.ActiveDoc
        if (
            not active
            or normpath(val(active.GetPathName)) != normpath(self.path)
            or active.ConfigurationManager.ActiveConfiguration.Name != self.config
        ):
            raise RuntimeError("活动装配或配置已切换，请重新扫描。")

    def ensure_editable(self):
        self.check_active()
        edit = val(self.doc.GetEditTargetComponent)
        if (edit and edit.Name2 != Path(self.path).stem) or val(self.doc.GetActiveSketch2):
            raise RuntimeError("请先退出草图或零件编辑，再执行添加。")
        if val(self.doc.IsOpenedReadOnly):
            raise RuntimeError("当前装配以只读方式打开。")

    def highlight_plate(self, plate_name):
        """Highlight a plate component in SOLIDWORKS so the engineer can inspect it visually."""
        self.check_active()
        null = com.VARIANT(pythoncom.VT_DISPATCH, None)
        for c in self.doc.GetComponents(False) or ():
            if c.Name2 == plate_name:
                self.doc.ClearSelection2(True)
                c.Select4(False, null, False)
                val(self.doc.GraphicsRedraw2)
                return True
        return False

    def scan(self, data, progress=lambda s: None, settings=None, auto_discover=True):
        prior = self.sw.CommandInProgress
        try:
            self.sw.CommandInProgress = True
            return self._scan(data, progress, settings, auto_discover=auto_discover)
        finally:
            self.sw.CommandInProgress = prior

    def _collect_existing(self, data):
        parts = {}
        existing = {}
        aliases = {
            normpath(p): normpath(r["part"])
            for r in data["rules"].values()
            for p in [r["part"], *r.get("source_paths", [])]
        }
        wanted = set(aliases)
        wanted.update(Path(p).name.lower() for p in aliases)
        for c in self.doc.GetComponents(False) or ():
            if val(c.GetSuppression) == 0:
                continue
            name = c.Name2
            parts[name] = c
            path = val(c.GetPathName)
            rail_file = Path(path).parent.name == "定长" and Path(path).parent.parent.name in ("HGH20", "HGH25")
            if normpath(path) in wanted or Path(path).name.lower() in wanted or rail_file:
                key = normpath(component_key(c))
                existing.setdefault(aliases.get(key, key), []).append((c, pose(c), c.ReferencedConfiguration))
        return parts, existing, wanted

    def _classify_row(self, row, transforms, requested, existing, data, b_dia, rail_info, series):
        rule = row["rule"]
        h = row["h"]
        candidates = existing.get(normpath(rule["part"]), [])
        if rail_info:
            other = "HGH25" if series == "HGH20" else "HGH20"
            candidates = candidates + existing.get(normpath(str(rail_path(data["library_root"], other, rail_info["count"]))), [])
        matches = [
            (c, ch, cfg)
            for c, ch, cfg in candidates
            if any(np.linalg.norm(ch[3, :3] - t[3, :3]) < 0.0003 for t in transforms.values())
        ]
        if matches:
            c, ch, cfg = matches[0]
            # Circular 4-bolt flange bearings (CFC6005) are 90°-symmetric around local Z shaft axis
            sym_rots = (
                (
                    np.eye(3),
                    np.array([[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]]),
                    np.array([[-1.0, 0.0, 0.0], [0.0, -1.0, 0.0], [0.0, 0.0, 1.0]]),
                    np.array([[0.0, 1.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 0.0, 1.0]]),
                )
                if rule["name"] in ("CFC6005", "CFC6005 · 开口U槽")
                else (np.eye(3),)
            )
            actual = next(
                (
                    mode
                    for mode, t in transforms.items()
                    if np.linalg.norm(ch[3, :3] - t[3, :3]) < 0.0003
                    and any(np.max(np.abs(ch[:3, :3] - (sr @ t[:3, :3]))) < 0.0005 for sr in sym_rots)
                ),
                None,
            )
            if (
                len(matches) == 1
                and actual
                and (val(c.IsFixed) or val(c.GetMates) or val(c.IsPatternInstance))
                and cfg == rule["config"]
            ):
                note = c.Name2 if actual == requested else f"已按{actual}安装，本次选择{requested}。"
                row.update(state="已装", note=note, orientation=actual, h=ch)
                if rail_info:
                    row["rail"]["series"] = Path(val(c.GetPathName)).parent.parent.name
            else:
                row.update(state="待核对", note="已有同款零件占位，方向、配置或数量不同。")
        if row["state"] == "待添加" and any(
            np.linalg.norm(ch[3, :3] - h[3, :3]) < max(0.001, b_dia * 0.25)
            for lst in existing.values()
            for _, ch, _ in lst
        ):
            row.update(state="待核对", note="孔位附近已有库内零件，需核对占位。")
        if not Path(rule.get("template", rule["part"])).is_file() and row["state"] == "待添加":
            row.update(state="待核对", note="标准配件库文件未找到。")
        if requested not in transforms and row["state"] == "待添加":
            row.update(state="待核对", note=row["binding"].get("blocked_orientation", "请先登记另一朝向样件。"))

    def _scan(self, data, progress, settings, auto_discover=True):
        settings = settings or {}
        side = settings.get("side", "两侧")
        orientation = settings.get("orientation", "按孔位记忆")
        wanted_rule = settings.get("rule", "全部孔型")
        series = wanted_rule if wanted_rule in ("HGH20", "HGH25") else settings.get("rail_series", "HGH20")
        bindings = [
            b
            for b in data["bindings"]
            if normpath(b["assembly"]) == normpath(self.path)
            and b.get("assembly_config", self.config) == self.config
        ]
        if wanted_rule != "全部孔型":
            bindings = [
                b
                for b in bindings
                if b["rule"] == wanted_rule or (b.get("rail_run") and wanted_rule in ("HGH20", "HGH25"))
            ]

        progress("正在读取装配零件…")
        parts, existing, wanted_paths = self._collect_existing(data)
        cache = {}
        rows = []
        covered_world = []  # (plate_name, rule_family, world_center_3d)

        # ---- Phase 1: Scan saved bindings (exact memory + exclusions) ----
        for idx, b in enumerate(bindings):
            if side != "两侧" and b.get("side") in ("左侧", "右侧") and b["side"] != side:
                continue
            progress(f"正在核对已记忆板面 {idx + 1} / {len(bindings)}")
            if b["rule"] not in data["rules"]:
                continue
            rule = data["rules"][b["rule"]]
            plate = parts.get(b["plate"])
            base = {"binding": b, "rule": rule, "plate": plate, "center": None, "h": None, "auto": False}
            if (
                plate is None
                or plate.ReferencedConfiguration != b["configuration"]
                or (
                    normpath(component_key(plate)) != normpath(b["model"])
                    and not (b.get("legacy_name") and Path(val(plate.GetPathName)).name == b["model"])
                )
            ):
                rows.append(dict(base, state="待核对", note="板件缺失、已压缩或配置已变。"))
                continue
            model = val(plate.GetModelDoc2)
            if not model or model.ConfigurationManager.ActiveConfiguration.Name != plate.ReferencedConfiguration:
                rows.append(dict(base, state="待核对", note="请解析轻化板件并核对所用配置。"))
                continue
            template = {k: b[k] for k in ("normal", "level", "diameter", "neighbors")}
            if "slot_pattern" in b:
                template["slot_pattern"] = b["slot_pattern"]
            if b.get("open_arc"):
                template["open_arc"] = True
                template["open_dir"] = b.get("open_dir")
            if b.get("rail_run"):
                template["rail_axis"] = b["rail_axis"]
            cachekey = (val(plate.GetPathName), b["configuration"], json.dumps(template, sort_keys=True))
            if cachekey not in cache:
                cache[cachekey] = on_plane(model, b)
            if not cache[cachekey]:
                rows.append(dict(base, state="待核对", note="该板面未找到记忆中的完整孔组。"))
            for found in cache[cachekey]:
                center = found[0] if b.get("rail_run") else found
                board = pose(plate)
                wcenter = point(center, board)
                location = b.get("side", "未登记")
                if location == "未登记" and self.path in data.get("side_planes", {}):
                    plane = data["side_planes"][self.path]
                    offset = wcenter @ plane["axis"] - plane["level"]
                    location = "中线" if abs(offset) <= TOL else ("右侧" if offset > 0 else "左侧")
                if side != "两侧" and location != side:
                    continue
                default = b.get("orientation", "正装")
                poses = {default: b}
                if "reverse_pose" in b:
                    poses["反装" if default == "正装" else "正装"] = b["reverse_pose"]
                rail_info = {}
                if b.get("rail_run"):
                    _, axis, count = found
                    normal = np.asarray(b["normal"], dtype=float)
                    rotation = np.vstack([np.cross(normal, axis), normal, axis])
                    poses = {"正装": dict(rotation=rotation, translation=np.zeros(3))}
                    if b.get("plate_thickness"):
                        poses["反装"] = dict(
                            rotation=np.vstack([np.cross(-normal, axis), -normal, axis]),
                            translation=-normal * b["plate_thickness"],
                        )
                    file = rail_path(data["library_root"], series, count)
                    rule = dict(data["rules"][series], part=str(file), template=data["rules"][series]["part"], config="默认")
                    half = (0.06 * (count - 1) + 0.04) / 2.0
                    rail_info = dict(
                        series=series,
                        count=count,
                        length=round(half * 2000),
                        segment=[(point(center + s * axis * half, board) * 1000).tolist() for s in (-1, 1)],
                    )
                transforms = {}
                for mode, recipe in poses.items():
                    local = np.eye(4)
                    local[:3, :3] = recipe["rotation"]
                    local[3, :3] = center + recipe["translation"]
                    transforms[mode] = local @ board
                requested = default if orientation == "按孔位记忆" else orientation
                h = transforms.get(requested, transforms[default])
                row = dict(
                    base,
                    center=center,
                    h=h,
                    transforms=transforms,
                    state="待添加",
                    note="",
                    side=location,
                    orientation=requested,
                    world_center=wcenter,
                    rule=rule,
                    rail=rail_info,
                )
                for ex in b["exclude"]:
                    if np.linalg.norm(center - ex["point"]) < TOL:
                        row.update(state="保留", note=ex["reason"])
                if row["state"] != "保留":
                    self._classify_row(row, transforms, requested, existing, data, b["diameter"], rail_info, series)
                rows.append(row)
                rfam = "RAIL" if b.get("rail_run") else b["rule"]
                covered_world.append((b["plate"], rfam, wcenter))

        # ---- Phase 2: Universal Auto-Scan of ALL remaining plates in the assembly ----
        dynamic_guides = []
        if auto_discover:
            templates = canonical_templates(data)
            has_rail = any(r.get("rail") for r in data["rules"].values())
            auto_excludes = [
                ex for ex in data.get("auto_excludes", []) if normpath(ex.get("assembly", "")) == normpath(self.path)
            ]
            candidate_plates = []
            for cname, comp in parts.items():
                if _should_skip_component(comp, data.get("library_root"), wanted_paths):
                    continue
                model = val(comp.GetModelDoc2)
                if not model or val(model.GetType) != 1:
                    continue
                if model.ConfigurationManager.ActiveConfiguration.Name != comp.ReferencedConfiguration:
                    continue
                candidate_plates.append((cname, comp, model))

            # Deduplicate unique part models first so progress & COM calls are minimal
            unique_models = collections.OrderedDict()
            for cname, comp, model in candidate_plates:
                pkey = (val(comp.GetPathName), comp.ReferencedConfiguration)
                if pkey not in unique_models:
                    unique_models[pkey] = (cname, model)

            part_cache = {}
            total_u = len(unique_models)
            for ui, (pkey, (sample_cname, model)) in enumerate(unique_models.items(), 1):
                progress(f"正在智能识别板件 {ui} / {total_u} · {pretty_plate_name(sample_cname)}")
                try:
                    part_cache[pkey] = analyze_part_plates(model, templates, has_rail)
                except Exception:
                    part_cache[pkey] = dict(entries=[], quads=[], raw_faces=[])

            plate_positions_z = []
            for cname, comp, model in candidate_plates:
                pkey = (val(comp.GetPathName), comp.ReferencedConfiguration)
                analysis = part_cache[pkey]
                board = pose(comp)
                for q in analysis["quads"]:
                    wquad = [(point(pt, board) * 1000.0).tolist() for pt in q]
                    dynamic_guides.append(wquad)
                    plate_positions_z.append(sum(p[2] for p in wquad) / 4.0)

            mid_z = (min(plate_positions_z) + max(plate_positions_z)) / 2000.0 if len(plate_positions_z) >= 2 else 0.0

            for cname, comp, model in candidate_plates:
                pkey = (val(comp.GetPathName), comp.ReferencedConfiguration)
                analysis = part_cache.get(pkey)
                if not analysis or not analysis["entries"]:
                    continue
                board = pose(comp)
                for ent in analysis["entries"]:
                    is_rail = ent["rail_run"]
                    rname = series if is_rail else ent["rule"]
                    if wanted_rule != "全部孔型":
                        if is_rail and wanted_rule not in ("HGH20", "HGH25"):
                            continue
                        if not is_rail and rname != wanted_rule:
                            continue
                    center = ent["center"]
                    wcenter = point(center, board)
                    rfam = "RAIL" if is_rail else rname
                    # Skip if already covered by an explicit saved binding on the same plate
                    if any(
                        cp == cname and cr == rfam and np.linalg.norm(wcenter - wc) < max(ent["thickness"] + 0.002, 0.015)
                        for cp, cr, wc in covered_world
                    ):
                        continue
                    # Determine side
                    if self.path in data.get("side_planes", {}):
                        plane = data["side_planes"][self.path]
                        offset = float(wcenter @ plane["axis"] - plane["level"])
                    else:
                        offset = float(wcenter[2] - mid_z)
                    location = "中线" if abs(offset) <= 0.015 else ("右侧" if offset > 0 else "左侧")
                    if side != "两侧" and location != side:
                        continue

                    # Build synthetic binding dict (compatible with row_key / public / apply)
                    syn_binding = dict(
                        assembly=self.path,
                        assembly_config=self.config,
                        plate=cname,
                        model=component_key(comp),
                        configuration=comp.ReferencedConfiguration,
                        rule="HGH20" if is_rail else rname,
                        normal=ent["normal"].tolist(),
                        level=float(center @ ent["normal"]),
                        diameter=0.0051 if is_rail else ent["diameter"],
                        rail_run=is_rail,
                        plate_thickness=ent["thickness"],
                        side=location,
                        orientation=ent.get("orientation", "正装"),
                        blocked_orientation=ent.get("blocked", "另一朝向未登记或可能干涉。"),
                        exclude=[],
                        auto=True,
                    )
                    poses = {}
                    rail_info = {}
                    if is_rail:
                        axis = ent["axis"]
                        count = ent["count"]
                        normal = ent["normal"]
                        poses["正装"] = dict(
                            rotation=np.vstack([np.cross(normal, axis), normal, axis]),
                            translation=np.zeros(3),
                            center=center,
                        )
                        if ent["thickness"] > 0.001 or ent.get("opposite"):
                            opp_c = ent["opposite"]["center"] if ent.get("opposite") else (center - normal * ent["thickness"])
                            opp_n = ent["opposite"]["normal"] if ent.get("opposite") else -normal
                            poses["反装"] = dict(
                                rotation=np.vstack([np.cross(opp_n, axis), opp_n, axis]),
                                translation=np.zeros(3),
                                center=opp_c,
                            )
                            syn_binding["reverse_pose"] = True
                        file = rail_path(data["library_root"], series, count)
                        rule = dict(data["rules"][series], part=str(file), template=data["rules"][series]["part"], config="默认")
                        half = (0.06 * (count - 1) + 0.04) / 2.0
                        rail_info = dict(
                            series=series,
                            count=count,
                            length=round(half * 2000),
                            segment=[(point(center + s * axis * half, board) * 1000).tolist() for s in (-1, 1)],
                        )
                        default = "正装"
                    else:
                        default = ent["orientation"]
                        poses[default] = dict(rotation=ent["rotation"], translation=ent["translation"], center=center)
                        other_mode = "反装" if default == "正装" else "正装"
                        if ent.get("reverse_pose"):
                            rp = ent["reverse_pose"]
                            poses[other_mode] = dict(rotation=rp["rotation"], translation=rp["translation"], center=center)
                            syn_binding["reverse_pose"] = True
                        elif ent.get("opposite") and not ent.get("slot"):
                            opp = ent["opposite"]
                            poses[other_mode] = dict(rotation=opp["rotation"], translation=opp["translation"], center=opp["center"])
                            syn_binding["reverse_pose"] = True
                        rule = data["rules"][rname]

                    transforms = {}
                    for mode, recipe in poses.items():
                        local = np.eye(4)
                        local[:3, :3] = recipe["rotation"]
                        local[3, :3] = recipe["center"] + recipe["translation"]
                        transforms[mode] = local @ board

                    requested = default if orientation == "按孔位记忆" else orientation
                    h = transforms.get(requested, transforms[default])
                    row = dict(
                        binding=syn_binding,
                        rule=rule,
                        plate=comp,
                        center=center,
                        h=h,
                        transforms=transforms,
                        state="待添加",
                        note="",
                        side=location,
                        orientation=requested,
                        world_center=wcenter,
                        rail=rail_info,
                        auto=True,
                    )
                    # Check auto_excludes
                    for ex in auto_excludes:
                        if ex.get("plate") == cname and ex.get("rule") == syn_binding["rule"]:
                            if np.linalg.norm(center - np.asarray(ex["point"], dtype=float)) < AUTO_TOL * 2:
                                row.update(state="保留", note=ex.get("reason", "手动保留"))
                                break
                    if row["state"] != "保留":
                        self._classify_row(row, transforms, requested, existing, data, syn_binding["diameter"], rail_info, series)
                    rows.append(row)
                    covered_world.append((cname, rfam, wcenter))

        # Disallow competing rules at identical world-space locations
        for row in rows:
            if row["state"] != "待添加":
                continue
            for other in rows:
                if other is row or other["h"] is None:
                    continue
                if np.linalg.norm(row["h"][3, :3] - other["h"][3, :3]) < TOL:
                    row.update(state="待核对", note="此位置存在重叠规则或已有占位。")
                    if other["state"] == "待添加":
                        other.update(state="待核对", note=row["note"])
        self.check_active()
        self.last_guides = dynamic_guides
        return rows

    def learn(self, data, name, side=None, orientation="正装", return_binding=False):
        self.check_active()
        sm = self.doc.SelectionManager
        count = sm.GetSelectedObjectCount2(-1)
        if count < 3 or sm.GetSelectedObjectType3(1, -1) != 20 or sm.GetSelectedObjectType3(2, -1) != 2:
            raise ValueError("请依次 Ctrl 选择已装的样件（特征树零件）、板件安装平面、定位孔圆边；可继续选择螺孔圆边。")
        seat = sm.GetSelectedObject6(1, -1)
        plate = sm.GetSelectedObjectsComponent4(2, -1)
        face = sm.GetSelectedObject6(2, -1)
        if not plate or seat.Name2 == plate.Name2 or not val(val(face.GetSurface).IsPlane):
            raise ValueError("第二项必须是另一块零件的平面。")
        file = val(seat.GetPathName)
        if val(seat.IsVirtual) or not Path(file).is_file():
            raise ValueError("请先把样件另存成独立的零件或子装配文件。")
        holes = planar_holes(face)
        selected = []
        for j in range(3, count + 1):
            owner = sm.GetSelectedObjectsComponent4(j, -1)
            if sm.GetSelectedObjectType3(j, -1) != 1 or not owner or owner.Name2 != plate.Name2:
                raise ValueError("孔边必须在同一块板件上。")
            edge = sm.GetSelectedObject6(j, -1)
            curve = val(edge.GetCurve)
            if not val(curve.IsCircle):
                raise ValueError("请选圆孔的圆形边线。")
            cp = np.array(val(curve.CircleParams))
            match = next(((p, d) for p, d in holes if np.linalg.norm(cp[:3] - p) < TOL and abs(d - 2 * cp[6]) < TOL), None)
            if match is None:
                raise ValueError("选中的圆边不在指定安装面上的完整圆孔中。")
            selected.append(match)
        center, diameter = selected[0]
        rel = pose(seat) @ np.linalg.inv(pose(plate))
        normal = outward(face)
        neighbors = [dict(delta=(p - center).tolist(), diameter=d) for p, d in selected[1:]]
        rule = data["rules"].get(name)
        if rule and (
            normpath(file) not in {normpath(p) for p in [rule["part"], *rule.get("source_paths", [])]}
            or rule["config"] != seat.ReferencedConfiguration
        ):
            raise ValueError("同名规则使用了其他样件，请另取名称。")
        b = dict(
            assembly=self.path,
            assembly_config=self.config,
            plate=plate.Name2,
            model=component_key(plate),
            configuration=plate.ReferencedConfiguration,
            rule=name,
            normal=normal.tolist(),
            level=float(center @ normal),
            rotation=rel[:3, :3].tolist(),
            translation=(rel[3, :3] - center).tolist(),
            diameter=diameter,
            neighbors=neighbors,
            exclude=[],
        )
        b["orientation"] = orientation
        if side in ("左侧", "右侧"):
            b["side"] = side
        for old in data["bindings"]:
            if (
                old["assembly"] == b["assembly"]
                and old["plate"] == b["plate"]
                and old["rule"] == name
                and abs(old["level"] - b["level"]) < TOL
                and abs(old["diameter"] - diameter) < TOL
                and np.linalg.norm(np.asarray(old["normal"]) - normal) < 0.001
            ):
                if (
                    old.get("orientation", "正装") != orientation
                    and "slot_pattern" not in old
                    and old.get("assembly_config", self.config) == self.config
                ):
                    if len(neighbors) != len(old["neighbors"]) or not all(
                        any(
                            abs(x["diameter"] - y["diameter"]) < TOL
                            and np.linalg.norm(np.array(x["delta"]) - y["delta"]) < TOL
                            for y in old["neighbors"]
                        )
                        for x in neighbors
                    ):
                        raise ValueError("另一朝向样件的辅助孔组与原规则不同。")
                    if np.max(np.abs(rel[:3, :3] - old["rotation"])) < 0.0001:
                        raise ValueError("样件朝向与已登记朝向相同。")
                    old["reverse_pose"] = dict(rotation=b["rotation"], translation=b["translation"])
                    save_memory(data)
                    return old if return_binding else name
                raise ValueError("这个板面已有同名孔型。")
        if not rule:
            stored = file
            if data.get("library_root"):
                same = next(
                    (
                        r
                        for r in data["rules"].values()
                        if normpath(file) in {normpath(p) for p in [r["part"], *r.get("source_paths", [])]}
                    ),
                    None,
                )
                stored = same["part"] if same else library_part(self.sw, file, name, data["library_root"])
            data["rules"][name] = dict(
                name=name,
                part=stored,
                source_paths=[file] if stored != file else [],
                config=seat.ReferencedConfiguration,
                summary=f"定位孔 Ø{diameter * 1000:g} mm · {len(neighbors)} 个辅助孔",
            )
        data["bindings"].append(b)
        save_memory(data)
        return b if return_binding else name

    def apply(self, data, rows, progress=lambda s: None, mate=True):
        self.ensure_editable()
        targets = [r for r in rows if r["state"] == "待添加"]
        if not targets:
            return 0
        created = []
        view = self.doc.ActiveView
        previous_graphics = view.EnableGraphicsUpdate
        math_util = val(self.sw.GetMathUtility)
        math_util._FlagAsMethod("CreateTransform")
        null = com.VARIANT(pythoncom.VT_DISPATCH, None)
        try:
            view.EnableGraphicsUpdate = False
            for i, row in enumerate(targets):
                self.ensure_editable()
                progress(f"正在安装 {i + 1} / {len(targets)} · {row['rule']['name']}")
                rule, h = row["rule"], row["h"]
                if row.get("rail"):
                    make_rail(self.sw, rule["template"], row["rail"]["series"], row["rail"]["count"], data["library_root"])
                    self.check_active()
                opened = self.sw.GetOpenDocumentByName(rule["part"])
                if not opened:
                    kind = 2 if Path(rule["part"]).suffix.lower() == ".sldasm" else 1
                    e, w = ref(), ref()
                    opened = self.sw.OpenDoc6(rule["part"], kind, 1, rule["config"], e, w)
                    if not opened:
                        raise RuntimeError("样件打开失败：" + rule["part"])
                    self.sw.ActivateDoc3(val(self.doc.GetTitle), False, 2, ref())
                c = self.doc.AddComponent5(rule["part"], 0, "", True, rule["config"], *h[3, :3])
                if not c:
                    raise RuntimeError("SOLIDWORKS 插入零件失败。")
                created.append(c)
                if c.ReferencedConfiguration != rule["config"]:
                    c.ReferencedConfiguration = rule["config"]
                values = [*h[:3, :3].ravel(), *h[3, :3], 1.0, 0.0, 0.0, 0.0]
                vec = com.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, values)
                c.Transform2 = math_util.CreateTransform(vec)
                self.doc.ClearSelection2(True)
                if mate and row.get("plate") is not None:
                    _apply_part_mates(self.doc, row["plate"], c, h, math_util)
                else:
                    if not c.Select4(False, null, False):
                        raise RuntimeError("零件固定失败。")
                    val(self.doc.FixComponent)
            self.doc.ClearSelection2(True)
            if not val(self.doc.EditRebuild3):
                raise RuntimeError("装配重建失败。")
            for row, c in zip(targets, created):
                if np.max(np.abs(pose(c) - row["h"])) > 0.0005 or (
                    mate and row.get("plate") is not None and not val(c.GetMates)
                ):
                    raise RuntimeError("重建后位置或配合未通过核对。")
            self.check_active()
            e, w = ref(), ref()
            if not self.doc.Save3(1, e, w) or e.value:
                raise RuntimeError(f"保存失败（{e.value}）。")
            return len(created)
        except Exception as error:
            if created:
                self.doc.ClearSelection2(True)
                selected = all(c.Select4(True, null, False) for c in created)
                if not selected or not self.doc.Extension.DeleteSelection2(1):
                    raise RuntimeError(f"{error} 本次新增零件未完全回退，请检查当前装配。") from error
                val(self.doc.EditRebuild3)
            raise
        finally:
            view.EnableGraphicsUpdate = previous_graphics
            self.doc.ClearSelection2(True)
            val(self.doc.GraphicsRedraw2)


def _iter_mate_leaf_comps(comp):
    """Yield leaf part components suitable for mating (prefer housing body over bearings/retaining rings)."""
    kids = val(comp.GetChildren) or ()
    if not kids:
        yield comp
        return
    leaves = []

    def walk(c):
        ch = val(c.GetChildren) or ()
        if ch:
            for k in ch:
                if val(k.GetSuppression) != 0:
                    walk(k)
        else:
            leaves.append(c)

    walk(comp)
    skip_sub = ("bearing", "gb_t", "gb/t", "挡圈", "dummy", "螺钉", "螺栓", "螺母", "垫圈")
    primary = [c for c in leaves if not any(kw in c.Name2.lower() for kw in skip_sub)]
    for c in (primary or leaves):
        yield c


def _find_geometric_mates(plate_comp, part_comp, tol=0.00025):
    """Find flush anti-parallel planar face pair + 2 furthest coaxial cylindrical hole pairs in assembly space."""
    pb = part_comp.GetBox(False, False)
    if not pb or len(pb) != 6:
        return None, []
    pmin, pmax = np.asarray(pb[:3], dtype=float), np.asarray(pb[3:6], dtype=float)
    pmid = 0.5 * (pmin + pmax)
    prad = 0.5 * float(np.linalg.norm(pmax - pmin)) + 0.03

    h_pl = pose(plate_comp)
    r_pl = h_pl[:3, :3]
    pl_bodies = plate_comp.GetBodies2(0) or ()
    pl_planes = []
    for b in pl_bodies:
        for f in (val(b.GetFaces) or ()):
            s = val(f.GetSurface)
            if not val(s.IsPlane):
                continue
            area = float(val(f.GetArea))
            if area < 0.0005:
                continue
            pr = np.asarray(val(s.PlaneParams), dtype=float)
            n = pr[:3] / np.linalg.norm(pr[:3])
            if val(f.FaceInSurfaceSense):
                n = -n
            n_w = n @ r_pl
            n_w /= np.linalg.norm(n_w)
            p_w = pt_w = point(pr[3:6], h_pl)
            pl_planes.append((f, n_w, pt_w, area))
    if not pl_planes:
        return None, []

    # Keep top planar directions (fast filter for part cylinders)
    pl_planes.sort(key=lambda x: -x[3])
    unique_norms = []
    for _, nw, _, _ in pl_planes:
        if not any(abs(float(np.dot(nw, u))) > 0.999 for u in unique_norms):
            unique_norms.append(nw)
        if len(unique_norms) >= 3:
            break

    planar_cands = []
    part_cyls = []
    for lc in _iter_mate_leaf_comps(part_comp):
        h_lc = pose(lc)
        r_lc = h_lc[:3, :3]
        for b in (lc.GetBodies2(0) or ()):
            for f in (val(b.GetFaces) or ()):
                s = val(f.GetSurface)
                if val(s.IsPlane):
                    pr = np.asarray(val(s.PlaneParams), dtype=float)
                    # Fast normal pre-check before FaceInSurfaceSense/GetArea
                    n_raw = pr[:3] @ r_lc
                    n_raw /= np.linalg.norm(n_raw)
                    if not any(abs(float(np.dot(n_raw, u))) > 0.999 for u in unique_norms):
                        continue
                    n_w = -n_raw if val(f.FaceInSurfaceSense) else n_raw
                    p_w = point(pr[3:6], h_lc)
                    for bf, bn, bp, _ in pl_planes:
                        if float(np.dot(n_w, bn)) < -0.999 and abs(float(np.dot(p_w - bp, bn))) < tol:
                            planar_cands.append((float(val(f.GetArea)), f, bf, bn, bp))
                elif val(s.IsCylinder):
                    cp = np.asarray(val(s.CylinderParams), dtype=float)
                    ax = cp[3:6] @ r_lc
                    ax /= np.linalg.norm(ax)
                    if any(abs(float(np.dot(ax, u))) > 0.9995 for u in unique_norms):
                        o_w = point(cp[:3], h_lc)
                        part_cyls.append((f, o_w, ax, float(cp[6])))

    if not planar_cands:
        return None, []
    planar_cands.sort(key=lambda x: -x[0])
    _, best_pf, best_bf, mate_n, mate_p = planar_cands[0]

    pl_cyls = []
    for b in pl_bodies:
        for f in (val(b.GetFaces) or ()):
            s = val(f.GetSurface)
            if not val(s.IsCylinder):
                continue
            cp = np.asarray(val(s.CylinderParams), dtype=float)
            ax = cp[3:6] @ r_pl
            ax /= np.linalg.norm(ax)
            if abs(float(np.dot(ax, mate_n))) < 0.9995:
                continue
            o_w = point(cp[:3], h_pl)
            proj_pl = o_w - float(np.dot(o_w - mate_p, mate_n)) * mate_n
            if float(np.linalg.norm(proj_pl - pmid)) > prad:
                continue
            pl_cyls.append((f, proj_pl, ax, float(cp[6])))

    raw_pairs = []
    for pf, po, pax, pr in part_cyls:
        if abs(float(np.dot(pax, mate_n))) < 0.9995:
            continue
        proj_p = po - float(np.dot(po - mate_p, mate_n)) * mate_n
        for bf, proj_b, bax, br in pl_cyls:
            perp = float(np.linalg.norm(proj_p - proj_b))
            if perp < tol:
                raw_pairs.append((perp, abs(pr - br), pr * 2000.0, br * 2000.0, proj_b, pf, bf))

    raw_pairs.sort(key=lambda x: (x[0] > 0.00005, x[1], x[0]))
    uniq_axes = []
    for item in raw_pairs:
        pt2 = item[4]
        if not any(float(np.linalg.norm(pt2 - u[4])) < 0.002 for u in uniq_axes):
            uniq_axes.append(item)

    chosen_cyls = []
    if len(uniq_axes) >= 2:
        best_pair = None
        best_d = -1.0
        for i in range(len(uniq_axes)):
            for j in range(i + 1, len(uniq_axes)):
                d = float(np.linalg.norm(uniq_axes[i][4] - uniq_axes[j][4]))
                if d > best_d:
                    best_d = d
                    best_pair = (uniq_axes[i], uniq_axes[j])
        chosen_cyls = list(best_pair)
    elif len(uniq_axes) == 1:
        chosen_cyls = [uniq_axes[0]]

    return (best_pf, best_bf), chosen_cyls


def _add_face_mate(doc, face_a, face_b, mate_type, align=2, lock_rot=False):
    """Select two assembly faces and create a SOLIDWORKS mate (0=Coincident, 1=Concentric)."""
    doc.ClearSelection2(True)
    sd = val(doc.SelectionManager.CreateSelectData)
    sd.Mark = 1
    if not face_a.Select4(False, sd) or not face_b.Select4(True, sd):
        doc.ClearSelection2(True)
        return None
    err = ref()
    m = doc.AddMate5(mate_type, align, False, 0, 0, 0, 0, 0, 0, 0, 0, False, lock_rot, 0, err)
    doc.ClearSelection2(True)
    if not m or err.value != 1:
        return None
    return m


def _apply_part_mates(doc, plate_comp, part_comp, target_h, math_util=None):
    """Apply real engineering mates (1x Coincident + 2x Concentric); fallback to Lock only when no coaxial holes exist."""
    try:
        planar_pair, cyl_pairs = _find_geometric_mates(plate_comp, part_comp)
    except Exception:
        planar_pair, cyl_pairs = None, []

    if planar_pair and len(cyl_pairs) >= 2:
        m_plane = _add_face_mate(doc, planar_pair[0], planar_pair[1], 0, align=2, lock_rot=False)
        m_c1 = _add_face_mate(doc, cyl_pairs[0][5], cyl_pairs[0][6], 1, align=2, lock_rot=False) if m_plane else None
        m_c2 = _add_face_mate(doc, cyl_pairs[1][5], cyl_pairs[1][6], 1, align=2, lock_rot=False) if m_c1 else None
        if m_plane and m_c1 and m_c2:
            val(doc.EditRebuild3)
            # Verify part did not drift or flip!
            if np.max(np.abs(pose(part_comp) - target_h)) <= 0.0005:
                return "geometric"
        # Clean up any partial/drifted mates before falling back
        null = com.VARIANT(pythoncom.VT_DISPATCH, None)
        to_del = [m for m in (m_plane, m_c1, m_c2) if m is not None]
        if to_del:
            doc.ClearSelection2(True)
            for m in to_del:
                m.Select4(True, null, False)
            doc.Extension.DeleteSelection2(1)
            doc.ClearSelection2(True)
            if math_util is not None:
                values = [*target_h[:3, :3].ravel(), *target_h[3, :3], 1.0, 0.0, 0.0, 0.0]
                part_comp.Transform2 = math_util.CreateTransform(com.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, values))

    # Fallback: Lock Mate (e.g., adjustable obround slot center with no coaxial circular hole)
    doc.ClearSelection2(True)
    sd = val(doc.SelectionManager.CreateSelectData)
    sd.Mark = 1
    if not plate_comp.Select4(False, sd, False) or not part_comp.Select4(True, sd, False):
        raise RuntimeError("安装面所属零件选择失败。")
    err = ref()
    m = doc.AddMate5(16, 2, False, 0, 0, 0, 0, 0, 0, 0, 0, False, False, 0, err)
    doc.ClearSelection2(True)
    if not m or err.value != 1:
        raise RuntimeError(f"配合创建失败（{err.value}）。")
    return "lock"


def extend_instances(api, data, b):
    for c in api.doc.GetComponents(False) or ():
        if val(c.GetSuppression) == 0 or c.Name2 == b["plate"]:
            continue
        if normpath(component_key(c)) != normpath(b["model"]) or c.ReferencedConfiguration != b["configuration"]:
            continue
        other = dict(b, plate=c.Name2, exclude=[])
        other.pop("side", None)
        if not any(
            x["assembly"] == b["assembly"]
            and x["rule"] == b["rule"]
            and x["plate"] == other["plate"]
            and abs(x["level"] - b["level"]) < TOL
            and abs(x["diameter"] - b["diameter"]) < TOL
            and np.linalg.norm(np.array(x["normal"]) - b["normal"]) < 0.001
            for x in data["bindings"]
        ):
            data["bindings"].append(other)


def associate(api, data, name, all_instances, side=None):
    sm = api.doc.SelectionManager
    if sm.GetSelectedObjectCount2(-1) < 2 or sm.GetSelectedObjectType3(1, -1) != 2:
        raise ValueError("请先 Ctrl 选择板件安装平面，再选择定位孔圆边；有辅助孔的规则还要选择一个安装孔圆边。")
    face = sm.GetSelectedObject6(1, -1)
    plate = sm.GetSelectedObjectsComponent4(1, -1)
    if not plate or not val(val(face.GetSurface).IsPlane):
        raise ValueError("请选择板件平面。")
    holes = planar_holes(face)
    picked = []
    for i in range(2, sm.GetSelectedObjectCount2(-1) + 1):
        own = sm.GetSelectedObjectsComponent4(i, -1)
        if not own or own.Name2 != plate.Name2 or sm.GetSelectedObjectType3(i, -1) != 1:
            raise ValueError("请选择同一板面上的圆孔边线。")
        edge = sm.GetSelectedObject6(i, -1)
        curve = val(edge.GetCurve)
        if not val(curve.IsCircle):
            raise ValueError("所选边不是圆孔。")
        cp = np.array(val(curve.CircleParams))
        found = next(((p, d) for p, d in holes if np.linalg.norm(p - cp[:3]) < TOL and abs(d - 2 * cp[-1]) < TOL), None)
        if found is None:
            raise ValueError("所选边不属于这个安装面的完整圆孔。")
        picked.append(found)
    ctr, dia = picked[0]
    normal = outward(face)
    if data["rules"][name].get("rail"):
        if len(picked) != 2 or abs(dia - 0.0051) > TOL or abs(picked[1][1] - dia) > TOL:
            raise ValueError("请选择同一排两个相邻的 Ø5.1 mm 安装孔。")
        direction = picked[1][0] - ctr
        if abs(np.linalg.norm(direction) - 0.06) > TOL:
            raise ValueError("相邻安装孔的中心距需要是 60 mm。")
        direction = direction / np.linalg.norm(direction)
        level = float(ctr @ normal)
        b = dict(
            assembly=api.path,
            assembly_config=api.config,
            plate=plate.Name2,
            model=component_key(plate),
            configuration=plate.ReferencedConfiguration,
            rule="HGH20",
            rail_run=True,
            rail_axis=direction.tolist(),
            normal=normal.tolist(),
            level=level,
            diameter=dia,
            rotation=np.eye(3).tolist(),
            translation=[0, 0, 0],
            neighbors=[],
            exclude=[],
        )
        if side in ("左侧", "右侧"):
            b["side"] = side
        if not on_plane(val(plate.GetModelDoc2), b):
            raise ValueError("该方向未识别到至少三个连续等距孔。")
        if any(
            old.get("rail_run")
            and old["assembly"] == api.path
            and old["plate"] == plate.Name2
            and old.get("assembly_config") == api.config
            and abs(old["level"] - level) < TOL
            and np.dot(old["normal"], normal) > 0.999
            and abs(np.dot(old["rail_axis"], direction)) > 0.999
            for old in data["bindings"]
        ):
            raise ValueError("这个板面的同向导轨孔列已登记。")
        data["bindings"].append(b)
        if all_instances:
            extend_instances(api, data, b)
        save_memory(data)
        return
    for old in data["bindings"]:
        if "slot_pattern" in old:
            continue
        if old["rule"] != name or abs(old["diameter"] - dia) > TOL:
            continue
        ns = old["neighbors"]
        if len(picked) != (2 if ns else 1):
            continue
        if ns and abs(ns[0]["diameter"] - picked[1][1]) > TOL:
            continue
        source = oriented_basis(old["normal"], ns[0]["delta"] if ns else None)
        dest = oriented_basis(normal, picked[1][0] - ctr if ns else None)
        rot = source.T @ dest
        b = dict(
            old,
            assembly=api.path,
            assembly_config=api.config,
            plate=plate.Name2,
            model=component_key(plate),
            configuration=plate.ReferencedConfiguration,
            normal=normal.tolist(),
            level=float(ctr @ normal),
            rotation=(np.array(old["rotation"]) @ rot).tolist(),
            translation=(np.array(old["translation"]) @ rot).tolist(),
            neighbors=[dict(delta=(np.array(n["delta"]) @ rot).tolist(), diameter=n["diameter"]) for n in ns],
            exclude=[],
        )
        b.pop("legacy_name", None)
        b.pop("side", None)
        if side in ("左侧", "右侧"):
            b["side"] = side
        if "reverse_pose" in old:
            reverse = old["reverse_pose"]
            b["reverse_pose"] = dict(
                rotation=(np.array(reverse["rotation"]) @ rot).tolist(),
                translation=(np.array(reverse["translation"]) @ rot).tolist(),
            )
        if ns and np.linalg.norm((picked[1][0] - ctr) - b["neighbors"][0]["delta"]) > TOL:
            continue
        if not any(np.linalg.norm(p - ctr) < TOL for p in hole_groups(holes, b)):
            continue
        if any(
            x["assembly"] == api.path
            and x["rule"] == name
            and x["plate"] == plate.Name2
            and abs(x["level"] - b["level"]) < TOL
            and np.linalg.norm(np.array(x["normal"]) - normal) < 0.001
            and abs(x["diameter"] - dia) < TOL
            for x in data["bindings"]
        ):
            raise ValueError("此板面的同类孔组已登记。")
        data["bindings"].append(b)
        if all_instances:
            extend_instances(api, data, b)
        save_memory(data)
        return
    raise ValueError("所选定位孔和辅助孔未匹配记忆中的孔径或孔距。")


def delete_rule(data, name):
    if name not in data["rules"]:
        raise ValueError("找不到该孔型规则。")
    del data["rules"][name]
    data["bindings"] = [b for b in data["bindings"] if b["rule"] != name]
    data["auto_excludes"] = [e for e in data.get("auto_excludes", []) if e.get("rule") != name]
    save_memory(data)


# ---------------------------------------------------------------------------
# CAD-to-SOLIDWORKS Intelligent Plate Registration & Batch Assembly Bridge
# ---------------------------------------------------------------------------

def _register_2d_constellation(cad_holes_mm, sw_holes_mm, anchor_points_mm=(), tol_mm=0.25):
    """Find 2D rigid transform (R_2x2, t_2, det) mapping CAD (x,y) mm -> SW face (u,v) mm.

    Supports both direct rotation (det=+1) and reflection (det=-1 for opposing/mirrored plate faces).
    """
    if len(cad_holes_mm) < 2 or len(sw_holes_mm) < 2:
        return None
    # Group SW holes by rounded diameter (0.2 mm buckets)
    sw_by_d = collections.defaultdict(list)
    for x, y, d in sw_holes_mm:
        sw_by_d[round(d * 5.0) / 5.0].append((x, y, d))

    # Build fast spatial lookup for SW holes
    cell = max(1.0, tol_mm * 4.0)
    sw_grid = collections.defaultdict(list)
    for x, y, d in sw_holes_mm:
        sw_grid[(math.floor(x / cell), math.floor(y / cell))].append((x, y, d))

    def match_sw(px, py, pd):
        cx, cy = math.floor(px / cell), math.floor(py / cell)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for sx, sy, sd in sw_grid.get((cx + dx, cy + dy), ()):
                    if abs(sd - pd) < max(0.18, tol_mm) and math.hypot(px - sx, py - sy) < tol_mm:
                        return (sx, sy)
        return None

    # Pick distinctive anchor holes from CAD (larger / rarer diameters first!)
    d_freq = collections.Counter(round(h[2] * 5.0) / 5.0 for h in cad_holes_mm)
    ranked = sorted(cad_holes_mm, key=lambda h: (d_freq[round(h[2] * 5.0) / 5.0], -h[2]))
    anchors = ranked[: min(14, len(ranked))]

    # Candidate pairs separated by >= 15 mm
    pairs = []
    for i in range(len(anchors)):
        for j in range(i + 1, len(anchors)):
            dist = math.hypot(anchors[j][0] - anchors[i][0], anchors[j][1] - anchors[i][1])
            if dist >= 15.0:
                pairs.append((dist, anchors[i], anchors[j]))
    pairs.sort(key=lambda item: -item[0])
    pairs = pairs[:28]

    best = None  # (score, err, R, t, det)
    tried = 0
    for dist, c1, c2 in pairs:
        if tried > 320:
            break
        d1_key = round(c1[2] * 5.0) / 5.0
        d2_key = round(c2[2] * 5.0) / 5.0
        s1_list = [h for dk in (d1_key - 0.2, d1_key, d1_key + 0.2) for h in sw_by_d.get(round(dk, 1), ())]
        s2_list = [h for dk in (d2_key - 0.2, d2_key, d2_key + 0.2) for h in sw_by_d.get(round(dk, 1), ())]
        if not s1_list or not s2_list or len(s1_list) * len(s2_list) > 900:
            continue
        v_cad = np.array([c2[0] - c1[0], c2[1] - c1[1]], dtype=float) / dist
        for s1 in s1_list:
            if abs(s1[2] - c1[2]) > 0.2:
                continue
            for s2 in s2_list:
                if abs(s2[2] - c2[2]) > 0.2:
                    continue
                sdist = math.hypot(s2[0] - s1[0], s2[1] - s1[1])
                if abs(sdist - dist) > tol_mm:
                    continue
                tried += 1
                v_sw = np.array([s2[0] - s1[0], s2[1] - s1[1]], dtype=float) / sdist
                n_cad = np.array([-v_cad[1], v_cad[0]])
                n_sw = np.array([-v_sw[1], v_sw[0]])
                p_c1 = np.array([c1[0], c1[1]])
                p_s1 = np.array([s1[0], s1[1]])
                for det in (1, -1):
                    # R maps CAD basis [v_cad, n_cad] -> SW basis [v_sw, det * n_sw]
                    R = np.column_stack([v_sw, det * n_sw]) @ np.vstack([v_cad, n_cad])
                    t = p_s1 - R @ p_c1
                    # Count matched CAD holes
                    inliers_c = []
                    inliers_s = []
                    for hx, hy, hd in cad_holes_mm:
                        mp = R @ np.array([hx, hy]) + t
                        hit = match_sw(mp[0], mp[1], hd)
                        if hit is not None:
                            inliers_c.append([hx, hy])
                            inliers_s.append([hit[0], hit[1]])
                    min_needed = max(2, min(4, len(cad_holes_mm) // 2))
                    if len(inliers_c) < min_needed:
                        continue
                    # Also check anchor_points (selected accessory centers) if provided
                    anc_ok = 0
                    for ax, ay, ad in anchor_points_mm:
                        mp = R @ np.array([ax, ay]) + t
                        if ad is None or match_sw(mp[0], mp[1], ad) is not None:
                            anc_ok += 1
                    score = (anc_ok, len(inliers_c))
                    if best is None or score > best[0]:
                        # Refine with Kabsch 2D SVD
                        C = np.asarray(inliers_c, dtype=float)
                        S = np.asarray(inliers_s, dtype=float)
                        c_mu, s_mu = C.mean(axis=0), S.mean(axis=0)
                        H = (C - c_mu).T @ (S - s_mu)
                        U, _, Vt = np.linalg.svd(H)
                        R_ref = Vt.T @ U.T
                        if det * np.linalg.det(R_ref) < 0:
                            Vt[-1, :] *= -1
                            R_ref = Vt.T @ U.T
                        t_ref = s_mu - R_ref @ c_mu
                        errs = np.linalg.norm((C @ R_ref.T + t_ref) - S, axis=1)
                        mean_err = float(errs.mean())
                        if mean_err <= tol_mm:
                            best = (score, mean_err, R_ref, t_ref, det, len(inliers_c))
                            if len(inliers_c) >= len(cad_holes_mm) * 0.85 and mean_err < 0.08:
                                return dict(R=R_ref, t=t_ref, det=det, inliers=len(inliers_c), total=len(cad_holes_mm), err=mean_err)
    if best is None:
        return None
    _, mean_err, R_ref, t_ref, det, n_in = best
    return dict(R=R_ref, t=t_ref, det=det, inliers=n_in, total=len(cad_holes_mm), err=mean_err)


def _cad_hit_to_sw_row(data, templates_by_rule, hit, plate_comp, face_origin, face_u, face_v, face_n, plate_thickness, R2, t2, board, existing):
    """Map a single CAD-recognized hit onto a SOLIDWORKS plate face -> exact 3D placement row."""
    rule_name = hit["rule"]
    is_rail = "rail_count" in hit
    series = hit.get("rail_series", rule_name) if is_rail else rule_name
    cx, cy = float(hit["x"]), float(hit["y"])
    # Transform CAD (x, y) mm -> SW face local (u, v) mm -> SW part 3D (meters)
    uv = R2 @ np.array([cx, cy], dtype=float) + t2
    center_local = face_origin + (uv[0] * 0.001) * face_u + (uv[1] * 0.001) * face_v

    axis_2d = np.asarray(hit.get("axis", [1.0, 0.0]), dtype=float)
    axis_uv = R2 @ axis_2d
    axis_3d = axis_uv[0] * face_u + axis_uv[1] * face_v
    ax_norm = np.linalg.norm(axis_3d)
    axis_3d = axis_3d / ax_norm if ax_norm > 1e-9 else face_u

    rail_info = {}
    poses = {}
    requested = hit.get("orientation", "正装")
    if is_rail:
        count = int(hit["rail_count"])
        poses["正装"] = dict(rotation=np.vstack([np.cross(face_n, axis_3d), face_n, axis_3d]), translation=np.zeros(3), center=center_local)
        if plate_thickness > 0.001:
            poses["反装"] = dict(
                rotation=np.vstack([np.cross(-face_n, axis_3d), -face_n, axis_3d]),
                translation=-face_n * plate_thickness,
                center=center_local,
            )
        file = rail_path(data["library_root"], series, count)
        rule = dict(data["rules"][series], part=str(file), template=data["rules"][series]["part"], config="默认")
        half = (0.06 * (count - 1) + 0.04) / 2.0
        rail_info = dict(
            series=series,
            count=count,
            length=round(half * 2000),
            segment=[(point(center_local + s * axis_3d * half, board) * 1000).tolist() for s in (-1, 1)],
        )
        default = "正装"
        b_dia = 0.0051
    else:
        tpl = templates_by_rule.get(rule_name)
        if hit.get("open_arc"):
            tpl = next((t for t in templates_by_rule.get("_all", []) if t["rule"] == rule_name and t.get("open_arc")), tpl)
        if tpl is None:
            raise ValueError(f"规则 {rule_name} 缺少三维姿态模板，请先在「孔位记忆」中登记样件。")
        dst_basis = oriented_basis(face_n, axis_3d)
        rot = tpl["basis"].T @ dst_basis
        default = tpl["orientation"]
        poses[default] = dict(rotation=tpl["rotation"] @ rot, translation=tpl["translation"] @ rot, center=center_local)
        other_mode = "反装" if default == "正装" else "正装"
        if tpl.get("reverse_pose"):
            rp = tpl["reverse_pose"]
            poses[other_mode] = dict(
                rotation=np.asarray(rp["rotation"], dtype=float) @ rot,
                translation=np.asarray(rp["translation"], dtype=float) @ rot,
                center=center_local,
            )
        elif plate_thickness > 0.001 and not tpl["slot"]:
            opp_basis = oriented_basis(-face_n, axis_3d)
            opp_rot = tpl["basis"].T @ opp_basis
            poses[other_mode] = dict(
                rotation=tpl["rotation"] @ opp_rot,
                translation=tpl["translation"] @ opp_rot,
                center=center_local - face_n * plate_thickness,
            )
        rule = data["rules"][rule_name]
        b_dia = tpl["diameter"]

    transforms = {}
    for mode, recipe in poses.items():
        local = np.eye(4)
        local[:3, :3] = recipe["rotation"]
        local[3, :3] = recipe["center"] + recipe["translation"]
        transforms[mode] = local @ board

    h = transforms.get(requested, transforms[default])
    wcenter = point(center_local, board)
    row = dict(
        hit_id=hit["id"],
        plate_name=plate_comp.Name2 if plate_comp else "CAD 坐标系",
        plate=plate_comp,
        rule=rule,
        rail=rail_info,
        h=h,
        transforms=transforms,
        center=center_local,
        world_center=wcenter,
        orientation=requested,
        state="待添加",
        note="",
        binding=dict(blocked_orientation="该孔型不支持此朝向。"),
    )
    if existing is not None:
        # Check if already installed at this exact world position
        candidates = existing.get(normpath(rule["part"]), [])
        if rail_info:
            other = "HGH25" if series == "HGH20" else "HGH20"
            candidates = candidates + existing.get(normpath(str(rail_path(data["library_root"], other, rail_info["count"]))), [])
        matches = [
            (c, ch, cfg)
            for c, ch, cfg in candidates
            if any(np.linalg.norm(ch[3, :3] - t[3, :3]) < 0.0004 for t in transforms.values())
        ]
        if matches:
            row.update(state="已装", note=matches[0][0].Name2)
        elif not Path(rule.get("template", rule["part"])).is_file():
            row.update(state="待核对", note="标准库文件缺失。")
        elif requested not in transforms:
            row.update(state="待核对", note="该孔型不支持此朝向。")
    return row


def match_cad_plates_to_sw(data, cad_plates, selected_hit_ids, progress=lambda s: None):
    """Automatically match selected CAD plates to planar faces in the active SOLIDWORKS assembly."""
    pythoncom.CoInitialize()
    try:
        api = Assembly()
        prior = api.sw.CommandInProgress
        api.sw.CommandInProgress = True
        try:
            progress("正在读取 SOLIDWORKS 装配板件…")
            parts, existing, wanted_paths = api._collect_existing(data)
            templates = canonical_templates(data)
            templates_by_rule = {t["rule"]: t for t in templates}
            templates_by_rule["_all"] = templates

            # Cache planar hole faces per unique part file
            part_faces_cache = {}
            candidate_plates = []
            for cname, comp in parts.items():
                if _should_skip_component(comp, data.get("library_root"), wanted_paths):
                    continue
                model = val(comp.GetModelDoc2)
                if not model or val(model.GetType) != 1:
                    continue
                if model.ConfigurationManager.ActiveConfiguration.Name != comp.ReferencedConfiguration:
                    continue
                candidate_plates.append((cname, comp, model))

            unique_models = collections.OrderedDict()
            for cname, comp, model in candidate_plates:
                pkey = (val(comp.GetPathName), comp.ReferencedConfiguration)
                if pkey not in unique_models:
                    unique_models[pkey] = (cname, model)

            total_u = len(unique_models)
            for idx, (pkey, (sample_cname, model)) in enumerate(unique_models.items(), 1):
                progress(f"正在提取装配板件孔位 {idx} / {total_u} · {pretty_plate_name(sample_cname)}")
                faces_out = []
                for body in model.GetBodies2(0, False) or ():
                    bb = np.asarray(val(body.GetBodyBox), dtype=float)
                    dims = bb[3:6] - bb[:3]
                    if not _is_plate_like_body(dims):
                        continue
                    body_faces = []
                    for face in val(body.GetFaces) or ():
                        if float(val(face.GetArea)) < 0.001:
                            continue
                        surf = val(face.GetSurface)
                        if not val(surf.IsPlane):
                            continue
                        loops = val(face.GetLoops) or ()
                        if len(loops) < 3:
                            continue
                        holes = planar_holes(face)
                        if len(holes) < 2:
                            continue
                        n = outward(face)
                        pr = np.asarray(val(surf.PlaneParams), dtype=float)
                        level = float(pr[3:6] @ n)
                        origin = holes[0][0]
                        b = oriented_basis(n)
                        u_vec, v_vec = b[0], b[1]
                        holes_2d = [
                            (float(np.dot(p - origin, u_vec) * 1000.0), float(np.dot(p - origin, v_vec) * 1000.0), float(d * 1000.0))
                            for p, d in holes
                        ]
                        body_faces.append(
                            dict(normal=n, level=level, origin=origin, u=u_vec, v=v_vec, holes_2d=holes_2d, thickness=0.0)
                        )
                    for fi in body_faces:
                        for other in body_faces:
                            if other is not fi and np.dot(fi["normal"], other["normal"]) < -0.999:
                                dist = abs(fi["level"] + other["level"])
                                if 0.002 <= dist <= 0.060 and (fi["thickness"] == 0.0 or dist < fi["thickness"]):
                                    fi["thickness"] = dist
                    faces_out.extend(body_faces)
                part_faces_cache[pkey] = faces_out

            # Match each selected CAD plate against unique SW parts first, then expand to instances
            report_plates = []
            for p_idx, cplate in enumerate(cad_plates):
                sel_hits = [h for h in cplate["hits"] if h["id"] in selected_hit_ids]
                if not sel_hits:
                    continue
                progress(f"正在匹配 CAD 板件 {p_idx + 1} / {len(cad_plates)} · {cplate['name']}")
                cad_holes = cplate.get("raw_holes", [])
                # Match against each unique part model once
                model_matches = {}
                for pkey, faces_out in part_faces_cache.items():
                    best_f = None
                    for fi in faces_out:
                        if len(fi["holes_2d"]) < max(2, len(cad_holes) * 0.4):
                            continue
                        reg = _register_2d_constellation(cad_holes, fi["holes_2d"])
                        if reg and (best_f is None or (reg["inliers"], -reg["err"]) > (best_f[0]["inliers"], -best_f[0]["err"])):
                            best_f = (reg, fi)
                    if best_f is not None:
                        model_matches[pkey] = best_f

                matched_instances = []
                for cname, comp, _ in candidate_plates:
                    pkey = (val(comp.GetPathName), comp.ReferencedConfiguration)
                    if pkey not in model_matches:
                        continue
                    reg, fi = model_matches[pkey]
                    board = pose(comp)
                    pending_n = installed_n = check_n = 0
                    for h in sel_hits:
                        row = _cad_hit_to_sw_row(
                            data,
                            templates_by_rule,
                            h,
                            comp,
                            fi["origin"],
                            fi["u"],
                            fi["v"],
                            fi["normal"],
                            fi["thickness"],
                            reg["R"],
                            reg["t"],
                            board,
                            existing,
                        )
                        if row["state"] == "待添加":
                            pending_n += 1
                        elif row["state"] == "已装":
                            installed_n += 1
                        else:
                            check_n += 1
                    w_origin = point(fi["origin"], board)
                    side_label = "右侧" if w_origin[2] > 0.015 else ("左侧" if w_origin[2] < -0.015 else "中线")
                    matched_instances.append(
                        dict(
                            plate_name=cname,
                            plate_label=pretty_plate_name(cname),
                            side=side_label,
                            inliers=reg["inliers"],
                            total_holes=reg["total"],
                            err=round(reg["err"], 3),
                            pending=pending_n,
                            installed=installed_n,
                            check=check_n,
                            reg=dict(R=reg["R"].tolist(), t=reg["t"].tolist()),
                            face=dict(
                                origin=fi["origin"].tolist(),
                                u=fi["u"].tolist(),
                                v=fi["v"].tolist(),
                                normal=fi["normal"].tolist(),
                                thickness=fi["thickness"],
                            ),
                        )
                    )
                report_plates.append(
                    dict(
                        plate_id=cplate["plate_id"],
                        plate_name=cplate["name"],
                        size=f"{cplate['width']:.0f}×{cplate['height']:.0f} mm",
                        selected_hits=len(sel_hits),
                        instances=matched_instances,
                    )
                )
            return dict(assembly=api.path, config=api.config, plates=report_plates)
        finally:
            api.sw.CommandInProgress = prior
    finally:
        pythoncom.CoUninitialize()


def match_cad_plate_to_selected_face(data, cplate, selected_hit_ids):
    """Align a single CAD plate to the planar face currently selected by the user in SOLIDWORKS."""
    pythoncom.CoInitialize()
    try:
        api = Assembly()
        sm = api.doc.SelectionManager
        if sm.GetSelectedObjectCount2(-1) < 1 or sm.GetSelectedObjectType3(1, -1) != 2:
            raise ValueError("请先在 SOLIDWORKS 装配体中单击选中一个板件安装平面。")
        face = sm.GetSelectedObject6(1, -1)
        comp = sm.GetSelectedObjectsComponent4(1, -1)
        if not comp or not val(val(face.GetSurface).IsPlane):
            raise ValueError("所选对象不是板件平面。")
        holes = planar_holes(face)
        if len(holes) < 2:
            raise ValueError("所选平面上至少需要 2 个完整圆孔才能自动对齐。")
        n = outward(face)
        origin = holes[0][0]
        b = oriented_basis(n)
        u_vec, v_vec = b[0], b[1]
        holes_2d = [
            (float(np.dot(p - origin, u_vec) * 1000.0), float(np.dot(p - origin, v_vec) * 1000.0), float(d * 1000.0))
            for p, d in holes
        ]
        reg = _register_2d_constellation(cplate.get("raw_holes", []), holes_2d)
        if not reg:
            raise ValueError("未能将该 CAD 板件的孔位对齐到所选 SOLIDWORKS 板面，请核对是否选错板件。")
        _, existing, _ = api._collect_existing(data)
        _all_tpls = canonical_templates(data)
        templates_by_rule = {t["rule"]: t for t in _all_tpls}
        templates_by_rule["_all"] = _all_tpls
        board = pose(comp)
        sel_hits = [h for h in cplate["hits"] if h["id"] in selected_hit_ids]
        pending_n = installed_n = check_n = 0
        for h in sel_hits:
            row = _cad_hit_to_sw_row(
                data, templates_by_rule, h, comp, origin, u_vec, v_vec, n, 0.01, reg["R"], reg["t"], board, existing
            )
            if row["state"] == "待添加":
                pending_n += 1
            elif row["state"] == "已装":
                installed_n += 1
            else:
                check_n += 1
        w_origin = point(origin, board)
        side_label = "右侧" if w_origin[2] > 0.015 else ("左侧" if w_origin[2] < -0.015 else "中线")
        return dict(
            plate_name=comp.Name2,
            plate_label=pretty_plate_name(comp.Name2),
            side=side_label,
            inliers=reg["inliers"],
            total_holes=reg["total"],
            err=round(reg["err"], 3),
            pending=pending_n,
            installed=installed_n,
            check=check_n,
            reg=dict(R=reg["R"].tolist(), t=reg["t"].tolist()),
            face=dict(origin=origin.tolist(), u=u_vec.tolist(), v=v_vec.tolist(), normal=n.tolist(), thickness=0.01),
        )
    finally:
        pythoncom.CoUninitialize()


def apply_cad_plan(data, cad_plates, selected_hit_ids, plan_items, mode="mate", progress=lambda s: None):
    """Install CAD-recognized accessories into SOLIDWORKS.

    mode == 'mate': install onto matched SW plates in the active assembly (with Lock Mate).
    mode == 'layout_new': create a new SW assembly and place all selected accessories at exact CAD XY coordinates.
    mode == 'layout_active': insert into the active SW assembly at exact CAD XY coordinates (Fixed).
    """
    pythoncom.CoInitialize()
    try:
        with operation():
            _all_tpls = canonical_templates(data)
            templates_by_rule = {t["rule"]: t for t in _all_tpls}
            templates_by_rule["_all"] = _all_tpls
            if mode == "layout_new":
                try:
                    sw = com.GetActiveObject("SldWorks.Application")
                except pythoncom.com_error:
                    raise RuntimeError("请先启动 SOLIDWORKS。") from None
                tpl_path = sw.GetUserPreferenceStringValue(9)
                if not tpl_path:
                    raise RuntimeError("未找到 SOLIDWORKS 装配体默认模板。")
                doc = sw.NewDocument(tpl_path, 0, 0, 0)
                if not doc:
                    raise RuntimeError("新建 SOLIDWORKS 装配体失败。")
                rows = []
                identity = np.eye(4)
                R2 = np.eye(2)
                t2 = np.zeros(2)
                for p in cad_plates:
                    for h in p["hits"]:
                        if h["id"] not in selected_hit_ids:
                            continue
                        row = _cad_hit_to_sw_row(
                            data,
                            templates_by_rule,
                            h,
                            None,
                            np.zeros(3),
                            np.array([1.0, 0.0, 0.0]),
                            np.array([0.0, 1.0, 0.0]),
                            np.array([0.0, 0.0, 1.0]),
                            0.01,
                            R2,
                            t2,
                            identity,
                            None,
                        )
                        rows.append(row)
                if not rows:
                    return dict(count=0, summary="没有可添加的选中孔位。")
                math_util = val(sw.GetMathUtility)
                math_util._FlagAsMethod("CreateTransform")
                null = com.VARIANT(pythoncom.VT_DISPATCH, None)
                view = doc.ActiveView
                prev_gfx = view.EnableGraphicsUpdate
                count = 0
                try:
                    view.EnableGraphicsUpdate = False
                    for i, row in enumerate(rows):
                        progress(f"按 CAD 坐标排布 {i + 1} / {len(rows)} · {row['rule']['name']}")
                        rule, h = row["rule"], row["h"]
                        if row.get("rail"):
                            make_rail(sw, rule["template"], row["rail"]["series"], row["rail"]["count"], data["library_root"])
                        opened = sw.GetOpenDocumentByName(rule["part"])
                        if not opened:
                            kind = 2 if Path(rule["part"]).suffix.lower() == ".sldasm" else 1
                            e, w = ref(), ref()
                            opened = sw.OpenDoc6(rule["part"], kind, 1, rule["config"], e, w)
                            if not opened:
                                raise RuntimeError("样件打开失败：" + rule["part"])
                            sw.ActivateDoc3(val(doc.GetTitle), False, 2, ref())
                        c = doc.AddComponent5(rule["part"], 0, "", True, rule["config"], *h[3, :3])
                        if not c:
                            raise RuntimeError("插入零件失败。")
                        if c.ReferencedConfiguration != rule["config"]:
                            c.ReferencedConfiguration = rule["config"]
                        values = [*h[:3, :3].ravel(), *h[3, :3], 1.0, 0.0, 0.0, 0.0]
                        c.Transform2 = math_util.CreateTransform(com.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, values))
                        doc.ClearSelection2(True)
                        c.Select4(False, null, False)
                        val(doc.FixComponent)
                        count += 1
                    doc.ClearSelection2(True)
                    val(doc.EditRebuild3)
                    val(doc.ViewZoomtofit2)
                finally:
                    view.EnableGraphicsUpdate = prev_gfx
                    val(doc.GraphicsRedraw2)
                return dict(count=count, summary=f"已在新装配体按 CAD 坐标排布 {count} 个零件（请在 SOLIDWORKS 中保存）")

            # Active assembly mode ('mate' or 'layout_active')
            api = Assembly()
            api.ensure_editable()
            parts, existing, _ = api._collect_existing(data)
            plates_by_id = {p["plate_id"]: p for p in cad_plates}
            rows = []
            if mode == "mate":
                for item in plan_items:
                    cplate = plates_by_id.get(item["plate_id"])
                    comp = parts.get(item["sw_plate"])
                    if not cplate or not comp:
                        continue
                    board = pose(comp)
                    R2 = np.asarray(item["reg"]["R"], dtype=float)
                    t2 = np.asarray(item["reg"]["t"], dtype=float)
                    f = item["face"]
                    origin = np.asarray(f["origin"], dtype=float)
                    u_vec = np.asarray(f["u"], dtype=float)
                    v_vec = np.asarray(f["v"], dtype=float)
                    n_vec = np.asarray(f["normal"], dtype=float)
                    thickness = float(f.get("thickness", 0.01))
                    for h in cplate["hits"]:
                        if h["id"] not in selected_hit_ids:
                            continue
                        row = _cad_hit_to_sw_row(
                            data, templates_by_rule, h, comp, origin, u_vec, v_vec, n_vec, thickness, R2, t2, board, existing
                        )
                        if row["state"] == "待添加":
                            rows.append(row)
                count = api.apply(data, rows, progress, mate=True)
                return dict(count=count, summary=f"已精准装配 {count} 个零件（贴面重合 + 孔位同心）并保存装配" if count else "选中孔位均已安装或无需补装")
            else:
                identity = np.eye(4)
                R2 = np.eye(2)
                t2 = np.zeros(2)
                for p in cad_plates:
                    for h in p["hits"]:
                        if h["id"] not in selected_hit_ids:
                            continue
                        row = _cad_hit_to_sw_row(
                            data,
                            templates_by_rule,
                            h,
                            None,
                            np.zeros(3),
                            np.array([1.0, 0.0, 0.0]),
                            np.array([0.0, 1.0, 0.0]),
                            np.array([0.0, 0.0, 1.0]),
                            0.01,
                            R2,
                            t2,
                            identity,
                            existing,
                        )
                        if row["state"] == "待添加":
                            rows.append(row)
                count = api.apply(data, rows, progress, mate=False)
                return dict(count=count, summary=f"已按 CAD 坐标向当前装配添加 {count} 个零件并保存" if count else "本次无需添加零件")
    finally:
        pythoncom.CoUninitialize()
