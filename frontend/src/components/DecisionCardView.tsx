import React, { useMemo, useState } from 'react';
import {
  AlertTriangle,
  Box,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  ClipboardCheck,
  Download,
  FileSpreadsheet,
  GitCompare,
  Layers,
  Loader2,
  Lock,
  ShieldAlert,
  Sparkles,
  Sun,
  Table2,
  TrendingUp,
  type LucideIcon,
} from 'lucide-react';
import { ROLE_MAP } from '../types';
import type { Action, DecisionCard, Obj, Role } from '../types';

type CardTheme = {
  accent: string;
  bgTint: string;
  label: string;
  Icon: LucideIcon;
};

const CARD_THEMES: Record<string, CardTheme> = {
  briefing: {
    accent: '#2468F2',
    bgTint: '#F2F6FF',
    label: '今日晨报',
    Icon: Sun,
  },
  forecast: {
    accent: '#7C3AED',
    bgTint: '#F5F3FF',
    label: '备料预测',
    Icon: TrendingUp,
  },
  packing: {
    accent: '#2563EB',
    bgTint: '#EFF6FF',
    label: '装柜规划',
    Icon: Box,
  },
  risk: {
    accent: '#D97706',
    bgTint: '#FFFBEB',
    label: '风险处置',
    Icon: AlertTriangle,
  },
  diff: {
    accent: '#4F46E5',
    bgTint: '#EEF2FF',
    label: '差异比对',
    Icon: GitCompare,
  },
  inspection: {
    accent: '#0D9488',
    bgTint: '#F0FDFA',
    label: '验货质检',
    Icon: ClipboardCheck,
  },
  writeoff: {
    accent: '#0891B2',
    bgTint: '#ECFEFF',
    label: '核销单证',
    Icon: Layers,
  },
  batch: {
    accent: '#334155',
    bgTint: '#F8FAFC',
    label: '批次详情',
    Icon: FileSpreadsheet,
  },
  receipt: {
    accent: '#16A34A',
    bgTint: '#F0FDF4',
    label: '执行回执',
    Icon: CheckCircle2,
  },
  table: {
    accent: '#2468F2',
    bgTint: '#F8FAFC',
    label: '数据明细',
    Icon: Table2,
  },
  error: {
    accent: '#DC2626',
    bgTint: '#FEF2F2',
    label: '安全拦截 / 提示',
    Icon: ShieldAlert,
  },
};

const FALLBACK_THEME: CardTheme = {
  accent: '#475569',
  bgTint: '#F8FAFC',
  label: '业务卡片',
  Icon: Sparkles,
};

function getBadgeTone(badge: string): string {
  const upper = badge.toUpperCase();
  if (upper.includes('423') || upper.includes('拦截') || upper.includes('保护')) {
    return 'badge-shield';
  }
  if (
    upper.includes('LOCKED') ||
    upper.includes('锁单') ||
    upper.includes('冻结')
  ) {
    return 'badge-locked';
  }
  if (
    upper.includes('A级') ||
    upper.includes('PASS') ||
    upper.includes('通过') ||
    upper.includes('成功') ||
    upper.includes('确认') ||
    upper.includes('推荐')
  ) {
    return 'badge-success';
  }
  if (
    upper.includes('FAIL') ||
    upper.includes('风险') ||
    upper.includes('异常') ||
    upper.includes('缺口') ||
    upper.includes('告警')
  ) {
    return 'badge-danger';
  }
  if (
    upper.includes('REVIEW') ||
    upper.includes('待审') ||
    upper.includes('B级') ||
    upper.includes('C级') ||
    upper.includes('脱敏') ||
    upper.includes('演示')
  ) {
    return 'badge-warning';
  }
  return 'badge-neutral';
}

function isMonospaceKey(key: string): boolean {
  const k = key.toLowerCase();
  return (
    k === 'po' ||
    k === 'po_nbr' ||
    k === 'sku' ||
    k === 'item_number' ||
    k === 'order_no' ||
    k === 'certificate' ||
    k === 'batch_id' ||
    k.includes('date')
  );
}

function formatCellValue(val: string | number | boolean | null | undefined): string {
  if (val === null || val === undefined || val === '') return '—';
  if (typeof val === 'boolean') return val ? '是' : '否';
  return String(val);
}

function isDownloadAction(action: Action): boolean {
  if (typeof action.payload?.download_url === 'string') return true;
  if (
    typeof action.payload?.url === 'string' &&
    action.payload.url.startsWith('/api/core/export')
  ) {
    return true;
  }
  return action.endpoint_action === 'export';
}

interface DecisionCardViewProps {
  card: DecisionCard;
  currentRole: Role;
  busyActionId: string | null;
  onExecuteAction: (action: Action, resolvedPayload: Obj) => void;
  onSwitchRoleHint?: (targetRole: Role) => void;
}

export const DecisionCardView: React.FC<DecisionCardViewProps> = ({
  card,
  currentRole,
  busyActionId,
  onExecuteAction,
  onSwitchRoleHint,
}) => {
  const options = Array.isArray(card.options) ? card.options : [];
  const badges = Array.isArray(card.badges) ? card.badges : [];
  const metrics = Array.isArray(card.metrics) ? card.metrics : [];
  const actions = Array.isArray(card.actions) ? card.actions : [];

  const defaultOptionId = useMemo(() => {
    const rec = options.find((o) => o.recommended);
    return rec?.id ?? options[0]?.id ?? '';
  }, [options]);

  const [selectedOptionId, setSelectedOptionId] = useState<string>(defaultOptionId);
  const [userPickedOption, setUserPickedOption] = useState(false);
  const [tableExpanded, setTableExpanded] = useState(false);

  const activeOptionId =
    selectedOptionId && options.some((o) => o.id === selectedOptionId)
      ? selectedOptionId
      : defaultOptionId;

  // Detect whether backend emitted distinct buttons per option_id
  const distinctActionOptionIds = useMemo(() => {
    const set = new Set<string>();
    for (const act of actions) {
      const oid = act.payload?.option_id;
      if (typeof oid === 'string' && oid) {
        set.add(oid);
      }
    }
    return set;
  }, [actions]);

  const hasPerOptionButtons = distinctActionOptionIds.size > 1;

  const is423 =
    badges.some((b) => b.includes('423') || b.includes('锁版拦截')) ||
    (card.title || '').includes('423') ||
    (card.summary || '').includes('423');

  const baseTheme = CARD_THEMES[card.card_type] ?? FALLBACK_THEME;
  const theme: CardTheme = is423
    ? {
        accent: '#D97706',
        bgTint: '#FFFBEB',
        label: '423 锁单保护',
        Icon: ShieldAlert,
      }
    : baseTheme;
  const ThemeIcon = theme.Icon;

  const tableRows = card.table?.rows ?? [];
  const tableCols = card.table?.columns ?? [];
  const visibleRows =
    tableExpanded || tableRows.length <= 8 ? tableRows : tableRows.slice(0, 8);

  const handleActionClick = (action: Action) => {
    const basePayload: Obj =
      action.payload && typeof action.payload === 'object'
        ? { ...action.payload }
        : {};

    // Only link selectedOptionId if user explicitly chose an option and backend didn't emit separate buttons per option
    if (
      options.length > 0 &&
      activeOptionId &&
      !hasPerOptionButtons &&
      userPickedOption &&
      ('option_id' in basePayload ||
        action.endpoint_action === 'lock' ||
        action.endpoint_action === 'decide' ||
        action.endpoint_action === 'solve')
    ) {
      basePayload.option_id = activeOptionId;
      // If decide action uses zero-based `choice`, keep it aligned with selected option index
      if (action.endpoint_action === 'decide' && 'choice' in basePayload) {
        const idx = options.findIndex((o) => o.id === activeOptionId);
        if (idx >= 0) {
          basePayload.choice = idx;
        }
      }
    }

    onExecuteAction(action, basePayload);
  };

  return (
    <div
      className={`decision-card ${is423 ? 'is-423' : ''}`}
      style={{ '--card-accent': theme.accent } as React.CSSProperties}
    >
      <div className="decision-card-bar" />

      <div className="decision-card-head">
        <div className="decision-card-title-row">
          <span
            className="decision-card-icon"
            style={{ backgroundColor: theme.bgTint, color: theme.accent }}
          >
            <ThemeIcon size={15} />
          </span>
          <div className="decision-card-title-wrap">
            <h4 className="decision-card-title">{card.title || theme.label}</h4>
            {badges.length > 0 && (
              <div className="decision-card-badges">
                {badges.map((badge, idx) => {
                  const tone = getBadgeTone(badge);
                  const showLock =
                    tone === 'badge-locked' || badge.toUpperCase().includes('LOCK');
                  return (
                    <span key={`${badge}-${idx}`} className={`card-badge ${tone}`}>
                      {showLock && <Lock size={11} />}
                      {badge}
                    </span>
                  );
                })}
              </div>
            )}
          </div>
        </div>
        {card.summary && <p className="decision-card-summary">{card.summary}</p>}
      </div>

      {metrics.length > 0 && (
        <div className="decision-metrics">
          {metrics.map((m, idx) => (
            <div
              key={`${m.label}-${idx}`}
              className={`metric-cell tone-${m.tone ?? 'normal'}`}
            >
              <div className="metric-label">{m.label}</div>
              <div className="metric-value">
                <span>{m.value === null || m.value === undefined ? '—' : m.value}</span>
                {m.unit && <span className="metric-unit">{m.unit}</span>}
              </div>
            </div>
          ))}
        </div>
      )}

      {options.length > 0 && (
        <div
          className={`decision-options cols-${Math.min(options.length, 3)}`}
        >
          {options.map((opt) => {
            const isSelected = activeOptionId === opt.id;
            const optMetrics = Array.isArray(opt.metrics) ? opt.metrics : [];
            return (
              <button
                key={opt.id}
                type="button"
                className={`option-card ${isSelected ? 'is-selected' : ''} ${
                  opt.recommended ? 'is-recommended' : ''
                }`}
                onClick={() => {
                  setSelectedOptionId(opt.id);
                  setUserPickedOption(true);
                }}
              >
                <div className="option-head">
                  <span className="option-radio">
                    {isSelected && <Check size={11} strokeWidth={3} />}
                  </span>
                  <span className="option-label">{opt.label}</span>
                  {opt.recommended && (
                    <span className="option-rec-tag">
                      <Sparkles size={10} /> AI 推荐
                    </span>
                  )}
                </div>
                {opt.summary && <div className="option-summary">{opt.summary}</div>}
                {optMetrics.length > 0 && (
                  <div className="option-metrics">
                    {optMetrics.map((om, idx) => (
                      <div key={`${om.label}-${idx}`} className="option-metric-row">
                        <span className="option-metric-label">{om.label}</span>
                        <span className={`option-metric-val tone-${om.tone ?? 'normal'}`}>
                          {om.value}
                          {om.unit ? ` ${om.unit}` : ''}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </button>
            );
          })}
        </div>
      )}

      {tableCols.length > 0 && tableRows.length > 0 && (
        <div className="decision-table-wrap">
          <div className="decision-table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  {tableCols.map((col) => (
                    <th key={col.key}>{col.label}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {visibleRows.map((row, rIdx) => (
                  <tr key={rIdx}>
                    {tableCols.map((col) => {
                      const raw = row[col.key];
                      const isNum = typeof raw === 'number';
                      const mono = isMonospaceKey(col.key);
                      return (
                        <td
                          key={col.key}
                          className={`${isNum ? 'td-num' : ''} ${mono ? 'td-mono' : ''}`}
                        >
                          {formatCellValue(raw)}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {tableRows.length > 8 && (
            <button
              type="button"
              className="table-expand-btn"
              onClick={() => setTableExpanded((v) => !v)}
            >
              {tableExpanded ? (
                <>
                  收起表格 <ChevronUp size={13} />
                </>
              ) : (
                <>
                  展开全部（共 {tableRows.length} 行） <ChevronDown size={13} />
                </>
              )}
            </button>
          )}
        </div>
      )}

      {actions.length > 0 && (
        <div className="decision-actions">
          {actions.map((action) => {
            const roleBlocked = Boolean(
              action.requires_role && action.requires_role !== currentRole,
            );
            const reqMeta = action.requires_role
              ? ROLE_MAP[action.requires_role]
              : undefined;
            const isBusy = busyActionId === action.action_id;
            const disabled = roleBlocked || Boolean(busyActionId);
            const isLinkedOption =
              hasPerOptionButtons &&
              typeof action.payload?.option_id === 'string' &&
              action.payload.option_id === activeOptionId;
            const showDownload = isDownloadAction(action);

            return (
              <div key={action.action_id} className="action-btn-wrap">
                <button
                  type="button"
                  disabled={disabled}
                  title={
                    roleBlocked && reqMeta
                      ? `需 ${reqMeta.shortLabel} 权限，可在左侧切换角色体验`
                      : action.label
                  }
                  className={`action-btn style-${action.style ?? 'secondary'} ${
                    roleBlocked ? 'is-role-locked' : ''
                  } ${isLinkedOption ? 'is-option-linked' : ''}`}
                  onClick={() => handleActionClick(action)}
                >
                  {isBusy ? (
                    <Loader2 size={14} className="spin" />
                  ) : roleBlocked ? (
                    <Lock size={13} />
                  ) : showDownload ? (
                    <Download size={14} />
                  ) : null}
                  <span>{action.label}</span>
                </button>
                {roleBlocked && reqMeta && (
                  <span className="role-lock-hint">
                    需 <strong>{reqMeta.name}</strong> 权限
                    {onSwitchRoleHint && action.requires_role && (
                      <button
                        type="button"
                        className="role-switch-inline"
                        onClick={() => onSwitchRoleHint(action.requires_role!)}
                      >
                        切换角色
                      </button>
                    )}
                  </span>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
