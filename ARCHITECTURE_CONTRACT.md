# 凤凰国际北美沃尔玛供应链 v3 · 阶段一接口契约 1.0

## 启动和集成

项目根目录用 Python 3.12 执行 `py -3.12 -m uvicorn backend.main:app --host 0.0.0.0 --port 8098` 或 `py -3.12 -m backend.main`。请固定工作目录为项目根。无需改动 demo 或 v2。首次启动初始化约十秒，启动脚本应轮询 GET /health 直至 200，返回 `{status:"ok", modules:["core","agent","frontend"], db:{batches:350,snapshots:5}}`，只列实际挂载模块。API 文档见 /docs。仅在启动时检查 backend/agent/router.py 和 frontend/dist/index.html。Claude 在该文件导出无前缀的 FastAPI APIRouter 变量 router，main 统一加 /api/agent。前端构建到 frontend/dist，同源相对 URL，开发时代理 /api 和 /health 到 8098。SPA 未匹配路由回退 index.html，API 例外。

本地数据在 backend/data/source，16 份基线和额外 DEC_8 上传快照。独立库 backend/data/phoenix_v3.db，可在导入前设置 PHOENIX_V3_URL 指向单独 SQLite 库。SQLite 单进程启动，WAL + 外键 + 版本校验。测试 `py -3.12 -m pytest backend/tests/test_core.py -q` 自带临时数据库。禁止将源码、数据库、源表、密钥放入静态目录。

## 身份和共用约定

角色按清单共七个账号。每次请求均发 X-Role，GET 也支持 ?role=。Agent 请求体/表单 role 必填，头优先，二者不一致时 Agent 拒绝 403。未指定身份的 core 业务请求 403。切换角色后重置活动会话，历史按角色隔离。演示角色可切换，不提供生产级身份认证。仅在受信任网络演示。

|role|可见与操作|
|---|---|
|ops_tang|业务运营，订单/RevLog、规划、申请、验货、核销、D7、脱敏备料结论|
|doc_gan|自行车单证，BIKE 单证、反查、申请、试算|
|doc_he|锂电与禧玛诺单证，EBIKE、ACCESSORY（含禧玛诺）、SHIMANO 单证，同上|
|approver_mini|锁单审批人，唯一 lock/unlock/relock，机密方案、风险决策|
|factory_yc / factory_df|悦驰工厂 / 丹凤工厂，仅本厂批次、返表回填、节点和相关事件。禁看预测、单证、全局风险、客户原表、资金|
|exec_boss|管理层，只读全局、机密摘要，可记录风险选择，不能修改生产明细|

PO、SKU、单号均为字符串，保留前导零。日期 YYYY-MM-DD，数量整数，体积 CBM，fill_rate 为 0–1，带 pct 的字段已经是百分数。port_fee 为人民币元，capital_wan 为万元，capital_wan_days 为万元·天。无权字段省略，缺失值 null。HTTP 异常结构 {detail:string 或 object}，403 无权、404 不可见、409 状态/版本冲突、422 入参、423 锁版拦截。Agent 捕获 423 后生成“已保留客户事实，生产未变更”的处置卡，禁止重试覆盖。工厂和单证的摘要、附件、历史、导出和工具轨迹同样要隔离。

## Agent HTTP 固定契约

所有成功响应直接返回对象，不包 data，不用 SSE。UTF-8 JSON，上传例外。以下 TypeScript 类型为两端共同标准，? 表示可省略。卡片通过 options[].id 与 action.payload.option_id 关联，动作仍统一置于 actions。按钮只请求 /api/agent/action。下载按钮也可直接用同源 core 导出路径并带角色头 fetch Blob。

```ts
type Role = "ops_tang"|"doc_gan"|"doc_he"|"approver_mini"|"factory_yc"|"factory_df"|"exec_boss"
type Tag = "Agent 1 机密预测"|"Agent 2 执行风控"|"双Agent协同"
type Obj = Record<string,unknown>
type Metric = {label:string,value:string|number,unit?:string,tone?:"normal"|"success"|"warning"|"danger"}
type Action = {
  action_id:string,label:string,style:"primary"|"secondary"|"danger",
  endpoint_action:string,payload:Obj,requires_role?:Role
}
type DecisionCard = {
  card_type:"briefing"|"forecast"|"packing"|"risk"|"diff"|"inspection"|"writeoff"|"batch"|"receipt"|"table"|"error",
  title:string,summary:string,badges:string[],metrics:Metric[],
  options:{id:string,label:string,summary:string,metrics:Metric[],recommended?:boolean}[],
  table?:{columns:{key:string,label:string}[],rows:Record<string,string|number|boolean|null>[]},
  actions:Action[]
}
type Trace = {tool:string,label:string,status:"ok"|"error"|"blocked",elapsed_ms?:number}
type Drawer = {tab:"detail"|"packing"|"tower"|"feishu",data:Obj}
type EventItem = {action:string,batch_id:number,status:string,role:string,id?:number,created_at?:string} & Obj
type Reply = {
  session_id:string,assistant_message:string,agent_tag:Tag,tool_traces:Trace[],
  cards:DecisionCard[],drawer_hint?:Drawer,suggested_prompts:string[],
  feishu_event?:EventItem|null,attachment_id?:string
}
type Session = {session_id:string,title:string,role:Role,updated_at:string}
type Message = {role:"user"|"assistant",content:string,created_at:string,reply?:Reply}
type Config = {mode:"local"|"external",base_url:string,model:string,has_api_key:boolean}
```

|路径（前缀 /api/agent）|请求|成功响应|
|---|---|---|
|POST /chat|{session_id:string,role:Role,message:string,attachment_id?:string}，空串新会话|Reply|
|POST /action|{session_id:string,role:Role,action:string,payload:Obj}，action 取 endpoint_action，原样回传 payload|Reply，至少一张 receipt 或 error 卡，包含 drawer_hint、feishu_event（无事件 null）|
|POST /upload|multipart/form-data，file、session_id、role；允许可选 batch_id 指定 PO List|Reply + attachment_id，直接分析无需再 chat|
|GET /briefing?role=...|首页|Reply，包含晨报卡和至多三件待拍板事项，suggested_prompts 恰六条，按权限过滤|
|GET /sessions?role=...|当前角色|{sessions:Session[]}，按 updated_at 降序|
|GET /sessions/{id}?role=...|id 是 session_id|{session:Session,messages:Message[]}，按时间升序，助手消息含 reply|
|GET /llm-config|X-Role|Config，初始 local，空 base_url/model、has_api_key=false|
|POST /llm-config|X-Role 仅限 ops_tang、approver_mini、exec_boss，其他角色返回 403，{mode:"local"或"external",base_url:string,model:string,api_key?:string}，省略保留、空串清除|Config，密钥绝不回传|

决策卡 1–3 个选项，无需选择的回执和表格 options=[]。抽屉 detail.data={title,table}，packing.data={batch_id,options,selected_index}（options 用 core.solve 完整数组），tower.data={rows,risks}，feishu.data={events}。选项 id 使用字符串。动作示例 `{"action_id":"lock-260","label":"审批并锁单","style":"primary","endpoint_action":"lock","requires_role":"approver_mini","payload":{"batch_id":260,"plan_id":1,"version":1,"option_id":"balanced"}}`。服务端按白名单分发并重新查权限和版本，禁止反射调用或信任客户端金额。transition 动作直接用下表 action 字符串，其他建议 solve、allocate、inspect、decide、mail、export。前端按服务端返回的 endpoint_action 透传，未知卡也渲染通用字段。LLM 只做意图解析和文案，不生成核销量或调用写接口。外部模式仅允许发送脱敏后结构化白名单，不传文件、任意聊天原文或 Agent 1 特征。

## Core Python 与 HTTP 对照

从 `backend.core` 导入下列模块。所有表中业务函数前两个位置参数固定是 `db, role`，表中仅列其余参数，stats 例外。每次工具调用使用独立同步 Session；写服务内部提交，异常时调用方关闭 Session 即回滚未提交部分。423 的差异记录已单独提交。可用 FastAPI Depends(get_db)。Agent 独立表应先在模块导入时注册到 db.Base，或自行初始化。

```python
from backend.core.db import SessionLocal, get_db
from backend.core import batch_lock, solver, ingestion, writeoff, inspection, forecast_risk, d7_export
from backend.core.rbac import require, sanitize_for_llm
with SessionLocal() as db:
    role = "approver_mini"
    risk = forecast_risk.risks(db, role)[0]
    result = solver.solve(db, role, risk["batch_id"])
    choice = result["options"][0]
    # 只在用户点击审批后调用，参数取自已保存结果
    # batch_lock.transition(db, role, risk["batch_id"], "lock", version=result["version"], plan_id=choice["plan_id"])
```

rbac.require(role,*allowed) 不符合抛 HTTPException；rbac.sanitize_for_llm(payload) 返回递归裁剪后的字典/数组，独立审计只记录是否发生裁剪。按键过滤含 v2 全部 14 类和扩展字段，无法识别任意自由文本里的报价。调用前只构造可公开结构，不传整段原文。rbac.get(db,role,batch_id) 返回经权限检查的内部 ORM，不可序列化出站。

下表前缀 /api/core。B 代表 /batches/{batch_id}，参数 batch_id 为 int 路径参数，GET 余参为 query，POST 余参按函数同名 JSON 对象，例外明确列出。所有成功响应直接为字典、数组或文件流。

|HTTP|Python|返回|
|---|---|---|
|GET /stats|ingestion.stats(db)，仅业务运营/锁单审批人/管理层允许调用|{snapshots:[{id,code,lines,pos,schema,market}],return_pos,containers,demand_lines,orders,certificates,active_skus,batches,health:{opening_closed,missing_cbm,quarantined:string[],score}}|
|GET /exceptions|ingestion.exceptions(snapshot_id=2)|[{po,sku,rule,severity,message,suggestion}]，默认 12.8，上传后传新 id|
|GET /reviews|router.reviews(db,actor)|[{id,batch_id,data}] 待审差异|
|POST /upload|ingestion.ingest(content:bytes,filename:str)，multipart file|Line Level 返回 {kind:"line_level",snapshot_id,lines,pos,diff:[{po,sku,line,field,old,new,confirmed,confidence,blocked,snapshot_id}],counts,locked:number[],exceptions}；423 时同一结构在 detail。修订同下一行|
|POST /revisions|ingestion.revisions(rows)，body 直接为 [{po,sku,field,value}]|{kind:"revision_log",rows,counts}，field 为 qty、ship_date、delivery_date|
|POST /revisions/mail|ingestion.revisions(rows=None)，无 body|模拟收件同上，simulated=true|
|GET /batches 或 GET B|batch_lock.batches(batch_id=None)|摘要数组或指定批次单对象并附 lines；摘要 {batch_id,key,factory,market,category,port,ship_date,delivery_date,status,version,inspection,qty}，lines:[{line_id,po,sku,qty,unit_cbm,blocked}]|
|POST B/transition|batch_lock.transition(batch_id,action,evidence="",quantities=None,version=None,plan_id=None)|摘要 + feishu_event，quantities 为 {"行号字符串":整数}|
|POST B/solve|solver.solve(batch_id,mode="new_order",inventory=None,delay_days=0,port_fee=0,soft=66.5,warn=68.5,hard=69.5)|{batch_id,version,mode,approach,options}，见下文|
|POST B/allocate|writeoff.allocate(batch_id,po_list=None)，默认 {}，po_list 为 [{po,sku,qty}]|{run,rows,delta:[{po,sku,order_no,delta}],superseded,gap,physical,unshipped}|
|POST B/po-list|writeoff.upload_list(batch_id,content:bytes)，multipart file，首行 po、sku、qty|同 allocate|
|POST B/virtual|writeoff.add_virtual(batch_id,sku,qty,order_no)|{sku,qty,order_no,is_virtual:true}|
|GET /reverse|writeoff.reverse(po=None,sku=None,batch_id=None,history=False)|[{batch_id,po,sku,qty,order_no,is_virtual,source,ship_date,run,superseded_by}]，无匹配 order_no=null|
|GET /rcep|writeoff.rcep()|[{batch_id,po,sku,qty,ship_date,matches:[{certificate,qty}],gap}]|
|POST B/inspection|inspection.inspect_batch(batch_id,result,report="")，PASS/FAIL/RECHECK|{inspection_id,production_status,bill_id,billing,feishu_event}|
|GET /events|inspection.events()|EventItem[]，最新 100 条，本地投影|
|GET /forecast|forecast_risk.forecast(sku=None,sales26=None)|{days,basis,masked,options:[{label,qty,capital_wan?,unpriced?,items:[{sku,qty,ort_avg26?,weekly_sales?,invoice_price_rmb?}]}]}|
|POST /forecast/{sku}|同上，body 为 26 个非负实销整数数组，仅锁单审批人/管理层|同上|
|GET /tower|forecast_risk.tower(batch_id=None)|[批次摘要 + {nodes:[{name,status}],projection:true}]，done/active/pending|
|GET /risks|forecast_risk.risks()|[{risk_id,batch_id,title,po,demo,options:[{label,delay_days,port_fee?}]}]|
|POST /risks/{risk_id}/decide?choice=0|forecast_risk.decide(risk_id,choice)，零基索引|{decision,feishu_event}，仅记录拍板，生产锁态不变|
|GET /export/{kind}|d7_export.report(kind,batch_id=None,fmt="xlsx")|bytes，customs 或 return 支持 xlsx/csv，d7 仅 xlsx；return 和 d7 必填 batch_id|
|POST B/d7|d7_export.d7(batch_id,changes=None)，body 直接为 {"1055":{"field":"Total Cartons Per Line","value":84,"comment":"可省略，提供须逐字匹配"}}|bytes 官方母版，US 限定，默认取生产数量生成草稿，D7 不自动外发|

## 业务边界与演示数据

- 12.2（id 1，1312 行 534 PO）为返表生产基线，12.8（id 2，1293 行 531 PO）是客户快照。另有 US 7.20、CA 8.7 和 10.28。订单按 market:category:canonical_port:ship_date:delivery_date 分组，生产行引用源行，不以新快照覆盖。按风险接口取真实 batch_id，初始 260 悦驰 PO 0130813953、261 丹凤 PO 0130813954 可直接试算后审批。初始化不是当前实时物流，预置风险、虚拟单、节点为演示。未封期初扣 20 分，缺体积每 SKU 扣 2，隔离每 SKU 扣 1，最低 0。688933902 不可算，689057120 隔离异常值 464 后使用复核尺寸。
- 修订 Excel 前十行内表头 PO、Item Number、Revised Field、New Value，默认已确认。模拟邮件确认 0130813953 / 677619099 为 84。确认一致 A，Line Level 尚未同步 B，未报备变化 C。B 不发静默告警，锁版冲突仍留痕。CN 旧号已替换为 ID 新号时阻断正式锁单，允许沙盘。全量快照比对包含消失行。上传后对新客户事实与工厂承诺分别展示。
- DRAFT → plan → PLANNING → submit → MINI_REVIEW → lock → LOCKED → request → CHANGE_REQUESTED → unlock → UNLOCKED → relock → RELOCKED。再次 request 可重开。申请提供 D7-编号 或 RevLog:编号，演示校验编号格式，原件需人工核对。edit 仅草稿、规划中或已解锁，feedback 仅工厂对已冻结批次回填实装数量。每次修改带最新 version，审批时传同版 plan_id，省略则锁当前数量。上传/核销/验货不会改生产数。跨状态后重算再审批。
- solve.options 每项含 plan_id、strategy、label、pareto、engine_used、unit_count、total_qty_orig、total_qty_plan、total_cbm、avg_fill_rate、avg_qty_dev_pct、delay_days、delayed_ship_date、port_fee、capital_wan_days?、factory_comparison:[{po,sku,factory_qty,available,deferred,unit_cbm,planned,vs_factory}]、units:[{unit_code,container_type,ports,total_qty,effective_cbm,capacity_cbm,fill_rate,fill_status,items,layout:{inner_cm,empty_pct,blocks:[{item_number,po_nbr,label,qty,cbm,start_pct,width_pct,color,row_est}]}}]。三种策略 balanced、minimal_change、clear_backlog 可同解，pareto 只在候选集按柜数、偏差、满载率、数量比较。≤80 行 CP-SAT 限时求解，无可行解退回启发式，大单直接启发式。2D 是体积示意，待工厂确认。refit 传 inventory:{SKU:可用件数} 或 delay_days，未列 SKU 按原量，有库存参数时仅缺口延期，否则整批顺延。换港差额和延误为情景输入，非实时报价。缺价不计资金。
- 核销以 PO List 作为本批实物出运，SKU 合计不可超生产数。虚拟历史单仅核数量，按批次优先匹配，再按工厂/市场/SKU 匹配可用要货单。重核整批替代，superseded_by 指向新 run。RCEP 对有效整车实物按船期重放，共享非强绑证池，仅匹配已有证号且进口日期不晚于船期的数量。报关前仍需人工复核。
- 预测为 75 天毛需求情景，期初未封账，不直接下采购单。ORT Fcst (Item) 的 Next 26 Wks Avg 是未来均值。缺历史 26 周实销时明确使用 WK41 的 13 周代理，允许传入真实 26 周。资金按可用人民币开票价估算，整车低于 100 元视为异常待核，金额仅锁单审批人与管理层可见。
