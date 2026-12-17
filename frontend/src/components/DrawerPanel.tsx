import React, { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  Bell,
  Box,
  CheckCircle2,
  Compass,
  Loader2,
  Package,
  RefreshCw,
  Search,
  Send,
  Sparkles,
  Table2,
  X,
  type LucideIcon,
} from 'lucide-react';
import { getCoreEvents, getCoreRisks, getCoreTower } from '../api';
import type {
  DecisionCardTable,
  DrawerTab,
  EventItem,
  Obj,
  PackingBlock,
  PackingOption,
  RiskItem,
  Role,
  TowerRow,
} from '../types';
import { formatBatchStatus, ROLE_MAP } from '../types';

export type DrawerStore = {
  detail?: {
    title?: string;
    table?: DecisionCardTable;
  };
  packing?: {
    batch_id?: number;
    options?: PackingOption[];
    selected_index?: number;
  };
  tower?: {
    rows?: TowerRow[];
    risks?: RiskItem[];
  };
  feishu?: {
    events?: EventItem[];
  };
};

interface DrawerPanelProps {
  open: boolean;
  activeTab: DrawerTab;
  store: DrawerStore;
  role: Role;
  onClose: () => void;
  onSelectTab: (tab: DrawerTab) => void;
  onAskAi: (prompt: string) => void;
  onUpdateStore: (patch: Partial<DrawerStore>) => void;
}

const DEFAULT_BLOCK_COLORS = [
  '#3370FF',
  '#0D9488',
  '#7C3AED',
  '#D97706',
  '#0891B2',
  '#2563EB',
  '#059669',
  '#6366F1',
];

function formatEventAction(action: string): string {
  const map: Record<string, string> = {
    plan: '发起排柜规划',
    submit: '提交锁单审批',
    lock: '审批锁单（LOCKED）',
    request: '发起改单申请',
    unlock: '审批解锁（UNLOCKED）',
    relock: '审批重锁（RELOCKED）',
    edit: '修改批次数量',
    feedback: '工厂实装回填',
    inspection: '验货一录联三表',
    inspect: '验货一录联三表',
    risk_decide: '风险处置拍板',
    decision: '风险处置拍板',
    decide: '风险处置拍板',
  };
  return map[action] || action;
}

function getFillTone(fillRate?: number, status?: string): 'good' | 'warn' | 'danger' {
  const s = (status || '').toLowerCase();
  if (s.includes('over') || s.includes('red') || (fillRate !== undefined && fillRate > 1)) {
    return 'danger';
  }
  if (s.includes('warn') || s.includes('amber') || (fillRate !== undefined && fillRate < 0.72)) {
    return 'warn';
  }
  return 'good';
}

export const DrawerPanel: React.FC<DrawerPanelProps> = ({
  open,
  activeTab,
  store,
  role,
  onClose,
  onSelectTab,
  onAskAi,
  onUpdateStore,
}) => {
  const [detailQuery, setDetailQuery] = useState('');
  const [towerQuery, setTowerQuery] = useState('');
  const [towerFilter, setTowerFilter] = useState<'all' | 'locked' | 'active'>('all');
  const [packingIndex, setPackingIndex] = useState<number>(0);
  const [hoveredBlock, setHoveredBlock] = useState<{
    unitCode: string;
    block: PackingBlock;
  } | null>(null);
  const [loadingFeishu, setLoadingFeishu] = useState(false);
  const [loadingTower, setLoadingTower] = useState(false);
  const [drawerError, setDrawerError] = useState<string | null>(null);

  useEffect(() => {
    if (typeof store.packing?.selected_index === 'number') {
      setPackingIndex(store.packing.selected_index);
    } else {
      setPackingIndex(0);
    }
    setHoveredBlock(null);
  }, [store.packing]);

  const refreshFeishu = async () => {
    setLoadingFeishu(true);
    setDrawerError(null);
    try {
      const events = await getCoreEvents(role);
      onUpdateStore({ feishu: { events: Array.isArray(events) ? events : [] } });
    } catch (err) {
      setDrawerError(err instanceof Error ? err.message : '拉取飞书协同流失败');
    } finally {
      setLoadingFeishu(false);
    }
  };

  const refreshTower = async () => {
    setLoadingTower(true);
    setDrawerError(null);
    try {
      const [rowsResult, risksResult] = await Promise.allSettled([
        getCoreTower(role),
        getCoreRisks(role),
      ]);
      const rows =
        rowsResult.status === 'fulfilled' && Array.isArray(rowsResult.value)
          ? rowsResult.value
          : store.tower?.rows ?? [];
      const risks =
        risksResult.status === 'fulfilled' && Array.isArray(risksResult.value)
          ? risksResult.value
          : [];
      onUpdateStore({ tower: { rows, risks } });
      if (rowsResult.status === 'rejected' && risksResult.status === 'rejected') {
        setDrawerError('当前角色暂无全局控制塔视图或服务未就绪');
      }
    } catch (err) {
      setDrawerError(err instanceof Error ? err.message : '拉取全链路控制塔失败');
    } finally {
      setLoadingTower(false);
    }
  };

  // Auto-load live data when user manually clicks Feishu or Tower tab and it's empty
  useEffect(() => {
    if (!open) return;
    setDrawerError(null);
    if (activeTab === 'feishu' && !store.feishu?.events) {
      void refreshFeishu();
    }
    if (activeTab === 'tower' && !store.tower?.rows) {
      void refreshTower();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, activeTab, role]);

  // Filtered detail table rows
  const detailTable = store.detail?.table;
  const filteredDetailRows = useMemo(() => {
    const rows = detailTable?.rows ?? [];
    const q = detailQuery.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter((row) =>
      Object.values(row).some((v) =>
        v !== null && v !== undefined && String(v).toLowerCase().includes(q),
      ),
    );
  }, [detailTable, detailQuery]);

  // Packing options
  const packingOptions = store.packing?.options ?? [];
  const activePackingOption =
    packingOptions[packingIndex] ?? packingOptions[0] ?? null;

  // Filtered tower rows
  const towerRows = store.tower?.rows ?? [];
  const towerRisks = store.tower?.risks ?? [];
  const filteredTowerRows = useMemo(() => {
    const q = towerQuery.trim().toLowerCase();
    return towerRows.filter((r) => {
      if (towerFilter === 'locked') {
        const s = (r.status || '').toUpperCase();
        if (!s.includes('LOCK')) return false;
      } else if (towerFilter === 'active') {
        const s = (r.status || '').toUpperCase();
        if (s === 'DRAFT') return false;
      }
      if (!q) return true;
      return [
        r.batch_id,
        r.key,
        r.factory,
        r.market,
        r.category,
        r.port,
        r.status,
      ].some((v) => v !== undefined && String(v).toLowerCase().includes(q));
    });
  }, [towerRows, towerQuery, towerFilter]);

  const feishuEvents = store.feishu?.events ?? [];

  if (!open) return null;

  const tabs: {
    id: DrawerTab;
    label: string;
    Icon: LucideIcon;
    count?: number;
  }[] = [
    {
      id: 'detail',
      label: '明细表',
      Icon: Table2,
      count: detailTable?.rows?.length,
    },
    {
      id: 'packing',
      label: '2D 排装',
      Icon: Box,
      count: packingOptions.length || undefined,
    },
    {
      id: 'tower',
      label: '全链路',
      Icon: Compass,
      count: towerRisks.length || undefined,
    },
    {
      id: 'feishu',
      label: '飞书流',
      Icon: Bell,
      count: feishuEvents.length || undefined,
    },
  ];

  return (
    <aside className="drawer-panel" aria-label="透明轻抽屉看板">
      <div className="drawer-header">
        <div className="drawer-tabs" role="tablist">
          {tabs.map(({ id, label, Icon, count }) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={activeTab === id}
              className={`drawer-tab ${activeTab === id ? 'is-active' : ''}`}
              onClick={() => onSelectTab(id)}
            >
              <Icon size={14} />
              <span>{label}</span>
              {typeof count === 'number' && count > 0 && (
                <span className="drawer-tab-count">
                  {count > 99 ? '99+' : count}
                </span>
              )}
            </button>
          ))}
        </div>
        <button
          type="button"
          className="icon-btn"
          title="收起右侧看板"
          onClick={onClose}
        >
          <X size={16} />
        </button>
      </div>

      {drawerError && <div className="drawer-banner-error">{drawerError}</div>}

      <div className="drawer-body">
        {/* TAB 1: DETAIL */}
        {activeTab === 'detail' && (
          <div className="drawer-section">
            {detailTable && detailTable.columns?.length > 0 ? (
              <>
                <div className="drawer-section-head">
                  <div>
                    <h4 className="drawer-title">
                      {store.detail?.title || '数据明细表'}
                    </h4>
                    <span className="drawer-sub">
                      共 {detailTable.rows.length} 条
                      {detailQuery.trim()
                        ? ` · 匹配 ${filteredDetailRows.length} 条`
                        : ''}
                    </span>
                  </div>
                </div>
                <div className="drawer-search">
                  <Search size={14} />
                  <input
                    type="text"
                    value={detailQuery}
                    onChange={(e) => setDetailQuery(e.target.value)}
                    placeholder="按 PO / SKU / 工厂 / 状态快速过滤…"
                  />
                  {detailQuery && (
                    <button
                      type="button"
                      className="search-clear"
                      onClick={() => setDetailQuery('')}
                    >
                      <X size={12} />
                    </button>
                  )}
                </div>
                <div className="drawer-table-scroll">
                  <table className="data-table compact">
                    <thead>
                      <tr>
                        {detailTable.columns.map((c) => (
                          <th key={c.key}>{c.label}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {filteredDetailRows.length === 0 ? (
                        <tr>
                          <td
                            colSpan={detailTable.columns.length}
                            className="empty-cell"
                          >
                            无匹配记录
                          </td>
                        </tr>
                      ) : (
                        filteredDetailRows.map((row, idx) => (
                          <tr key={idx}>
                            {detailTable.columns.map((c) => {
                              const val = row[c.key];
                              return (
                                <td
                                  key={c.key}
                                  className={
                                    typeof val === 'number' ? 'td-num' : ''
                                  }
                                >
                                  {val === null || val === undefined || val === ''
                                    ? '—'
                                    : typeof val === 'boolean'
                                      ? val
                                        ? '是'
                                        : '否'
                                      : String(val)}
                                </td>
                              );
                            })}
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>
              </>
            ) : (
              <div className="drawer-empty">
                <Table2 size={28} />
                <p>暂无明细表</p>
                <span>
                  在对话中查询批次差异、PO 反查、RCEP 核销或上传 Excel
                  后，明细将自动同步到这里供随时核对。
                </span>
              </div>
            )}
          </div>
        )}

        {/* TAB 2: PACKING 2D */}
        {activeTab === 'packing' && (
          <div className="drawer-section">
            {activePackingOption ? (
              <>
                <div className="drawer-section-head">
                  <div>
                    <h4 className="drawer-title">
                      2D 装柜剖面示意
                      {store.packing?.batch_id
                        ? ` · 批次 #${store.packing.batch_id}`
                        : ''}
                    </h4>
                    <span className="drawer-sub">
                      {activePackingOption.engine_used
                        ? `求解引擎: ${activePackingOption.engine_used}`
                        : '确定性排柜引擎'}
                      {activePackingOption.pareto ? ' · Pareto 最优' : ''}
                    </span>
                  </div>
                </div>

                {packingOptions.length > 1 && (
                  <div className="packing-strategy-tabs">
                    {packingOptions.map((opt, idx) => (
                      <button
                        key={opt.strategy || opt.label || idx}
                        type="button"
                        className={`strategy-pill ${
                          idx === packingIndex ? 'is-active' : ''
                        }`}
                        onClick={() => {
                          setPackingIndex(idx);
                          setHoveredBlock(null);
                        }}
                      >
                        <span>{opt.label || opt.strategy || `方案 ${idx + 1}`}</span>
                        {opt.pareto && <Sparkles size={11} />}
                      </button>
                    ))}
                  </div>
                )}

                <div className="packing-kpis">
                  <div className="kpi-mini">
                    <span>用柜数</span>
                    <strong>{activePackingOption.unit_count ?? '—'} 柜</strong>
                  </div>
                  <div className="kpi-mini">
                    <span>排装/原件</span>
                    <strong>
                      {activePackingOption.total_qty_plan ?? '—'}
                      {activePackingOption.total_qty_orig !== undefined
                        ? ` / ${activePackingOption.total_qty_orig}`
                        : ''}
                    </strong>
                  </div>
                  <div className="kpi-mini">
                    <span>平均满载</span>
                    <strong>
                      {typeof activePackingOption.avg_fill_rate === 'number'
                        ? `${(activePackingOption.avg_fill_rate * 100).toFixed(1)}%`
                        : '—'}
                    </strong>
                  </div>
                  <div className="kpi-mini">
                    <span>总体积</span>
                    <strong>
                      {typeof activePackingOption.total_cbm === 'number'
                        ? `${activePackingOption.total_cbm.toFixed(1)} CBM`
                        : '—'}
                    </strong>
                  </div>
                  {typeof activePackingOption.avg_qty_dev_pct === 'number' && (
                    <div className="kpi-mini">
                      <span>数量偏差</span>
                      <strong>
                        {activePackingOption.avg_qty_dev_pct.toFixed(1)}%
                      </strong>
                    </div>
                  )}
                  {typeof activePackingOption.port_fee === 'number' &&
                    activePackingOption.port_fee > 0 && (
                      <div className="kpi-mini">
                        <span>换港费</span>
                        <strong>¥{activePackingOption.port_fee}</strong>
                      </div>
                    )}
                  {typeof activePackingOption.capital_wan_days === 'number' && (
                    <div className="kpi-mini">
                      <span>资金占用</span>
                      <strong>
                        {activePackingOption.capital_wan_days.toFixed(1)} 万元·天
                      </strong>
                    </div>
                  )}
                </div>

                {/* SVG 2D container layouts */}
                <div className="packing-units">
                  {(activePackingOption.units ?? []).map((unit, uIdx) => {
                    const blocks = unit.layout?.blocks ?? [];
                    const fillPct =
                      typeof unit.fill_rate === 'number'
                        ? Math.min(unit.fill_rate * 100, 120)
                        : 0;
                    const fillTone = getFillTone(unit.fill_rate, unit.fill_status);
                    const portsText = Array.isArray(unit.ports)
                      ? unit.ports.join(' / ')
                      : unit.ports || '';
                    const isUnitHovered = hoveredBlock?.unitCode === unit.unit_code;

                    return (
                      <div key={unit.unit_code || uIdx} className="unit-card">
                        <div className="unit-head">
                          <div className="unit-title-row">
                            <Package size={14} />
                            <strong>{unit.unit_code || `柜 #${uIdx + 1}`}</strong>
                            <span className="unit-type">
                              {unit.container_type || '40HQ'}
                            </span>
                            {portsText && (
                              <span className="unit-port">{portsText}</span>
                            )}
                          </div>
                          <span className={`fill-badge tone-${fillTone}`}>
                            {typeof unit.fill_rate === 'number'
                              ? `${(unit.fill_rate * 100).toFixed(1)}%`
                              : '—'}
                          </span>
                        </div>

                        <div className="unit-meta">
                          <span>
                            {unit.total_qty ?? 0} 件 ·{' '}
                            {typeof unit.effective_cbm === 'number'
                              ? unit.effective_cbm.toFixed(2)
                              : '—'}{' '}
                            / {unit.capacity_cbm ?? 68} CBM
                          </span>
                          {unit.layout?.inner_cm && (
                            <span>
                              {Array.isArray(unit.layout.inner_cm)
                                ? `内尺寸 ${unit.layout.inner_cm.join('×')} cm`
                                : `内长 ${unit.layout.inner_cm} cm`}
                            </span>
                          )}
                        </div>

                        <div className="fill-bar-track">
                          <div
                            className={`fill-bar-val tone-${fillTone}`}
                            style={{ width: `${Math.min(fillPct, 100)}%` }}
                          />
                        </div>

                        {/* Interactive SVG 2D side-profile */}
                        <div className="svg-container-wrap">
                          <svg
                            viewBox="0 0 400 78"
                            className="packing-svg"
                            role="img"
                            aria-label={`${unit.unit_code} 2D 排装剖面`}
                          >
                            <defs>
                              <pattern
                                id={`hatch-${uIdx}`}
                                width="8"
                                height="8"
                                patternUnits="userSpaceOnUse"
                                patternTransform="rotate(45)"
                              >
                                <line
                                  x1="0"
                                  y1="0"
                                  x2="0"
                                  y2="8"
                                  stroke="#CBD5E1"
                                  strokeWidth="1.5"
                                />
                              </pattern>
                            </defs>

                            {/* Container shell */}
                            <rect
                              x="4"
                              y="6"
                              width="386"
                              height="62"
                              rx="5"
                              fill={`url(#hatch-${uIdx})`}
                              stroke="#94A3B8"
                              strokeWidth="1.4"
                            />
                            {/* Rear door frame */}
                            <rect
                              x="390"
                              y="8"
                              width="6"
                              height="58"
                              rx="2"
                              fill="#64748B"
                            />

                            {/* Cargo blocks */}
                            {blocks.map((blk, bIdx) => {
                              const startPct = Math.max(
                                0,
                                Math.min(100, Number(blk.start_pct) || 0),
                              );
                              const widthPct = Math.max(
                                1.2,
                                Math.min(
                                  100 - startPct,
                                  Number(blk.width_pct) || 0,
                                ),
                              );
                              const x = 6 + (startPct / 100) * 382;
                              const w = Math.max(4, (widthPct / 100) * 382 - 1.5);
                              const fillColor =
                                blk.color ||
                                DEFAULT_BLOCK_COLORS[
                                  bIdx % DEFAULT_BLOCK_COLORS.length
                                ];
                              const isActive =
                                isUnitHovered && hoveredBlock?.block === blk;

                              return (
                                <g
                                  key={`${blk.item_number || blk.label || bIdx}-${bIdx}`}
                                  className="svg-block"
                                  onMouseEnter={() =>
                                    setHoveredBlock({
                                      unitCode: unit.unit_code,
                                      block: blk,
                                    })
                                  }
                                  onMouseLeave={() => setHoveredBlock(null)}
                                >
                                  <rect
                                    x={x}
                                    y="10"
                                    width={w}
                                    height="54"
                                    rx="3"
                                    fill={fillColor}
                                    fillOpacity={isActive ? 1 : 0.88}
                                    stroke={isActive ? '#0F172A' : '#FFFFFF'}
                                    strokeWidth={isActive ? 1.8 : 1}
                                  />
                                  {w >= 34 && (
                                    <text
                                      x={x + w / 2}
                                      y="34"
                                      textAnchor="middle"
                                      fill="#FFFFFF"
                                      fontSize="9.5"
                                      fontWeight="600"
                                    >
                                      {(blk.item_number || blk.label || '').slice(
                                        -6,
                                      )}
                                    </text>
                                  )}
                                  {w >= 34 && blk.qty !== undefined && (
                                    <text
                                      x={x + w / 2}
                                      y="49"
                                      textAnchor="middle"
                                      fill="rgba(255,255,255,0.92)"
                                      fontSize="8.5"
                                    >
                                      {blk.qty}件
                                    </text>
                                  )}
                                </g>
                              );
                            })}
                          </svg>

                          {isUnitHovered && hoveredBlock ? (
                            <div className="svg-tooltip">
                              <div>
                                <strong>
                                  {hoveredBlock.block.label ||
                                    hoveredBlock.block.item_number ||
                                    '货品'}
                                </strong>
                                {hoveredBlock.block.item_number && (
                                  <span className="mono-chip">
                                    SKU {hoveredBlock.block.item_number}
                                  </span>
                                )}
                                {hoveredBlock.block.po_nbr && (
                                  <span className="mono-chip">
                                    PO {hoveredBlock.block.po_nbr}
                                  </span>
                                )}
                              </div>
                              <div className="svg-tooltip-nums">
                                <span>{hoveredBlock.block.qty ?? 0} 件</span>
                                <span>
                                  {typeof hoveredBlock.block.cbm === 'number'
                                    ? `${hoveredBlock.block.cbm.toFixed(2)} CBM`
                                    : ''}
                                </span>
                                <span>
                                  占柜{' '}
                                  {Number(hoveredBlock.block.width_pct || 0).toFixed(
                                    1,
                                  )}
                                  %
                                </span>
                              </div>
                            </div>
                          ) : (
                            <div className="svg-hint">
                              鼠标悬停色块查看 SKU / PO / 件数与体积占比
                              {typeof unit.layout?.empty_pct === 'number'
                                ? ` · 剩余空间 ${unit.layout.empty_pct.toFixed(1)}%`
                                : ''}
                            </div>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>

                <div className="packing-disclaimer">
                  2D 排装为按有效体积示意，最终装柜方案以工厂实装回填确认为准。
                </div>

                {/* Factory comparison table */}
                {activePackingOption.factory_comparison &&
                  activePackingOption.factory_comparison.length > 0 && (
                    <div className="packing-comparison">
                      <h5 className="sub-heading">工厂返表对照</h5>
                      <div className="drawer-table-scroll">
                        <table className="data-table compact">
                          <thead>
                            <tr>
                              <th>PO</th>
                              <th>SKU</th>
                              <th>返表数</th>
                              <th>方案数</th>
                              <th>差异</th>
                            </tr>
                          </thead>
                          <tbody>
                            {activePackingOption.factory_comparison.map(
                              (row, idx) => {
                                const diff = row.vs_factory ?? 0;
                                return (
                                  <tr key={`${row.po}-${row.sku}-${idx}`}>
                                    <td className="td-mono">{row.po}</td>
                                    <td className="td-mono">{row.sku}</td>
                                    <td className="td-num">
                                      {row.factory_qty ?? '—'}
                                    </td>
                                    <td className="td-num">
                                      {row.planned ?? '—'}
                                    </td>
                                    <td
                                      className={`td-num ${
                                        diff > 0
                                          ? 'txt-success'
                                          : diff < 0
                                            ? 'txt-danger'
                                            : ''
                                      }`}
                                    >
                                      {diff > 0 ? `+${diff}` : diff}
                                    </td>
                                  </tr>
                                );
                              },
                            )}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  )}
              </>
            ) : (
              <div className="drawer-empty">
                <Box size={28} />
                <p>暂无 2D 排装方案</p>
                <span>
                  试试在对话中让助手「帮我试算批次 260 的装柜方案」，即可在此交互查看
                  2D 货柜剖面与工厂返表对照。
                </span>
              </div>
            )}
          </div>
        )}

        {/* TAB 3: CONTROL TOWER */}
        {activeTab === 'tower' && (
          <div className="drawer-section">
            <div className="drawer-section-head">
              <div>
                <h4 className="drawer-title">全链路控制塔</h4>
                <span className="drawer-sub">
                  {towerRows.length} 个可见批次 · {towerRisks.length} 条待处置风险
                </span>
              </div>
              <button
                type="button"
                className="mini-refresh-btn"
                onClick={refreshTower}
                disabled={loadingTower}
              >
                <RefreshCw size={13} className={loadingTower ? 'spin' : ''} />
                刷新
              </button>
            </div>

            {loadingTower && towerRows.length === 0 ? (
              <div className="drawer-loading">
                <Loader2 size={18} className="spin" />
                正在加载控制塔数据…
              </div>
            ) : (
              <>
                {towerRisks.length > 0 && (
                  <div className="tower-risks">
                    <h5 className="sub-heading">待处置风险队列</h5>
                    {towerRisks.map((risk) => (
                      <div key={String(risk.risk_id)} className="risk-mini-card">
                        <div className="risk-mini-top">
                          <AlertTriangle size={14} className="txt-warning" />
                          <strong>{risk.title}</strong>
                        </div>
                        <div className="risk-mini-meta">
                          <span>批次 #{risk.batch_id}</span>
                          {risk.po && <span className="td-mono">PO {risk.po}</span>}
                          {risk.demo && <span className="demo-chip">演示情景</span>}
                        </div>
                        <button
                          type="button"
                          className="ask-ai-risk-btn"
                          onClick={() =>
                            onAskAi(
                              `帮我分析并处理批次 #${risk.batch_id} 的风险「${risk.title}」`,
                            )
                          }
                        >
                          <Send size={12} />
                          让 AI 处理
                        </button>
                      </div>
                    ))}
                  </div>
                )}

                <div className="tower-controls">
                  <div className="drawer-search">
                    <Search size={14} />
                    <input
                      type="text"
                      value={towerQuery}
                      onChange={(e) => setTowerQuery(e.target.value)}
                      placeholder="搜索批次号 / 工厂 / 港口 / 状态…"
                    />
                  </div>
                  <div className="filter-pills">
                    <button
                      type="button"
                      className={towerFilter === 'all' ? 'is-active' : ''}
                      onClick={() => setTowerFilter('all')}
                    >
                      全部
                    </button>
                    <button
                      type="button"
                      className={towerFilter === 'locked' ? 'is-active' : ''}
                      onClick={() => setTowerFilter('locked')}
                    >
                      已锁单
                    </button>
                    <button
                      type="button"
                      className={towerFilter === 'active' ? 'is-active' : ''}
                      onClick={() => setTowerFilter('active')}
                    >
                      进行中
                    </button>
                  </div>
                </div>

                {filteredTowerRows.length === 0 ? (
                  <div className="drawer-empty compact">
                    <Compass size={24} />
                    <p>暂无匹配的批次</p>
                  </div>
                ) : (
                  <div className="tower-list">
                    {filteredTowerRows.slice(0, 60).map((row) => {
                      const nodes = Array.isArray(row.nodes) ? row.nodes : [];
                      const doneCount = nodes.filter(
                        (n) => n.status === 'done',
                      ).length;
                      const activeNode = nodes.find((n) => n.status === 'active');

                      return (
                        <div key={row.batch_id} className="tower-batch-card">
                          <div className="tower-batch-top">
                            <span className="tower-batch-id">
                              #{row.batch_id}
                            </span>
                            <span className="tower-batch-factory">
                              {row.factory || '—'} · {row.market || ''} {row.category || ''}
                            </span>
                            <span
                              className={`status-chip status-${(
                                row.status || 'draft'
                              ).toLowerCase()}`}
                            >
                              {formatBatchStatus(row.status)}
                            </span>
                          </div>
                          <div className="tower-batch-meta">
                            <span>船期 {row.ship_date || '—'}</span>
                            <span>{row.qty ?? 0} 件</span>
                            {row.port && <span>{row.port}</span>}
                          </div>

                          {nodes.length > 0 && (
                            <div className="node-progress-wrap">
                              <div className="node-track">
                                {nodes.map((node, nIdx) => (
                                  <div
                                    key={`${node.name}-${nIdx}`}
                                    className={`node-seg state-${node.status}`}
                                    title={`${node.name}（${
                                      node.status === 'done'
                                        ? '已完成'
                                        : node.status === 'active'
                                          ? '进行中'
                                          : '待处理'
                                    }）`}
                                  />
                                ))}
                              </div>
                              <div className="node-caption">
                                <span>
                                  进度 {doneCount}/{nodes.length}
                                  {activeNode ? ` · 当前：${activeNode.name}` : ''}
                                </span>
                                <button
                                  type="button"
                                  className="inline-link-btn"
                                  onClick={() =>
                                    onAskAi(`查看批次 #${row.batch_id} 的详情与排柜状态`)
                                  }
                                >
                                  问助手
                                </button>
                              </div>
                            </div>
                          )}
                        </div>
                      );
                    })}
                    {filteredTowerRows.length > 60 && (
                      <div className="tower-more-hint">
                        已显示前 60 条（共 {filteredTowerRows.length} 条），可用上方搜索精确筛选。
                      </div>
                    )}
                  </div>
                )}
              </>
            )}
          </div>
        )}

        {/* TAB 4: FEISHU STREAM */}
        {activeTab === 'feishu' && (
          <div className="drawer-section">
            <div className="drawer-section-head">
              <div>
                <h4 className="drawer-title">飞书协同推送流</h4>
                <span className="drawer-sub">
                  锁单 / 验货一录联三表 / 风险拍板留痕（最新 100 条）
                </span>
              </div>
              <button
                type="button"
                className="mini-refresh-btn"
                onClick={refreshFeishu}
                disabled={loadingFeishu}
              >
                <RefreshCw size={13} className={loadingFeishu ? 'spin' : ''} />
                刷新
              </button>
            </div>

            {loadingFeishu && feishuEvents.length === 0 ? (
              <div className="drawer-loading">
                <Loader2 size={18} className="spin" />
                正在同步飞书事件流…
              </div>
            ) : feishuEvents.length === 0 ? (
              <div className="drawer-empty">
                <Bell size={28} />
                <p>暂无协同推送记录</p>
                <span>
                  当您完成审批锁单、验货录入或风险拍板后，飞书通知卡片会实时记录在此。
                </span>
              </div>
            ) : (
              <div className="feishu-timeline">
                {feishuEvents.map((ev, idx) => {
                  const actorMeta = ROLE_MAP[ev.role as Role];
                  const extraEntries = Object.entries(ev as Obj).filter(
                    ([k, v]) =>
                      ![
                        'id',
                        'action',
                        'batch_id',
                        'status',
                        'role',
                        'created_at',
                      ].includes(k) &&
                      v !== null &&
                      v !== undefined &&
                      v !== '',
                  );

                  return (
                    <div key={ev.id ?? idx} className="feishu-card">
                      <div className="feishu-card-top">
                        <span className="feishu-bot-badge">
                          <CheckCircle2 size={12} /> 飞书协同机器人
                        </span>
                        <span className="feishu-time">
                          {ev.created_at
                            ? ev.created_at.replace('T', ' ').slice(0, 19)
                            : '刚刚'}
                        </span>
                      </div>
                      <div className="feishu-card-title">
                        <strong>{formatEventAction(ev.action)}</strong>
                        {ev.batch_id ? (
                          <span className="mono-chip">批次 #{ev.batch_id}</span>
                        ) : null}
                      </div>
                      <div className="feishu-card-meta">
                        <span>
                          操作人：{actorMeta ? actorMeta.shortLabel : ev.role}
                        </span>
                        <span className="feishu-status-pill">
                          {formatBatchStatus(ev.status)}
                        </span>
                      </div>
                      {extraEntries.length > 0 && (
                        <div className="feishu-extras">
                          {extraEntries.slice(0, 5).map(([k, v]) => (
                            <div key={k} className="feishu-extra-row">
                              <span>{k}</span>
                              <span>
                                {typeof v === 'object'
                                  ? JSON.stringify(v)
                                  : String(v)}
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </div>
    </aside>
  );
};
