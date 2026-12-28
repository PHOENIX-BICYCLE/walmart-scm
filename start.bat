@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PORT=8098"
if not "%1"=="" set "PORT=%1"

echo ========================================================================
echo   Phoenix Walmart SCM v3 - Chat-first AI Supply Chain Assistant
echo   Bind: http://0.0.0.0:%PORT%  [Local: http://127.0.0.1:%PORT%]
echo   Note: Demo role-switcher - use on trusted local/LAN networks only.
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

echo [ERROR] Python 3.11/3.12 not found. Run: winget install -e --id Python.Python.3.12
if /I not "%PHOENIX_NO_PAUSE%"=="1" pause
exit /b 1

:found_py
%PY_CMD% -c "import fastapi, uvicorn, sqlalchemy, openpyxl, ortools" >nul 2>&1
if not errorlevel 1 goto :deps_ready

echo [Init] Bootstrapping Python virtual environment and backend dependencies...
if not exist "backend\.venv\Scripts\python.exe" %PY_CMD% -m venv backend\.venv
if exist "backend\.venv\Scripts\python.exe" set "PY_CMD=backend\.venv\Scripts\python.exe"
%PY_CMD% -m pip install --upgrade pip -q >nul 2>&1
%PY_CMD% -m pip install -r backend/requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn
if errorlevel 1 %PY_CMD% -m pip install -r backend/requirements.txt

:deps_ready

powershell -NoProfile -Command "$pStr = '%PORT%'; $portNum = 0; if (-not [int]::TryParse($pStr, [ref]$portNum) -or $portNum -lt 1 -or $portNum -gt 65535) { Write-Host ('[ERROR] Invalid port: ' + $pStr); exit 1 }; $c = Get-NetTCPConnection -LocalPort $portNum -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; if ($c) { $p = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue; Write-Host ('[ERROR] Port ' + $portNum + ' is already in use by PID=' + $c.OwningProcess + ' (' + $p.Name + '). Run stop.bat first.'); exit 1 }; exit 0"
if errorlevel 1 (
    if /I not "%PHOENIX_NO_PAUSE%"=="1" pause
    exit /b 1
)

echo [Access URLs]
echo   -^> Local: http://127.0.0.1:%PORT%
echo   -^> Docs:  http://127.0.0.1:%PORT%/docs
powershell -NoProfile -Command "$ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' -and $_.PrefixOrigin -ne 'WellKnown' -and $_.InterfaceAlias -notmatch 'VMware|VirtualBox|vEthernet|WSL|Hyper-V|Loopback' }; if ($ips) { foreach ($ip in $ips) { Write-Host ('  -> LAN:   http://' + $ip.IPAddress + ':%PORT%  [' + $ip.InterfaceAlias + ']') } } else { Write-Host '  [INFO] No physical LAN IPv4 address detected; use Local URL above.' }; exit 0"
echo.

if not exist "frontend\dist\index.html" goto :build_frontend
where npm >nul 2>&1
if errorlevel 1 goto :frontend_ready
powershell -NoProfile -Command "$dist = (Get-Item 'frontend\dist\index.html').LastWriteTimeUtc.AddSeconds(15); $newer = Get-ChildItem -Path 'frontend\src','frontend\index.html' -Recurse -File | Where-Object { $_.LastWriteTimeUtc -gt $dist } | Select-Object -First 1; if ($newer) { exit 1 }; exit 0"
if not errorlevel 1 goto :frontend_ready

:build_frontend
echo [1/2] Building frontend static bundle ^(frontend\dist^)...
pushd frontend
if not exist "node_modules" call npm install --no-audit --no-fund
call npm run build
if errorlevel 1 (
    echo [ERROR] Frontend build failed. Please check Node.js.
    popd
    if /I not "%PHOENIX_NO_PAUSE%"=="1" pause
    exit /b 1
)
popd
goto :start_server

:frontend_ready
echo [1/2] Frontend bundle up to date [frontend\dist].

:start_server
echo [2/2] Starting Phoenix SCM v3 on http://0.0.0.0:%PORT% ^(polling /health until 200 OK^)...
if /I "%PHOENIX_NO_BROWSER%"=="1" goto :run_uvicorn
start "" /b powershell -NoProfile -Command "for ($i=0; $i -lt 120; $i++) { Start-Sleep -Milliseconds 500; try { $req = [System.Net.WebRequest]::Create('http://127.0.0.1:%PORT%/health'); $req.Proxy = $null; $req.Timeout = 1500; $resp = $req.GetResponse(); $code = [int]$resp.StatusCode; $sr = New-Object System.IO.StreamReader($resp.GetResponseStream()); $body = $sr.ReadToEnd(); $sr.Close(); $resp.Close(); $json = $body | ConvertFrom-Json; if ($code -eq 200 -and $json.status -eq 'ok') { Start-Process 'http://127.0.0.1:%PORT%'; break } } catch {} }; exit 0"

:run_uvicorn
%PY_CMD% -m uvicorn backend.main:app --host 0.0.0.0 --port %PORT%
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo [ERROR] Server exited with code %EXIT_CODE%.
    if /I not "%PHOENIX_NO_PAUSE%"=="1" pause
)
endlocal & exit /b %EXIT_CODE%
