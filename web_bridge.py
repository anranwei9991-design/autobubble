"""Thread-safe pywebview JS-to-Python API bridge for 创园机械 · 孔位装配助手."""
import collections
import hashlib
import json
import math
import os
import tempfile
import threading
import time
from pathlib import Path

import webview

from cad_import import VIEWS, export_bom_csv, extract_plates, load_drawing, match
from engine import (
    ASSETS,
    DATA,
    STORE,
    Assembly,
    apply_cad_plan,
    associate,
    delete_rule,
    extend_instances,
    load_memory,
    match_cad_plate_to_selected_face,
    match_cad_plates_to_sw,
    operation,
    pretty_plate_name,
    pythoncom,
    save_memory,
)
from parts_library import LocalPartsLibrary
from rail_fit import rail_path

DEFAULT_SETTINGS = dict(rule="全部孔型", side="两侧", orientation="按孔位记忆", rail_series="HGH20", auto_discover=True)


def row_key(b, center):
    return hashlib.sha256(
        json.dumps(
            [
                b["assembly"],
                b["plate"],
                b["rule"],
                round(float(b["level"]), 6),
                [round(float(v), 5) for v in b["normal"]],
                None if center is None else [round(float(v), 6) for v in center],
            ],
            ensure_ascii=False,
        ).encode()
    ).hexdigest()


def public_row(row):
    center = row["center"]
    b = row["binding"]
    xyz = None if row.get("world_center") is None else [round(float(v) * 1000.0, 2) for v in row["world_center"]]
    rail = row.get("rail", {})
    return dict(
        key=row_key(b, center),
        rule=rail.get("series", b["rule"]),
        plate=b["plate"],
        plate_label=pretty_plate_name(b["plate"]),
        rail=rail,
        side=row.get("side", b.get("side", "未登记")),
        orientation=row.get("orientation", b.get("orientation", "正装")),
        xyz=xyz,
        alternative="reverse_pose" in b or bool(b.get("rail_run") and b.get("plate_thickness")),
        blocked=b.get("blocked_orientation", "请先登记另一朝向样件。"),
        loc="—" if xyz is None else " / ".join(f"{v:,.1f}" for v in xyz),
        state=row["state"],
        note=row["note"],
        auto=bool(row.get("auto", False)),
        center=None if center is None else [float(v) for v in center],
    )


def _apply_row_overrides(row, override, data):
    if not isinstance(override, dict):
        return
    if row.get("rail") and override.get("rail_series") in ("HGH20", "HGH25"):
        series = override["rail_series"]
        if series != row["rail"]["series"]:
            count = row["rail"]["count"]
            file = rail_path(data["library_root"], series, count)
            row["rule"] = dict(data["rules"][series], part=str(file), template=data["rules"][series]["part"], config="默认")
            row["rail"]["series"] = series
    req_orient = override.get("orientation")
    if req_orient in ("正装", "反装") and req_orient != row.get("orientation"):
        transforms = row.get("transforms") or {}
        if req_orient in transforms:
            row["orientation"] = req_orient
            row["h"] = transforms[req_orient]
        else:
            row["state"] = "待核对"
            row["note"] = row["binding"].get("blocked_orientation", "该孔型不支持此朝向。")


def execute_sw_action(action, params, report=lambda _: None):
    """Execute a SOLIDWORKS workbench action synchronously (used by both GUI API and CLI)."""
    pythoncom.CoInitialize()
    t0 = time.perf_counter()
    try:
        with operation():
            data = load_memory()
            if not STORE.exists():
                save_memory(data)
            if action == "delete_rule":
                delete_rule(data, params["name"])
                return dict(ok=True, deleted=params["name"], summary=f"已删除孔型规则：{params['name']}")

            api = Assembly()
            if action == "highlight":
                ok = api.highlight_plate(params["plate"])
                return dict(ok=ok, summary="已在 SOLIDWORKS 中高亮选中板件" if ok else "未找到该板件")

            settings = dict(DEFAULT_SETTINGS, **params.get("settings", {}))
            auto_discover = bool(settings.get("auto_discover", True))
            if params.get("remember_settings") and settings != data.get("install_settings"):
                data["install_settings"] = settings
                save_memory(data)

            summary = ""
            if action in ("learn", "associate"):
                name = params["name"].strip()
                if not name:
                    raise ValueError("请填写孔型名称。")
                if action == "learn":
                    binding = api.learn(
                        data,
                        name,
                        params.get("sample_side"),
                        params.get("sample_orientation", "正装"),
                        return_binding=True,
                    )
                    if params.get("all"):
                        extend_instances(api, data, binding)
                        save_memory(data)
                else:
                    associate(api, data, name, params.get("all", False), params.get("sample_side"))
                summary = f"已记住安装规则：{name}"

            desktop = params.get("remember_settings", False)
            scan_settings = settings if action == "apply" or not desktop else None
            rows = api.scan(data, report, scan_settings, auto_discover=auto_discover)

            if action == "apply":
                targets = rows
                if "picks" in params:
                    picks = params["picks"]
                    if (api.path, api.config) != tuple(params["document"]):
                        raise ValueError("活动装配或配置已切换，请重新扫描并选位。")
                    targets = []
                    for r in rows:
                        if r["center"] is None:
                            continue
                        rk = row_key(r["binding"], r["center"])
                        if rk in picks:
                            pv = picks[rk]
                            expected_xyz = pv["xyz"] if isinstance(pv, dict) else pv
                            if math.dist((r["world_center"] * 1000.0).tolist(), expected_xyz) > 0.08:
                                raise ValueError("选中孔位坐标已变化，请重新扫描并选位。")
                            _apply_row_overrides(r, pv, data)
                            targets.append(r)
                    if not picks or len(targets) != len(picks):
                        raise ValueError("部分选中孔位已变化，请重新扫描并选位。")
                count = api.apply(data, targets, report)
                if count or desktop:
                    rows = api.scan(data, report, None if desktop else settings, auto_discover=auto_discover)
                summary = f"已成功添加 {count} 个零件（贴面重合 + 孔位同心）并保存装配" if count else "本次无需添加零件"

            if action == "exclude":
                row = next((r for r in rows if r["center"] is not None and row_key(r["binding"], r["center"]) == params["key"]), None)
                if not row:
                    raise ValueError("孔位已变化，请重新扫描后再操作。")
                b = row["binding"]
                center = row["center"].tolist()
                if row.get("auto"):
                    ex_list = data.setdefault("auto_excludes", [])
                    if row["state"] == "保留":
                        data["auto_excludes"] = [
                            x
                            for x in ex_list
                            if not (
                                x.get("assembly") == api.path
                                and x.get("plate") == b["plate"]
                                and x.get("rule") == b["rule"]
                                and sum((a - y) ** 2 for a, y in zip(x["point"], center)) <= (0.0001) ** 2
                            )
                        ]
                    else:
                        ex_list.append(
                            dict(assembly=api.path, plate=b["plate"], rule=b["rule"], point=center, reason=params["reason"])
                        )
                else:
                    if row["state"] == "保留":
                        b["exclude"] = [
                            x for x in b["exclude"] if sum((a - y) ** 2 for a, y in zip(x["point"], center)) > (0.00002) ** 2
                        ]
                    else:
                        b["exclude"].append(dict(point=center, reason=params["reason"]))
                save_memory(data)
                rows = api.scan(data, report, settings, auto_discover=auto_discover)
                summary = "孔位保留设置已保存"

            guides = data.get("frame_guides", {}).get(api.path) or getattr(api, "last_guides", [])
            bounds = data.get("frame_bounds", {}).get(api.path)
            if not bounds:
                all_pts = [p for g in guides for p in g] + [
                    (r["world_center"] * 1000.0).tolist() for r in rows if r.get("world_center") is not None
                ]
                if all_pts:
                    bounds = [
                        [min(p[i] for p in all_pts) - 35 for i in range(3)],
                        [max(p[i] for p in all_pts) + 35 for i in range(3)],
                    ]
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            return dict(
                ok=True,
                path=api.path,
                name=Path(api.path).name,
                config=api.config,
                rows=[public_row(r) for r in rows],
                summary=summary,
                bounds=bounds,
                guides=guides,
                sided=data.get("side_planes", {}).get(api.path, {}).get("axis") == [0, 0, 1] or True,
                elapsed_ms=elapsed_ms,
            )
    finally:
        pythoncom.CoUninitialize()


def _cad_choices_load():
    p = DATA / "CAD选位.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf8"))
        except Exception:
            pass
    return load_memory().get("cad_choices", {})


def _cad_choices_save(choices):
    with operation("cad-selection.lock"):
        with tempfile.NamedTemporaryFile(mode="w", dir=DATA, encoding="utf8", delete=False) as f:
            json.dump(choices, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, DATA / "CAD选位.json")


class BridgeAPI:
    """Exposed to WebView2 frontend as `window.pywebview.api.*`."""

    def __init__(self):
        self._window = None
        self._cad_docs = {}  # fid -> dict(drawing, views_plates, active_view, file_key)
        self._cad_order = []
        self._lock = threading.Lock()
        self._parts = LocalPartsLibrary()

    def attach(self, window):
        self._window = window

    def _emit_progress(self, channel, text):
        if not self._window:
            return
        try:
            payload = json.dumps({"channel": channel, "text": str(text)}, ensure_ascii=False)
            self._window.evaluate_js(f"window.__cyProgress && window.__cyProgress({payload})")
        except Exception:
            pass

    def _emit_event(self, name, data):
        if not self._window:
            return
        try:
            payload = json.dumps(data, ensure_ascii=False)
            self._window.evaluate_js(f"window.__cyEvent && window.__cyEvent({json.dumps(name)}, {payload})")
        except Exception:
            pass

    # ---- Bootstrap & Library ----

    def get_bootstrap(self):
        data = load_memory()
        settings = dict(DEFAULT_SETTINGS, **data.get("install_settings", {}))
        return dict(
            ok=True,
            settings=settings,
            rules=self._format_rules(data),
            library_root=data.get("library_root", ""),
            data_dir=str(DATA),
            views=list(VIEWS.keys()),
        )

    def _format_rules(self, data):
        out = []
        for name, r in data.get("rules", {}).items():
            bs = [b for b in data.get("bindings", []) if b["rule"] == name]
            ex = sorted({x["reason"] for b in bs for x in b.get("exclude", [])})
            part_path = r.get("part", "")
            out.append(
                dict(
                    name=name,
                    summary=r.get("summary", ""),
                    config=r.get("config", "默认"),
                    part=part_path,
                    part_name=Path(part_path).name if part_path else "",
                    exists=Path(part_path).is_file() if part_path else False,
                    rail=bool(r.get("rail", False)),
                    binding_count=len(bs),
                    has_reverse=any("reverse_pose" in b for b in bs) or bool(r.get("rail", False)),
                    excludes=ex,
                )
            )
        return out

    def get_library(self):
        data = load_memory()
        return dict(ok=True, rules=self._format_rules(data), library_root=data.get("library_root", ""), data_dir=str(DATA))

    def save_settings(self, settings):
        try:
            with operation():
                data = load_memory()
                data["install_settings"] = dict(DEFAULT_SETTINGS, **(settings or {}))
                save_memory(data)
            return dict(ok=True)
        except Exception as e:
            return dict(ok=False, error=str(e))

    def open_folder(self, kind):
        try:
            if kind == "library":
                d = load_memory().get("library_root")
                if d and Path(d).is_dir():
                    os.startfile(d)
                    return dict(ok=True)
                return dict(ok=False, error="标准配件库目录当前不可用。")
            DATA.mkdir(parents=True, exist_ok=True)
            os.startfile(str(DATA))
            return dict(ok=True)
        except Exception as e:
            return dict(ok=False, error=str(e))

    # ---- SOLIDWORKS Workbench Actions ----

    def sw_scan(self, settings=None):
        try:
            res = execute_sw_action(
                "scan",
                dict(settings=settings or {}, remember_settings=True),
                report=lambda s: self._emit_progress("sw", s),
            )
            res["rules"] = self._format_rules(load_memory())
            return res
        except Exception as e:
            return dict(ok=False, error=str(e))

    def sw_apply(self, picks, document, settings=None):
        try:
            res = execute_sw_action(
                "apply",
                dict(picks=picks, document=document, settings=settings or {}, remember_settings=True),
                report=lambda s: self._emit_progress("sw", s),
            )
            res["rules"] = self._format_rules(load_memory())
            return res
        except Exception as e:
            return dict(ok=False, error=str(e))

    def sw_exclude(self, key, reason, settings=None):
        try:
            return execute_sw_action(
                "exclude",
                dict(key=key, reason=reason, settings=settings or {}, remember_settings=True),
                report=lambda s: self._emit_progress("sw", s),
            )
        except Exception as e:
            return dict(ok=False, error=str(e))

    def sw_highlight(self, plate):
        try:
            return execute_sw_action("highlight", dict(plate=plate))
        except Exception as e:
            return dict(ok=False, error=str(e))

    def sw_teach(self, mode, name, sample_side="自动", sample_orientation="正装", all_instances=True, settings=None):
        try:
            res = execute_sw_action(
                mode,
                dict(
                    name=name,
                    sample_side=sample_side,
                    sample_orientation=sample_orientation,
                    all=bool(all_instances),
                    settings=settings or {},
                    remember_settings=True,
                ),
                report=lambda s: self._emit_progress("sw", s),
            )
            res["rules"] = self._format_rules(load_memory())
            return res
        except Exception as e:
            return dict(ok=False, error=str(e))

    def rule_delete(self, name):
        try:
            res = execute_sw_action("delete_rule", dict(name=name))
            res["rules"] = self._format_rules(load_memory())
            return res
        except Exception as e:
            return dict(ok=False, error=str(e))

    # ---- CAD Multi-Plate Recognition ("先识别所有板 → 再添加") ----

    def cad_browse_files(self, append=False, rail_series="HGH20"):
        if not self._window:
            return dict(ok=False, error="窗口未就绪")
        files = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=True,
            file_types=("CAD 图纸 (*.dwg;*.dxf)", "所有文件 (*.*)"),
        )
        if not files:
            return dict(ok=True, cancelled=True)
        return self.cad_load_files(list(files), append=bool(append), rail_series=rail_series)

    def _serialize_cad_state(self):
        multi_file = len(self._cad_order) > 1
        docs_out = []
        plates_out = []
        for fid in self._cad_order:
            rec = self._cad_docs[fid]
            v = rec["active_view"]
            a, b, _ = VIEWS[v]
            # Round coordinates to 0.05 mm to keep JSON super compact & crisp for HTML5 Canvas2D!
            strokes_2d = [[[round(pt[a], 2), round(pt[b], 2)] for pt in s] for s in rec["drawing"]["strokes"]]
            docs_out.append(
                dict(
                    fid=fid,
                    name=rec["drawing"]["name"],
                    path=rec["drawing"]["path"],
                    active_view=v,
                    unit_note=rec["drawing"].get("unit_note", ""),
                    strokes=strokes_2d,
                    view_counts={vk: sum(len(pl["hits"]) for pl in rec["views_plates"][vk]) for vk in VIEWS},
                )
            )
            for pl in rec["views_plates"][v]:
                disp = f"{Path(rec['drawing']['name']).stem[:12]} · {pl['name']}" if multi_file else pl["name"]
                pl["doc_id"] = fid
                pl["display_name"] = disp
                plates_out.append(
                    dict(
                        plate_id=pl["plate_id"],
                        doc_id=fid,
                        index=pl["index"],
                        name=pl["name"],
                        display_name=disp,
                        source_name=pl["source_name"],
                        width=pl["width"],
                        height=pl["height"],
                        bbox=[round(x, 2) for x in pl["bbox"]],
                        contour=[[round(x, 2), round(y, 2)] for x, y in pl["contour"]],
                        cutouts=[[[round(x, 2), round(y, 2)] for x, y in cut] for cut in pl.get("cutouts", [])],
                        hole_count=pl["hole_count"],
                        hits=[
                            dict(
                                id=h["id"],
                                plate_id=h["plate_id"],
                                plate_name=h["plate_name"],
                                rule=h["rule"],
                                x=round(h["x"], 2),
                                y=round(h["y"], 2),
                                lx=h["lx"],
                                ly=h["ly"],
                                depth=round(h["depth"], 2),
                                orientation=h.get("orientation", "正装"),
                                has_reverse=h.get("has_reverse", True),
                                blocked=h.get("blocked", ""),
                                part=h["part"],
                                part_name=Path(h["part"]).name,
                                rail_count=h.get("rail_count"),
                                rail_length=h.get("rail_length"),
                                segment=[[round(px, 2), round(py, 2)] for px, py in h["segment"]] if h.get("segment") else None,
                            )
                            for h in pl["hits"]
                        ],
                    )
                )
        return dict(ok=True, docs=docs_out, plates=plates_out)

    def cad_load_files(self, file_paths, append=False, rail_series="HGH20"):
        try:
            valid = [str(Path(f).resolve()) for f in file_paths if Path(f).suffix.lower() in (".dwg", ".dxf") and Path(f).is_file()]
            if not valid:
                return dict(ok=False, error="请选择有效的 .dwg 或 .dxf 图纸文件。")
            t0 = time.perf_counter()
            if not append:
                self._cad_docs.clear()
                self._cad_order.clear()
            db = load_memory()
            saved_map = _cad_choices_load()
            default_selected = []
            for idx, fp in enumerate(valid, 1):
                p = Path(fp)
                self._emit_progress("cad", f"[{idx}/{len(valid)}] 正在解析图纸：{p.name}")
                d = load_drawing(p, lambda msg: self._emit_progress("cad", msg))
                st = p.stat()
                fkey = hashlib.sha256(f"{p}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()
                fid = fkey[:12]
                views_plates = {}
                for v in VIEWS:
                    self._emit_progress("cad", f"[{idx}/{len(valid)}] 正在切分板件并识别孔位（{v}）：{p.name}")
                    hits, raw_holes = match(d, db, v, rail_series=rail_series)
                    views_plates[v] = extract_plates(d, hits, raw_holes, v, file_id=fid, file_label=p.name)
                best_view = max(VIEWS, key=lambda v: (sum(len(pl["hits"]) for pl in views_plates[v]), len(views_plates[v])))
                self._cad_docs[fid] = dict(
                    fid=fid,
                    file_key=fkey,
                    drawing=d,
                    views_plates=views_plates,
                    active_view=best_view,
                )
                if fid not in self._cad_order:
                    self._cad_order.append(fid)
                all_ids = [h["id"] for pl in views_plates[best_view] for h in pl["hits"]]
                saved = [x for x in saved_map.get(fkey, []) if x in all_ids]
                default_selected.extend(saved if saved else all_ids)
            state = self._serialize_cad_state()
            state["default_selected"] = default_selected
            state["elapsed_ms"] = int((time.perf_counter() - t0) * 1000)
            return state
        except Exception as e:
            return dict(ok=False, error=str(e))

    def cad_clear(self):
        self._cad_docs.clear()
        self._cad_order.clear()
        return dict(ok=True, docs=[], plates=[])

    def cad_set_view(self, fid, view):
        if fid not in self._cad_docs or view not in VIEWS:
            return dict(ok=False, error="无效的图纸或视图。")
        self._cad_docs[fid]["active_view"] = view
        state = self._serialize_cad_state()
        all_ids = [h["id"] for pl in self._cad_docs[fid]["views_plates"][view] for h in pl["hits"]]
        state["default_selected"] = all_ids
        return state

    def cad_update_hits(self, updates):
        """Apply orientation / rail_series changes to backend CAD hit objects so Add-to-SW & BOM stay synced."""
        db = load_memory()
        id_remap = {}
        for fid in self._cad_order:
            rec = self._cad_docs[fid]
            v = rec["active_view"]
            for pl in rec["views_plates"][v]:
                for h in pl["hits"]:
                    upd = updates.get(h["id"])
                    if not upd:
                        continue
                    if "orientation" in upd:
                        h["orientation"] = upd["orientation"]
                    if "rail_series" in upd and "rail_count" in h:
                        ns = upd["rail_series"]
                        old_id = h["id"]
                        h["rule"] = ns
                        h["rail_series"] = ns
                        f = rail_path(db["library_root"], ns, h["rail_count"])
                        h["part"] = str(f) if f.is_file() else db["rules"][ns]["part"]
                        h["id"] = f"{pl['plate_id']}|{ns}|{h['x']:.2f}|{h['y']:.2f}|{h['depth']:.2f}"
                        id_remap[old_id] = h["id"]
        state = self._serialize_cad_state()
        state["id_remap"] = id_remap
        return state

    def cad_save_selection(self, selected_ids):
        try:
            sel = set(selected_ids or [])
            choices = _cad_choices_load()
            for fid in self._cad_order:
                rec = self._cad_docs[fid]
                v = rec["active_view"]
                doc_ids = {h["id"] for pl in rec["views_plates"][v] for h in pl["hits"]}
                choices[rec["file_key"]] = sorted(sel & doc_ids)
            _cad_choices_save(choices)
            return dict(ok=True)
        except Exception as e:
            return dict(ok=False, error=str(e))

    def _all_active_cad_plates(self):
        plates = []
        for fid in self._cad_order:
            rec = self._cad_docs[fid]
            plates.extend(rec["views_plates"][rec["active_view"]])
        return plates

    def cad_export_bom(self, selected_ids):
        if not self._window:
            return dict(ok=False, error="窗口未就绪")
        if not selected_ids:
            return dict(ok=False, error="请先勾选需要导出的孔位配件。")
        default_name = "CAD孔位配件清单.csv"
        if self._cad_order:
            default_name = Path(self._cad_docs[self._cad_order[0]]["drawing"]["name"]).stem + "-配件清单.csv"
        out = self._window.create_file_dialog(
            webview.FileDialog.SAVE,
            save_filename=default_name,
            file_types=("CSV 表格 (*.csv)",),
        )
        if not out:
            return dict(ok=True, cancelled=True)
        path = out[0] if isinstance(out, (list, tuple)) else out
        try:
            n = export_bom_csv(self._all_active_cad_plates(), set(selected_ids), path)
            return dict(ok=True, count=n, path=str(path), summary=f"已导出 {n} 处配件清单到 {Path(path).name}")
        except Exception as e:
            return dict(ok=False, error=str(e))

    def cad_match_sw(self, selected_ids):
        try:
            data = load_memory()
            rep = match_cad_plates_to_sw(
                data,
                self._all_active_cad_plates(),
                set(selected_ids),
                progress=lambda s: self._emit_progress("cad_sw", s),
            )
            rep["ok"] = True
            return rep
        except Exception as e:
            return dict(ok=False, error=str(e))

    def cad_manual_align_face(self, plate_id, selected_ids):
        try:
            plates = self._all_active_cad_plates()
            cplate = next((p for p in plates if p["plate_id"] == plate_id), None)
            if not cplate:
                return dict(ok=False, error="未找到该 CAD 板件。")
            inst = match_cad_plate_to_selected_face(load_memory(), cplate, set(selected_ids))
            return dict(ok=True, plate_id=plate_id, instance=inst)
        except Exception as e:
            return dict(ok=False, error=str(e))

    def cad_apply_sw(self, selected_ids, plan_items, mode="mate"):
        try:
            res = apply_cad_plan(
                load_memory(),
                self._all_active_cad_plates(),
                set(selected_ids),
                plan_items or [],
                mode=mode,
                progress=lambda s: self._emit_progress("cad_sw", s),
            )
            res["ok"] = True
            return res
        except Exception as e:
            return dict(ok=False, error=str(e))


    # ---- Local Standard Parts Library ----

    def parts_list(self):
        try:
            return dict(ok=True, **self._parts.catalog())
        except (OSError, ValueError) as exc:
            return dict(ok=False, error=str(exc))

    def parts_choose_folder(self):
        if not self._window:
            return dict(ok=False, error="窗口未就绪。")
        try:
            chosen = self._window.create_file_dialog(webview.FileDialog.FOLDER)
            if not chosen:
                return dict(ok=True, cancelled=True)
            directory = Path(chosen[0] if isinstance(chosen, (list, tuple)) else chosen).resolve()
            if not directory.is_dir():
                return dict(ok=False, error="请选择一个可用的配件目录。")
            with operation():
                data = load_memory()
                data["library_root"] = str(directory)
                save_memory(data)
            return self.parts_list()
        except Exception as exc:
            return dict(ok=False, error=str(exc))

    def parts_open(self, part_id):
        try:
            return self._parts.open_in_sw(part_id)
        except Exception as exc:
            return dict(ok=False, error=str(exc))

    def parts_insert(self, part_id):
        try:
            with operation():
                return self._parts.insert_into_sw(part_id)
        except Exception as exc:
            return dict(ok=False, error=str(exc))
