@echo off
chcp 65001 >nul
rem 直播伴侣调试端口解锁（线路3/线路4）。直接双击 = 解锁 + 重启伴侣 + 验证端口。
rem 参数：status 只查看 / restore 还原 / patch -Port 19333 -NoLaunch 自定义
setlocal
net session >nul 2>&1
if errorlevel 1 (
  echo 需要管理员权限，正在请求提升……（弹窗请点“是”）
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '%*' -Verb RunAs"
  exit /b
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0companion-cdp-patch.ps1" %*
echo.
pause
