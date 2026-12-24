@echo off
chcp 65001 >nul
cd /d "%~dp0"
title QuickDesk Firewall Setup

net session >nul 2>&1
if errorlevel 1 (
    echo [ต้องใช้สิทธิ์ Administrator]
    echo กรุณาคลิกขวาที่ไฟล์ setup_firewall.bat แล้วเลือก "Run as administrator"
    pause
    exit /b 1
)

echo กำลังเพิ่มกฎ Windows Firewall อนุญาตพอร์ต TCP 8000 สำหรับ QuickDesk...
netsh advfirewall firewall delete rule name="QuickDesk Remote Agent (TCP 8000)" >nul 2>&1
netsh advfirewall firewall add rule name="QuickDesk Remote Agent (TCP 8000)" dir=in action=allow protocol=TCP localport=8000

if errorlevel 1 (
    echo [ERROR] เพิ่มกฎ Firewall ไม่สำเร็จ
) else (
    echo [สำเร็จ] เปิดพอร์ต TCP 8000 เรียบร้อยแล้ว! เครื่องอื่นใน Wi-Fi / LAN สามารถเชื่อมต่อได้ทันที
)
pause
