import { useCallback, useEffect, useState } from 'react'
import { Button, ConfigProvider, Layout, Menu, Space, Tag, message } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import {
  AppstoreOutlined,
  BoxPlotOutlined,
  CompassOutlined,
  DatabaseOutlined,
  FileDoneOutlined,
  FileSyncOutlined,
  RocketOutlined,
} from '@ant-design/icons'
import { api, extractErrorMessage } from './api/client'
import type { DashboardSummary } from './api/client'
import { ContainerWorkbenchPage } from './pages/ContainerWorkbenchPage'
import { MasterDataPage } from './pages/MasterDataPage'
import { OrdersPage } from './pages/OrdersPage'
import { OverviewPage } from './pages/OverviewPage'
import { RevisionsPage } from './pages/RevisionsPage'
import { RoadmapPage } from './pages/RoadmapPage'

const { Sider, Header, Content } = Layout

const PAGE_TITLES: Record<string, string> = {
  overview: '供应链运营总览',
  orders: '收单同步与 5 类异常工作台',
  containers: 'OR-Tools 智能算柜与拼柜工作台',
  revisions: 'D7 / D9 修订与双态审批中心',
  mdm: '主数据与可配置规则引擎',
  roadmap: '二 / 三期扩展接口预留',
}

export default function App() {
  const [tab, setTab] = useState('overview')
  const [summary, setSummary] = useState<DashboardSummary | null>(null)
  const [loading, setLoading] = useState(false)
  const [demoLoading, setDemoLoading] = useState(false)
  const [refreshSignal, setRefreshSignal] = useState(0)

  const [preselectedPoIds, setPreselectedPoIds] = useState<number[]>([])
  const [preselectedFactory, setPreselectedFactory] = useState('YC')
  const [preselectedMarket, setPreselectedMarket] = useState('US')

  const fetchSummary = useCallback(async () => {
    setLoading(true)
    try {
      const res = await api.get<DashboardSummary>('/dashboard/summary')
      setSummary(res.data)
    } catch (err) {
      message.error(extractErrorMessage(err, '无法连接后端 API，请确认 FastAPI 服务已启动'))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    fetchSummary()
  }, [fetchSummary])

  const handleLoadDemo = async () => {
    setDemoLoading(true)
    try {
      const res = await api.post('/orders/load-demo')
      message.success(
        `演示数据已就绪：新增 ${res.data.skus_added} 个 SKU、${res.data.po_lines_added} 行脱敏 PO、${res.data.exceptions_added} 条异常工单`,
      )
      setRefreshSignal((n) => n + 1)
      await fetchSummary()
    } catch (err) {
      message.error(extractErrorMessage(err, '加载演示数据失败'))
    } finally {
      setDemoLoading(false)
    }
  }

  const handleSendToSolver = (poIds: number[], factory: string, market: string) => {
    setPreselectedPoIds(poIds)
    setPreselectedFactory(factory)
    setPreselectedMarket(market)
    setTab('containers')
  }

  const sop = summary?.sop_defaults

  return (
    <ConfigProvider
      locale={zhCN}
      theme={{
        token: {
          colorPrimary: '#1d6fa5',
          borderRadius: 8,
          fontFamily:
            "'Inter', -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei', sans-serif",
        },
      }}
    >
      <Layout className="scm-shell">
        <Sider width={236} breakpoint="lg" collapsedWidth={68} className="scm-sider">
          <div className="scm-brand">
            <div className="scm-brand-mark">PX</div>
            <div style={{ overflow: 'hidden' }}>
              <div className="scm-brand-title">Phoenix Walmart SCM</div>
              <div className="scm-brand-sub">北美供应链工作台 · v1.1</div>
            </div>
          </div>
          <Menu
            theme="dark"
            mode="inline"
            selectedKeys={[tab]}
            onClick={({ key }) => setTab(key)}
            items={[
              { key: 'overview', icon: <AppstoreOutlined />, label: '工作概览' },
              {
                key: 'orders',
                icon: <FileSyncOutlined />,
                label: `收单与异常${summary && summary.kpis.open_exceptions > 0 ? ` (${summary.kpis.open_exceptions})` : ''}`,
              },
              { key: 'containers', icon: <BoxPlotOutlined />, label: '智能算柜工作台' },
              { key: 'revisions', icon: <FileDoneOutlined />, label: 'D7 / D9 修订追踪' },
              { key: 'mdm', icon: <DatabaseOutlined />, label: '主数据与规则库' },
              { key: 'roadmap', icon: <CompassOutlined />, label: '二 / 三期预留' },
            ]}
          />
        </Sider>

        <Layout style={{ background: 'var(--canvas)' }}>
          <Header className="scm-header">
            <h1 className="scm-page-title">{PAGE_TITLES[tab]}</h1>
            <Space size={8} wrap>
              {sop && (
                <Space size={4} wrap>
                  <Tag color={sop.default_capacity_mode === 'STD_LOAD_RATIO' ? 'blue' : 'default'}>
                    {sop.default_capacity_mode === 'STD_LOAD_RATIO' ? '满柜系数' : '纯CBM'}
                  </Tag>
                  <Tag color={sop.df_allow_same_port_40_43 ? 'cyan' : 'default'}>
                    DF同港40+43: {sop.df_allow_same_port_40_43 ? '允许' : '禁止'}
                  </Tag>
                  <Tag className="num">MAAP: +{sop.maap_flow_offset_days}d</Tag>
                </Space>
              )}
              <Button size="small" icon={<RocketOutlined />} loading={demoLoading} onClick={handleLoadDemo}>
                加载演示数据
              </Button>
            </Space>
          </Header>

          <Content className="scm-content">
            {tab === 'overview' && (
              <OverviewPage
                summary={summary}
                loading={loading}
                onNavigate={setTab}
                onLoadDemo={handleLoadDemo}
                demoLoading={demoLoading}
              />
            )}
            {tab === 'orders' && (
              <OrdersPage
                refreshSignal={refreshSignal}
                onSendToSolver={handleSendToSolver}
                onNavigate={setTab}
                onDataChanged={fetchSummary}
              />
            )}
            {tab === 'containers' && (
              <ContainerWorkbenchPage
                preselectedPoIds={preselectedPoIds}
                preselectedFactory={preselectedFactory}
                preselectedMarket={preselectedMarket}
                onClearPreselection={() => setPreselectedPoIds([])}
                onNavigate={setTab}
                onDataChanged={fetchSummary}
              />
            )}
            {tab === 'revisions' && <RevisionsPage onDataChanged={fetchSummary} />}
            {tab === 'mdm' && <MasterDataPage onDataChanged={fetchSummary} />}
            {tab === 'roadmap' && <RoadmapPage />}
          </Content>
        </Layout>
      </Layout>
    </ConfigProvider>
  )
}
