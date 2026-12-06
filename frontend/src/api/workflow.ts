/** 污染事件分段处置结案 + 流域调查交界联动的接口封装。 */
import { request } from './client'

export type SegmentStatus = string

export interface WorkflowSegment {
  id: number
  key: string
  segment_name: string
  kind: 'reach' | 'boundary' | string
  scope: string
  scope_keys: string[]
  status: SegmentStatus
  owner_role?: string
  eliminated_at?: string | null
  receipt_id?: number | null
  scope_at_sign?: string
  remark?: string
  progress_log?: { at: string; note: string; operator: string }[]
}

export interface DisposalReceipt {
  id: number
  receipt_no: string
  receipt_type: string
  title: string
  event_id: number
  event_code?: string
  segment_id: number
  segment_key: string
  segment_name: string
  scope_snapshot: string
  scope_keys_snapshot: string[]
  signed_at: string
  signed_by_role?: string
  signed_by?: string
  issued_via?: string
  status: string
  immutable: boolean
  linked_survey_ids: number[]
  remark?: string
}

export interface FollowUpSource {
  survey_id: number
  order_no?: string
  channel?: string
  order_kind?: string
  submitted_at?: string
  opened_at?: string
  investigator?: string
  requester?: string
  conclusion_key?: string
  conclusion?: string
  coverage_keys?: string[]
  verdict?: string | null
  decision_reason?: string
  decided_at?: string
}

export interface FollowUp {
  id: number
  event_id: number
  segment_key: string
  segment_name: string
  conclusion_key: string
  conclusion: string
  status: string
  source_results: FollowUpSource[]
  created_at?: string
  updated_at?: string
  closed_by_survey_id?: number | null
  closed_at?: string | null
}

export interface WorkflowLog {
  id: number
  ts: string
  actor: string
  role?: string
  action: string
  target?: string
  detail: string
}

export interface SurveyWorkflow {
  scenario?: string
  event_id: number
  event_code?: string
  order_no: string
  order_kind: string
  channel: string
  segment_key?: string
  scope?: string
  scope_keys?: string[]
  held_by?: string
  follow_up_id?: number | null
  conclusion_key?: string | null
  conclusion?: string | null
  coverage_keys?: string[]
  report?: Record<string, unknown> | null
  review?: Record<string, unknown> | null
  junction_route?: { verdict?: string; action?: string; reason?: string; decided_at?: string } | null
}

export interface LinkedSurvey {
  id: number
  status: string
  调查流域?: string
  调查内容?: string
  调查人?: string
  调查日期?: string
  workflow: SurveyWorkflow
}

export interface CaseGate {
  can_close: boolean
  blockers: string[]
  open_reaches: { id: number; key: string; name: string; status: string }[]
  open_follow_ups: { id: number; segment: string; conclusion_key: string; status: string }[]
  eliminated_count: number
  reach_count: number
}

export interface Decision {
  follow_up_id?: number
  survey_id: number
  order_no?: string
  channel?: string
  status: string
  submitted: boolean
  reviewed: boolean
  coverage_keys: string[]
  covers_junction: boolean
  eligible: boolean
  verdict: 'closer' | 'returned' | 'continued' | string
  action: string
  reason: string
}

export interface Reconciliation {
  at: string
  operator: string
  closed: boolean
  reconciled_follow_up_ids: number[]
  decisions: Decision[]
}

export interface WorkflowSnapshot {
  ok: boolean
  event: {
    id: number
    事件编号: string
    发生河段: string
    污染物: string
    污染范围: string
    处置措施: string
    记录人: string
    发生日期: string
    备注说明: string
    status: string
    pending: boolean
    abnormal: boolean
  }
  event_status: string
  segments: WorkflowSegment[]
  receipts: DisposalReceipt[]
  follow_ups: FollowUp[]
  logs: WorkflowLog[]
  survey_coverage: Record<string, { survey_id: number; order_no?: string; coverage_keys: string[]; reviewed_at?: string }>
  last_reconciliation: Reconciliation | null
  last_submission_worklist?: {
    survey_id: number
    uncovered_before: { segment_key: string; segment_name: string; receipt_no?: string }[]
    remaining_uncovered: unknown[]
  } | null
  surveys: LinkedSurvey[]
  case_gate: CaseGate
}

export interface WorkflowActionResult {
  ok: boolean
  message: string
  [key: string]: unknown
}

async function postJson<T>(path: string, body: Record<string, unknown> = {}): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  const data = (await response.json()) as T & { detail?: string }
  if (!response.ok) {
    throw new Error(data.detail ?? `接口返回 ${response.status}`)
  }
  return data
}

async function getJson<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) {
    const data = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(data.detail ?? `接口返回 ${response.status}`)
  }
  return (await response.json()) as T
}

export function getScenarioSnapshot(): Promise<WorkflowSnapshot> {
  return getJson<WorkflowSnapshot>('/api/pollution-workflow/scenario')
}

export function getWorkflow(eventId: number): Promise<WorkflowSnapshot> {
  return getJson<WorkflowSnapshot>(`/api/pollution_event/${eventId}/workflow`)
}

export function bootstrapScenario(reset = false): Promise<WorkflowActionResult & { snapshot?: WorkflowSnapshot }> {
  return postJson('/api/pollution-workflow/bootstrap', { reset })
}

export function eliminateSegment(
  eventId: number,
  segmentId: number,
  body: Record<string, unknown>,
): Promise<WorkflowActionResult> {
  return postJson(`/api/pollution_event/${eventId}/segments/${segmentId}/eliminate`, body)
}

export function progressSegment(
  eventId: number,
  segmentId: number,
  body: Record<string, unknown>,
): Promise<WorkflowActionResult> {
  return postJson(`/api/pollution_event/${eventId}/segments/${segmentId}/progress`, body)
}

export function closeCase(eventId: number, body: Record<string, unknown>): Promise<WorkflowActionResult> {
  return postJson(`/api/pollution_event/${eventId}/case-close`, body)
}

export function openJunctionInvestigation(
  eventId: number,
  body: Record<string, unknown>,
): Promise<WorkflowActionResult & { survey_id?: number; follow_up?: FollowUp }> {
  return postJson(`/api/pollution_event/${eventId}/junction/new-investigation`, body)
}

export function reconcileJunction(
  eventId: number,
  body: Record<string, unknown>,
): Promise<WorkflowActionResult & { reconciliation?: Reconciliation }> {
  return postJson(`/api/pollution_event/${eventId}/reconcile-junction`, body)
}

export function submitSupplement(
  surveyId: number,
  body: Record<string, unknown>,
): Promise<WorkflowActionResult> {
  return postJson(`/api/basin_survey/${surveyId}/submit-supplement`, body)
}

export function reviewSurvey(
  surveyId: number,
  body: Record<string, unknown>,
): Promise<WorkflowActionResult> {
  return postJson(`/api/basin_survey/${surveyId}/review`, body)
}
