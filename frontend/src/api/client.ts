import axios from 'axios'

export const api = axios.create({
  baseURL: '/api/v1',
  timeout: 60000,
})

export interface ItemMapping {
  id: number
  sku_id: number
  market: string
  item_number: string
  upc?: string | null
  origin_country: string
  is_active_valid: boolean
  replaced_by_item_number?: string | null
  remark?: string | null
}

export interface Sku {
  id: number
  vendor_stock_nbr: string
  ea_material_code?: string | null
  frame_model_key?: string | null
  product_desc: string
  brand?: string | null
  category: string
  factory_code: string
  default_loading_port: string
  channel_attr: string
  season: string
  is_new_item: boolean
  lead_time_days: number
  vnpk_qty: number
  box_l_cm?: number | null
  box_w_cm?: number | null
  box_h_cm?: number | null
  gross_weight_kg?: number | null
  net_weight_kg?: number | null
  cbm_booking: number
  cbm_actual?: number | null
  std_load_40hq?: number | null
  std_load_40gp?: number | null
  units_per_row?: number | null
  allow_top_fill: boolean
  is_accessory_filler: boolean
  swelling_factor: number
  max_avail_qty?: number | null
  notes?: string | null
  item_mappings: ItemMapping[]
}

export interface PortWarehouse {
  id: number
  market: string
  whse_nbr: string
  port_code: string
  port_name: string
  port_group: string
  po_type: number
  channel_mode: string
  default_transit_days: number
  aliases: string[]
}

export interface PortPairRule {
  id: number
  market: string
  port_code_a: string
  port_code_b: string
  rule_type: string
  allow_ebike: boolean
  allow_pedal: boolean
  need_mini_approval: boolean
  notes?: string | null
}

export interface SystemRule {
  rule_key: string
  category: string
  label: string
  value_json: unknown
  description?: string | null
  updated_at?: string | null
}

export interface PoLine {
  id: number
  market: string
  dept_nbr?: string | null
  po_nbr: string
  po_line_nbr: string
  is_intention_order: boolean
  po_type: number
  event_code?: string | null
  season?: string | null
  buyer_name?: string | null
  po_create_date?: string | null
  item_number: string
  upc?: string | null
  vendor_stock_nbr?: string | null
  product_desc: string
  category: string
  factory_code: string
  loading_port: string
  origin_country: string
  whse_nbr?: string | null
  destination_raw: string
  port_code?: string | null
  qty_original: number
  qty_latest: number
  qty_suggested?: number | null
  qty_approved?: number | null
  ship_date_original?: string | null
  ship_date_latest?: string | null
  ship_date_revised?: string | null
  instore_date_original?: string | null
  status: string
  is_settled: boolean
  is_locked: boolean
  dispatch_blocked: boolean
  notes?: string | null
  open_exception_count: number
}

export interface PoException {
  id: number
  po_line_id?: number | null
  po_nbr: string
  item_number: string
  exception_type: string
  severity: string
  status: string
  allow_fcl_planning: boolean
  block_factory_dispatch: boolean
  suggested_action: string
  payload_json: Record<string, unknown>
  resolution_note?: string | null
  created_at?: string | null
}

export interface UploadSnapshot {
  id: number
  market: string
  source_type: string
  filename: string
  schema_variant?: string | null
  total_rows: number
  new_rows: number
  changed_rows: number
  exception_rows: number
  summary_json: Record<string, unknown>
  cpv_broadcast_text?: string | null
  created_at?: string | null
}

export interface PoDiff {
  id: number
  po_nbr: string
  po_line_nbr: string
  diff_type: string
  field_name?: string | null
  old_value?: string | null
  new_value?: string | null
  is_expected_pending_revision: boolean
  detail?: string | null
}

export interface AllocItem {
  id: number
  unit_id: number
  po_line_id?: number | null
  po_nbr: string
  po_type: number
  event_code?: string | null
  item_number: string
  product_desc: string
  destination: string
  port_code: string
  orig_qty: number
  sh_suggested_qty: number
  factory_confirmed_qty?: number | null
  cbm_per_unit: number
  std_load_40hq?: number | null
  units_per_row?: number | null
  is_accessory_filler: boolean
  is_locked: boolean
  is_settled: boolean
  needs_po_split: boolean
  planned_ship_date?: string | null
  planned_instore_date?: string | null
  formula_note?: string | null
  packing_note: string
}

export interface ContainerUnit {
  id: number
  plan_id: number
  seq_no: number
  container_label: string
  container_type: string
  color_hex: string
  factory_code: string
  loading_port: string
  origin_country: string
  port_codes_json: string[]
  destination_summary: string
  planned_ship_date?: string | null
  flow_instore_date?: string | null
  is_pure_sku: boolean
  total_qty: number
  total_cbm: number
  fill_ratio: number
  fill_status: string
  requires_mini_approval: boolean
  touches_settled_po: boolean
  needs_po_split: boolean
  violations_json: string[]
  packing_summary: string
  items: AllocItem[]
}

export interface ContainerPlan {
  id: number
  batch_id: number
  strategy_code: string
  strategy_label: string
  capacity_mode: string
  total_containers: number
  count_40hq: number
  count_40gp: number
  avg_fill_ratio: number
  avg_cbm: number
  total_qty_delta_pct: number
  unassigned_count: number
  approval_required_count: number
  settled_touched_count: number
  warnings_json: string[]
  unassigned_json: Array<{ po_nbr: string; item_number: string; destination: string; orig_qty: number; reason: string }>
  is_selected: boolean
  units: ContainerUnit[]
}

export interface ContainerBatchSummary {
  id: number
  batch_code: string
  title: string
  market: string
  factory_code: string
  capacity_mode: string
  selected_plan_id?: number | null
  status: string
  created_at?: string | null
}

export interface ContainerBatchDetail extends ContainerBatchSummary {
  plans: ContainerPlan[]
}

export interface RevisionItem {
  id: number
  batch_id: number
  supplier_name: string
  buyer_name: string
  po_nbr: string
  po_type: number
  event_code: string
  po_qty_carton: number
  po_ship_date?: string | null
  instore_date?: string | null
  item_number: string
  item_description: string
  loading_port: string
  destination: string
  revised_field: string
  new_value: string
  qty_delta?: number | null
  revision_reason: string
  rvsn_comment_text: string
  request_submit_date: string
  supplier_remark: string
  pm_comment: string
  rm_comment: string
}

export interface RevisionBatch {
  id: number
  batch_code: string
  title: string
  market: string
  form_type: string
  email_stage_status: string
  email_reviewer: string
  email_sent_at?: string | null
  email_approved_at?: string | null
  revlog_stage_status: string
  revlog_reviewer: string
  revlog_submitted_at?: string | null
  revlog_approved_at?: string | null
  email_draft_subject?: string | null
  email_draft_body?: string | null
  notes?: string | null
  created_at?: string | null
  items: RevisionItem[]
}

export interface DashboardSummary {
  kpis: {
    open_po_lines: number
    total_units: number
    unsettled_lines: number
    open_exceptions: number
    critical_exceptions: number
    container_batches: number
    pending_email_revisions: number
    pending_revlog_revisions: number
    sku_count: number
    port_count: number
  }
  charts: {
    by_status: Array<{ name: string; value: number }>
    by_factory: Array<{ name: string; code: string; value: number }>
    top_ports: Array<{ name: string; value: number }>
    exceptions_by_type: Array<{ name: string; value: number }>
  }
  sop_defaults: {
    df_allow_same_port_40_43: boolean
    yc_midwest_elwood_require_approval: boolean
    maap_flow_offset_days: number
    default_capacity_mode: string
  }
  sla_alerts: Array<{ level: string; category: string; ref: string; message: string }>
  sla_total: number
  recent_snapshots: UploadSnapshot[]
  recent_audit_logs: Array<{ id: number; entity_type: string; entity_id: string; action: string; detail_json: Record<string, unknown>; created_at?: string | null }>
}

export function extractErrorMessage(err: unknown, fallback = '操作失败'): string {
  if (axios.isAxiosError(err)) {
    const detail = err.response?.data?.detail
    if (typeof detail === 'string') return detail
    return err.message || fallback
  }
  return err instanceof Error ? err.message : fallback
}
