import argparse
import asyncio
import concurrent.futures
import ctypes
import io
import json
import os
import platform
import secrets
import socket
import struct
import time
from collections import defaultdict
from pathlib import Path

import mss
import pyautogui
import pyperclip
import uvicorn
from fastapi import FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageDraw

IS_WINDOWS = platform.system() == "Windows"

# Fix Windows DPI scaling so mouse clicks match screen pixels 100%
if IS_WINDOWS:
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
PUBLIC_DIR = BASE_DIR / "docs" if (BASE_DIR / "docs").exists() else BASE_DIR / "public"
CONFIG_FILE = BASE_DIR / "host_config.json"

# --- Windows Native Input (Multi-Monitor + Unicode/Thai without Clipboard) ---
if IS_WINDOWS:
    _ULONG_PTR = ctypes.c_size_t
    _INPUT_MOUSE = 0
    _INPUT_KEYBOARD = 1
    _KEYEVENTF_KEYUP = 0x0002
    _KEYEVENTF_UNICODE = 0x0004
    _MOUSEEVENTF_LEFTDOWN = 0x0002
    _MOUSEEVENTF_LEFTUP = 0x0004
    _MOUSEEVENTF_RIGHTDOWN = 0x0008
    _MOUSEEVENTF_RIGHTUP = 0x0010
    _MOUSEEVENTF_MIDDLEDOWN = 0x0020
    _MOUSEEVENTF_MIDDLEUP = 0x0040
    _MOUSEEVENTF_WHEEL = 0x0800

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", ctypes.c_long),
            ("dy", ctypes.c_long),
            ("mouseData", ctypes.c_uint32),
            ("dwFlags", ctypes.c_uint32),
            ("time", ctypes.c_uint32),
            ("dwExtraInfo", _ULONG_PTR),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.c_uint16),
            ("wScan", ctypes.c_uint16),
            ("dwFlags", ctypes.c_uint32),
            ("time", ctypes.c_uint32),
            ("dwExtraInfo", _ULONG_PTR),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", ctypes.c_uint32),
            ("wParamL", ctypes.c_uint16),
            ("wParamH", ctypes.c_uint16),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", _MOUSEINPUT),
            ("ki", _KEYBDINPUT),
            ("hi", _HARDWAREINPUT),
        ]

    class _INPUT(ctypes.Structure):
        _fields_ = [
            ("type", ctypes.c_uint32),
            ("union", _INPUT_UNION),
        ]

    _SendInput = ctypes.windll.user32.SendInput
    _SendInput.argtypes = (ctypes.c_uint, ctypes.POINTER(_INPUT), ctypes.c_int)
    _SendInput.restype = ctypes.c_uint

    def _win_send_unicode_text(text: str):
        if not text:
            return
        # Encode as UTF-16LE code units so Thai, symbols, and emojis work reliably
        raw = text.encode("utf-16-le")
        code_units = struct.unpack(f"<{len(raw) // 2}H", raw)
        events = []
        for unit in code_units:
            down = _INPUT(type=_INPUT_KEYBOARD)
            down.union.ki = _KEYBDINPUT(wVk=0, wScan=unit, dwFlags=_KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)
            up = _INPUT(type=_INPUT_KEYBOARD)
            up.union.ki = _KEYBDINPUT(
                wVk=0, wScan=unit, dwFlags=_KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, time=0, dwExtraInfo=0
            )
            events.append(down)
            events.append(up)
        arr = (_INPUT * len(events))(*events)
        _SendInput(len(events), arr, ctypes.sizeof(_INPUT))

    def _win_mouse_move(x: int, y: int):
        ctypes.windll.user32.SetCursorPos(int(x), int(y))

    def _win_mouse_button(btn: str, down: bool):
        flag_map = {
            ("left", True): _MOUSEEVENTF_LEFTDOWN,
            ("left", False): _MOUSEEVENTF_LEFTUP,
            ("right", True): _MOUSEEVENTF_RIGHTDOWN,
            ("right", False): _MOUSEEVENTF_RIGHTUP,
            ("middle", True): _MOUSEEVENTF_MIDDLEDOWN,
            ("middle", False): _MOUSEEVENTF_MIDDLEUP,
        }
        flag = flag_map.get((btn, down), _MOUSEEVENTF_LEFTDOWN if down else _MOUSEEVENTF_LEFTUP)
        inp = _INPUT(type=_INPUT_MOUSE)
        inp.union.mi = _MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=flag, time=0, dwExtraInfo=0)
        _SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))

    def _win_mouse_wheel(delta_y: float):
        if delta_y == 0:
            return
        notches = max(-4.0, min(4.0, -delta_y / 100.0))
        amount = int(round(notches * 120))
        if amount == 0:
            amount = 120 if delta_y < 0 else -120
        inp = _INPUT(type=_INPUT_MOUSE)
        inp.union.mi = _MOUSEINPUT(
            dx=0,
            dy=0,
            mouseData=ctypes.c_uint32(amount & 0xFFFFFFFF).value,
            dwFlags=_MOUSEEVENTF_WHEEL,
            time=0,
            dwExtraInfo=0,
        )
        _SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


def is_windows_admin() -> bool:
    if not IS_WINDOWS:
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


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
        "ssl_cert": "",
        "ssl_key": "",
    }
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    return cfg


CONFIG = load_or_create_config()

# PIN brute-force protection: max 5 failed attempts per IP in 30 seconds
FAILED_PIN_ATTEMPTS: dict[str, list[float]] = defaultdict(list)
PIN_WINDOW_SEC = 30.0
PIN_MAX_ATTEMPTS = 5

app = FastAPI(title="QuickDesk Real Remote Agent")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_private_network_header(request: Request, call_next):
    response = await call_next(request)
    # Allow Chrome/Edge Private Network Access checks to LAN/localhost hosts
    response.headers["Access-Control-Allow-Private-Network"] = "true"
    return response


def get_local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def get_monitors_info() -> list[dict]:
    try:
        with mss.mss() as sct:
            monitors = []
            for idx, mon in enumerate(sct.monitors[1:], start=1):
                monitors.append({
                    "index": idx,
                    "width": mon["width"],
                    "height": mon["height"],
                    "left": mon["left"],
                    "top": mon["top"],
                    "label": f"หน้าจอ {idx} ({mon['width']}x{mon['height']})",
                })
            if monitors:
                return monitors
    except Exception:
        pass
    return [{"index": 1, "width": 1280, "height": 720, "left": 0, "top": 0, "label": "หน้าจอ 1"}]


def _make_placeholder_jpeg(message: str) -> bytes:
    img = Image.new("RGB", (960, 540), color=(15, 23, 42))
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, 920, 500], outline=(51, 65, 85), width=2)
    draw.text((80, 230), "QuickDesk Host", fill=(239, 68, 68))
    draw.text((80, 265), message, fill=(226, 232, 240))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=75)
    return buf.getvalue()


class ScreenCapturer:
    """Dedicated single-thread mss capturer to avoid Windows GDI handle leaks."""

    def __init__(self):
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        self._sct = None

    def _capture_sync(self, monitor_idx: int, scale: float, quality: int):
        if self._sct is None:
            self._sct = mss.mss()
        max_idx = len(self._sct.monitors) - 1
        if max_idx < 1:
            raise RuntimeError("No active display found")
        idx = max(1, min(monitor_idx, max_idx))
        mon = self._sct.monitors[idx]
        raw = self._sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        if scale < 0.99:
            new_w = max(320, int(raw.width * scale))
            new_h = max(180, int(raw.height * scale))
            img = img.resize((new_w, new_h), Image.Resampling.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=False)
        return buf.getvalue(), mon

    async def capture(self, monitor_idx: int, scale: float, quality: int):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self._capture_sync, monitor_idx, scale, quality)

    def _close_sync(self):
        if self._sct is not None:
            try:
                self._sct.close()
            except Exception:
                pass
            self._sct = None

    async def close(self):
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(self._executor, self._close_sync)
        except Exception:
            pass
        self._executor.shutdown(wait=False)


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
            if IS_WINDOWS:
                _win_mouse_move(x, y)
            else:
                pyautogui.moveTo(x, y, _pause=False)

        elif evt_type == "mousedown":
            x, y = norm_to_abs(data["x"], data["y"])
            btn = data.get("button", "left")
            if btn not in ("left", "right", "middle"):
                btn = "left"
            if IS_WINDOWS:
                _win_mouse_move(x, y)
                _win_mouse_button(btn, True)
            else:
                pyautogui.moveTo(x, y, _pause=False)
                pyautogui.mouseDown(button=btn, _pause=False)

        elif evt_type == "mouseup":
            x, y = norm_to_abs(data["x"], data["y"])
            btn = data.get("button", "left")
            if btn not in ("left", "right", "middle"):
                btn = "left"
            if IS_WINDOWS:
                _win_mouse_move(x, y)
                _win_mouse_button(btn, False)
            else:
                pyautogui.moveTo(x, y, _pause=False)
                pyautogui.mouseUp(button=btn, _pause=False)

        elif evt_type == "wheel":
            delta_y = float(data.get("deltaY", 0))
            if IS_WINDOWS:
                _win_mouse_wheel(delta_y)
            else:
                clicks = int(max(-5, min(5, -delta_y / 40.0)))
                if clicks == 0 and delta_y != 0:
                    clicks = 1 if delta_y < 0 else -1
                if clicks != 0:
                    pyautogui.scroll(clicks, _pause=False)

        elif evt_type == "keydown":
            key = data.get("key", "")
            ctrl = bool(data.get("ctrl"))
            alt = bool(data.get("alt"))
            shift = bool(data.get("shift"))
            meta = bool(data.get("meta"))

            if key in ("Control", "Shift", "Alt", "Meta", "OS", "Dead", "Process"):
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
                if IS_WINDOWS:
                    _win_send_unicode_text(key)
                elif ord(key) < 128:
                    pyautogui.write(key, _pause=False)
                else:
                    pyperclip.copy(key)
                    pyautogui.hotkey("ctrl", "v", _pause=False)

        elif evt_type == "hotkey":
            keys = data.get("keys", [])
            if isinstance(keys, list) and keys:
                pyautogui.hotkey(*keys, _pause=False)

        elif evt_type == "paste_text":
            text = data.get("text", "")
            if text:
                if IS_WINDOWS and len(text) <= 200:
                    _win_send_unicode_text(text)
                else:
                    prev_clip = None
                    try:
                        prev_clip = pyperclip.paste()
                    except Exception:
                        pass
                    pyperclip.copy(text)
                    pyautogui.hotkey("ctrl", "v", _pause=False)
                    if prev_clip is not None:
                        time.sleep(0.08)
                        try:
                            pyperclip.copy(prev_clip)
                        except Exception:
                            pass
                if data.get("enter"):
                    pyautogui.press("enter", _pause=False)
    except Exception as e:
        print(f"[Input Error] {evt_type}: {e}")


@app.get("/api/health")
async def api_health():
    return JSONResponse({"status": "ok"})


@app.get("/api/info")
async def api_info():
    return JSONResponse({
        "status": "online",
        "hostname": CONFIG.get("host_name", socket.gethostname()),
        "platform": platform.system(),
        "is_admin": is_windows_admin(),
        "monitors": get_monitors_info(),
    })


def _check_pin_rate_limit(client_ip: str) -> bool:
    now = time.monotonic()
    attempts = [t for t in FAILED_PIN_ATTEMPTS[client_ip] if now - t < PIN_WINDOW_SEC]
    FAILED_PIN_ATTEMPTS[client_ip] = attempts
    return len(attempts) >= PIN_MAX_ATTEMPTS


def _record_pin_failure(client_ip: str):
    FAILED_PIN_ATTEMPTS[client_ip].append(time.monotonic())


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
    client_ip = websocket.client.host if websocket.client else "unknown"

    if _check_pin_rate_limit(client_ip):
        await websocket.send_json({
            "type": "error",
            "message": "กรอกรหัส PIN ผิดหลายครั้ง กรุณารอ 30 วินาทีแล้วลองใหม่",
        })
        await websocket.close(code=4029)
        return

    expected_pin = str(CONFIG.get("pin", "")).strip()
    if expected_pin and not secrets.compare_digest(pin.strip(), expected_pin):
        _record_pin_failure(client_ip)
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
        "is_admin": is_windows_admin(),
        "monitors": monitors,
        "active_monitor": state["monitor"],
    })

    capturer = ScreenCapturer()
    ack_event = asyncio.Event()
    ack_event.set()  # Allow first frame immediately

    async def stream_frames():
        while state["running"]:
            # Backpressure: wait for client ACK before capturing next frame
            try:
                await asyncio.wait_for(ack_event.wait(), timeout=1.5)
            except asyncio.TimeoutError:
                pass
            if not state["running"]:
                break

            t0 = time.perf_counter()
            ack_event.clear()
            try:
                jpeg_bytes, mon = await capturer.capture(
                    state["monitor"], state["scale"], state["quality"]
                )
                state["active_mon"] = mon
                await websocket.send_bytes(jpeg_bytes)
            except WebSocketDisconnect:
                state["running"] = False
                break
            except Exception as e:
                # Handle locked screen / UAC secure desktop gracefully without dropping session
                try:
                    placeholder = _make_placeholder_jpeg(
                        f"Screen unavailable (Lock Screen / UAC): {type(e).__name__}"
                    )
                    await websocket.send_bytes(placeholder)
                    await asyncio.sleep(0.6)
                except Exception:
                    state["running"] = False
                    break
                continue

            elapsed = time.perf_counter() - t0
            target_interval = 1.0 / state["fps"]
            await asyncio.sleep(max(0.005, target_interval - elapsed))

    sender_task = asyncio.create_task(stream_frames())

    try:
        while True:
            raw_msg = await websocket.receive_text()
            data = json.loads(raw_msg)
            msg_type = data.get("type")
            if msg_type == "ack":
                ack_event.set()
            elif msg_type == "config":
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
        ack_event.set()
        sender_task.cancel()
        await capturer.close()


# Serve PWA files (works both locally via host_agent.py and statically on GitHub Pages /docs)
@app.get("/")
async def serve_index():
    return FileResponse(PUBLIC_DIR / "index.html")


@app.get("/manifest.json")
async def serve_manifest():
    return FileResponse(PUBLIC_DIR / "manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
async def serve_sw():
    return FileResponse(PUBLIC_DIR / "sw.js", media_type="application/javascript")


@app.get("/icon-192.png")
async def serve_icon_192():
    return FileResponse(PUBLIC_DIR / "icon-192.png", media_type="image/png")


@app.get("/icon-512.png")
async def serve_icon_512():
    return FileResponse(PUBLIC_DIR / "icon-512.png", media_type="image/png")


if PUBLIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(PUBLIC_DIR)), name="static")


def main():
    parser = argparse.ArgumentParser(description="QuickDesk Real Remote Host Agent")
    parser.add_argument("--host", default="0.0.0.0", help="Bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=int(CONFIG.get("port", 8000)), help="Port (default: 8000)")
    parser.add_argument("--pin", default=None, help="Override PIN for this session")
    args = parser.parse_args()

    if args.pin is not None:
        CONFIG["pin"] = args.pin

    port = args.port
    local_ip = get_local_ip()
    ssl_cert = str(CONFIG.get("ssl_cert", "")).strip()
    ssl_key = str(CONFIG.get("ssl_key", "")).strip()
    use_ssl = bool(ssl_cert and ssl_key and Path(ssl_cert).exists() and Path(ssl_key).exists())
    scheme = "https" if use_ssl else "http"

    print("=" * 64)
    print("  QuickDesk Real Remote Agent")
    print("=" * 64)
    print(f"  ชื่อเครื่อง (Host) : {CONFIG.get('host_name')}")
    print(f"  รหัส PIN          : {CONFIG.get('pin')}  (แก้ได้ที่ไฟล์ host_config.json)")
    if str(CONFIG.get("pin", "")).strip() == "123456":
        print("  [คำเตือน] ยังใช้รหัส PIN เริ่มต้น (123456) ควรเปลี่ยนก่อนเปิดข้ามเน็ต")
    if IS_WINDOWS:
        admin_label = "Administrator (คุมหน้าต่าง Admin ได้)" if is_windows_admin() else "ผู้ใช้ปกติ (คุมหน้าต่าง UAC/Admin ไม่ได้)"
        print(f"  สิทธิ์การรัน       : {admin_label}")
    print("-" * 64)
    print(f"  เปิดเว็บแอป / ติดตั้ง PWA บนเครื่องนี้:")
    print(f"    -> {scheme}://localhost:{port}")
    print(f"  เชื่อมต่อจากเครื่องอื่นใน Wi-Fi / LAN เดียวกัน:")
    print(f"    -> {scheme}://{local_ip}:{port}")
    print("    (ถ้าเครื่องอื่นเข้าไม่ได้ ให้รัน setup_firewall.bat แบบ Run as Administrator)")
    print("-" * 64)
    print("  รีโมทข้ามเน็ต (4G/5G / นอกบ้าน / มหาวิทยาลัย):")
    print(f"    1) Cloudflare Tunnel : cloudflared tunnel --url http://localhost:{port}")
    print("    2) Tailscale         : ใช้เลข Tailscale IP (100.x.x.x:8000)")
    print("=" * 64)

    uvicorn_kwargs = {
        "host": args.host,
        "port": port,
        "log_level": "warning",
    }
    if use_ssl:
        uvicorn_kwargs["ssl_certfile"] = ssl_cert
        uvicorn_kwargs["ssl_keyfile"] = ssl_key

    uvicorn.run(app, **uvicorn_kwargs)


if __name__ == "__main__":
    main()
