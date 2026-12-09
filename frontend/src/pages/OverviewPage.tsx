import { useEffect, useRef } from 'react'
import { Alert, Button, Col, Empty, Row, Space, Spin, Table, Tag } from 'antd'
import { ArrowRightOutlined, WarningOutlined } from '@ant-design/icons'
import * as echarts from 'echarts'
import type { DashboardSummary } from '../api/client'

interface OverviewPageProps {
  summary: DashboardSummary | null
  loading: boolean
  onNavigate: (tab: string) => void
  onLoadDemo: () => void
  demoLoading: boolean
}

export function OverviewPage({
  summary,
  loading,
  onNavigate,
  onLoadDemo,
  demoLoading,
}: OverviewPageProps) {
  const portChartRef = useRef<HTMLDivElement | null>(null)
  const facChartRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (!summary || !portChartRef.current) return
    const chart = echarts.init(portChartRef.current)
    const items = summary.charts.top_ports
    chart.setOption({
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      grid: { left: 150, right: 24, top: 14, bottom: 26 },
      xAxis: { type: 'value', axisLabel: { color: '#64748b', fontSize: 11 } },
      yAxis: {
        type: 'category',
        inverse: true,
        data: items.map((i) => i.name),
        axisLabel: { color: '#334155', fontSize: 11.5 },
      },
      series: [
        {
          type: 'bar',
          barMaxWidth: 20,
          data: items.map((i) => i.value),
          itemStyle: { color: '#1d6fa5', borderRadius: [0, 4, 4, 0] },
          label: { show: true, position: 'right', color: '#334155', fontSize: 11 },
        },
      ],
    })
    const onResize = () => chart.resize()
    window.addEventListener('resize', onResize)
    return () => {
      window.removeEventListener('resize', onResize)
      chart.dispose()
    }
  }, [summary])

  useEffect(() => {
    if (!summary || !facChartRef.current) return
    const chart = echarts.init(facChartRef.current)
    const items = summary.charts.by_factory
    chart.setOption({
      tooltip: { trigger: 'item', formatter: '{b}: {c} 台 ({d}%)' },
      legend: { bottom: 4, textStyle: { color: '#475569', fontSize: 12 } },
      color: ['#0e7490', '#1d6fa5', '#64748b'],
      series: [
        {
          type: 'pie',
          radius: ['44%', '74%'],
          center: ['50%', '43%'],
          itemStyle: { borderColor: '#fff', borderWidth: 2 },
          label: { show: true, position: 'inside', color: '#ffffff', fontWeight: 600, formatter: '{d}%', fontSize: 12 },
          labelLine: { show: false },
          data: items,
        },
      ],
    })
    const onResize = () => chart.resize()
    window.addEventListener('resize', onResize)
    return () => {
      window.removeEventListener('resize', onResize)
      chart.dispose()
    }
  }, [summary])

  if (loading && !summary) {
    return (
      <div style={{ padding: 80, textAlign: 'center' }}>
        <Spin size="large" />
      </div>
    )
  }

  const kpis = summary?.kpis
  const isEmpty = !kpis || kpis.open_po_lines === 0

  return (
    <div>
      {isEmpty && (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
          message="当前尚未导入订单数据（已自动预置美站 14 仓 + 加站 2 仓与保守 SOP 规则）"
          description="你可以前往「收单与异常」上传沃尔玛 Line_Level_GM（兼容 69/38 列），或点击右侧按钮载入脱敏演示数据立即体验 OR-Tools 智能算柜与 D7 双态流转。"
          action={
            <Space>
              <Button type="primary" loading={demoLoading} onClick={onLoadDemo}>
                加载脱敏演示数据
              </Button>
              <Button onClick={() => onNavigate('orders')}>去上传 Excel</Button>
            </Space>
          }
        />
      )}

      <div className="scm-kpi-grid">
        <div className="scm-kpi-card">
          <div className="scm-kpi-label">在途 / 待排 PO 行数</div>
          <div className="scm-kpi-value num">{kpis?.open_po_lines ?? 0}</div>
          <div className="scm-kpi-meta num">合计 {(kpis?.total_units ?? 0).toLocaleString()} 台/件</div>
        </div>
        <div className="scm-kpi-card">
          <div className="scm-kpi-label">未 Settle 待拼存量行</div>
          <div className="scm-kpi-value num" style={{ color: 'var(--ocean-600)' }}>
            {kpis?.unsettled_lines ?? 0}
          </div>
          <div className="scm-kpi-meta">排柜时支持一键自动带入</div>
        </div>
        <div className="scm-kpi-card">
          <div className="scm-kpi-label">待处理异常拦截</div>
          <div
            className="scm-kpi-value num"
            style={{ color: (kpis?.open_exceptions ?? 0) > 0 ? 'var(--crimson-600)' : 'var(--emerald-600)' }}
          >
            {kpis?.open_exceptions ?? 0}
          </div>
          <div className="scm-kpi-meta num">其中高危 CRITICAL：{kpis?.critical_exceptions ?? 0}</div>
        </div>
        <div className="scm-kpi-card">
          <div className="scm-kpi-label">待批 D7/D9 邮件 / RevLog</div>
          <div className="scm-kpi-value num" style={{ color: 'var(--amber-600)' }}>
            {kpis?.pending_email_revisions ?? 0} / {kpis?.pending_revlog_revisions ?? 0}
          </div>
          <div className="scm-kpi-meta">双阶段追踪防漏提系统</div>
        </div>
        <div className="scm-kpi-card">
          <div className="scm-kpi-label">主数据规模 & 算柜批次</div>
          <div className="scm-kpi-value num">
            {kpis?.sku_count ?? 0} <span style={{ fontSize: 15, fontWeight: 500, color: 'var(--ink-400)' }}>SKU</span>
          </div>
          <div className="scm-kpi-meta num">
            {kpis?.port_count ?? 0} 个仓库 · {kpis?.container_batches ?? 0} 个算柜批次
          </div>
        </div>
      </div>

      <Row gutter={[16, 16]} style={{ marginBottom: 16 }}>
        <Col xs={24} lg={15}>
          <div className="scm-panel">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
              <h2 className="section-heading" style={{ margin: 0 }}>
                目的港待排件数分布（Top 8）
              </h2>
              <Button type="link" size="small" icon={<ArrowRightOutlined />} onClick={() => onNavigate('containers')}>
                进入智能算柜
              </Button>
            </div>
            {summary && summary.charts.top_ports.length > 0 ? (
              <div ref={portChartRef} style={{ height: 260 }} />
            ) : (
              <Empty description="暂无订单分布数据" style={{ padding: '48px 0' }} />
            )}
          </div>
        </Col>
        <Col xs={24} lg={9}>
          <div className="scm-panel">
            <h2 className="section-heading">工厂 / 品类件数占比（分厂分柜）</h2>
            {summary && summary.charts.by_factory.length > 0 ? (
              <div ref={facChartRef} style={{ height: 260 }} />
            ) : (
              <Empty description="暂无工厂占比数据" style={{ padding: '48px 0' }} />
            )}
          </div>
        </Col>
      </Row>

      <Row gutter={[16, 16]}>
        <Col xs={24} lg={14}>
          <div className="scm-panel">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
              <h2 className="section-heading" style={{ margin: 0 }}>
                <WarningOutlined style={{ color: 'var(--amber-600)', marginRight: 6 }} />
                SLA 红黄绿预警清单（共 {summary?.sla_total ?? 0} 条）
              </h2>
              <Button type="link" size="small" onClick={() => onNavigate('revisions')}>
                查看修订批次
              </Button>
            </div>
            <Table
              size="small"
              rowKey={(r, i) => `${r.ref}-${i}`}
              pagination={{ pageSize: 6, hideOnSinglePage: true }}
              dataSource={summary?.sla_alerts ?? []}
              locale={{ emptyText: '当前无超时或红线预警' }}
              columns={[
                {
                  title: '级别',
                  dataIndex: 'level',
                  width: 82,
                  render: (v: string) =>
                    v === 'CRITICAL' ? <Tag color="error">红线</Tag> : <Tag color="warning">预警</Tag>,
                },
                { title: '类型', dataIndex: 'category', width: 135 },
                { title: '关联单号', dataIndex: 'ref', width: 165, className: 'num' },
                { title: '预警说明', dataIndex: 'message' },
              ]}
            />
          </div>
        </Col>
        <Col xs={24} lg={10}>
          <div className="scm-panel">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
              <h2 className="section-heading" style={{ margin: 0 }}>
                近期导入快照与审计动态
              </h2>
              <Button type="link" size="small" onClick={() => onNavigate('orders')}>
                历史 Diff
              </Button>
            </div>
            <Table
              size="small"
              rowKey="id"
              pagination={false}
              dataSource={summary?.recent_audit_logs ?? []}
              locale={{ emptyText: '尚无操作审计记录' }}
              columns={[
                {
                  title: '对象',
                  dataIndex: 'entity_type',
                  width: 118,
                  render: (v: string) => <Tag>{v}</Tag>,
                },
                { title: '动作', dataIndex: 'action', width: 140 },
                { title: '标识', dataIndex: 'entity_id', ellipsis: true, className: 'num' },
              ]}
            />
          </div>
        </Col>
      </Row>
    </div>
  )
}
