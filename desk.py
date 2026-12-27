"""创园机械 · 孔位装配助手 — Native WebView2 Desktop App (创园诊断中心同款视觉) & CLI Entrypoint."""
import argparse
import ctypes
import json
import sys
from pathlib import Path

from engine import ASSETS, STORE, load_memory, operation, save_memory
from web_bridge import BridgeAPI, execute_sw_action


def _on_drop(api, e):
    try:
        files = e.get("dataTransfer", {}).get("files", [])
        paths = [f["pywebviewFullPath"] for f in files if f.get("pywebviewFullPath")]
        if paths:
            api._emit_event("drop_files", paths)
    except Exception:
        pass


def launch_gui():
    try:
        # Must be set before WinForms/WebView2 initializes (Per-Monitor V2 DPI aware)
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                pass

    import webview
    from webview.dom import DOMEventHandler

    if not STORE.exists():
        try:
            with operation():
                if not STORE.exists():
                    save_memory(load_memory())
        except RuntimeError:
            pass

    api = BridgeAPI()
    web_index = str((ASSETS / "web" / "index.html").resolve())
    icon_path = str((ASSETS / "workbench.ico").resolve()) if (ASSETS / "workbench.ico").is_file() else None

    # Compute screen work area in real pixels (and maximize on compact screens like 创园设备诊断中心)
    dpi = 96
    try:
        dpi = ctypes.windll.user32.GetDpiForSystem() or 96
    except Exception:
        pass
    scale = dpi / 96.0
    phys_w = ctypes.windll.user32.GetSystemMetrics(0)
    phys_h = ctypes.windll.user32.GetSystemMetrics(1)
    log_w = int(phys_w / scale)
    log_h = int(phys_h / scale)
    win_w = min(1440, max(1060, log_w - 80))
    win_h = min(880, max(680, log_h - 80))
    should_max = log_w < 1480 or log_h < 880

    window = webview.create_window(
        "创园机械 · 孔位装配助手",
        url=web_index,
        js_api=api,
        width=win_w,
        height=win_h,
        min_size=(1020, 640),
        maximized=should_max,
        background_color="#eff0f2",
        text_select=False,
    )
    api.attach(window)

    def bind_dnd():
        try:
            window.dom.document.events.drop += DOMEventHandler(lambda e: _on_drop(api, e), True, True)
        except Exception:
            pass

    def on_shown():
        try:
            import win32gui
            title = "创园机械 · 孔位装配助手"
            hwnd = win32gui.FindWindow(None, title)
            if hwnd:
                # Set Windows 11 crisp white titlebar matching the 创园诊断中心 light header
                dark_off = ctypes.c_int(0)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark_off), ctypes.sizeof(dark_off))
                caption_white = ctypes.c_int(0x00FFFFFF)  # COLORREF BGR white
                ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption_white), ctypes.sizeof(caption_white))
                text_dark = ctypes.c_int(0x001C1816)  # COLORREF BGR #16181c
                ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(text_dark), ctypes.sizeof(text_dark))
        except Exception:
            pass

    window.events.loaded += bind_dnd
    window.events.shown += on_shown
    webview.start(gui="edgechromium", http_server=True, icon=icon_path)
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--scan", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--learn")
    parser.add_argument("--associate")
    parser.add_argument("--all-instances", action="store_true")
    parser.add_argument("--no-auto", action="store_true")
    parser.add_argument("--result", type=Path)
    parser.add_argument("--side", choices=("两侧", "左侧", "右侧"), default="两侧")
    parser.add_argument("--orientation", choices=("按孔位记忆", "正装", "反装"), default="按孔位记忆")
    parser.add_argument("--rule", default="全部孔型")
    parser.add_argument("--rail-series", choices=("HGH20", "HGH25"), default="HGH20")
    args = parser.parse_args()
    if args.scan or args.apply or args.learn or args.associate:
        action = "learn" if args.learn else "associate" if args.associate else "apply" if args.apply else "scan"
        try:
            result = execute_sw_action(
                action,
                {
                    "name": args.learn or args.associate,
                    "all": args.all_instances,
                    "settings": dict(
                        rule=args.rule,
                        side=args.side,
                        orientation=args.orientation,
                        rail_series=args.rail_series,
                        auto_discover=not args.no_auto,
                    ),
                },
                lambda _: None,
            )
        except Exception as e:
            result = {"error": str(e)}
        output = json.dumps(result, ensure_ascii=False, indent=2)
        if args.result:
            args.result.write_text(output, encoding="utf-8")
        elif sys.stdout is not None:
            print(output)
        return int("error" in result)
    return launch_gui()


if __name__ == "__main__":
    sys.exit(main())
