@echo off
chcp 65001 >nul
setlocal

set "PORT=8098"
if not "%1"=="" set "PORT=%1"
set "RULE_NAME=Phoenix Walmart O-Agent TCP %PORT%"

echo ========================================================================
echo   Phoenix O-Agent - Windows 内网防火墙一键放行脚本 (TCP %PORT%)
echo ========================================================================

net session >nul 2>&1
if errorlevel 1 (
    echo [提示] 正在请求 Windows 管理员权限以添加内网防火墙入站规则...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '%PORT%' -Verb RunAs"
    exit /b 0
)

powershell -NoProfile -Command "$name = '%RULE_NAME%'; $port = [int]'%PORT%'; Remove-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue; New-NetFirewallRule -DisplayName $name -Direction Inbound -Action Allow -Protocol TCP -LocalPort $port -Profile Private,Domain | Out-Null; Write-Host ('[成功] 已放行内网（专用/域网络）TCP ' + $port + ' 端口：' + $name) -ForegroundColor Green"

echo.
echo 现在同局域网/公司内网的同事即可通过你的本机内网 IP:%PORT% 访问 O-Agent 了！
pause
endlocal
