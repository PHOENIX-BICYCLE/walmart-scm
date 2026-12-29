@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PORT=8098"
if not "%1"=="" set "PORT=%1"
set "PHOENIX_LAN_AUTH=1"

echo ========================================================================
echo   Phoenix O-Agent 沃尔玛订单智能体 [内网多用户正式服务模式]
echo   监听地址: http://0.0.0.0:%PORT%  [已开启 7 岗位专属口令与权限锁定]
echo ========================================================================

set "PY_CMD="
if exist "backend\.venv\Scripts\python.exe" set "PY_CMD=backend\.venv\Scripts\python.exe"
if not "%PY_CMD%"=="" goto :found_py

if exist ".venv\Scripts\python.exe" set "PY_CMD=.venv\Scripts\python.exe"
if not "%PY_CMD%"=="" goto :found_py

py -3.12 --version >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3.12"
if not "%PY_CMD%"=="" goto :found_py

py -3.11 --version >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3.11"
if not "%PY_CMD%"=="" goto :found_py

py -3 --version >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3"
if not "%PY_CMD%"=="" goto :found_py

python --version >nul 2>&1
if not errorlevel 1 set "PY_CMD=python"
if not "%PY_CMD%"=="" goto :found_py

echo [ERROR] 未检测到 Python 环境，请先安装 Python 3.12 [winget install -e --id Python.Python.3.12]。
if /I not "%PHOENIX_NO_PAUSE%"=="1" pause
exit /b 1

:found_py
%PY_CMD% -c "import fastapi, uvicorn, sqlalchemy, openpyxl, ortools" >nul 2>&1
if not errorlevel 1 goto :deps_ready

echo [初始化] 检测到新电脑首次部署，正在自动创建虚拟环境并安装后端依赖 [约 1-2 分钟]...
if not exist "backend\.venv\Scripts\python.exe" %PY_CMD% -m venv backend\.venv
if exist "backend\.venv\Scripts\python.exe" set "PY_CMD=backend\.venv\Scripts\python.exe"
%PY_CMD% -m pip install --upgrade pip -q >nul 2>&1
%PY_CMD% -m pip install -r backend/requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn
if errorlevel 1 %PY_CMD% -m pip install -r backend/requirements.txt
%PY_CMD% -c "import fastapi, uvicorn, sqlalchemy, openpyxl, ortools" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 依赖自动安装失败，请检查网络或确认 Python 版本为 3.11 / 3.12。
    if /I not "%PHOENIX_NO_PAUSE%"=="1" pause
    exit /b 1
)

:deps_ready
echo [环境] 使用 Python: %PY_CMD%

powershell -NoProfile -Command "$pStr = '%PORT%'; $portNum = 0; if (-not [int]::TryParse($pStr, [ref]$portNum) -or $portNum -lt 1 -or $portNum -gt 65535) { Write-Host ('[ERROR] 端口号无效: ' + $pStr); exit 1 }; $c = Get-NetTCPConnection -LocalPort $portNum -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; if ($c) { $p = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue; Write-Host ('[提示] 端口 ' + $portNum + ' 已被占用 (PID=' + $c.OwningProcess + ')，请先双击运行 stop.bat 再启动。'); exit 1 }; exit 0"
if errorlevel 1 (
    if /I not "%PHOENIX_NO_PAUSE%"=="1" pause
    exit /b 1
)

powershell -NoProfile -Command "$rule = Get-NetFirewallRule -DisplayName 'Phoenix Walmart O-Agent TCP %PORT%' -ErrorAction SilentlyContinue; if (-not $rule) { Write-Host '[防火墙提醒] 尚未检测到 Windows 防火墙 8098 放行规则！若内网同事打不开网页，请双击一次 open_lan_firewall.bat 放行端口。' -ForegroundColor Yellow }"

if not exist "frontend\dist\index.html" goto :build_frontend
where npm >nul 2>&1
if errorlevel 1 goto :frontend_ready
powershell -NoProfile -Command "$dist = (Get-Item 'frontend\dist\index.html').LastWriteTimeUtc.AddSeconds(15); $newer = Get-ChildItem -Path 'frontend\src','frontend\index.html' -Recurse -File | Where-Object { $_.LastWriteTimeUtc -gt $dist } | Select-Object -First 1; if ($newer) { exit 1 }; exit 0"
if not errorlevel 1 goto :frontend_ready

:build_frontend
echo [1/3] 正在构建最新 O-Agent 前端静态包 [frontend\dist]...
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
%PY_CMD% -c "from backend.core.lan_auth import write_lan_handout, ROOT_HANDOUT_PATH; p = write_lan_handout(port=int('%PORT%')); print(p.read_text(encoding='utf-8')); print('[分发单已生成] ' + str(ROOT_HANDOUT_PATH)); print('[分发单备份]   ' + str(p))"
if errorlevel 1 (
    echo [ERROR] 生成岗位口令单失败，请先执行: %PY_CMD% -m pip install -r backend/requirements.txt
    if /I not "%PHOENIX_NO_PAUSE%"=="1" pause
    exit /b 1
)

echo.
echo [3/3] 正在启动 O-Agent 内网服务器 [首次初始化数据约需 10 秒，请保持此窗口开启]...
if /I "%PHOENIX_NO_BROWSER%"=="1" goto :run_uvicorn
start "" /b powershell -NoProfile -Command "for ($i=0; $i -lt 120; $i++) { Start-Sleep -Milliseconds 500; try { $req = [System.Net.WebRequest]::Create('http://127.0.0.1:%PORT%/health'); $req.Proxy = $null; $req.Timeout = 1500; $resp = $req.GetResponse(); $code = [int]$resp.StatusCode; $resp.Close(); if ($code -eq 200) { Start-Process 'http://127.0.0.1:%PORT%'; break } } catch {} }; exit 0"

:run_uvicorn
%PY_CMD% -m uvicorn backend.main:app --host 0.0.0.0 --port %PORT%
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo [ERROR] 服务异常退出 [code %EXIT_CODE%]。
    if /I not "%PHOENIX_NO_PAUSE%"=="1" pause
)
endlocal & exit /b %EXIT_CODE%
