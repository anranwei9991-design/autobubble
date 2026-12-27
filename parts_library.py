"""Browse a local standard-parts directory and work with its models in SOLIDWORKS."""

import json
import os
from pathlib import Path

from engine import load_memory, pythoncom, ref, val

CAD_EXTS = {".sldprt", ".sldasm", ".step", ".stp", ".igs", ".iges", ".x_t", ".x_b", ".sldlfp"}

AUTOMATION_CATEGORIES = [
    {
        "code": "01",
        "name": "直线导轨与模组",
        "dir": "01_直线导轨与模组",
        "hint": "导轨滑块 HGH·HGW·MGN / 滚珠丝杠 SFU / BK·BF支座 / 直线模组",
        "keywords": ("hgh", "hgw", "egh", "egw", "mgn", "mgw", "sfu", "dfu", "bk10", "bk12", "bf12", "ek12", "导轨", "滑轨", "滑块", "丝杠", "丝杆", "模组", "滑台", "rail"),
    },
    {
        "code": "02",
        "name": "轴承与轴承座",
        "dir": "02_轴承与轴承座",
        "hint": "深沟球 6005·6904 / 法兰座 CFC·CHC / 带座轴承 UCP·UCF / 直线轴承 LM / 随动器",
        "keywords": ("cfc", "chc", "ucp", "ucf", "ucfl", "kfl", "bgf", "lmf", "lmk", "lm12", "lm20", "lm25", "sc20uu", "轴承", "bearing", "法兰座", "随动器", "单向轴承", "滚针"),
    },
    {
        "code": "03",
        "name": "光轴与导向支撑",
        "dir": "03_光轴与导向支撑",
        "hint": "镀铬光轴通轴 / 支撑座 SHF·SK / 止动环 SCS / 导柱导套 / 油压缓冲器",
        "keywords": ("shf", "sk12", "sk16", "sk20", "sk25", "sk30", "scs", "scj", "光轴", "通轴", "支撑座", "导向轴", "止动环", "固定环", "导柱", "导套", "缓冲器"),
    },
    {
        "code": "04",
        "name": "电机与减速机",
        "dir": "04_电机与减速机",
        "hint": "伺服电机 / 步进 42·57·86 / 行星减速机 / 蜗轮蜗杆 RV·NMRV / 调速电机",
        "keywords": ("rv30", "rv40", "rv50", "rv63", "rv050", "nmrv", "减速", "电机", "伺服", "步进", "motor", "servo", "行星", "马达", "调速"),
    },
    {
        "code": "05",
        "name": "同步带与传动件",
        "dir": "05_同步带与传动件",
        "hint": "同步轮 3M·5M·8M·HTD / 同步带 / 链轮链条 / 齿轮齿条 / 联轴器 / 滚筒涨紧轮",
        "keywords": ("同步轮", "同步带", "皮带", "输送带", "链轮", "链条", "齿轮", "齿条", "联轴器", "涨紧", "滚筒", "包胶辊", "htd", "5m", "3m", "8m", "t5", "xl", "pulley", "coupling"),
    },
    {
        "code": "06",
        "name": "气动元件",
        "dir": "06_气动元件",
        "hint": "标准·薄型·双轴·滑台气缸 / 气爪 MHZ2 / 电磁阀阀岛 / 三联件 / 接头调速阀",
        "keywords": ("气缸", "气爪", "手指气缸", "电磁阀", "阀岛", "三联件", "调速阀", "节流阀", "快插", "接头", "消声器", "磁性开关", "smc", "airtac", "亚德客", "cxsm", "tn", "sda", "cq2", "mal", "cdj2", "mxs", "hlq", "mhz2", "sc32", "sc40", "sc50", "cyl"),
    },
    {
        "code": "07",
        "name": "真空吸盘与搬运",
        "dir": "07_真空吸盘与搬运",
        "hint": "平型·波纹·海绵真空吸盘 / 缓冲吸盘杆 / 真空发生器 / 真空过滤器",
        "keywords": ("真空", "吸盘", "发生器", "缓冲杆", "zp", "zpt", "vacuum", "suction"),
    },
    {
        "code": "08",
        "name": "传感器与电气元件",
        "dir": "08_传感器与电气元件",
        "hint": "光电·接近·光纤·限位开关 / 三色灯 / 急停按钮 / PLC继电器 / 拖链航插",
        "keywords": ("传感器", "光电", "接近开关", "光纤", "微动", "限位", "三色灯", "报警灯", "急停", "按钮", "开关电源", "plc", "继电器", "接触器", "航插", "拖链", "坦克链", "sensor", "omron", "keyence"),
    },
    {
        "code": "09",
        "name": "铝型材与机架配件",
        "dir": "09_铝型材与机架配件",
        "hint": "欧标型材 2020~4080 / 角件T型螺母 / 合页门锁拉手 / 脚杯福马轮脚轮",
        "keywords": ("型材", "铝型材", "2020", "3030", "4040", "4080", "角件", "合页", "铰链", "门锁", "插销", "拉手", "提手", "脚杯", "蹄脚", "脚轮", "福马轮", "机架", "防护门", "caster"),
    },
    {
        "code": "10",
        "name": "定位与夹紧元件",
        "dir": "10_定位与夹紧元件",
        "hint": "定位销 / 分度销柱塞 / 肘节夹钳 / 压缩·模具弹簧 / 聚氨酯限位防撞块",
        "keywords": ("定位销", "圆柱销", "分度销", "柱塞", "球头", "夹钳", "肘节", "快速夹", "限位块", "防撞", "聚氨酯", "弹簧", "压板", "v型块", "spring", "clamp", "plunger"),
    },
    {
        "code": "11",
        "name": "紧固件与五金标准件",
        "dir": "11_紧固件与五金标准件",
        "hint": "内六角·沉头·机米螺钉 / 螺母 / 平弹垫 / 轴孔用挡圈 / 平键铆钉",
        "keywords": ("螺钉", "螺栓", "螺丝", "螺母", "垫圈", "平垫", "弹垫", "挡圈", "卡簧", "平键", "铆钉", "gb_t", "gb/t", "din912", "bolt", "screw", "nut", "washer"),
    },
    {
        "code": "12",
        "name": "包装与捆扎专用件",
        "dir": "12_包装与捆扎专用件",
        "hint": "烫头切刀 / 送退带轮 / 压带束紧 / 带盘放带架 / 捆扎机头总成",
        "keywords": ("捆扎", "打包", "烫头", "切刀", "送带", "退带", "压带", "束紧", "带盘", "放带", "夹料", "包带", "热熔", "切带"),
    },
    {
        "code": "13",
        "name": "常用外购总成与模块",
        "dir": "13_常用外购总成与模块",
        "hint": "输送线模块 / 视觉相机光源支架 / 贴标喷码机 / 称重工控支架",
        "keywords": ("相机", "镜头", "光源", "视觉", "输送线", "贴标", "喷码", "打标", "称重", "显示器", "工控机", "支架", "camera"),
    },
    {
        "code": "14",
        "name": "其他标准件",
        "dir": "14_其他标准件",
        "hint": "暂未归类的其他三维标准件与参考模型",
        "keywords": (),
    },
]

_CAT_BY_DIR = {c["dir"].lower(): c for c in AUTOMATION_CATEGORIES}

def _infer_category(name, code="", folder=""):
    hay = f"{name} {code} {folder}".lower()
    for c in AUTOMATION_CATEGORIES:
        if c["keywords"] and any(k in hay for k in c["keywords"]):
            return c["name"]
    return "其他标准件"

def _pick_main_cad_file(filenames):
    """Choose the primary SOLIDWORKS/CAD entry file inside a part folder."""
    cands = [f for f in filenames if Path(f).suffix.lower() in CAD_EXTS and not Path(f).name.startswith("~$")]
    if not cands:
        return ""
    # Prefer .SLDASM over .SLDPRT when a folder packages an assembly + sub-parts
    asms = [f for f in cands if Path(f).suffix.lower() == ".sldasm"]
    if asms:
        asms.sort(key=lambda x: (x.count("/"), len(x)))
        return asms[0]
    # Prefer template / non-slider / top-level .SLDPRT
    prts = [f for f in cands if Path(f).suffix.lower() == ".sldprt"]
    if prts:
        prts.sort(key=lambda x: (x.count("/"), "母件" not in x and "CY_" not in x, len(x)))
        return prts[0]
    cands.sort(key=lambda x: (x.count("/"), len(x)))
    return cands[0]

class LocalPartsLibrary:
    @staticmethod
    def _configured_root(data):
        path = data.get("library_root")
        return Path(path).resolve() if path else None

    @staticmethod
    def _model(entry):
        if entry.is_file():
            return entry if entry.suffix.lower() in CAD_EXTS else None
        if not entry.is_dir():
            return None
        try:
            info = json.loads((entry / "配件来源.json").read_text(encoding="utf-8"))
            main = (entry / info.get("main", "")).resolve()
            if main.is_relative_to(entry.resolve()) and main.is_file() and main.suffix.lower() in CAD_EXTS:
                return main
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        candidates = [
            child.relative_to(entry).as_posix()
            for child in entry.rglob("*")
            if child.is_file() and not child.name.startswith((".", "~"))
        ]
        relative = _pick_main_cad_file(sorted(candidates))
        return entry / relative if relative else None

    def catalog(self):
        data = load_memory()
        root = self._configured_root(data)
        if root is None or not root.is_dir():
            return dict(root=str(root) if root else "", available=False, items=[])
        rules = {
            Path(rule["part"]).resolve(): (name, rule.get("summary", ""))
            for name, rule in data.get("rules", {}).items()
            if rule.get("part")
        }
        items = []
        for entry in sorted(root.iterdir(), key=lambda item: item.name.casefold()):
            if entry.name.startswith((".", "~")):
                continue
            group = _CAT_BY_DIR.get(entry.name.lower()) if entry.is_dir() else None
            packages = sorted(entry.iterdir(), key=lambda item: item.name.casefold()) if group else [entry]
            for package in packages:
                if package.name.startswith((".", "~")):
                    continue
                model = self._model(package)
                if model is None:
                    continue
                model = model.resolve()
                if not model.is_relative_to(root):
                    continue
                rule, summary = rules.get(model, ("", ""))
                name = package.name if package.is_dir() else model.stem
                items.append(dict(
                    id=model.relative_to(root).as_posix(),
                    name=name,
                    model=model.name,
                    kind=model.suffix.lstrip(".").upper(),
                    category=group["name"] if group else _infer_category(name),
                    spec=summary,
                    rule=rule,
                ))
        return dict(root=str(root), available=True, items=items)

    def _local_part(self, part_id):
        if not isinstance(part_id, str) or not part_id:
            raise ValueError("请选择配件。")
        root = self._configured_root(load_memory())
        if root is None:
            raise ValueError("请先选择本地标准配件目录。")
        model = (root / part_id).resolve()
        if not model.is_relative_to(root) or model.suffix.lower() not in CAD_EXTS or not model.is_file():
            raise FileNotFoundError("所选配件不存在或不在本地配件库内。")
        return model, {"name": model.stem}


    def _connect_sw(self):
        import win32com.client as com

        try:
            return com.GetActiveObject("SldWorks.Application")
        except Exception:
            raise RuntimeError("未检测到正在运行的 SOLIDWORKS，请先打开 SOLIDWORKS。") from None

    def insert_into_sw(self, part_id, progress=lambda _: None):
        """Insert a local part into the active SOLIDWORKS assembly."""
        main_path, it = self._local_part(part_id)
        pythoncom.CoInitialize()
        try:
            sw = self._connect_sw()
            doc = sw.ActiveDoc
            if not doc or val(doc.GetType) != 2:
                raise RuntimeError("请先在 SOLIDWORKS 中打开一个目标装配体（.SLDASM），再点击插入。")

            progress(f"正在向当前装配体插入：{it['name']}…")
            ext = main_path.suffix.lower()
            if ext in (".step", ".stp", ".igs", ".iges", ".x_t", ".x_b"):
                raise RuntimeError(f"该配件为中间格式（{ext}），请点击「在 SW 中打开」转换保存为 .SLDPRT 后再装配。")

            kind = 2 if ext == ".sldasm" else 1
            opened = sw.GetOpenDocumentByName(str(main_path))
            opened_here = False
            if not opened:
                e, w = ref(), ref()
                opened = sw.OpenDoc6(str(main_path), kind, 1, "", e, w)
                opened_here = bool(opened)
                if not opened:
                    raise RuntimeError(f"SOLIDWORKS 无法打开模型：{main_path.name}")

            # Place cleanly near assembly bounding-box center so it's immediately visible in the viewport
            x, y, z = 0.0, 0.0, 0.0
            try:
                box = doc.GetBox(0)
                if box and len(box) >= 6:
                    bx0, by0, bz0, bx1, by1, bz1 = [float(v) for v in box[:6]]
                    if max(abs(bx1 - bx0), abs(by1 - by0), abs(bz1 - bz0)) > 1e-4:
                        x = 0.5 * (bx0 + bx1)
                        y = 0.5 * (by0 + by1)
                        z = bz1 + 0.08
            except Exception:
                pass

            comp = doc.AddComponent5(str(main_path), 0, "", False, "", x, y, z)
            if not comp:
                raise RuntimeError(f"SOLIDWORKS 插入组件失败：{main_path.name}")
            comp_name = val(comp.Name2)
            try:
                doc.ClearSelection2(True)
                comp.Select4(False, None, False)
            except Exception:
                pass
            try:
                doc.GraphicsRedraw2()
            except Exception:
                pass
            if opened_here:
                try:
                    sw.CloseDoc(val(opened.GetTitle))
                except Exception:
                    pass
            return {
                "ok": True,
                "component": comp_name,
                "local_path": str(main_path),
                "summary": f"已插入「{it['name']}」到当前装配体（{comp_name}）",
            }
        finally:
            pythoncom.CoUninitialize()

    def open_in_sw(self, part_id, progress=lambda _: None):
        """Open a local part in SOLIDWORKS."""
        main_path, it = self._local_part(part_id)
        pythoncom.CoInitialize()
        try:
            try:
                sw = self._connect_sw()
            except RuntimeError:
                os.startfile(str(main_path))
                return {"ok": True, "local_path": str(main_path), "summary": f"已调用系统打开：{main_path.name}"}
            ext = main_path.suffix.lower()
            kind = 2 if ext == ".sldasm" else 1
            e, w = ref(), ref()
            doc = sw.OpenDoc6(str(main_path), kind, 0, "", e, w)
            if doc:
                sw.ActivateDoc3(val(doc.GetTitle), False, 2, ref())
            else:
                os.startfile(str(main_path))
            return {"ok": True, "local_path": str(main_path), "summary": f"已在 SOLIDWORKS 中打开：{it['name']}"}
        finally:
            pythoncom.CoUninitialize()
