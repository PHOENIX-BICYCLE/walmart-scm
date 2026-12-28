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
  avatar: string;
  title: string;
  tag: string;
  description: string;
  formsToDrop: string;
  dutiesHint: string;
  guardHint: string;
  placeholder: string;
  accent: string;
  shortLabel: string;
};

export const ROLES: RoleMeta[] = [
  {
    role: 'ops_tang',
    name: '业务运营',
    avatar: '运',
    title: '',
    tag: '收单 / 算柜 / D7 / 最终 PO LIST',
    description:
      '负责收单异常校验、SH算柜、D7+Revision Log 双阶跟进、预测要货单核销、预约BV验货，并汇总输出最终版 PO LIST 对接飞书看板。',
    formsToDrop: 'Line Level 订单表 / Revision Log / 工厂返表 / PO List',
    dutiesHint: '说「算一下 260 柜子」「生成 260 D7」「登记 260 已提 Revision Log」「输出最终版 PO LIST 对接飞书」',
    guardHint: '锁单/驳回/解锁终审归锁单审批人；机密资金敞口不展示',
    placeholder:
      '直接对 O-Agent 说句话（如「看看今日 7 类超期预警」「输出最终版 PO LIST 对接飞书」），或直接把表单拖进来…',
    accent: '#2468F2',
    shortLabel: '业务运营',
  },
  {
    role: 'doc_gan',
    name: '自行车单证',
    avatar: '自',
    title: '',
    tag: 'BIKE 单证 · 船期 / 水单 / 产地证',
    description:
      '负责自行车（BIKE）要货单核销反查、BV验货水单付款登记、印尼 RCEP 产地证周更核销与延期保期船期核查。',
    formsToDrop: '自行车 PO List 核销表（.xlsx / .csv）',
    dutiesHint: '说「登记 262 验货水单已付」「查一下印尼产地证核销和缺口」「输出最终版 PO LIST 对接飞书」',
    guardHint: '严格隔离：仅可见自行车（BIKE）品类，自动隔离锂电单据与机密预测',
    placeholder:
      '对 O-Agent 说句话（如「查一下印尼产地证核销和缺口」「输出最终版 PO LIST」），或直接拖入自行车核销表…',
    accent: '#0D9488',
    shortLabel: '自行车单证',
  },
  {
    role: 'doc_he',
    name: '锂电与禧玛诺单证',
    avatar: '锂',
    title: '',
    tag: 'EBIKE 单证 · 船期 / 水单 / 核销',
    description:
      '负责锂电、配件及禧玛诺要货单核销反查、BV验货水单登记，以及交期风险下替代 on-time 保期船期核查。',
    formsToDrop: '锂电 / 配件 PO List 核销表（.xlsx / .csv）',
    dutiesHint: '说「登记 260 验货水单已付」「260 已查有替代保期船期」「输出最终版 PO LIST 对接飞书」',
    guardHint: '严格隔离：仅可见锂电与配件品类，自动隔离自行车单据与机密预测',
    placeholder:
      '对 O-Agent 说句话（如「登记 260 验货水单已付」「260 已查有替代保期船期」），或直接拖入锂电核销表…',
    accent: '#0891B2',
    shortLabel: '锂电与禧玛诺单证',
  },
  {
    role: 'approver_mini',
    name: '锁单审批人',
    avatar: '审',
    title: '',
    tag: 'D7 审批 · 唯一锁单 / 退回 / 解锁',
    description:
      '负责 D7/D9 方案拍板锁单、不同意退回重调、已锁单批次解锁/取消确认，以及审阅并同步最终版 PO LIST。',
    formsToDrop: 'Revision Log 修订表（可选，日常直接对话审批）',
    dutiesHint: '说「把 262 锁单」「不同意 262 方案退回重调」「把 260 解锁」或「输出最终版 PO LIST 对接飞书」',
    guardHint: '唯一拥有锁单、D7驳回重调、解锁与已锁批次正式取消终审权',
    placeholder:
      '直接对 O-Agent 下达审批指令（如「把 262 锁单」「不同意 262 方案退回重调」「输出最终版 PO LIST」）…',
    accent: '#1D4ED8',
    shortLabel: '锁单审批人',
  },
  {
    role: 'factory_yc',
    name: '悦驰工厂',
    avatar: '悦',
    title: '',
    tag: '悦驰本厂 · 返表回填 / 货好报验',
    description:
      '核对悦驰锂电订单实际可装柜数量（直接拖入算柜返表或一句话回填）、提前报货好申请验货及缺料交期预警。',
    formsToDrop: '悦驰工厂算柜返表（.xlsx / .csv，含 PO / Item / 实装数量）',
    dutiesHint: '直接拖入返表，或说「260 全部按原数回填」「260 货好申请验货」「260 缺料预计延期 5 天」',
    guardHint: '本厂严格隔离：客户单价、友商工厂、产地证与全局 PO LIST 均不可见',
    placeholder:
      '直接把悦驰算柜返表拖进来，或对 O-Agent 说「260 货好申请验货」「260 缺料预计延期 5 天」…',
    accent: '#D97706',
    shortLabel: '悦驰工厂',
  },
  {
    role: 'factory_df',
    name: '丹凤工厂',
    avatar: '丹',
    title: '',
    tag: '丹凤本厂 · 算柜返表 / 货好报验',
    description:
      '负责丹凤自行车订单算柜返表回传（直接拖入算柜返表或一句话回填）、提前报货好申请验货及物料交期预警。',
    formsToDrop: '丹凤工厂算柜返表（.xlsx / .csv，含 PO / Item / 实装数量）',
    dutiesHint: '直接拖入返表，或说「261 全部按原数回填」「261 货好申请验货」「看看今日本厂待办预警」',
    guardHint: '本厂严格隔离：客户单价、友商工厂、产地证与全局 PO LIST 均不可见',
    placeholder:
      '直接把丹凤算柜返表拖进来，或对 O-Agent 说「261 全部按原数回填」「261 货好申请验货」…',
    accent: '#EA580C',
    shortLabel: '丹凤工厂',
  },
  {
    role: 'exec_boss',
    name: '管理层',
    avatar: '管',
    title: '',
    tag: '全局总览 · 备料资金 / 风险拍板',
    description:
      '全局审阅 75 天备料预测与资金敞口、7 类超期预警、交期风险战略拍板，以及最终版 PO LIST 全局总表。',
    formsToDrop: '无需传表，全程直接对话查询或拍板',
    dutiesHint: '说「看看今日 7 类超期预警」「看 75 天备料预测和资金敞口」「输出最终版 PO LIST 对接飞书」',
    guardHint: '全局只读与风险决策，不直接改动一线排柜明细，保障生产防误改',
    placeholder:
      '直接对 O-Agent 说句话（如「看看今日 7 类超期预警」「输出最终版 PO LIST 对接飞书」）…',
    accent: '#1E3A8A',
    shortLabel: '管理层',
  },
];

export const BATCH_STATUS_LABEL: Record<string, string> = {
  DRAFT: '草稿',
  PLANNING: '规划中',
  MINI_REVIEW: '待锁单审批',
  LOCKED: '已锁单',
  CHANGE_REQUESTED: '变更申请中',
  UNLOCKED: '已解锁',
  RELOCKED: '已重新锁定',
  CANCELLED: '已取消',
};

export function formatBatchStatus(status?: string): string {
  if (!status) return '草稿';
  return BATCH_STATUS_LABEL[status] || status;
}

export function formatAgentDisplayName(tag?: string): string {
  if (tag && (tag.includes('Agent 1') || tag.includes('机密预测'))) {
    return 'O-Agent · 备料资金域';
  }
  return 'O-Agent · 订单智能体';
}

export const ROLE_MAP: Record<Role, RoleMeta> = ROLES.reduce(
  (acc, item) => {
    acc[item.role] = item;
    return acc;
  },
  {} as Record<Role, RoleMeta>,
);
