@echo off
rem ===== AI Interview Demo local launcher =====
rem Double-click this file to start the server.
rem Close this window (or Ctrl+C) to stop the server.

cd /d "D:\AI智能面试Demo\p2-realtime-agent"

rem 优先读取本地私有配置（local-config.bat，不入库）；没有则要求手动设置环境变量
if exist local-config.bat (
  call local-config.bat
) else (
  if "%ZHIPU_API_KEY%"=="" (
    echo [提示] 未找到 API Key。请复制 local-config.example.bat 为 local-config.bat 并填入 Key。
  )
)

echo ================================================
echo  AI Interview Demo starting...
echo  URL: http://localhost:8302
echo  Browser will open in 3 seconds.
echo  To STOP: close this window or press Ctrl+C
echo ================================================

rem open browser after server has ~3s to boot
start /min cmd /c "timeout /t 3 /nobreak >nul & start "" http://localhost:8302"

"C:\Users\20393\.workbuddy\binaries\python\envs\default\Scripts\python.exe" -m uvicorn app:app --host 0.0.0.0 --port 8302

echo.
echo Server stopped.
pause
