import { useCallback, useEffect, useState } from 'react'
import {
  Alert,
  Button,
  Divider,
  Empty,
  Input,
  InputNumber,
  Modal,
  Segmented,
  Select,
  Slider,
  Space,
  Switch,
  Table,
  Tag,
  Upload,
  message,
} from 'antd'
import type { UploadProps } from 'antd'
import {
  CheckOutlined,
  CopyOutlined,
  DownloadOutlined,
  FileTextOutlined,
  RobotOutlined,
  ThunderboltOutlined,
  UploadOutlined,
} from '@ant-design/icons'
import { api, extractErrorMessage } from '../api/client'
import type { ContainerBatchDetail, ContainerBatchSummary, ContainerPlan } from '../api/client'
import { ContainerFillBar } from '../components/ContainerFillBar'

interface ContainerWorkbenchPageProps {
  preselectedPoIds: number[]
  preselectedFactory: string
  preselectedMarket: string
  onClearPreselection: () => void
  onNavigate: (tab: string) => void
  onDataChanged: () => void
}

export function ContainerWorkbenchPage({
  preselectedPoIds,
  preselectedFactory,
  preselectedMarket,
  onClearPreselection,
  onNavigate,
  onDataChanged,
}: ContainerWorkbenchPageProps) {
  const [batches, setBatches] = useState<ContainerBatchSummary[]>([])
  const [activeBatch, setActiveBatch] = useState<ContainerBatchDetail | null>(null)
  const [activePlanId, setActivePlanId] = useState<number | null>(null)
  const [solving, setSolving] = useState(false)
  const [confirming, setConfirming] = useState(false)

  // Solver controls
  const [title, setTitle] = useState('北美智能算柜方案')
  const [market, setMarket] = useState(preselectedMarket || 'US')
  const [factoryCode, setFactoryCode] = useState(preselectedFactory || 'YC')
  const [capacityMode, setCapacityMode] = useState<'STD_LOAD_RATIO' | 'BOOKING_CBM'>('STD_LOAD_RATIO')
  const [autoIncludeUnsettled, setAutoIncludeUnsettled] = useState(true)
  const [peelFull, setPeelFull] = useState(true)
  const [preferRows, setPreferRows] = useState(true)
  const [includeSettled, setIncludeSettled] = useState(false)
  const [maxDevPct, setMaxDevPct] = useState(35)
  const [shipWindowDays, setShipWindowDays] = useState(14)
  const [shipDateFrom, setShipDateFrom] = useState('')
  const [shipDateTo, setShipDateTo] = useState('')

  // Sanitized NL helper
  const [nlText, setNlText] = useState('')
  const [nlOverrides, setNlOverrides] = useState<Record<string, unknown>>({})
  const [nlHint, setNlHint] = useState('')

  // Modals
  const [liaisonText, setLiaisonText] = useState<string | null>(null)
  const [calibrationRows, setCalibrationRows] = useState<
    Array<{ container_label: string; total_cbm_confirmed: number; fill_ratio_confirmed: number; observed_swelling_hint: number }> | null
  >(null)

  useEffect(() => {
    if (preselectedFactory) setFactoryCode(preselectedFactory)
    if (preselectedMarket) setMarket(preselectedMarket)
    if (preselectedPoIds.length > 0) setAutoIncludeUnsettled(false)
  }, [preselectedFactory, preselectedMarket, preselectedPoIds.length])

  const loadBatchDetail = useCallback(async (id: number) => {
    try {
      const res = await api.get<ContainerBatchDetail>(`/containers/batches/${id}`)
      setActiveBatch(res.data)
      setActivePlanId(res.data.selected_plan_id ?? res.data.plans[0]?.id ?? null)
    } catch (err) {
      message.error(extractErrorMessage(err, '加载算柜批次失败'))
    }
  }, [])

  const loadBatches = useCallback(async () => {
    try {
      const res = await api.get<ContainerBatchSummary[]>('/containers/batches')
      setBatches(res.data)
      if (!activeBatch && res.data.length > 0) {
        await loadBatchDetail(res.data[0].id)
      }
    } catch (err) {
      message.error(extractErrorMessage(err))
    }
  }, [activeBatch, loadBatchDetail])

  useEffect(() => {
    loadBatches()
  }, [loadBatches])

  const handleParseNl = async () => {
    if (!nlText.trim()) return
    try {
      const res = await api.post('/containers/parse-instruction', { instruction: nlText })
      const ov = res.data.overrides || {}
      setNlOverrides(ov)
      setNlHint(res.data.explanation || '')
      if (ov.capacity_mode === 'STD_LOAD_RATIO' || ov.capacity_mode === 'BOOKING_CBM') {
        setCapacityMode(ov.capacity_mode)
      }
      if (typeof ov.prefer_row_multiples === 'boolean') setPreferRows(ov.prefer_row_multiples)
      if (typeof ov.include_settled === 'boolean') setIncludeSettled(ov.include_settled)
      if (typeof ov.ship_window_days === 'number') setShipWindowDays(ov.ship_window_days)
      if (typeof ov.max_dev_pct === 'number') setMaxDevPct(Math.round(ov.max_dev_pct * 100))
      message.success('已转译为结构化求解约束（经脱敏网关过滤）')
    } catch (err) {
      message.error(extractErrorMessage(err))
    }
  }

  const handleSolve = async () => {
    setSolving(true)
    try {
      const res = await api.post<ContainerBatchDetail>(
        '/containers/solve',
        {
          title,
          market,
          factory_code: factoryCode,
          po_line_ids: preselectedPoIds,
          auto_include_unsettled: autoIncludeUnsettled,
          capacity_mode: capacityMode,
          prefer_row_multiples: preferRows,
          peel_full_containers: peelFull,
          max_dev_pct: maxDevPct / 100,
          ship_window_days: shipWindowDays,
          ship_date_from: shipDateFrom || null,
          ship_date_to: shipDateTo || null,
          include_settled: includeSettled,
          sku_max_avail_overrides: nlOverrides.sku_max_avail_overrides || {},
          port_max_dev_overrides: nlOverrides.port_max_dev_overrides || {},
          extra_locked_event_codes: nlOverrides.extra_locked_event_codes || [],
        },
        { timeout: 180000 },
      )
      setActiveBatch(res.data)
      setActivePlanId(res.data.selected_plan_id ?? res.data.plans[0]?.id ?? null)
      const listRes = await api.get<ContainerBatchSummary[]>('/containers/batches')
      setBatches(listRes.data)
      onDataChanged()
      message.success(`OR-Tools 求解完成：已生成 ${res.data.plans.length} 套备选拼柜方案`)
    } catch (err) {
      message.error(extractErrorMessage(err, '算柜求解失败'))
    } finally {
      setSolving(false)
    }
  }

  const activePlan: ContainerPlan | undefined = activeBatch?.plans.find((p) => p.id === activePlanId)

  const replacePlanInState = (updated: ContainerPlan) => {
    setActiveBatch((prev) =>
      prev
        ? { ...prev, plans: prev.plans.map((p) => (p.id === updated.id ? updated : p)) }
        : prev,
    )
  }

  const handleSelectPlan = async (planId: number) => {
    setActivePlanId(planId)
    try {
      const res = await api.post<ContainerBatchDetail>(`/containers/plans/${planId}/select`)
      setActiveBatch(res.data)
    } catch (err) {
      message.error(extractErrorMessage(err))
    }
  }

  const handleAdjustItem = async (itemId: number, patch: { sh_suggested_qty?: number; target_unit_id?: number }) => {
    try {
      const res = await api.patch<ContainerPlan>(`/containers/alloc-items/${itemId}`, patch)
      replacePlanInState(res.data)
    } catch (err) {
      message.error(extractErrorMessage(err, '调整明细失败'))
    }
  }

  const handleUnitTypeChange = async (unitId: number, containerType: string) => {
    try {
      const res = await api.patch<ContainerPlan>(`/containers/units/${unitId}`, { container_type: containerType })
      replacePlanInState(res.data)
    } catch (err) {
      message.error(extractErrorMessage(err))
    }
  }

  const handleConfirmAndCreateD7 = async () => {
    if (!activePlan) return
    setConfirming(true)
    try {
      await api.post(`/containers/plans/${activePlan.id}/confirm`)
      const rev = await api.post('/revisions/from-plan', { plan_id: activePlan.id })
      message.success(`方案已定稿并生成修订批次 ${rev.data.batch_code}`)
      onDataChanged()
      onNavigate('revisions')
    } catch (err) {
      message.error(extractErrorMessage(err, '生成 D7/D9 失败'))
      if (activeBatch) await loadBatchDetail(activeBatch.id)
    } finally {
      setConfirming(false)
    }
  }

  const handleOpenLiaison = async () => {
    if (!activePlan) return
    try {
      const res = await api.get<{ content: string }>(`/containers/plans/${activePlan.id}/liaison-letter`)
      setLiaisonText(res.data.content)
    } catch (err) {
      message.error(extractErrorMessage(err))
    }
  }

  const returnUploadProps: UploadProps = {
    accept: '.xlsx',
    showUploadList: false,
    customRequest: async ({ file }) => {
      if (!activePlan || !activeBatch) return
      const form = new FormData()
      form.append('file', file as File)
      try {
        const res = await api.post(`/containers/plans/${activePlan.id}/import-return`, form)
        message.success(`工厂返表回写完成：匹配更新 ${res.data.matched_rows} 行`)
        setCalibrationRows(res.data.calibration_observations)
        await loadBatchDetail(activeBatch.id)
      } catch (err) {
        message.error(extractErrorMessage(err, '导入工厂返表失败'))
      }
    },
  }

  return (
    <div className="workbench-grid">
      {/* Left solver panel */}
      <div className="scm-panel" style={{ position: 'sticky', top: 76 }}>
        <h2 className="section-heading">OR-Tools CP-SAT 求解参数</h2>

        {preselectedPoIds.length > 0 && (
          <Alert
            type="info"
            style={{ marginBottom: 12 }}
            message={`已带入勾选 PO：${preselectedPoIds.length} 行`}
            action={
              <Button size="small" type="link" onClick={onClearPreselection}>
                清空
              </Button>
            }
          />
        )}

        <Space direction="vertical" size={11} style={{ width: '100%' }}>
          <div>
            <div style={{ fontSize: 12, color: 'var(--ink-600)', marginBottom: 4 }}>批次名称</div>
            <Input value={title} onChange={(e) => setTitle(e.target.value)} />
          </div>

          <Space style={{ width: '100%' }}>
            <div style={{ flex: 1 }}>
              <div style={{ fontSize: 12, color: 'var(--ink-600)', marginBottom: 4 }}>站点</div>
              <Select
                value={market}
                onChange={setMarket}
                style={{ width: '100%' }}
                options={[
                  { value: 'US', label: '美国 US' },
                  { value: 'CA', label: '加拿大 CA' },
                ]}
              />
            </div>
            <div style={{ flex: 1 }}>
              <div style={{ fontSize: 12, color: 'var(--ink-600)', marginBottom: 4 }}>工厂隔离</div>
              <Select
                value={factoryCode}
                onChange={setFactoryCode}
                style={{ width: '100%' }}
                options={[
                  { value: 'YC', label: 'YC 悦驰(锂电)' },
                  { value: 'DF', label: 'DF 丹凤(自行)' },
                  { value: 'ALL', label: '全厂分别求解' },
                ]}
              />
            </div>
          </Space>

          <div>
            <div style={{ fontSize: 12, color: 'var(--ink-600)', marginBottom: 4 }}>容量判定模式</div>
            <Segmented
              block
              size="small"
              value={capacityMode}
              onChange={(v) => setCapacityMode(v as 'STD_LOAD_RATIO' | 'BOOKING_CBM')}
              options={[
                { value: 'STD_LOAD_RATIO', label: '满柜系数 (推荐)' },
                { value: 'BOOKING_CBM', label: '纯订舱 CBM' },
              ]}
            />
          </div>

          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12, color: 'var(--ink-600)' }}>
              <span>均衡方案加减量上限</span>
              <span className="num">±{maxDevPct}%</span>
            </div>
            <Slider min={5} max={60} value={maxDevPct} onChange={setMaxDevPct} />
          </div>

          <div>
            <div style={{ fontSize: 12, color: 'var(--ink-600)', marginBottom: 4 }}>船期范围筛选（推荐按半月/月分批精算）</div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6 }}>
              <Input type="date" size="small" value={shipDateFrom} onChange={(e) => setShipDateFrom(e.target.value)} aria-label="船期起" />
              <Input type="date" size="small" value={shipDateTo} onChange={(e) => setShipDateTo(e.target.value)} aria-label="船期止" />
            </div>
          </div>

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 12.5 }}>
            <span>同柜船期窗口（天）</span>
            <InputNumber size="small" min={1} max={60} value={shipWindowDays} onChange={(v) => setShipWindowDays(v || 14)} style={{ width: 78 }} />
          </div>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 12.5 }}>
            <span>先剥离纯品 40HQ 整柜</span>
            <Switch size="small" checked={peelFull} onChange={setPeelFull} />
          </div>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 12.5 }}>
            <span>优先 1.5D 按排整数倍</span>
            <Switch size="small" checked={preferRows} onChange={setPreferRows} />
          </div>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 12.5 }}>
            <span>自动带入未 Settle 存量单</span>
            <Switch size="small" checked={autoIncludeUnsettled} onChange={setAutoIncludeUnsettled} />
          </div>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 12.5 }}>
            <span>均衡方案允许含已 Settle 单</span>
            <Switch size="small" checked={includeSettled} onChange={setIncludeSettled} />
          </div>

          <Divider style={{ margin: '8px 0' }} />

          <div>
            <div style={{ fontSize: 12, color: 'var(--ink-600)', marginBottom: 4 }}>
              <RobotOutlined style={{ marginRight: 4 }} />
              脱敏自然语言调参助手
            </div>
            <Input.TextArea
              rows={2}
              value={nlText}
              onChange={(e) => setNlText(e.target.value)}
              placeholder="例：保BIKMOD不动，Statesboro加量15%，677619099最多100"
            />
            <Button size="small" block style={{ marginTop: 6 }} onClick={handleParseNl}>
              转译为结构化约束
            </Button>
            {nlHint && (
              <div style={{ marginTop: 6, fontSize: 11.5, color: 'var(--ocean-700)', lineHeight: 1.45 }}>
                {nlHint}
              </div>
            )}
          </div>

          <Button type="primary" size="large" block icon={<ThunderboltOutlined />} loading={solving} onClick={handleSolve}>
            生成 3 套最优拼柜方案
          </Button>

          {batches.length > 0 && (
            <>
              <Divider style={{ margin: '8px 0' }} />
              <div>
                <div style={{ fontSize: 12, color: 'var(--ink-600)', marginBottom: 4 }}>历史算柜批次 ({batches.length})</div>
                <Select
                  style={{ width: '100%' }}
                  value={activeBatch?.id}
                  onChange={loadBatchDetail}
                  options={batches.map((b) => ({
                    value: b.id,
                    label: `${b.batch_code} · ${b.status}`,
                  }))}
                />
              </div>
            </>
          )}
        </Space>
      </div>

      {/* Right results workspace */}
      <div>
        {!activeBatch || !activePlan ? (
          <div className="scm-panel" style={{ padding: '72px 24px', textAlign: 'center' }}>
            <Empty
              description={
                <span>
                  两种用法：① 在左侧选定工厂与<b>船期范围</b>（如 2–4 周）直接求解；② 在「收单与异常」勾选指定 PO 后点击「送入智能算柜」
                </span>
              }
            />
          </div>
        ) : (
          <>
            <div
              className="scm-panel"
              style={{
                marginBottom: 14,
                display: 'flex',
                flexWrap: 'wrap',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 10,
              }}
            >
              <div>
                <Space size={8}>
                  <span style={{ fontWeight: 600, fontSize: 15 }} className="num">
                    {activeBatch.batch_code}
                  </span>
                  <Tag color={activeBatch.status === 'FINALIZED' ? 'success' : 'processing'}>{activeBatch.status}</Tag>
                  <Tag>{activeBatch.capacity_mode === 'STD_LOAD_RATIO' ? '满柜系数模式' : '纯订舱 CBM'}</Tag>
                </Space>
                <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 2 }}>{activeBatch.title}</div>
              </div>
              <Space wrap>
                <Button
                  icon={<DownloadOutlined />}
                  href={`/api/v1/containers/plans/${activePlan.id}/export-xlsx`}
                  target="_blank"
                >
                  导出配色算柜表
                </Button>
                <Upload {...returnUploadProps}>
                  <Button icon={<UploadOutlined />}>导入工厂返表</Button>
                </Upload>
                <Button icon={<FileTextOutlined />} onClick={handleOpenLiaison}>
                  彩贴联络函
                </Button>
                <Button
                  type="primary"
                  icon={<CheckOutlined />}
                  loading={confirming}
                  onClick={handleConfirmAndCreateD7}
                >
                  定稿并生成 {activeBatch.market === 'CA' ? 'D9' : 'D7'}
                </Button>
              </Space>
            </div>

            {/* 3 Pareto Strategy Comparison Cards */}
            <div className="strategy-grid">
              {activeBatch.plans.map((p) => (
                <div
                  key={p.id}
                  className={`strategy-card ${p.id === activePlan.id ? 'active' : ''}`}
                  onClick={() => handleSelectPlan(p.id)}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                    <span style={{ fontWeight: 600, fontSize: 13.5 }}>{p.strategy_label}</span>
                    {p.id === activePlan.id && <Tag color="blue">当前</Tag>}
                  </div>
                  <div className="num" style={{ fontSize: 20, fontWeight: 700, color: 'var(--ink-900)' }}>
                    {p.total_containers} 柜
                    <span style={{ fontSize: 12, fontWeight: 400, color: 'var(--ink-600)', marginLeft: 8 }}>
                      {p.count_40hq}×40HQ{p.count_40gp > 0 ? ` + ${p.count_40gp}×40GP` : ''}
                    </span>
                  </div>
                  <div className="num" style={{ fontSize: 12, color: 'var(--ink-600)', marginTop: 6 }}>
                    均满柜 {(p.avg_fill_ratio * 100).toFixed(1)}% · 均方 {p.avg_cbm.toFixed(2)} CBM · 改动 {p.total_qty_delta_pct}%
                  </div>
                  <Space size={4} wrap style={{ marginTop: 8 }}>
                    {p.unassigned_count > 0 && <Tag color="default">尾量暂留 {p.unassigned_count}</Tag>}
                    {p.approval_required_count > 0 && <Tag color="warning">需 Mini 审批 {p.approval_required_count}</Tag>}
                    {p.settled_touched_count > 0 && <Tag color="error">动已 Settle {p.settled_touched_count}</Tag>}
                    {p.unassigned_count === 0 && p.approval_required_count === 0 && p.settled_touched_count === 0 && (
                      <Tag color="success">零风险标记</Tag>
                    )}
                  </Space>
                </div>
              ))}
            </div>

            {activePlan.warnings_json.length > 0 && (
              <Alert
                type="warning"
                showIcon
                style={{ marginBottom: 14 }}
                message="方案提示与风险留痕"
                description={
                  <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
                    {activePlan.warnings_json.map((w, i) => (
                      <li key={i}>{w}</li>
                    ))}
                  </ul>
                }
              />
            )}

            {/* Container unit cards */}
            {activePlan.units.map((u) => (
              <div key={u.id} className="unit-card">
                <div className="unit-card-head">
                  <Space size={10} wrap>
                    <div className="unit-swatch" style={{ background: `#${u.color_hex}` }} />
                    <div>
                      <Space size={6} wrap>
                        <span style={{ fontWeight: 700, fontSize: 14.5 }} className="num">
                          {u.container_label}
                        </span>
                        <Select
                          size="small"
                          value={u.container_type}
                          style={{ width: 82 }}
                          onChange={(val) => handleUnitTypeChange(u.id, val)}
                          options={[
                            { value: '40HQ', label: '40HQ' },
                            { value: '40GP', label: '40GP' },
                          ]}
                        />
                        <Tag color={u.factory_code === 'YC' ? 'cyan' : 'geekblue'}>
                          {u.factory_code} · {u.loading_port} · {u.origin_country}
                        </Tag>
                        {u.is_pure_sku && <Tag color="success">纯品整柜</Tag>}
                        {u.requires_mini_approval && <Tag color="warning">需 Mini 书面 Approval</Tag>}
                        {u.touches_settled_po && <Tag color="error">触及已 Settle（需联络函）</Tag>}
                        {u.needs_po_split && <Tag color="purple">多柜拆 PO 提示</Tag>}
                      </Space>
                      <div style={{ fontSize: 12, color: 'var(--ink-600)', marginTop: 3 }}>
                        {u.destination_summary}
                        {u.planned_ship_date && (
                          <span className="num" style={{ marginLeft: 10, color: 'var(--ink-400)' }}>
                            Ship Date: {u.planned_ship_date}
                          </span>
                        )}
                        {u.flow_instore_date && (
                          <span className="num" style={{ marginLeft: 10, color: 'var(--ink-400)' }}>
                            Flow In-Store(估): {u.flow_instore_date}
                          </span>
                        )}
                      </div>
                    </div>
                  </Space>

                  <ContainerFillBar
                    capacityMode={activePlan.capacity_mode}
                    containerType={u.container_type}
                    fillRatio={u.fill_ratio}
                    totalCbm={u.total_cbm}
                    fillStatus={u.fill_status}
                  />
                </div>

                {u.violations_json.length > 0 && (
                  <Alert
                    type="error"
                    banner
                    message={u.violations_json.join(' ； ')}
                  />
                )}

                <Table
                  size="small"
                  rowKey="id"
                  pagination={false}
                  scroll={{ x: 860 }}
                  dataSource={u.items}
                  columns={[
                    {
                      title: 'PO / Type',
                      width: 148,
                      className: 'num',
                      render: (_, it) => (
                        <Space size={4}>
                          <span>{it.po_nbr}</span>
                          <Tag style={{ margin: 0 }}>{it.po_type}</Tag>
                          {it.is_locked && <Tag color="red" style={{ margin: 0 }}>锁</Tag>}
                          {it.is_settled && <Tag color="gold" style={{ margin: 0 }}>S</Tag>}
                        </Space>
                      ),
                    },
                    {
                      title: 'Item / 车型',
                      width: 225,
                      render: (_, it) => (
                        <div>
                          <div style={{ fontWeight: 500 }}>
                            {it.product_desc}{' '}
                            {it.is_accessory_filler && <Tag color="default">尾缝配件</Tag>}
                          </div>
                          <div className="num" style={{ fontSize: 11, color: 'var(--ink-400)' }}>
                            {it.item_number} · {it.cbm_per_unit} CBM
                            {it.std_load_40hq ? ` · ${it.std_load_40hq}/HQ` : ''}
                            {it.units_per_row ? ` · ${it.units_per_row}/排` : ''}
                          </div>
                        </div>
                      ),
                    },
                    { title: '原数量', dataIndex: 'orig_qty', width: 70, align: 'right', className: 'num' },
                    {
                      title: '建议装柜数',
                      width: 115,
                      render: (_, it) => (
                        <InputNumber
                          size="small"
                          min={0}
                          max={2000}
                          value={it.sh_suggested_qty}
                          style={{ width: 84 }}
                          className="num"
                          onChange={(val) => {
                            if (typeof val === 'number' && val !== it.sh_suggested_qty) {
                              handleAdjustItem(it.id, { sh_suggested_qty: val })
                            }
                          }}
                        />
                      ),
                    },
                    {
                      title: '工厂回填',
                      dataIndex: 'factory_confirmed_qty',
                      width: 78,
                      align: 'right',
                      className: 'num',
                      render: (v: number | null) =>
                        v != null ? <span style={{ color: 'var(--emerald-600)', fontWeight: 600 }}>{v}</span> : '—',
                    },
                    {
                      title: '体积 CBM',
                      width: 82,
                      align: 'right',
                      className: 'num',
                      render: (_, it) => {
                        const q = it.factory_confirmed_qty ?? it.sh_suggested_qty
                        return (q * it.cbm_per_unit).toFixed(2)
                      },
                    },
                    {
                      title: '排装 / 拆单说明',
                      render: (_, it) => (
                        <span style={{ fontSize: 12 }}>
                          {it.packing_note}
                          {it.formula_note && (
                            <Tag color="blue" style={{ marginLeft: 6 }} className="num">
                              {it.formula_note}
                            </Tag>
                          )}
                        </span>
                      ),
                    },
                    {
                      title: '移至货柜',
                      width: 108,
                      render: (_, it) => (
                        <Select
                          size="small"
                          value={it.unit_id}
                          style={{ width: 92 }}
                          onChange={(targetId) => handleAdjustItem(it.id, { target_unit_id: targetId })}
                          options={activePlan.units.map((other) => ({
                            value: other.id,
                            label: other.container_label,
                          }))}
                        />
                      ),
                    },
                  ]}
                />

                <div className="unit-packing-bar">
                  <span>排布汇总：{u.packing_summary}</span>
                  <span className="num" style={{ fontWeight: 600 }}>
                    共 {u.total_qty} 件 · {u.total_cbm.toFixed(2)} CBM
                  </span>
                </div>
              </div>
            ))}

            {activePlan.unassigned_json.length > 0 && (
              <div className="scm-panel">
                <h3 className="section-heading">暂留未排柜尾量（{activePlan.unassigned_json.length} 行）</h3>
                <Table
                  size="small"
                  rowKey={(r, i) => `${r.po_nbr}-${r.item_number}-${i}`}
                  pagination={false}
                  dataSource={activePlan.unassigned_json}
                  columns={[
                    { title: 'PO Nbr', dataIndex: 'po_nbr', width: 140, className: 'num' },
                    { title: 'Item', dataIndex: 'item_number', width: 120, className: 'num' },
                    { title: '目的港', dataIndex: 'destination', width: 180 },
                    { title: '数量', dataIndex: 'orig_qty', width: 80, className: 'num' },
                    { title: '未排原因', dataIndex: 'reason' },
                  ]}
                />
              </div>
            )}
          </>
        )}
      </div>

      <Modal
        title="工厂彩贴变更工作联络函（草稿）"
        open={liaisonText !== null}
        width={680}
        onCancel={() => setLiaisonText(null)}
        footer={[
          <Button key="c" onClick={() => setLiaisonText(null)}>
            关闭
          </Button>,
          <Button
            key="cp"
            type="primary"
            icon={<CopyOutlined />}
            onClick={() => {
              if (liaisonText) navigator.clipboard.writeText(liaisonText)
              message.success('已复制联络函草稿')
            }}
          >
            复制全文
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
          {liaisonText}
        </pre>
      </Modal>

      <Modal
        title="工厂返表回写与胀箱校准观测"
        open={calibrationRows !== null}
        onCancel={() => setCalibrationRows(null)}
        footer={[
          <Button key="ok" type="primary" onClick={() => setCalibrationRows(null)}>
            确认
          </Button>,
        ]}
      >
        <p style={{ fontSize: 12.5, color: 'var(--ink-600)' }}>
          以下为根据工厂确认装柜数反推的满柜系数与建议胀箱系数（`1 / fill_ratio`），可在「主数据 → SKU 装柜」按需微调：
        </p>
        <Table
          size="small"
          rowKey="container_label"
          pagination={false}
          dataSource={calibrationRows ?? []}
          columns={[
            { title: '柜号', dataIndex: 'container_label', className: 'num' },
            { title: '确认体积 (CBM)', dataIndex: 'total_cbm_confirmed', className: 'num' },
            { title: '确认满柜系数', dataIndex: 'fill_ratio_confirmed', className: 'num' },
            { title: '观测胀箱参考', dataIndex: 'observed_swelling_hint', className: 'num' },
          ]}
        />
      </Modal>
    </div>
  )
}
