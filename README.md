# Phoenix Walmart SCM（北美沃尔玛供应链工作台 · v1.1 MVP）

面向上海凤凰进出口北美沃尔玛（US / CA 站点）的独立 Web 供应链工作台，覆盖 **主数据与规则引擎、收单同步与 5 类异常前置拦截、Google OR-Tools 智能算柜（含满柜系数与 1.5D 按排整数倍模型）、D7/D9 无损模板导出与双态审批追踪**，并预留二期 `fontanf/packingsolver` 3D 物理排装与 `ORT + Scintilla + Nixtla` 预测扩展契约。

> 全部核心依赖均采用 **MIT / Apache-2.0** 商用友好协议；仓库仅含源码与匿名化演示种子，**不含**任何明文登录凭据、个人联系方式或真实商业报价/成本数据。

## 核心特性（Phase 0 + Phase 1 MVP）

1. **主数据与可配置规则库（`/api/v1/mdm`）**
   - 预置 SOP v2.2 权威 **美站 7 组 14 仓**（Storage 40 / Flow 43 精确 IDC#/VDC#）与 **加站 2 仓**（`6071`、`VIDC WEST`）。
   - 默认按**保守口径**初始化 3 条 SOP 冲突规则，支持后台随时一键切换并自动同步跨港配对矩阵：
     - `df_allow_same_port_40_43 = false`（自行车 DF 禁止同港 40+43 合拼）
     - `yc_midwest_elwood_require_approval = true`（锂电 YC `Midwest Flow × Elwood Storage` 强制标注需 Mini 书面 Approval）
     - `maap_flow_offset_days = 3`（同柜 Flow 相对 Storage 晚 3 天，可切为 `0` 统一 Ship Date）
   - 支持一键导入 `WM quote basic information.xlsx`（自动调用 `ws.reset_dimensions()`、兼容 `自行车loding information` 拼写与 16,384 空尾列、跳过 `DISPIMG` 公式，且**自动忽略 FOB / Net FOB / Store cost / 开票价列**）。

2. **收单同步与 5 类异常拦截（`/api/v1/orders`）**
   - 兼容美/加 `Line_Level_GM` **新版 69 列**（自动跳过首行提示横幅）与 **旧版 38 列**，以及 Mini 无 PO 意向单；兼容 Excel 序列号日期与 `MM/DD/YYYY`。
   - 每次上传生成不可变快照并自动输出 Diff（区分沃尔玛静默**跳船期**与在审 D7/D9 修订）。
   - 内置 **5 类自动拦截**：空字段/占位漏单、静默跳船期、CN/ID 产地 Item 错配（阻断下厂但允许照常算柜，支持一键发起取消重下 D7）、Omni/Dotcom 渠道错配、新品首批未出即返单。
   - 自动生成符合 CPV SOP 格式的每日群播报文案。

3. **OR-Tools CP-SAT 智能算柜工作台（`/api/v1/containers`）**
   - **硬隔离**：`(market, factory_code, loading_port, origin_country)` 严格分柜，端口组合由 `port_pair_rule` 表驱动。
   - **双容量模式**：默认 **`STD_LOAD_RATIO`（满柜系数 `∑ q_i / std_load_i`）**，并可切换 **`BOOKING_CBM`（纯订舱立方）**，同步保留胀箱校准系数。
   - **工厂排装建模**：先剥离纯品 40HQ 整柜（输出 `=146+60` 拆单公式说明），CP-SAT 软约束偏好 1.5D 按排整数倍（如 `21 / 30 / 33 / 36` 台/排）并生成装柜排布备注，小配件作为尾缝填充件随车同行。
   - **3 套帕累托方案对比**：均衡推荐 / 最小改动（允许 40GP）/ 存量全清（触及已 Settle 订单自动提示并生成中文**彩贴变更工作联络函**）。
   - 支持**脱敏自然语言调参**、行内改数、跨柜调拨实时重算校验、导出按柜配色含公式的 YC/DF Excel，以及工厂返表回写与胀箱观测。

4. **D7 / D9 修订与双态审批追踪（`/api/v1/revisions`）**
   - 从定稿算柜方案或产地 Item 错配异常一键生成 D7（US）/ D9（CA）批次；自动执行 PO Type 40 改 `Supplier Ship Date`、PO Type 43 推算 `In Store Date`。
   - 内置全部 **41 条官方 `Rvsn Comment Text` 下拉话术**，导出 3 子表（`Scenarios` / `RequestForm` / `DropdownList`）并附带真实 Excel `DataValidation` 与 `Qty Delta` 公式。
   - 强制双阶段状态机：`草稿 → 已发买手邮件 → 买手已批 → 已提 Retail Link Revision Log → 终审通过`，并生成经脱敏网关过滤的英文审批 / Follow-up 邮件草稿与全链路审计日志。

## 快速启动

### 方式一：Docker Compose 一键部署（推荐，PostgreSQL 16 + FastAPI + Nginx）

```bash
cp .env.example .env
# 建议先修改 .env 中的 POSTGRES_PASSWORD
docker compose up -d --build
```

- 前端访问：http://localhost:8080
- 后端 API 文档（Swagger）：http://localhost:8000/docs

### 方式二：本地开发启动（零 Docker，SQLite 默认落盘至 `backend/data/walmart_scm.db`）

**后端（Python 3.12+）：**
```bash
python -m venv backend/.venv
# Linux/macOS: source backend/.venv/bin/activate
# Windows PowerShell: .\backend\.venv\Scripts\Activate.ps1
pip install -r backend/requirements.txt
uvicorn app.main:app --app-dir backend --reload --port 8000
```

**前端（Node.js 20+）：**
```bash
npm --prefix frontend install
npm --prefix frontend run dev
```

打开 http://localhost:5173 ，点击右上角 **「加载演示数据」** 即可体验完整闭环，或直接上传本机真实 Excel 文件。

## 验证与测试

```bash
# 后端单测 + 端到端 API 测试
pytest --rootdir=backend backend/tests -v

# 后端静态检查
ruff check --config backend/pyproject.toml backend/app backend/tests

# 前端类型检查与生产构建
npm --prefix frontend run build
```

## 二 / 三期预留接口

- **3D 物理排装验证**：`backend/app/engines/container_opt.py` 中 `Packing3DAdapter`（目标对接 `fontanf/packingsolver`，MIT）
- **多源需求预测与三档备料**：`backend/app/engines/forecast_stub.py` 中 `ForecastEnginePort`（目标对接 ORT + Scintilla 与 `Nixtla/statsforecast` / `mlforecast`，Apache-2.0）
- **异步队列与定时 SLA**：`docker-compose.yml` 已预留 `redis` (`profiles: ["async"]`)
