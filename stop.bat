@echo off
chcp 65001 >nul
setlocal

set "PORT=8098"
if not "%1"=="" set "PORT=%1"

echo Checking Phoenix SCM v3 service on port %PORT%...
powershell -NoProfile -Command "$pStr = '%PORT%'; $portNum = 0; if (-not [int]::TryParse($pStr, [ref]$portNum) -or $portNum -lt 1 -or $portNum -gt 65535) { Write-Host ('[ERROR] Invalid port: ' + $pStr); exit 1 }; $conns = Get-NetTCPConnection -LocalPort $portNum -State Listen -ErrorAction SilentlyContinue; if (-not $conns) { Write-Host ('No listener on port ' + $portNum + '.'); exit 0 }; $healthOk = $false; try { $req = [System.Net.WebRequest]::Create('http://127.0.0.1:' + $portNum + '/health'); $req.Proxy = $null; $req.Timeout = 2000; $resp = $req.GetResponse(); $sr = New-Object System.IO.StreamReader($resp.GetResponseStream()); $body = $sr.ReadToEnd(); $sr.Close(); $resp.Close(); $json = $body | ConvertFrom-Json; if ($json.status -eq 'ok' -and $json.modules -contains 'core') { $healthOk = $true } } catch {}; $stopped = 0; foreach ($pidVal in ($conns.OwningProcess | Sort-Object -Unique)) { $proc = Get-CimInstance Win32_Process -Filter ('ProcessId = ' + $pidVal) -ErrorAction SilentlyContinue; $cmd = if ($proc) { [string]$proc.CommandLine } else { '' }; if ($proc -and (($cmd -match 'uvicorn' -and $cmd -match 'backend\.main:app') -or $cmd -match 'phoenix-walmart-scm-v3' -or ($healthOk -and $cmd -match 'backend\.main'))) { Write-Host ('Stopping Phoenix SCM v3 (PID=' + $pidVal + ')...'); Stop-Process -Id $pidVal -Force -ErrorAction SilentlyContinue; $stopped++ } else { Write-Host ('[SAFE SKIP] PID=' + $pidVal + ' (' + $proc.Name + ') on port ' + $portNum + ' is NOT verified as Phoenix SCM v3.') } }; if ($stopped -gt 0) { Write-Host 'Stopped safely.' }; exit 0"
set "EXIT_CODE=%ERRORLEVEL%"
endlocal & exit /b %EXIT_CODE%
