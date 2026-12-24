import asyncio
import ctypes
import io
import json
import os
import platform
import secrets
import socket
import sys
import time
from pathlib import Path

import mss
import pyautogui
import pyperclip
import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image

# Fix Windows DPI scaling so mouse clicks match screen pixels 100%
if platform.system() == "Windows":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # Per-Monitor DPI Aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

pyautogui.FAILSAFE = False
pyautogui.PAUSE = 0

BASE_DIR = Path(__file__).resolve().parent
PUBLIC_DIR = BASE_DIR / "public"
CONFIG_FILE = BASE_DIR / "host_config.json"


def load_or_create_config():
    default_pin = "123456"
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
                if "pin" in cfg and "port" in cfg:
                    return cfg
        except Exception:
            pass
    cfg = {
        "host_name": socket.gethostname(),
        "pin": default_pin,
        "port": 8000,
    }
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    return cfg


CONFIG = load_or_create_config()

app = FastAPI(title="QuickDesk Real Remote Agent")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def get_monitors_info():
    with mss.mss() as sct:
        monitors = []
        # sct.monitors[0] is all monitors combined; 1..N are individual screens
        for idx, mon in enumerate(sct.monitors[1:], start=1):
            monitors.append({
                "index": idx,
                "width": mon["width"],
                "height": mon["height"],
                "left": mon["left"],
                "top": mon["top"],
                "label": f"หน้าจอ {idx} ({mon['width']}x{mon['height']})",
            })
        return monitors


def capture_jpeg(monitor_idx: int, scale: float, quality: int):
    with mss.mss() as sct:
        max_idx = len(sct.monitors) - 1
        idx = max(1, min(monitor_idx, max_idx))
        mon = sct.monitors[idx]
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        if scale < 0.99:
            new_w = max(320, int(raw.width * scale))
            new_h = max(180, int(raw.height * scale))
            img = img.resize((new_w, new_h), Image.Resampling.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=False)
        return buf.getvalue(), mon


KEY_MAP = {
    "Enter": "enter",
    "Backspace": "backspace",
    "Tab": "tab",
    "Escape": "esc",
    "Delete": "delete",
    "Insert": "insert",
    "Home": "home",
    "End": "end",
    "PageUp": "pageup",
    "PageDown": "pagedown",
    "ArrowUp": "up",
    "ArrowDown": "down",
    "ArrowLeft": "left",
    "ArrowRight": "right",
    " ": "space",
    "CapsLock": "capslock",
    "Control": "ctrl",
    "Alt": "alt",
    "Shift": "shift",
    "Meta": "win",
    "OS": "win",
    "PrintScreen": "printscreen",
    "Pause": "pause",
    **{f"F{i}": f"f{i}" for i in range(1, 13)},
}


def execute_input_event(data: dict, active_mon: dict):
    evt_type = data.get("type")
    if not evt_type:
        return

    def norm_to_abs(nx: float, ny: float):
        nx = max(0.0, min(1.0, float(nx)))
        ny = max(0.0, min(1.0, float(ny)))
        x = int(active_mon["left"] + nx * active_mon["width"])
        y = int(active_mon["top"] + ny * active_mon["height"])
        return x, y

    try:
        if evt_type == "mousemove":
            x, y = norm_to_abs(data["x"], data["y"])
            pyautogui.moveTo(x, y, _pause=False)

        elif evt_type == "mousedown":
            x, y = norm_to_abs(data["x"], data["y"])
            btn = data.get("button", "left")
            if btn not in ("left", "right", "middle"):
                btn = "left"
            pyautogui.moveTo(x, y, _pause=False)
            pyautogui.mouseDown(button=btn, _pause=False)

        elif evt_type == "mouseup":
            x, y = norm_to_abs(data["x"], data["y"])
            btn = data.get("button", "left")
            if btn not in ("left", "right", "middle"):
                btn = "left"
            pyautogui.moveTo(x, y, _pause=False)
            pyautogui.mouseUp(button=btn, _pause=False)

        elif evt_type == "wheel":
            delta_y = float(data.get("deltaY", 0))
            clicks = int(-delta_y * 2)
            if clicks != 0:
                pyautogui.scroll(clicks, _pause=False)

        elif evt_type == "keydown":
            key = data.get("key", "")
            ctrl = bool(data.get("ctrl"))
            alt = bool(data.get("alt"))
            shift = bool(data.get("shift"))
            meta = bool(data.get("meta"))

            # Ignore standalone modifier presses unless explicitly sent via hotkey
            if key in ("Control", "Shift", "Alt", "Meta", "OS"):
                return

            mapped = KEY_MAP.get(key)

            # Shortcut combination (Ctrl+C, Alt+Tab, etc.)
            if ctrl or alt or meta:
                mods = []
                if ctrl:
                    mods.append("ctrl")
                if alt:
                    mods.append("alt")
                if shift:
                    mods.append("shift")
                if meta:
                    mods.append("win")
                target_key = mapped if mapped else key.lower()
                if target_key:
                    pyautogui.hotkey(*mods, target_key, _pause=False)
                return

            if mapped:
                pyautogui.press(mapped, _pause=False)
            elif len(key) == 1:
                if ord(key) < 128:
                    pyautogui.write(key, _pause=False)
                else:
                    # Unicode / Thai character support via clipboard paste
                    pyperclip.copy(key)
                    pyautogui.hotkey("ctrl", "v", _pause=False)

        elif evt_type == "hotkey":
            keys = data.get("keys", [])
            if isinstance(keys, list) and keys:
                pyautogui.hotkey(*keys, _pause=False)

        elif evt_type == "paste_text":
            text = data.get("text", "")
            if text:
                pyperclip.copy(text)
                pyautogui.hotkey("ctrl", "v", _pause=False)
                if data.get("enter"):
                    pyautogui.press("enter", _pause=False)
    except Exception as e:
        print(f"[Input Error] {evt_type}: {e}")


@app.get("/api/info")
async def api_info():
    return JSONResponse({
        "status": "online",
        "hostname": CONFIG.get("host_name", socket.gethostname()),
        "platform": platform.system(),
        "monitors": get_monitors_info(),
    })


@app.websocket("/ws")
async def websocket_endpoint(
    websocket: WebSocket,
    pin: str = Query(default=""),
    quality: int = Query(default=65),
    fps: int = Query(default=15),
    scale: float = Query(default=0.75),
    monitor: int = Query(default=1),
):
    await websocket.accept()

    expected_pin = str(CONFIG.get("pin", "")).strip()
    if expected_pin and pin.strip() != expected_pin:
        await websocket.send_json({"type": "error", "message": "รหัส PIN ไม่ถูกต้อง"})
        await websocket.close(code=4001)
        return

    monitors = get_monitors_info()
    state = {
        "quality": max(20, min(95, quality)),
        "fps": max(2, min(30, fps)),
        "scale": max(0.3, min(1.0, scale)),
        "monitor": max(1, min(len(monitors), monitor)),
        "active_mon": monitors[max(0, min(len(monitors) - 1, monitor - 1))],
        "running": True,
    }

    await websocket.send_json({
        "type": "init",
        "hostname": CONFIG.get("host_name", socket.gethostname()),
        "monitors": monitors,
        "active_monitor": state["monitor"],
    })

    async def stream_frames():
        while state["running"]:
            t0 = time.perf_counter()
            try:
                jpeg_bytes, mon = await asyncio.to_thread(
                    capture_jpeg, state["monitor"], state["scale"], state["quality"]
                )
                state["active_mon"] = mon
                await websocket.send_bytes(jpeg_bytes)
            except Exception:
                state["running"] = False
                break
            elapsed = time.perf_counter() - t0
            target_interval = 1.0 / state["fps"]
            await asyncio.sleep(max(0.005, target_interval - elapsed))

    sender_task = asyncio.create_task(stream_frames())

    try:
        while True:
            raw_msg = await websocket.receive_text()
            data = json.loads(raw_msg)
            msg_type = data.get("type")
            if msg_type == "config":
                if "quality" in data:
                    state["quality"] = max(20, min(95, int(data["quality"])))
                if "fps" in data:
                    state["fps"] = max(2, min(30, int(data["fps"])))
                if "scale" in data:
                    state["scale"] = max(0.3, min(1.0, float(data["scale"])))
                if "monitor" in data:
                    state["monitor"] = max(1, min(len(monitors), int(data["monitor"])))
            else:
                await asyncio.to_thread(execute_input_event, data, state["active_mon"])
    except WebSocketDisconnect:
        pass
    except Exception as e:
        print(f"[WS Error] {e}")
    finally:
        state["running"] = False
        sender_task.cancel()


# Serve PWA files
@app.get("/")
async def serve_index():
    return FileResponse(PUBLIC_DIR / "index.html")


@app.get("/manifest.json")
async def serve_manifest():
    return FileResponse(PUBLIC_DIR / "manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
async def serve_sw():
    return FileResponse(PUBLIC_DIR / "sw.js", media_type="application/javascript")


app.mount("/static", StaticFiles(directory=str(PUBLIC_DIR)), name="static")


if __name__ == "__main__":
    port = int(CONFIG.get("port", 8000))
    local_ip = get_local_ip()
    print("=" * 62)
    print("  QuickDesk Real Remote Agent (ใช้งานได้จริงเหมือน AnyDesk)")
    print("=" * 62)
    print(f"  ชื่อเครื่อง (Host) : {CONFIG.get('host_name')}")
    print(f"  รหัส PIN          : {CONFIG.get('pin')}  (แก้ได้ที่ไฟล์ host_config.json)")
    print("-" * 62)
    print(f"  เปิดเว็บแอป / ติดตั้ง PWA บนเครื่องนี้:")
    print(f"    -> http://localhost:{port}")
    print(f"  เชื่อมต่อจากเครื่องอื่นใน Wi-Fi / LAN เดียวกัน:")
    print(f"    -> http://{local_ip}:{port}")
    print("-" * 62)
    print("  ต้องการรีโมทข้ามเน็ต (นอกบ้าน / มหาลัย / 4G-5G):")
    print(f"    รัน: cloudflared tunnel --url http://localhost:{port}")
    print("    หรือใช้ Tailscale IP แทน LAN IP ได้ทันที!")
    print("=" * 62)
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")
