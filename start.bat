@echo off
chcp 65001 >nul
cd /d "%~dp0"
title QuickDesk Real Remote Agent

echo ==============================================================
echo   QuickDesk Real Remote — กำลังเตรียมระบบและเปิดเซิร์ฟเวอร์...
echo ==============================================================

:: หาคำสั่ง Python (รองรับทั้ง python และ py -3)
set "PY_CMD="
python --version >nul 2>&1
if not errorlevel 1 set "PY_CMD=python"
if not defined PY_CMD (
    py -3 --version >nul 2>&1
    if not errorlevel 1 set "PY_CMD=py -3"
)

if not defined PY_CMD (
    echo [ERROR] ไม่พบ Python ในเครื่อง กรุณาติดตั้ง Python 3.10+ ก่อนครับ
    echo ดาวน์โหลดได้ที่: https://www.python.org/downloads/
    echo (ตอนติดตั้งอย่าลืมติ๊ก "Add python.exe to PATH")
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo กำลังสร้าง Virtual Environment (.venv)...
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo [ERROR] สร้าง Virtual Environment ไม่สำเร็จ
        pause
        exit /b 1
    )
)

call ".venv\Scripts\activate.bat"
if errorlevel 1 (
    echo [ERROR] เปิดใช้งาน .venv ไม่สำเร็จ
    pause
    exit /b 1
)

echo กำลังตรวจสอบและติดตั้งไลบรารีที่จำเป็น...
python -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 (
    echo [ERROR] ติดตั้งไลบรารีไม่สำเร็จ กรุณาตรวจสอบอินเทอร์เน็ตแล้วลองใหม่
    pause
    exit /b 1
)

echo.
echo กำลังเริ่มเซิร์ฟเวอร์ QuickDesk (รอพอร์ต 8000 พร้อมแล้วจึงเปิดเบราว์เซอร์)...
start "" /b powershell -NoProfile -WindowStyle Hidden -Command "for ($i=0; $i -lt 40; $i++) { try { $r = Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8000/api/health' -TimeoutSec 1; if ($r.StatusCode -eq 200) { Start-Process 'http://localhost:8000'; break } } catch {} Start-Sleep -Milliseconds 300 }"

python host_agent.py
echo.
echo เซิร์ฟเวอร์ปิดการทำงานแล้ว
pause
