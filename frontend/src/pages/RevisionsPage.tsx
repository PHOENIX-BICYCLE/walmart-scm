import { useCallback, useEffect, useState } from 'react'
import {
  Alert,
  Button,
  Drawer,
  Empty,
  Input,
  Modal,
  Select,
  Space,
  Steps,
  Table,
  Tag,
  message,
} from 'antd'
import { CopyOutlined, DownloadOutlined, HistoryOutlined, MailOutlined } from '@ant-design/icons'
import { api, extractErrorMessage } from '../api/client'
import type { RevisionBatch } from '../api/client'

interface Dropdowns {
  revised_fields: string[]
  revision_reasons: string[]
  rvsn_comment_texts: string[]
}

export function RevisionsPage({ onDataChanged }: { onDataChanged: () => void }) {
  const [batches, setBatches] = useState<RevisionBatch[]>([])
  const [activeId, setActiveId] = useState<number | null>(null)
  const [dropdowns, setDropdowns] = useState<Dropdowns>({
    revised_fields: [],
    revision_reasons: [],
    rvsn_comment_texts: [],
  })
  const [emailModal, setEmailModal] = useState<{ subject: string; body: string; engine?: string } | null>(null)
  const [auditOpen, setAuditOpen] = useState(false)
  const [auditLogs, setAuditLogs] = useState<
    Array<{ id: number; entity_type: string; entity_id: string; action: string; detail_json: Record<string, unknown>; created_at?: string }>
  >([])

  const fetchAll = useCallback(async () => {
    try {
      const [bRes, dRes] = await Promise.all([
        api.get<RevisionBatch[]>('/revisions'),
        api.get<Dropdowns>('/revisions/dropdowns'),
      ])
      setBatches(bRes.data)
      setDropdowns(dRes.data)
      setActiveId((cur) => cur ?? bRes.data[0]?.id ?? null)
    } catch (err) {
      message.error(extractErrorMessage(err, '加载修订批次失败'))
    }
  }, [])

  useEffect(() => {
    fetchAll()
  }, [fetchAll])

  const active = batches.find((b) => b.id === activeId)

  const replaceBatch = (updated: RevisionBatch) => {
    setBatches((prev) => prev.map((b) => (b.id === updated.id ? updated : b)))
    onDataChanged()
  }

  const patchItem = async (itemId: number, patch: Record<string, string>) => {
    try {
      const res = await api.patch<RevisionBatch>(`/revisions/items/${itemId}`, patch)
      replaceBatch(res.data)
    } catch (err) {
      message.error(extractErrorMessage(err))
    }
  }

  const transition = async (action: string) => {
    if (!active) return
    try {
      const res = await api.post<RevisionBatch>(`/revisions/${active.id}/transition`, { action })
      replaceBatch(res.data)
      message.success('审批阶段已推进')
    } catch (err) {
      message.error(extractErrorMessage(err))
    }
  }

  const openEmail = async (followUp = false) => {
    if (!active) return
    try {
      const res = await api.post<{ subject: string; body: string; engine: string }>(
        `/revisions/${active.id}/draft-email`,
        null,
        { params: { follow_up: followUp } },
      )
      setEmailModal(res.data)
    } catch (err) {
      message.error(extractErrorMessage(err))
    }
  }

  const openAudit = async () => {
    setAuditOpen(true)
    const res = await api.get('/revisions/audit-logs')
    setAuditLogs(res.data)
  }

  const currentStep = (b: RevisionBatch): number => {
    if (b.revlog_stage_status === 'REVLOG_APPROVED') return 4
    if (b.revlog_stage_status === 'REVLOG_SUBMITTED') return 3
    if (b.email_stage_status === 'BUYER_APPROVED') return 2
    if (b.email_stage_status === 'EMAIL_SENT') return 1
    return 0
  }

  return (
    <div className="revisions-grid">
      <div className="scm-panel">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
          <h2 className="section-heading" style={{ margin: 0 }}>
            D7 / D9 批次 ({batches.length})
          </h2>
          <Button size="small" icon={<HistoryOutlined />} onClick={openAudit}>
            审计日志
          </Button>
        </div>
        {batches.length === 0 ? (
          <Empty description="暂无修订批次" />
        ) : (
          batches.map((b) => (
            <div
              key={b.id}
              className={`rev-list-item ${b.id === active?.id ? 'active' : ''}`}
              onClick={() => setActiveId(b.id)}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <span style={{ fontWeight: 600, fontSize: 13 }} className="num">
                  {b.batch_code}
                </span>
                <Tag color="blue">{b.form_type}</Tag>
              </div>
              <div style={{ fontSize: 12, color: 'var(--ink-600)', margin: '4px 0 6px' }}>{b.title}</div>
              <Space size={4} wrap>
                <Tag color={b.email_stage_status === 'BUYER_APPROVED' ? 'success' : b.email_stage_status === 'REJECTED' ? 'error' : 'default'}>
                  邮件: {b.email_stage_status}
                </Tag>
                <Tag color={b.revlog_stage_status === 'REVLOG_APPROVED' ? 'success' : b.revlog_stage_status === 'REVLOG_SUBMITTED' ? 'processing' : 'default'}>
                  RevLog: {b.revlog_stage_status}
                </Tag>
              </Space>
            </div>
          ))
        )}
      </div>

      <div className="scm-panel">
        {!active ? (
          <Empty description="请先在「智能算柜工作台」定稿生成 D7/D9，或在「收单与异常」勾选 CN 产地错配发起取消重下" style={{ padding: '64px 0' }} />
        ) : (
          <>
            <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', gap: 10, marginBottom: 16 }}>
              <div>
                <Space>
                  <span style={{ fontWeight: 700, fontSize: 15.5 }} className="num">
                    {active.batch_code}
                  </span>
                  <Tag color="blue">{active.market} · {active.form_type}</Tag>
                </Space>
                <div style={{ fontSize: 12.5, color: 'var(--ink-600)', marginTop: 2 }}>{active.title}</div>
              </div>
              <Space wrap>
                <Button icon={<MailOutlined />} onClick={() => openEmail(false)}>
                  英文审批邮件
                </Button>
                <Button onClick={() => openEmail(true)}>催办 Follow-up</Button>
                <Button type="primary" icon={<DownloadOutlined />} href={`/api/v1/revisions/${active.id}/export-xlsx`} target="_blank">
                  导出官方结构 {active.form_type} Excel
                </Button>
              </Space>
            </div>

            <Steps
              size="small"
              current={currentStep(active)}
              status={active.email_stage_status === 'REJECTED' ? 'error' : 'process'}
              style={{ marginBottom: 14 }}
              items={[
                { title: '草稿校验', description: `${active.items.length} 行` },
                { title: '已发 D7/D9 邮件', description: active.email_reviewer },
                { title: '买手邮件已批', description: '准备提系统' },
                { title: '已提 Revision Log', description: active.revlog_reviewer },
                { title: '终审通过', description: 'PO 已更新' },
              ]}
            />

            {active.email_stage_status === 'BUYER_APPROVED' && active.revlog_stage_status === 'NOT_STARTED' && (
              <Alert
                type="warning"
                showIcon
                style={{ marginBottom: 12 }}
                message={`防漏提提醒：阶段一邮件已获批，请尽快登录 Retail Link 提交 Revision Log（终审：${active.revlog_reviewer}）并在下方推进状态。`}
              />
            )}

            <Space wrap style={{ marginBottom: 14 }}>
              {active.email_stage_status === 'DRAFT' && (
                <Button type="primary" onClick={() => transition('SEND_EMAIL')}>
                  标记已发送邮件给买手
                </Button>
              )}
              {active.email_stage_status === 'EMAIL_SENT' && (
                <>
                  <Button type="primary" onClick={() => transition('BUYER_APPROVE')}>
                    阶段一：买手邮件批准
                  </Button>
                  <Button danger onClick={() => transition('BUYER_REJECT')}>
                    买手驳回（退回改柜）
                  </Button>
                </>
              )}
              {active.email_stage_status === 'BUYER_APPROVED' && active.revlog_stage_status === 'NOT_STARTED' && (
                <Button type="primary" onClick={() => transition('SUBMIT_REVLOG')}>
                  阶段二：已提交 Retail Link Revision Log
                </Button>
              )}
              {active.revlog_stage_status === 'REVLOG_SUBMITTED' && (
                <Button type="primary" onClick={() => transition('REVLOG_APPROVE')}>
                  阶段二：Revision Log 终审通过（回写 PO）
                </Button>
              )}
              {active.email_stage_status === 'REJECTED' && (
                <Button onClick={() => transition('REOPEN')}>重新打开为草稿</Button>
              )}
            </Space>

            <Table
              size="small"
              rowKey="id"
              scroll={{ x: 1240 }}
              pagination={false}
              dataSource={active.items}
              columns={[
                { title: 'PO Nbr', dataIndex: 'po_nbr', width: 128, className: 'num' },
                { title: 'Type', dataIndex: 'po_type', width: 58, className: 'num' },
                { title: 'Item', dataIndex: 'item_number', width: 108, className: 'num' },
                { title: '目的港', dataIndex: 'destination', width: 155, ellipsis: true },
                { title: '原量', dataIndex: 'po_qty_carton', width: 64, align: 'right', className: 'num' },
                {
                  title: 'Revised Field',
                  width: 175,
                  render: (_, it) => (
                    <Select
                      size="small"
                      style={{ width: 162 }}
                      value={it.revised_field}
                      onChange={(v) => patchItem(it.id, { revised_field: v })}
                      options={dropdowns.revised_fields.map((f) => ({ value: f, label: f }))}
                    />
                  ),
                },
                {
                  title: 'New Value',
                  width: 118,
                  render: (_, it) => (
                    <Input
                      size="small"
                      defaultValue={it.new_value}
                      className="num"
                      onBlur={(e) => {
                        if (e.target.value !== it.new_value) patchItem(it.id, { new_value: e.target.value })
                      }}
                    />
                  ),
                },
                {
                  title: 'Delta',
                  dataIndex: 'qty_delta',
                  width: 68,
                  align: 'right',
                  className: 'num',
                  render: (v: number | null) =>
                    v == null ? '—' : <span style={{ color: v >= 0 ? 'var(--emerald-600)' : 'var(--crimson-600)' }}>{v > 0 ? `+${v}` : v}</span>,
                },
                {
                  title: 'Rvsn Comment Text (41条官方下拉)',
                  width: 280,
                  render: (_, it) => (
                    <Select
                      size="small"
                      showSearch
                      style={{ width: 268 }}
                      value={it.rvsn_comment_text}
                      onChange={(v) => patchItem(it.id, { rvsn_comment_text: v })}
                      options={dropdowns.rvsn_comment_texts.map((c) => ({ value: c, label: c }))}
                    />
                  ),
                },
                {
                  title: 'Supplier Remark',
                  width: 200,
                  render: (_, it) => (
                    <Input
                      size="small"
                      defaultValue={it.supplier_remark}
                      onBlur={(e) => {
                        if (e.target.value !== it.supplier_remark) patchItem(it.id, { supplier_remark: e.target.value })
                      }}
                    />
                  ),
                },
              ]}
            />
          </>
        )}
      </div>

      <Modal
        title="英文审批邮件草稿（已过脱敏网关 · 人工审核后发送）"
        open={emailModal !== null}
        width={680}
        onCancel={() => setEmailModal(null)}
        footer={[
          <Button key="c" onClick={() => setEmailModal(null)}>
            关闭
          </Button>,
          <Button
            key="cp"
            type="primary"
            icon={<CopyOutlined />}
            onClick={() => {
              if (emailModal) navigator.clipboard.writeText(`Subject: ${emailModal.subject}\n\n${emailModal.body}`)
              message.success('已复制主题与正文')
            }}
          >
            复制邮件内容
          </Button>,
        ]}
      >
        <div style={{ marginBottom: 10 }}>
          <div style={{ fontSize: 12, color: 'var(--ink-400)' }}>Subject</div>
          <Input readOnly value={emailModal?.subject} />
        </div>
        <Input.TextArea readOnly rows={14} value={emailModal?.body} />
      </Modal>

      <Drawer title="全链路审计留痕（最近 80 条）" width={720} open={auditOpen} onClose={() => setAuditOpen(false)}>
        <Table
          size="small"
          rowKey="id"
          pagination={{ pageSize: 20 }}
          dataSource={auditLogs}
          columns={[
            { title: '类型', dataIndex: 'entity_type', width: 130, render: (v: string) => <Tag>{v}</Tag> },
            { title: '对象 ID', dataIndex: 'entity_id', width: 170, className: 'num' },
            { title: '操作', dataIndex: 'action', width: 145 },
            {
              title: '详情',
              dataIndex: 'detail_json',
              ellipsis: true,
              render: (v: Record<string, unknown>) => JSON.stringify(v),
            },
          ]}
        />
      </Drawer>
    </div>
  )
}
