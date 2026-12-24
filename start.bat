@echo off
chcp 65001 >nul
title QuickDesk Real Remote Agent
echo ======================================================
echo   กำลังเตรียมติดตั้งและเปิดระบบ QuickDesk Remote...
echo ======================================================
python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] ไม่พบ Python ในเครื่อง กรุณาติดตั้ง Python 3.10+ ก่อนครับ
    echo ดาวน์โหลดได้ที่: https://www.python.org/downloads/
    pause
    exit /b 1
)
if not exist ".venv" (
    echo กำลังสร้าง Virtual Environment (.venv)...
    python -m venv .venv
)
call .venv\Scripts\activate.bat
echo กำลังตรวจสอบและติดตั้งไลบรารีที่จำเป็น...
pip install -q -r requirements.txt
echo.
echo เปิดระบบสำเร็จ! กำลังเปิดเว็บแอปในเบราว์เซอร์...
start "" "http://localhost:8000"
python host_agent.py
pause
