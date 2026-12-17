export type Role =
  | 'ops_tang'
  | 'doc_gan'
  | 'doc_he'
  | 'approver_mini'
  | 'factory_yc'
  | 'factory_df'
  | 'exec_boss';

export type Tag = 'Agent 1 机密预测' | 'Agent 2 执行风控' | '双Agent协同';

export type Obj = Record<string, unknown>;

export type Metric = {
  label: string;
  value: string | number;
  unit?: string;
  tone?: 'normal' | 'success' | 'warning' | 'danger';
};

export type Action = {
  action_id: string;
  label: string;
  style: 'primary' | 'secondary' | 'danger';
  endpoint_action: string;
  payload: Obj;
  requires_role?: Role;
};

export type DecisionCardOption = {
  id: string;
  label: string;
  summary: string;
  metrics: Metric[];
  recommended?: boolean;
};

export type DecisionCardTable = {
  columns: { key: string; label: string }[];
  rows: Record<string, string | number | boolean | null>[];
};

export type KnownCardType =
  | 'briefing'
  | 'forecast'
  | 'packing'
  | 'risk'
  | 'diff'
  | 'inspection'
  | 'writeoff'
  | 'batch'
  | 'receipt'
  | 'table'
  | 'error';

export type DecisionCard = {
  card_type: KnownCardType | (string & {});
  title: string;
  summary: string;
  badges: string[];
  metrics: Metric[];
  options: DecisionCardOption[];
  table?: DecisionCardTable;
  actions: Action[];
};

export type Trace = {
  tool: string;
  label: string;
  status: 'ok' | 'error' | 'blocked';
  elapsed_ms?: number;
};

export type DrawerTab = 'detail' | 'packing' | 'tower' | 'feishu';

export type Drawer = {
  tab: DrawerTab;
  data: Obj;
};

export type EventItem = {
  action: string;
  batch_id: number;
  status: string;
  role: string;
  id?: number;
  created_at?: string;
} & Obj;

export type Reply = {
  session_id: string;
  assistant_message: string;
  agent_tag: Tag | (string & {});
  tool_traces: Trace[];
  cards: DecisionCard[];
  drawer_hint?: Drawer;
  suggested_prompts: string[];
  feishu_event?: EventItem | null;
  attachment_id?: string;
};

export type Session = {
  session_id: string;
  title: string;
  role: Role;
  updated_at: string;
};

export type Message = {
  role: 'user' | 'assistant';
  content: string;
  created_at: string;
  reply?: Reply;
  /** Local UI hint when user uploaded a file in this turn */
  uploaded_file?: string;
};

export type Config = {
  mode: 'local' | 'external';
  base_url: string;
  model: string;
  has_api_key: boolean;
};

export type HealthStatus = {
  status: string;
  modules: string[];
  db?: {
    batches: number;
    snapshots: number;
  };
};

// Drawer structured payload shapes (defensively parsed)
export type PackingBlock = {
  item_number?: string;
  po_nbr?: string;
  label?: string;
  qty?: number;
  cbm?: number;
  start_pct: number;
  width_pct: number;
  color?: string;
  row_est?: number;
};

export type PackingUnit = {
  unit_code: string;
  container_type: string;
  ports?: string[] | string;
  total_qty?: number;
  effective_cbm?: number;
  capacity_cbm?: number;
  fill_rate?: number;
  fill_status?: string;
  items?: Obj[];
  layout?: {
    inner_cm?: number | number[];
    empty_pct?: number;
    blocks?: PackingBlock[];
  };
};

export type FactoryComparisonRow = {
  po: string;
  sku: string;
  factory_qty?: number;
  available?: number;
  deferred?: number;
  unit_cbm?: number;
  planned?: number;
  vs_factory?: number;
};

export type PackingOption = {
  plan_id?: number;
  strategy?: string;
  label?: string;
  pareto?: boolean;
  engine_used?: string;
  unit_count?: number;
  total_qty_orig?: number;
  total_qty_plan?: number;
  total_cbm?: number;
  avg_fill_rate?: number;
  avg_qty_dev_pct?: number;
  delay_days?: number;
  delayed_ship_date?: string;
  port_fee?: number;
  capital_wan_days?: number;
  factory_comparison?: FactoryComparisonRow[];
  units?: PackingUnit[];
};

export type TowerNode = {
  name: string;
  status: 'done' | 'active' | 'pending' | (string & {});
};

export type TowerRow = {
  batch_id: number;
  key?: string;
  factory?: string;
  market?: string;
  category?: string;
  port?: string;
  ship_date?: string;
  delivery_date?: string;
  status?: string;
  version?: number;
  inspection?: string;
  qty?: number;
  nodes?: TowerNode[];
  projection?: boolean;
};

export type RiskItem = {
  risk_id: string | number;
  batch_id: number;
  title: string;
  po?: string;
  demo?: boolean;
  options?: {
    label: string;
    delay_days?: number;
    port_fee?: number;
  }[];
};

export type RoleMeta = {
  role: Role;
  name: string;
  title: string;
  tag: string;
  description: string;
  accent: string;
  shortLabel: string;
};

export const ROLES: RoleMeta[] = [
  {
    role: 'ops_tang',
    name: '媛媛',
    title: '业务运营',
    tag: '订单 / 核销 / D7',
    description: '全流程排柜试算、差异比对、验货核销、D7 草稿与脱敏备料结论',
    accent: '#2468F2',
    shortLabel: '媛媛 · 业务运营',
  },
  {
    role: 'doc_gan',
    name: '甘老师',
    title: '自行车单证',
    tag: 'BIKE 单证',
    description: 'BIKE 整车批次反查、RCEP 核销、改单申请与装柜试算',
    accent: '#0D9488',
    shortLabel: '甘老师 · 自行车单证',
  },
  {
    role: 'doc_he',
    name: '贺姐',
    title: '锂电/禧玛诺单证',
    tag: 'EBIKE / 配件',
    description: 'EBIKE、配件及禧玛诺单证反查、核销与装柜试算',
    accent: '#0891B2',
    shortLabel: '贺姐 · 锂电/禧玛诺单证',
  },
  {
    role: 'approver_mini',
    name: 'Mini',
    title: '锁单审批人',
    tag: '唯一锁单 / 配置',
    description: '唯一锁单/解锁/重锁审批权限，可见机密资金方案与模型配置',
    accent: '#7C3AED',
    shortLabel: 'Mini · 锁单审批人',
  },
  {
    role: 'factory_yc',
    name: '悦驰工厂',
    title: '价格已脱敏',
    tag: '本厂批次',
    description: '仅见悦驰工厂批次与实装回填，客户原表与金额已自动隔离',
    accent: '#D97706',
    shortLabel: '悦驰工厂 · 价格已脱敏',
  },
  {
    role: 'factory_df',
    name: '丹凤工厂',
    title: '价格已脱敏',
    tag: '本厂批次',
    description: '仅见丹凤工厂批次与实装回填，客户原表与金额已自动隔离',
    accent: '#EA580C',
    shortLabel: '丹凤工厂 · 价格已脱敏',
  },
  {
    role: 'exec_boss',
    name: '管理层',
    title: '全局经营视图',
    tag: '只读 / 决策',
    description: '全局控制塔与机密预测资金摘要，可记录风险拍板，不改生产明细',
    accent: '#1E3A8A',
    shortLabel: '管理层 · 全局经营视图',
  },
];

export const ROLE_MAP: Record<Role, RoleMeta> = ROLES.reduce(
  (acc, item) => {
    acc[item.role] = item;
    return acc;
  },
  {} as Record<Role, RoleMeta>,
);
