@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ========================================================================
echo   Phoenix O-Agent 一键清空测试订单数据 [100%% 完整保留全部基础主数据]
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

:deps_ready
%PY_CMD% -c "import shutil; from pathlib import Path; from backend.core.config import SOURCE_DIR; from backend.core.seed_loader import run_seed; from backend.core.db import SessionLocal; from backend.core.po_list import reset_transactional_test_data, export_clean_sample_line_level_bytes, export_change_sample_line_level_bytes; run_seed(); db = SessionLocal(); res = reset_transactional_test_data(db, 'ops_tang'); f1 = Path('1_正常无变更试跑订单_LineLevel_双品类无异常.xlsx'); f2 = Path('2_各类订单变更试跑订单_LineLevel_全场景.xlsx'); f3 = Path('3_客户静默改单比对测试_LineLevel.xlsx'); f1.write_bytes(export_clean_sample_line_level_bytes(db, 'ops_tang')); f2.write_bytes(export_change_sample_line_level_bytes(db, 'ops_tang', variant='changes')); f3.write_bytes(export_change_sample_line_level_bytes(db, 'ops_tang', variant='silent_diff')); db.close(); rd = Path('实际业务原表_可直接拖入测试'); rd.mkdir(exist_ok=True); pairs = [('美国Line_Level_GM_DEC_2_2026_1796179082663.xlsx', '实表1_沃尔玛美国12月2日原始订单_LineLevel_1312行534PO.xlsx'), ('SGPO0130813954DF返表12.2.xlsx', '实表2_丹凤工厂12月2日真实算柜返表_SGPO0130813954DF.xlsx'), ('SGPO0130813953YC返表12.2.xlsx', '实表3_悦驰工厂12月2日真实算柜返表_SGPO0130813953YC.xlsx'), ('up_20261209125143_9bdfea_美国Line_Level_GM_DEC_8_2026_1796690634198.xlsx', '实表4_沃尔玛美国12月8日更新订单_LineLevel_1293行531PO.xlsx'), ('加拿大Line_Level_GM_OCT_28_2026_1793174469829.xlsx', '实表5_沃尔玛加拿大10月28日原始订单_LineLevel.xlsx')]; [shutil.copy2(SOURCE_DIR / s, rd / t) for s, t in pairs if (SOURCE_DIR / s).exists()]; cl = res['cleared']; pr = res['preserved']; print('[已清空测试数据] 订单快照 ' + str(cl['snapshots']) + ' 个 / 订单行 ' + str(cl['po_lines']) + ' 条 / 装柜批次 ' + str(cl['batches']) + ' 个 / 异常记录 ' + str(cl['exceptions']) + ' 条'); print('[已保留基础数据] 车型主数据 ' + str(pr['skus']) + ' 款 / 港口与拼柜规则 ' + str(pr['ports']) + '+' + str(pr['port_pair_rules']) + ' 条 / 预测单底账 ' + str(pr['demand_ledger_lines']) + ' 条 / 印尼产地证 ' + str(pr['rcep_coo_entries']) + ' 份'); print('[真实业务原表目录] ' + str(rd.resolve()))"
if errorlevel 1 (
    echo [ERROR] 清空测试数据失败，请检查服务状态。
    if /I not "%PHOENIX_NO_PAUSE%"=="1" pause
    exit /b 1
)

echo.
echo [完成] 测试数据已归零，基础主数据已完整保留，3 张试跑订单表已生成在当前目录！
if /I not "%PHOENIX_NO_PAUSE%"=="1" pause
endlocal & exit /b 0
