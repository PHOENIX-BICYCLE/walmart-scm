import { useCallback, useEffect, useState } from 'react'
import {
  Alert,
  Button,
  Drawer,
  Form,
  Input,
  InputNumber,
  Modal,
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
import { PlusOutlined, UploadOutlined } from '@ant-design/icons'
import { api, extractErrorMessage } from '../api/client'
import type { PortPairRule, PortWarehouse, Sku, SystemRule } from '../api/client'

export function MasterDataPage({ onDataChanged }: { onDataChanged: () => void }) {
  const [skus, setSkus] = useState<Sku[]>([])
  const [ports, setPorts] = useState<PortWarehouse[]>([])
  const [pairRules, setPairRules] = useState<PortPairRule[]>([])
  const [sysRules, setSysRules] = useState<SystemRule[]>([])
  const [loading, setLoading] = useState(false)
  const [importing, setImporting] = useState(false)

  const [skuDrawerOpen, setSkuDrawerOpen] = useState(false)
  const [editingSku, setEditingSku] = useState<Sku | null>(null)
  const [skuForm] = Form.useForm()

  const [mapModalSku, setMapModalSku] = useState<Sku | null>(null)
  const [mapForm] = Form.useForm()

  const fetchAll = useCallback(async () => {
    setLoading(true)
    try {
      const [sRes, pRes, prRes, srRes] = await Promise.all([
        api.get<Sku[]>('/mdm/skus'),
        api.get<PortWarehouse[]>('/mdm/ports'),
        api.get<PortPairRule[]>('/mdm/port-pair-rules'),
        api.get<SystemRule[]>('/mdm/system-rules'),
      ])
      setSkus(sRes.data)
      setPorts(pRes.data)
      setPairRules(prRes.data)
      setSysRules(srRes.data)
    } catch (err) {
      message.error(extractErrorMessage(err, '加载主数据失败'))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    fetchAll()
  }, [fetchAll])

  const wmQuoteUpload: UploadProps = {
    accept: '.xlsx',
    showUploadList: false,
    customRequest: async ({ file }) => {
      const form = new FormData()
      form.append('file', file as File)
      setImporting(true)
      try {
        const res = await api.post('/mdm/skus/import-wm-quote', form)
        message.success(
          `导入完成：新增 ${res.data.sku_created} SKU，更新 ${res.data.sku_updated}，Item 映射 ${res.data.mappings_upserted} 条（已自动跳过价格列）`,
        )
        await fetchAll()
        onDataChanged()
      } catch (err) {
        message.error(extractErrorMessage(err))
      } finally {
        setImporting(false)
      }
    },
  }

  const openSkuForm = (sku: Sku | null) => {
    setEditingSku(sku)
    if (sku) {
      skuForm.setFieldsValue(sku)
    } else {
      skuForm.resetFields()
      skuForm.setFieldsValue({
        category: 'PEDAL',
        factory_code: 'DF',
        default_loading_port: 'SHANGHAI',
        channel_attr: 'OMNI',
        season: 'SS26',
        lead_time_days: 60,
        vnpk_qty: 1,
        cbm_booking: 0.25,
        swelling_factor: 1.0,
        is_new_item: false,
        allow_top_fill: false,
        is_accessory_filler: false,
      })
    }
    setSkuDrawerOpen(true)
  }

  const saveSku = async () => {
    const vals = await skuForm.validateFields()
    try {
      if (editingSku) {
        await api.put(`/mdm/skus/${editingSku.id}`, vals)
      } else {
        await api.post('/mdm/skus', vals)
      }
      message.success('SKU 已保存')
      setSkuDrawerOpen(false)
      await fetchAll()
      onDataChanged()
    } catch (err) {
      message.error(extractErrorMessage(err))
    }
  }

  const saveMapping = async () => {
    if (!mapModalSku) return
    const vals = await mapForm.validateFields()
    try {
      await api.post(`/mdm/skus/${mapModalSku.id}/mappings`, vals)
      message.success('Item 映射已保存')
      setMapModalSku(null)
      await fetchAll()
    } catch (err) {
      message.error(extractErrorMessage(err))
    }
  }

  const togglePair = async (rule: PortPairRule, field: 'allow_ebike' | 'allow_pedal' | 'need_mini_approval', val: boolean) => {
    try {
      await api.patch(`/mdm/port-pair-rules/${rule.id}`, { [field]: val })
      setPairRules((prev) => prev.map((r) => (r.id === rule.id ? { ...r, [field]: val } : r)))
      onDataChanged()
    } catch (err) {
      message.error(extractErrorMessage(err))
    }
  }

  const updateSysRule = async (ruleKey: string, value_json: unknown) => {
    try {
      await api.patch(`/mdm/system-rules/${ruleKey}`, { value_json })
      message.success('业务规则已更新并即时生效')
      await fetchAll()
      onDataChanged()
    } catch (err) {
      message.error(extractErrorMessage(err))
    }
  }

  const sopRules = sysRules.filter((r) => r.category === 'SOP_CONFLICT')
  const otherRules = sysRules.filter((r) => r.category !== 'SOP_CONFLICT')
  const allMappings = skus.flatMap((s) =>
    s.item_mappings.map((m) => ({ ...m, vendor_stock_nbr: s.vendor_stock_nbr, product_desc: s.product_desc })),
  )

  return (
    <div className="scm-panel">
      <Tabs
        items={[
          {
            key: 'rules',
            label: 'SOP 冲突与系统规则',
            children: (
              <>
                <Alert
                  type="info"
                  showIcon
                  style={{ marginBottom: 14 }}
                  message="3 条已按保守默认初始化的 SOP 冲突规则（随时可在此切换，无需改代码发版）"
                  description="切换「自行车允许同港 40+43 合拼」或「锂电 Midwest Flow × Elwood Storage 需审批」时，系统会自动同步更新跨港配对规则矩阵。"
                />
                {sopRules.map((r) => (
                  <div
                    key={r.rule_key}
                    className="sop-rule-banner"
                    style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 16 }}
                  >
                    <div>
                      <div style={{ fontWeight: 600, fontSize: 13.5 }}>{r.label}</div>
                      <div style={{ fontSize: 12, color: 'var(--ink-600)', marginTop: 3 }}>{r.description}</div>
                    </div>
                    {typeof r.value_json === 'boolean' ? (
                      <Switch checked={r.value_json} onChange={(v) => updateSysRule(r.rule_key, v)} />
                    ) : (
                      <Select
                        style={{ width: 232, flexShrink: 0 }}
                        value={Number(r.value_json)}
                        onChange={(v) => updateSysRule(r.rule_key, v)}
                        options={[
                          { value: 3, label: '+3 天（MAAP 保守默认）' },
                          { value: 0, label: '0 天（同柜统一 Ship Date）' },
                        ]}
                      />
                    )}
                  </div>
                ))}

                <h3 className="section-heading" style={{ marginTop: 18 }}>
                  算柜、锁单、分类与 SLA 规则表
                </h3>
                <Table
                  size="small"
                  rowKey="rule_key"
                  pagination={false}
                  scroll={{ x: 760 }}
                  dataSource={otherRules}
                  columns={[
                    { title: '分类', dataIndex: 'category', width: 112, render: (v: string) => <Tag>{v}</Tag> },
                    { title: '规则名称', dataIndex: 'label', width: 215 },
                    {
                      title: '当前配置',
                      dataIndex: 'value_json',
                      width: 225,
                      className: 'num',
                      render: (v: unknown, r) =>
                        r.rule_key === 'default_capacity_mode' ? (
                          <Select
                            size="small"
                            style={{ width: 205 }}
                            value={String(v)}
                            onChange={(nv) => updateSysRule(r.rule_key, nv)}
                            options={[
                              { value: 'STD_LOAD_RATIO', label: 'STD_LOAD_RATIO (满柜系数)' },
                              { value: 'BOOKING_CBM', label: 'BOOKING_CBM (纯订舱 CBM)' },
                            ]}
                          />
                        ) : (
                          <code style={{ fontSize: 11, wordBreak: 'break-all', whiteSpace: 'pre-wrap' }}>{JSON.stringify(v)}</code>
                        ),
                    },
                    { title: '说明', dataIndex: 'description' },
                  ]}
                />
              </>
            ),
          },
          {
            key: 'pairs',
            label: `跨港配对矩阵 (${pairRules.length})`,
            children: (
              <Table
                size="small"
                rowKey="id"
                pagination={false}
                dataSource={pairRules}
                columns={[
                  { title: '站点', dataIndex: 'market', width: 65 },
                  { title: '类型', dataIndex: 'rule_type', width: 165, render: (v: string) => <Tag>{v}</Tag> },
                  { title: '港口 A', dataIndex: 'port_code_a', width: 145, className: 'num' },
                  { title: '港口 B', dataIndex: 'port_code_b', width: 145, className: 'num' },
                  {
                    title: '锂电 (YC) 可拼',
                    width: 115,
                    render: (_, r) => <Switch size="small" checked={r.allow_ebike} onChange={(v) => togglePair(r, 'allow_ebike', v)} />,
                  },
                  {
                    title: '自行车 (DF) 可拼',
                    width: 125,
                    render: (_, r) => <Switch size="small" checked={r.allow_pedal} onChange={(v) => togglePair(r, 'allow_pedal', v)} />,
                  },
                  {
                    title: '需 Mini 审批',
                    width: 115,
                    render: (_, r) => (
                      <Switch size="small" checked={r.need_mini_approval} onChange={(v) => togglePair(r, 'need_mini_approval', v)} />
                    ),
                  },
                  { title: '说明', dataIndex: 'notes' },
                ]}
              />
            ),
          },
          {
            key: 'skus',
            label: `SKU 装柜主数据 (${skus.length})`,
            children: (
              <>
                <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 12, flexWrap: 'wrap', gap: 10 }}>
                  <span style={{ fontSize: 12.5, color: 'var(--ink-600)' }}>
                    导入 `WM quote basic information.xlsx` 时自动兼容 `自行车loding information` 拼写与 16,384 空尾列，且**自动忽略价格/成本列**。
                  </span>
                  <Space>
                    <Upload {...wmQuoteUpload}>
                      <Button icon={<UploadOutlined />} loading={importing}>
                        导入 WM quote 表（脱敏）
                      </Button>
                    </Upload>
                    <Button type="primary" icon={<PlusOutlined />} onClick={() => openSkuForm(null)}>
                      新增 SKU
                    </Button>
                  </Space>
                </div>
                <Table
                  size="small"
                  rowKey="id"
                  loading={loading}
                  scroll={{ x: 1160 }}
                  dataSource={skus}
                  columns={[
                    { title: '款号 (Vendor Stk)', dataIndex: 'vendor_stock_nbr', width: 155, className: 'num' },
                    { title: '车型描述', dataIndex: 'product_desc', width: 210, ellipsis: true },
                    {
                      title: '工厂 / POL',
                      width: 125,
                      render: (_, r) => (
                        <Space size={4}>
                          <Tag color={r.factory_code === 'YC' ? 'cyan' : 'geekblue'}>{r.factory_code}</Tag>
                          <span>{r.default_loading_port}</span>
                        </Space>
                      ),
                    },
                    { title: '渠道 / 季', width: 115, render: (_, r) => `${r.channel_attr} · ${r.season}` },
                    { title: '订舱 CBM', dataIndex: 'cbm_booking', width: 92, align: 'right', className: 'num' },
                    { title: '40HQ/40GP', width: 100, align: 'right', className: 'num', render: (_, r) => `${r.std_load_40hq ?? '—'} / ${r.std_load_40gp ?? '—'}` },
                    { title: '每排台数', dataIndex: 'units_per_row', width: 82, align: 'right', className: 'num', render: (v) => v ?? '—' },
                    { title: '胀箱系数', dataIndex: 'swelling_factor', width: 82, align: 'right', className: 'num' },
                    { title: '物料上限', dataIndex: 'max_avail_qty', width: 82, align: 'right', className: 'num', render: (v) => v ?? '不限' },
                    {
                      title: 'Item 映射',
                      width: 125,
                      render: (_, r) => (
                        <Button
                          size="small"
                          type="link"
                          onClick={() => {
                            setMapModalSku(r)
                            mapForm.resetFields()
                            mapForm.setFieldsValue({ market: 'US', origin_country: 'ID', is_active_valid: true })
                          }}
                        >
                          {r.item_mappings.length} 个 · +绑定
                        </Button>
                      ),
                    },
                    {
                      title: '操作',
                      width: 68,
                      render: (_, r) => (
                        <Button size="small" type="link" onClick={() => openSkuForm(r)}>
                          编辑
                        </Button>
                      ),
                    },
                  ]}
                />
              </>
            ),
          },
          {
            key: 'mappings',
            label: `CN/ID/KH 产地 Item 映射 (${allMappings.length})`,
            children: (
              <Table
                size="small"
                rowKey="id"
                dataSource={allMappings}
                columns={[
                  { title: '站点', dataIndex: 'market', width: 68 },
                  { title: 'Item Number', dataIndex: 'item_number', width: 130, className: 'num' },
                  { title: '原产地', dataIndex: 'origin_country', width: 88, render: (v: string) => <Tag color={v === 'CN' ? 'error' : 'green'}>{v}</Tag> },
                  {
                    title: '状态',
                    dataIndex: 'is_active_valid',
                    width: 110,
                    render: (v: boolean) => (v ? <Tag color="success">有效可下单</Tag> : <Tag color="error">停用/拦截</Tag>),
                  },
                  { title: '应替换为新 Item', dataIndex: 'replaced_by_item_number', width: 140, className: 'num', render: (v) => v || '—' },
                  { title: '关联款号', dataIndex: 'vendor_stock_nbr', width: 160, className: 'num' },
                  { title: '车型描述', dataIndex: 'product_desc' },
                ]}
              />
            ),
          },
          {
            key: 'ports',
            label: `港口仓库目录 (${ports.length})`,
            children: (
              <Table
                size="small"
                rowKey="id"
                pagination={false}
                dataSource={ports}
                columns={[
                  { title: '站点', dataIndex: 'market', width: 65 },
                  { title: 'Whse / IDC#', dataIndex: 'whse_nbr', width: 105, className: 'num' },
                  { title: 'PO Type', dataIndex: 'po_type', width: 82, className: 'num' },
                  { title: '模式', dataIndex: 'channel_mode', width: 95, render: (v: string) => <Tag color={v === 'FLOW' ? 'cyan' : 'blue'}>{v}</Tag> },
                  { title: '标准编码', dataIndex: 'port_code', width: 145, className: 'num' },
                  { title: '仓库名称', dataIndex: 'port_name', width: 200 },
                  { title: '所属港群', dataIndex: 'port_group', width: 115 },
                  { title: '参考海运偏移(天)', dataIndex: 'default_transit_days', width: 130, align: 'right', className: 'num' },
                ]}
              />
            ),
          },
        ]}
      />

      <Drawer
        title={editingSku ? `编辑 SKU · ${editingSku.vendor_stock_nbr}` : '新增 SKU 装柜主数据'}
        width={480}
        open={skuDrawerOpen}
        onClose={() => setSkuDrawerOpen(false)}
        extra={
          <Button type="primary" onClick={saveSku}>
            保存
          </Button>
        }
      >
        <Form form={skuForm} layout="vertical" size="small">
          <Form.Item name="vendor_stock_nbr" label="款号 (Vendor Stock Nbr)" rules={[{ required: true }]}>
            <Input disabled={!!editingSku} />
          </Form.Item>
          <Form.Item name="product_desc" label="产品描述" rules={[{ required: true }]}>
            <Input />
          </Form.Item>
          <Space style={{ width: '100%' }}>
            <Form.Item name="category" label="品类">
              <Select style={{ width: 130 }} options={['PEDAL', 'EBIKE', 'ACCESSORY', 'TRAILER'].map((v) => ({ value: v, label: v }))} />
            </Form.Item>
            <Form.Item name="factory_code" label="工厂">
              <Select style={{ width: 130 }} options={[{ value: 'DF', label: 'DF 丹凤' }, { value: 'YC', label: 'YC 悦驰' }]} />
            </Form.Item>
            <Form.Item name="default_loading_port" label="起运港 POL">
              <Input style={{ width: 130 }} />
            </Form.Item>
          </Space>
          <Space style={{ width: '100%' }}>
            <Form.Item name="channel_attr" label="渠道属性">
              <Select style={{ width: 130 }} options={['OMNI', 'STORE', 'DOTCOM'].map((v) => ({ value: v, label: v }))} />
            </Form.Item>
            <Form.Item name="season" label="季度">
              <Input style={{ width: 130 }} />
            </Form.Item>
            <Form.Item name="lead_time_days" label="交期红线(天)">
              <InputNumber style={{ width: 130 }} />
            </Form.Item>
          </Space>
          <Space style={{ width: '100%' }}>
            <Form.Item name="cbm_booking" label="订舱 CBM/item" rules={[{ required: true }]}>
              <InputNumber step={0.001} style={{ width: 130 }} />
            </Form.Item>
            <Form.Item name="std_load_40hq" label="40HQ 标准装柜量">
              <InputNumber style={{ width: 130 }} />
            </Form.Item>
            <Form.Item name="std_load_40gp" label="40GP 标准装柜量">
              <InputNumber style={{ width: 130 }} />
            </Form.Item>
          </Space>
          <Space style={{ width: '100%' }}>
            <Form.Item name="units_per_row" label="每排台数 (1.5D)">
              <InputNumber style={{ width: 130 }} />
            </Form.Item>
            <Form.Item name="swelling_factor" label="胀箱校准系数">
              <InputNumber step={0.01} style={{ width: 130 }} />
            </Form.Item>
            <Form.Item name="max_avail_qty" label="物料可用上限">
              <InputNumber style={{ width: 130 }} />
            </Form.Item>
          </Space>
          <Space size={24}>
            <Form.Item name="is_new_item" label="新品 (触发首批校验)" valuePropName="checked">
              <Switch />
            </Form.Item>
            <Form.Item name="is_accessory_filler" label="小配件尾缝填充件" valuePropName="checked">
              <Switch />
            </Form.Item>
          </Space>
        </Form>
      </Drawer>

      <Modal
        title={`绑定沃尔玛 Item Number · ${mapModalSku?.vendor_stock_nbr ?? ''}`}
        open={mapModalSku !== null}
        onCancel={() => setMapModalSku(null)}
        onOk={saveMapping}
      >
        <Form form={mapForm} layout="vertical" size="small">
          <Form.Item name="market" label="站点">
            <Select options={[{ value: 'US', label: 'US' }, { value: 'CA', label: 'CA' }]} />
          </Form.Item>
          <Form.Item name="item_number" label="Item Number" rules={[{ required: true }]}>
            <Input />
          </Form.Item>
          <Form.Item name="origin_country" label="原产地 (CoO)">
            <Select options={[{ value: 'ID', label: 'ID 印尼' }, { value: 'CN', label: 'CN 中国' }, { value: 'KH', label: 'KH 柬埔寨' }]} />
          </Form.Item>
          <Form.Item name="is_active_valid" label="是否有效（关闭后收单将自动阻断下厂）" valuePropName="checked">
            <Switch />
          </Form.Item>
          <Form.Item name="replaced_by_item_number" label="替代的新 Item Number（旧 CN 号必填）">
            <Input placeholder="例如 677619101" />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  )
}
