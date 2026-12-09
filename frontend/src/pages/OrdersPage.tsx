import { useCallback, useEffect, useState } from 'react'
import {
  Button,
  Drawer,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Tag,
  Upload,
  message,
} from 'antd'
import type { UploadProps } from 'antd'
import {
  CheckCircleOutlined,
  CopyOutlined,
  DeleteOutlined,
  FileSearchOutlined,
  HistoryOutlined,
  SendOutlined,
  UploadOutlined,
} from '@ant-design/icons'
import { api, extractErrorMessage } from '../api/client'
import type { PoDiff, PoException, PoLine, UploadSnapshot } from '../api/client'

interface OrdersPageProps {
  refreshSignal: number
  onSendToSolver: (poLineIds: number[], factoryCode: string, market: string) => void
  onNavigate: (tab: string) => void
  onDataChanged: () => void
}

const EXC_LABELS: Record<string, { label: string; color: string }> = {
  ORIGIN_ITEM_MISMATCH: { label: 'CN/ID 产地 Item 错配', color: 'error' },
  MISSING_REQUIRED_FIELD: { label: '空字段 / 占位漏单风险', color: 'volcano' },
  SHIP_DATE_JUMP: { label: '静默跳船期', color: 'orange' },
  CHANNEL_MISMATCH: { label: 'Omni/Dotcom 渠道错配', color: 'gold' },
  NEW_ITEM_PREMATURE_REORDER: { label: '新品首批未出即返单', color: 'magenta' },
}

export function OrdersPage({
  refreshSignal,
  onSendToSolver,
  onNavigate,
  onDataChanged,
}: OrdersPageProps) {
  const [orders, setOrders] = useState<PoLine[]>([])
  const [exceptions, setExceptions] = useState<PoException[]>([])
  const [snapshots, setSnapshots] = useState<UploadSnapshot[]>([])
  const [loading, setLoading] = useState(false)
  const [uploading, setUploading] = useState(false)

  const [uploadMarket, setUploadMarket] = useState<'US' | 'CA'>('US')
  const [uploadType, setUploadType] = useState<'LINE_LEVEL' | 'NEW_ORDER'>('LINE_LEVEL')
  const [filterMarket, setFilterMarket] = useState('')
  const [filterFactory, setFilterFactory] = useState('')
  const [filterStatus, setFilterStatus] = useState('')
  const [searchText, setSearchText] = useState('')

  const [selectedPoIds, setSelectedPoIds] = useState<number[]>([])
  const [selectedExcIds, setSelectedExcIds] = useState<number[]>([])
  const [broadcastModal, setBroadcastModal] = useState<string | null>(null)
  const [diffDrawerOpen, setDiffDrawerOpen] = useState(false)
  const [activeSnapshot, setActiveSnapshot] = useState<UploadSnapshot | null>(null)
  const [diffs, setDiffs] = useState<PoDiff[]>([])
  const [resolveTarget, setResolveTarget] = useState<PoException | null>(null)
  const [resolveNote, setResolveNote] = useState('')

  const fetchAll = useCallback(async () => {
    setLoading(true)
    try {
      const [ordRes, excRes, snapRes] = await Promise.all([
        api.get<PoLine[]>('/orders', {
          params: {
            market: filterMarket || undefined,
            factory_code: filterFactory || undefined,
            status: filterStatus || undefined,
            q: searchText || undefined,
          },
        }),
        api.get<PoException[]>('/orders/exceptions'),
        api.get<UploadSnapshot[]>('/orders/snapshots'),
      ])
      setOrders(ordRes.data)
      setExceptions(excRes.data)
      setSnapshots(snapRes.data)
    } catch (err) {
      message.error(extractErrorMessage(err, '加载订单数据失败'))
    } finally {
      setLoading(false)
    }
  }, [filterMarket, filterFactory, filterStatus, searchText])

  useEffect(() => {
    fetchAll()
  }, [fetchAll, refreshSignal])

  const openDiff = async (snap: UploadSnapshot) => {
    setActiveSnapshot(snap)
    setDiffDrawerOpen(true)
    try {
      const res = await api.get<PoDiff[]>(`/orders/snapshots/${snap.id}/diffs`)
      setDiffs(res.data)
    } catch (err) {
      message.error(extractErrorMessage(err, '加载 Diff 失败'))
    }
  }

  const uploadProps: UploadProps = {
    accept: '.xlsx,.xlsm',
    showUploadList: false,
    customRequest: async ({ file }) => {
      const form = new FormData()
      form.append('file', file as File)
      form.append('market', uploadMarket)
      form.append('source_type', uploadType)
      setUploading(true)
      try {
        const res = await api.post<{ snapshot: UploadSnapshot }>('/orders/upload', form)
        const snap = res.data.snapshot
        message.success(
          `解析完成（${snap.schema_variant}）：共 ${snap.total_rows} 行，新增 ${snap.new_rows}，变更 ${snap.changed_rows}，异常 ${snap.exception_rows}`,
        )
        if (snap.cpv_broadcast_text) {
          setBroadcastModal(snap.cpv_broadcast_text)
        }
        await fetchAll()
        onDataChanged()
      } catch (err) {
        message.error(extractErrorMessage(err, '上传解析失败'))
      } finally {
        setUploading(false)
      }
    },
  }

  const togglePoFlag = async (po: PoLine, field: 'is_settled' | 'is_locked', val: boolean) => {
    try {
      await api.patch(`/orders/${po.id}`, { [field]: val })
      setOrders((prev) => prev.map((r) => (r.id === po.id ? { ...r, [field]: val } : r)))
      onDataChanged()
    } catch (err) {
      message.error(extractErrorMessage(err))
    }
  }

  const submitResolve = async (status: 'ACKNOWLEDGED' | 'RESOLVED') => {
    if (!resolveTarget) return
    try {
      await api.patch(`/orders/exceptions/${resolveTarget.id}`, {
        status,
        resolution_note: resolveNote,
        unblock_dispatch: status === 'RESOLVED',
      })
      message.success('异常状态已更新')
      setResolveTarget(null)
      setResolveNote('')
      await fetchAll()
      onDataChanged()
    } catch (err) {
      message.error(extractErrorMessage(err))
    }
  }

  const createCancelD7 = async () => {
    try {
      const res = await api.post('/revisions/from-origin-exceptions', {
        exception_ids: selectedExcIds,
        market: uploadMarket,
        title: `CN/ID 产地 Item 错配取消重下（${selectedExcIds.length} 条）`,
      })
      message.success(`已生成 ${res.data.batch_code}，正在跳转修订中心`)
      setSelectedExcIds([])
      onDataChanged()
      onNavigate('revisions')
    } catch (err) {
      message.error(extractErrorMessage(err, '仅支持对「CN/ID 产地 Item 错配」异常一键生成取消重下 D7'))
    }
  }

  const handleGoSolve = () => {
    const picked = orders.filter((o) => selectedPoIds.includes(o.id))
    const facs = new Set(picked.map((p) => p.factory_code))
    const mkts = new Set(picked.map((p) => p.market))
    onSendToSolver(
      selectedPoIds,
      facs.size === 1 ? [...facs][0] : 'ALL',
      mkts.size === 1 ? [...mkts][0] : 'US',
    )
  }

  const openExcCount = exceptions.filter((e) => e.status === 'OPEN').length
  const latestBroadcast = snapshots.find((s) => s.cpv_broadcast_text)?.cpv_broadcast_text

  return (
    <div>
      <div
        className="scm-panel"
        style={{
          marginBottom: 16,
          display: 'flex',
          flexWrap: 'wrap',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 12,
        }}
      >
        <Space wrap>
          <Select
            value={uploadMarket}
            onChange={setUploadMarket}
            style={{ width: 118 }}
            options={[
              { value: 'US', label: '美国站 (US)' },
              { value: 'CA', label: '加拿大 (CA)' },
            ]}
          />
          <Select
            value={uploadType}
            onChange={setUploadType}
            style={{ width: 275 }}
            options={[
              { value: 'LINE_LEVEL', label: 'Supplier One Line_Level (69/38列)' },
              { value: 'NEW_ORDER', label: 'Mini 无 PO 意向单 / New Order' },
            ]}
          />
          <Upload {...uploadProps}>
            <Button type="primary" icon={<UploadOutlined />} loading={uploading}>
              上传并自动 Diff 校验
            </Button>
          </Upload>
        </Space>

        <Space wrap>
          {latestBroadcast && (
            <Button icon={<CopyOutlined />} onClick={() => setBroadcastModal(latestBroadcast)}>
              最近 CPV 播报文案
            </Button>
          )}
          <Button
            icon={<HistoryOutlined />}
            disabled={snapshots.length === 0}
            onClick={() => snapshots[0] && openDiff(snapshots[0])}
          >
            上传快照与 Diff ({snapshots.length})
          </Button>
          {orders.length > 0 && (
            <Popconfirm
              title="确认清空所有已导入订单、快照与异常？"
              description="SKU 主数据、Item 映射、港口与规则配置会保留，清空后可重新上传。"
              okText="确认清空"
              cancelText="取消"
              okButtonProps={{ danger: true }}
              onConfirm={async () => {
                try {
                  const res = await api.delete('/orders/reset')
                  message.success(`已清空 ${res.data.po_deleted} 行订单与 ${res.data.exceptions_deleted} 条异常`)
                  setSelectedPoIds([])
                  setSelectedExcIds([])
                  await fetchAll()
                  onDataChanged()
                } catch (err) {
                  message.error(extractErrorMessage(err, '清空订单失败'))
                }
              }}
            >
              <Button danger icon={<DeleteOutlined />}>
                清空订单重导
              </Button>
            </Popconfirm>
          )}
        </Space>
      </div>

      <div className="scm-panel">
        <Tabs
          items={[
            {
              key: 'po',
              label: `PO 订单台账 (${orders.length})`,
              children: (
                <>
                  <div
                    style={{
                      display: 'flex',
                      flexWrap: 'wrap',
                      justifyContent: 'space-between',
                      gap: 10,
                      marginBottom: 12,
                    }}
                  >
                    <Space wrap>
                      <Input.Search
                        allowClear
                        placeholder="搜 PO / Item / 描述 / 目的港 / Event"
                        style={{ width: 260 }}
                        onSearch={setSearchText}
                        onChange={(e) => !e.target.value && setSearchText('')}
                      />
                      <Select
                        allowClear
                        placeholder="站点"
                        style={{ width: 95 }}
                        value={filterMarket || undefined}
                        onChange={(v) => setFilterMarket(v || '')}
                        options={[
                          { value: 'US', label: 'US' },
                          { value: 'CA', label: 'CA' },
                        ]}
                      />
                      <Select
                        allowClear
                        placeholder="工厂"
                        style={{ width: 125 }}
                        value={filterFactory || undefined}
                        onChange={(v) => setFilterFactory(v || '')}
                        options={[
                          { value: 'YC', label: 'YC 悦驰(锂电)' },
                          { value: 'DF', label: 'DF 丹凤(自行车)' },
                        ]}
                      />
                      <Select
                        allowClear
                        placeholder="状态"
                        style={{ width: 145 }}
                        value={filterStatus || undefined}
                        onChange={(v) => setFilterStatus(v || '')}
                        options={[
                          'RECEIVED',
                          'EXCEPTION',
                          'PLANNING',
                          'D7_PENDING',
                          'REVLOG_PENDING',
                          'ORDERED',
                          'CANCELLED',
                        ].map((s) => ({ value: s, label: s }))}
                      />
                    </Space>
                    <Button
                      type="primary"
                      icon={<SendOutlined />}
                      disabled={selectedPoIds.length === 0}
                      onClick={handleGoSolve}
                    >
                      送入智能算柜 ({selectedPoIds.length})
                    </Button>
                  </div>

                  <Table
                    size="small"
                    rowKey="id"
                    loading={loading}
                    scroll={{ x: 1320 }}
                    pagination={{ pageSize: 15, showTotal: (t) => `共 ${t} 行` }}
                    rowSelection={{
                      selectedRowKeys: selectedPoIds,
                      onChange: (keys) => setSelectedPoIds(keys.map(Number)),
                    }}
                    dataSource={orders}
                    columns={[
                      {
                        title: 'PO Nbr',
                        dataIndex: 'po_nbr',
                        width: 138,
                        fixed: 'left',
                        className: 'num',
                        render: (v: string, r) => (
                          <Space size={4}>
                            <span style={{ fontWeight: 500 }}>{v}</span>
                            {r.is_intention_order && <Tag color="blue">意向</Tag>}
                          </Space>
                        ),
                      },
                      {
                        title: '工厂 / POL',
                        width: 126,
                        render: (_, r) => (
                          <Space size={4}>
                            <Tag color={r.factory_code === 'YC' ? 'cyan' : 'geekblue'}>{r.factory_code}</Tag>
                            <span style={{ fontSize: 11.5, color: 'var(--ink-600)' }}>{r.loading_port}</span>
                          </Space>
                        ),
                      },
                      { title: 'Type', dataIndex: 'po_type', width: 60, className: 'num' },
                      {
                        title: 'Item / 产地',
                        width: 140,
                        className: 'num',
                        render: (_, r) => (
                          <Space size={4}>
                            <span>{r.item_number || '—'}</span>
                            <Tag color={r.origin_country === 'CN' ? 'error' : 'default'}>{r.origin_country}</Tag>
                          </Space>
                        ),
                      },
                      { title: '车型描述', dataIndex: 'product_desc', width: 205, ellipsis: true },
                      { title: '目的港 / 仓', dataIndex: 'destination_raw', width: 170, ellipsis: true },
                      {
                        title: 'Event Code',
                        dataIndex: 'event_code',
                        width: 118,
                        render: (v: string | null) => v || '—',
                      },
                      {
                        title: '最新 / 建议量',
                        width: 112,
                        align: 'right',
                        className: 'num',
                        render: (_, r) => (
                          <span>
                            {r.qty_latest}
                            {r.qty_suggested != null && r.qty_suggested !== r.qty_latest && (
                              <span style={{ color: 'var(--ocean-600)', marginLeft: 4 }}>→ {r.qty_suggested}</span>
                            )}
                          </span>
                        ),
                      },
                      {
                        title: 'Ship Date',
                        dataIndex: 'ship_date_latest',
                        width: 104,
                        className: 'num',
                        render: (v: string | null) => v || 'TBD',
                      },
                      {
                        title: '状态 / 异常',
                        width: 150,
                        render: (_, r) => (
                          <Space size={4} wrap>
                            <Tag
                              color={
                                r.status === 'ORDERED'
                                  ? 'success'
                                  : r.status === 'EXCEPTION'
                                    ? 'error'
                                    : r.status.includes('PENDING')
                                      ? 'warning'
                                      : 'default'
                              }
                            >
                              {r.status}
                            </Tag>
                            {r.dispatch_blocked && <Tag color="red">阻断下厂</Tag>}
                            {r.open_exception_count > 0 && <Tag color="volcano">{r.open_exception_count} 异</Tag>}
                          </Space>
                        ),
                      },
                      {
                        title: 'Settle',
                        width: 68,
                        render: (_, r) => (
                          <Switch
                            size="small"
                            checked={r.is_settled}
                            onChange={(val) => togglePoFlag(r, 'is_settled', val)}
                          />
                        ),
                      },
                      {
                        title: '锁单',
                        width: 64,
                        render: (_, r) => (
                          <Switch
                            size="small"
                            checked={r.is_locked}
                            onChange={(val) => togglePoFlag(r, 'is_locked', val)}
                          />
                        ),
                      },
                    ]}
                  />
                </>
              ),
            },
            {
              key: 'exceptions',
              label: (
                <span>
                  5 类异常拦截工单{' '}
                  {openExcCount > 0 && <Tag color="error" style={{ marginLeft: 4 }}>{openExcCount}</Tag>}
                </span>
              ),
              children: (
                <>
                  <div style={{ marginBottom: 12, display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <span style={{ fontSize: 12.5, color: 'var(--ink-600)' }}>
                      按流程图 2 规则：CN/ID 产地 Item 错配会自动阻断下发要货单，但允许照常参与算柜，并可勾选一键发起 D7/D9 取消重下。
                    </span>
                    <Button
                      danger
                      disabled={selectedExcIds.length === 0}
                      onClick={createCancelD7}
                    >
                      选中 CN 错配一键生成取消重下 D7 ({selectedExcIds.length})
                    </Button>
                  </div>
                  <Table
                    size="small"
                    rowKey="id"
                    rowSelection={{
                      selectedRowKeys: selectedExcIds,
                      onChange: (keys) => setSelectedExcIds(keys.map(Number)),
                      getCheckboxProps: (r) => ({ disabled: r.exception_type !== 'ORIGIN_ITEM_MISMATCH' }),
                    }}
                    dataSource={exceptions}
                    columns={[
                      {
                        title: '级别',
                        dataIndex: 'severity',
                        width: 90,
                        render: (v: string) => (
                          <Tag color={v === 'CRITICAL' ? 'error' : v === 'HIGH' ? 'warning' : 'gold'}>{v}</Tag>
                        ),
                      },
                      {
                        title: '异常类型',
                        dataIndex: 'exception_type',
                        width: 195,
                        render: (v: string) => {
                          const meta = EXC_LABELS[v] || { label: v, color: 'default' }
                          return <Tag color={meta.color}>{meta.label}</Tag>
                        },
                      },
                      { title: 'PO Nbr', dataIndex: 'po_nbr', width: 135, className: 'num' },
                      { title: 'Item', dataIndex: 'item_number', width: 112, className: 'num' },
                      {
                        title: '拦截策略',
                        width: 140,
                        render: (_, r) => (
                          <Space size={4} wrap>
                            {r.block_factory_dispatch && <Tag color="red">禁下厂</Tag>}
                            <Tag color={r.allow_fcl_planning ? 'green' : 'volcano'}>
                              {r.allow_fcl_planning ? '可算柜' : '禁算柜'}
                            </Tag>
                          </Space>
                        ),
                      },
                      { title: '处理建议', dataIndex: 'suggested_action' },
                      {
                        title: '状态',
                        dataIndex: 'status',
                        width: 100,
                        render: (v: string) => (
                          <Tag color={v === 'RESOLVED' ? 'success' : v === 'ACKNOWLEDGED' ? 'processing' : 'error'}>
                            {v}
                          </Tag>
                        ),
                      },
                      {
                        title: '操作',
                        width: 85,
                        render: (_, r) => (
                          <Button
                            size="small"
                            type="link"
                            icon={<CheckCircleOutlined />}
                            onClick={() => {
                              setResolveTarget(r)
                              setResolveNote(r.resolution_note || '')
                            }}
                          >
                            处置
                          </Button>
                        ),
                      },
                    ]}
                  />
                </>
              ),
            },
          ]}
        />
      </div>

      <Modal
        title="CPV 每日查询群播报文案"
        open={broadcastModal !== null}
        onCancel={() => setBroadcastModal(null)}
        footer={[
          <Button key="close" onClick={() => setBroadcastModal(null)}>
            关闭
          </Button>,
          <Button
            key="copy"
            type="primary"
            icon={<CopyOutlined />}
            onClick={() => {
              if (broadcastModal) navigator.clipboard.writeText(broadcastModal)
              message.success('已复制到剪贴板')
            }}
          >
            一键复制
          </Button>,
        ]}
      >
        <pre
          style={{
            background: 'var(--surface-muted)',
            border: '1px solid var(--border)',
            borderRadius: 8,
            padding: 14,
            whiteSpace: 'pre-wrap',
            fontFamily: 'inherit',
            margin: 0,
          }}
        >
          {broadcastModal}
        </pre>
      </Modal>

      <Modal
        title={`处置异常 · ${resolveTarget?.po_nbr ?? ''}`}
        open={resolveTarget !== null}
        onCancel={() => setResolveTarget(null)}
        footer={[
          <Button key="c" onClick={() => setResolveTarget(null)}>
            取消
          </Button>,
          <Button key="ack" onClick={() => submitResolve('ACKNOWLEDGED')}>
            标记已跟进
          </Button>,
          <Button key="res" type="primary" onClick={() => submitResolve('RESOLVED')}>
            闭环并解除阻断
          </Button>,
        ]}
      >
        <p style={{ color: 'var(--ink-600)' }}>{resolveTarget?.suggested_action}</p>
        <Input.TextArea
          rows={3}
          placeholder="填写处置说明 / 关联新 PO 号 / 邮件确认日期"
          value={resolveNote}
          onChange={(e) => setResolveNote(e.target.value)}
        />
      </Modal>

      <Drawer
        title="不可变上传快照与 Diff 对比"
        width={880}
        open={diffDrawerOpen}
        onClose={() => setDiffDrawerOpen(false)}
      >
        <Space wrap style={{ marginBottom: 12 }}>
          <Select
            style={{ width: 460 }}
            value={activeSnapshot?.id}
            onChange={(id) => {
              const found = snapshots.find((s) => s.id === id)
              if (found) openDiff(found)
            }}
            options={snapshots.map((s) => ({
              value: s.id,
              label: `#${s.id} [${s.market}/${s.source_type}] ${s.filename} (+${s.new_rows} / ~${s.changed_rows} / !${s.exception_rows})`,
            }))}
          />
          {activeSnapshot?.schema_variant && (
            <Tag icon={<FileSearchOutlined />} color="blue">
              {activeSnapshot.schema_variant}
            </Tag>
          )}
        </Space>
        <Table
          size="small"
          rowKey="id"
          pagination={{ pageSize: 15 }}
          dataSource={diffs}
          columns={[
            {
              title: '差异类型',
              dataIndex: 'diff_type',
              width: 145,
              render: (v: string, r) => (
                <Space size={4}>
                  <Tag color={v === 'SHIP_DATE_JUMP' ? 'error' : v === 'NEW_LINE' ? 'green' : 'orange'}>{v}</Tag>
                  {r.is_expected_pending_revision && <Tag color="blue">在审</Tag>}
                </Space>
              ),
            },
            { title: 'PO Nbr', dataIndex: 'po_nbr', width: 130, className: 'num' },
            { title: '原值', dataIndex: 'old_value', width: 115, className: 'num' },
            { title: '新值', dataIndex: 'new_value', className: 'num' },
            { title: '说明', dataIndex: 'detail', ellipsis: true },
          ]}
        />
      </Drawer>
    </div>
  )
}
