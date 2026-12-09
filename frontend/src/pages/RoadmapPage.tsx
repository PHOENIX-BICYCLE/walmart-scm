import { Col, Row, Tag } from 'antd'

const EXTENSIONS = [
  {
    phase: 'Phase 2 · 核心',
    title: 'ORT + Scintilla 多源订单预测与三档备料',
    oss: 'pandas / Nixtla statsforecast & mlforecast (Apache-2.0)',
    contract: 'backend/app/engines/forecast_stub.py -> ForecastEnginePort',
    scope:
      '解构 563 列 ORT 线下周表并融合 Scintilla 线上 Dotcom 销售/冻结库存，内置是否计入 RDC 库存开关与 Walmart Calendar 周历，输出保底 / 中性 / 激进三档备料建议并一键生成 Weekly Report 三子表与脱敏英文周报草稿。',
  },
  {
    phase: 'Phase 2 · 核心',
    title: '3D 物理排装验证与交互可视化',
    oss: 'fontanf/packingsolver (MIT, Python >= 3.12)',
    contract: 'backend/app/engines/container_opt.py -> Packing3DAdapter',
    scope:
      '在一期「满柜系数 + 1.5D 按排整数倍」基础上，利用 sku_master 已预留的外箱 L×W×H 与毛重字段，调用 PackingSolver box/boxstacks 对复杂异形混装进行几何落位校验并渲染 Three.js 分排装柜图。',
  },
  {
    phase: 'Phase 2 · 配套',
    title: '要货单 FIFO 核销与印尼 RCEP 产地证台账',
    oss: 'PostgreSQL 16 事务流水 + openpyxl (reset_dimensions)',
    contract: '预留独立领域服务域 demand_order_line / coo_rcep_ledger',
    scope:
      '以统一主键导入 ZC/26SC 正式单、预测单、Flow Plan 与样车单（不可核销），自动按 FIFO 冲减预测单余量，联动凤驰车架管料与多 Item 共用的印尼 RCEP 车架产地证按半月滚动核销。',
  },
  {
    phase: 'Phase 3 · 生态',
    title: '用友 ERP OpenAPI / 飞书卡片 / BV 验货闭环',
    oss: 'Redis 7 + Celery 异步队列 (docker-compose profile: async)',
    contract: 'Webhook & OpenAPI 适配器待确认用友版本 (U8/NC/YonBIP)',
    scope:
      '每日 9:00 定时向飞书推送 7 类 SLA 红黄绿卡片；BV 约验按 Supplier One 单次 ≤5 PO 限制分组并提示同日同厂合单省 PI 费、超船期 >1 个月提醒申请 MQE 提前验货审批。',
  },
]

export function RoadmapPage() {
  return (
    <Row gutter={[16, 16]}>
      {EXTENSIONS.map((item) => (
        <Col xs={24} md={12} key={item.title}>
          <div className="scm-panel" style={{ height: '100%' }}>
            <Tag color={item.phase.includes('Phase 2') ? 'blue' : 'default'} style={{ marginBottom: 10 }}>
              {item.phase} · 接口已预留
            </Tag>
            <h3 style={{ margin: '0 0 8px', fontSize: 15.5, color: 'var(--ink-900)' }}>{item.title}</h3>
            <p style={{ fontSize: 13, color: 'var(--ink-600)', lineHeight: 1.6, marginBottom: 12 }}>{item.scope}</p>
            <div style={{ fontSize: 12, color: 'var(--ink-400)', borderTop: '1px solid var(--border)', paddingTop: 10 }}>
              <div>开源组件：{item.oss}</div>
              <div style={{ marginTop: 4 }}>
                代码契约：<code style={{ color: 'var(--ocean-700)' }}>{item.contract}</code>
              </div>
            </div>
          </div>
        </Col>
      ))}
    </Row>
  )
}
