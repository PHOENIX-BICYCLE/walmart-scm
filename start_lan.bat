@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PORT=8098"
if not "%1"=="" set "PORT=%1"
set "PHOENIX_LAN_AUTH=1"

echo ========================================================================
echo   凤凰国际 · O-Agent 沃尔玛订单智能体 [内网多用户正式服务模式]
echo   监听地址: http://0.0.0.0:%PORT%  (已开启 7 岗位专属口令与权限锁定)
echo ========================================================================

set "PY_CMD="
if exist "backend\.venv\Scripts\python.exe" (
    set "PY_CMD=backend\.venv\Scripts\python.exe"
) else if exist ".venv\Scripts\python.exe" (
    set "PY_CMD=.venv\Scripts\python.exe"
) else (
    py -3.12 --version >nul 2>&1
    if not errorlevel 1 (
        set "PY_CMD=py -3.12"
    ) else (
        python --version >nul 2>&1
        if not errorlevel 1 set "PY_CMD=python"
    )
)

if "%PY_CMD%"=="" (
    echo [ERROR] 未检测到 Python 3.12 环境，请先安装 Python 3.12。
    if /I not "%PHOENIX_NO_PAUSE%"=="1" pause
    exit /b 1
)

powershell -NoProfile -Command "$pStr = '%PORT%'; $portNum = 0; if (-not [int]::TryParse($pStr, [ref]$portNum) -or $portNum -lt 1 -or $portNum -gt 65535) { Write-Host ('[ERROR] 端口号无效: ' + $pStr); exit 1 }; $c = Get-NetTCPConnection -LocalPort $portNum -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; if ($c) { $p = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue; Write-Host ('[提示] 端口 ' + $portNum + ' 已被占用 (PID=' + $c.OwningProcess + ')，请先双击运行 stop.bat 再启动。'); exit 1 }; exit 0"
if errorlevel 1 (
    if /I not "%PHOENIX_NO_PAUSE%"=="1" pause
    exit /b 1
)

powershell -NoProfile -Command "$rule = Get-NetFirewallRule -DisplayName 'Phoenix Walmart O-Agent TCP %PORT%' -ErrorAction SilentlyContinue; if (-not $rule) { Write-Host '[防火墙提醒] 尚未检测到 Windows 防火墙 8098 放行规则！若内网同事打不开网页，请双击一次 open_lan_firewall.bat 放行端口。' -ForegroundColor Yellow }"

if not exist "frontend\dist\index.html" goto :build_frontend
powershell -NoProfile -Command "$dist = (Get-Item 'frontend\dist\index.html').LastWriteTimeUtc; $newer = Get-ChildItem -Path 'frontend\src','frontend\index.html' -Recurse -File | Where-Object { $_.LastWriteTimeUtc -gt $dist } | Select-Object -First 1; if ($newer) { exit 1 }; exit 0"
if not errorlevel 1 goto :frontend_ready

:build_frontend
echo [1/3] 正在构建最新 O-Agent 前端静态包 ^(frontend\dist^)...
pushd frontend
if not exist "node_modules" call npm install --no-audit --no-fund
call npm run build
if errorlevel 1 (
    echo [ERROR] 前端构建失败，请检查本机 Node.js 环境。
    popd
    if /I not "%PHOENIX_NO_PAUSE%"=="1" pause
    exit /b 1
)
popd
goto :print_lan_sheet

:frontend_ready
echo [1/3] 前端静态包已是最新 [frontend\dist]。

:print_lan_sheet
echo [2/3] 正在生成内网访问地址与 7 岗位专属口令分发单...
for /f "usebackq delims=" %%I in (`powershell -NoProfile -Command "$ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' -and $_.PrefixOrigin -ne 'WellKnown' -and $_.InterfaceAlias -notmatch 'VMware|VirtualBox|vEthernet|WSL|Hyper-V|Loopback' } | Select-Object -ExpandProperty IPAddress; ($ips | ForEach-Object { 'http://' + $_ + ':%PORT%' }) -join ','"`) do set "LAN_URLS=%%I"

%PY_CMD% -c "import os; from backend.core.lan_auth import write_lan_handout; urls = [u for u in os.environ.get('LAN_URLS', '').split(',') if u]; p = write_lan_handout(urls, int('%PORT%')); print(p.read_text(encoding='utf-8')); print(f'[已保存分发单文件] {p}')"

echo.
echo [3/3] 正在启动 O-Agent 内网服务器 ^(关闭此黑框将停止服务，或双击 stop.bat 安全停止^)...
if /I "%PHOENIX_NO_BROWSER%"=="1" goto :run_uvicorn
start "" /b powershell -NoProfile -Command "for ($i=0; $i -lt 120; $i++) { Start-Sleep -Milliseconds 500; try { $req = [System.Net.WebRequest]::Create('http://127.0.0.1:%PORT%/health'); $req.Proxy = $null; $req.Timeout = 1500; $resp = $req.GetResponse(); $code = [int]$resp.StatusCode; $resp.Close(); if ($code -eq 200) { Start-Process 'http://127.0.0.1:%PORT%'; break } } catch {} }; exit 0"

:run_uvicorn
%PY_CMD% -m uvicorn backend.main:app --host 0.0.0.0 --port %PORT%
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo [ERROR] 服务异常退出 ^(code %EXIT_CODE%^)。
    if /I not "%PHOENIX_NO_PAUSE%"=="1" pause
)
endlocal & exit /b %EXIT_CODE%
