<template>
  <section class="pw-panel" data-testid="pollution-workflow-panel">
    <header class="pw-head">
      <div>
        <h3>分段处置结案 · 流域调查交界联动</h3>
        <p class="pw-sub">
          值班员对东段 / 西段分别消除并签发保留签收范围的消除凭证；调查旧单补报与工作台新入口调查的同结论
          只合并为一项当前跟进；复核回写覆盖后核对哪份结果真正核销交界待办。
        </p>
      </div>
      <div class="pw-head-actions">
        <select v-model.number="eventId" class="pw-select" data-testid="pw-event-select" @change="load">
          <option v-for="ev in segmentedEvents" :key="ev.id" :value="ev.id">{{ ev.code }}（#{{ ev.id }}）</option>
        </select>
        <button class="btn" type="button" data-testid="pw-refresh" :disabled="loading" @click="load">刷新状态</button>
        <button class="btn ghost" type="button" data-testid="pw-reset-scenario" :disabled="busy !== ''" @click="resetScenario">
          复位标准场景
        </button>
      </div>
    </header>

    <p v-if="loading" class="pw-hint">工作流状态加载中…</p>
    <p v-if="errorMessage" class="error-text pw-banner" data-testid="pw-error">{{ errorMessage }}</p>
    <p v-if="notice" class="pw-notice pw-banner" data-testid="pw-notice">{{ notice }}</p>

    <template v-if="snap">
      <!-- 结案闸门 -->
      <div class="pw-gate" :class="{ blocked: !snap.case_gate.can_close }" data-testid="pw-case-gate">
        <div class="pw-gate-text">
          <strong>事件 {{ snap.event.事件编号 }} 当前状态：{{ snap.event_status }}</strong>
          <span v-if="snap.case_gate.can_close" class="pw-gate-ok">
            应消除河段 {{ snap.case_gate.eliminated_count }}/{{ snap.case_gate.reach_count }} 已解除，交界跟进均办结，允许整案结案。
          </span>
          <span v-else class="pw-gate-block">结案闸门未通过：{{ snap.case_gate.blockers.join('；') }}</span>
        </div>
        <button class="btn primary" type="button" data-testid="pw-close-case" :disabled="busy !== ''" @click="doCloseCase">
          分段齐备后整案结案归档
        </button>
      </div>

      <!-- 一、河段分段 -->
      <h4 class="pw-section-title">一、受影响河段分段消除（分别处置、分别签凭证）</h4>
      <div class="table-scroll">
        <table class="data-table pw-table" data-testid="pw-segment-table">
          <thead>
            <tr>
              <th>分段</th><th>类型</th><th>原河段范围（签收依据）</th><th>状态</th>
              <th>解除时间</th><th>凭证</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="seg in snap.segments" :key="seg.id" :data-testid="`pw-segment-${seg.key}`">
              <td>{{ seg.segment_name }}<br /><span class="pw-muted">{{ seg.key }}</span></td>
              <td>{{ seg.kind === 'reach' ? '受影响河段' : '交界核查段' }}</td>
              <td class="pw-scope">{{ seg.scope }}</td>
              <td><span class="pw-badge" :class="segmentStatusClass(seg.status)">{{ seg.status }}</span></td>
              <td>{{ seg.eliminated_at || '—' }}</td>
              <td>
                <button v-if="seg.receipt_id" class="link" type="button"
                        :data-testid="`pw-view-receipt-${seg.receipt_id}`" @click="scrollToReceipt(seg.receipt_id)">
                  凭证 #{{ seg.receipt_id }}
                </button>
                <span v-else class="pw-muted">未签发</span>
              </td>
              <td class="row-actions">
                <button v-if="seg.kind === 'reach' && seg.status !== '已解除'" class="btn primary pw-mini"
                        type="button" :data-testid="`pw-eliminate-${seg.key}`"
                        :disabled="busy !== ''" @click="doEliminate(seg)">
                  分段解除并签凭证
                </button>
                <button v-if="seg.kind === 'reach' && seg.status !== '已解除'" class="btn pw-mini"
                        type="button" :data-testid="`pw-progress-${seg.key}`"
                        :disabled="busy !== ''" @click="doProgress(seg)">
                  推进处置
                </button>
                <span v-if="seg.status === '已解除'" class="pw-muted">已消除</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- 二、凭证 -->
      <h4 class="pw-section-title">二、消除凭证 / 处置回执（签收范围快照永久保留、仍可查询）</h4>
      <div class="pw-receipt-grid">
        <article v-for="rc in snap.receipts" :key="rc.id" class="pw-receipt"
                 :id="`pw-receipt-card-${rc.id}`" :data-testid="`pw-receipt-${rc.id}`">
          <header>
            <strong>{{ rc.title }}</strong>
            <span class="pw-badge pw-badge-immutable">范围快照已封存</span>
          </header>
          <dl>
            <dt>凭证编号</dt><dd>{{ rc.receipt_no }}</dd>
            <dt>对应分段</dt><dd>{{ rc.segment_name }}（{{ rc.segment_key }}）</dd>
            <dt>签收时间</dt><dd>{{ rc.signed_at }}（{{ rc.signed_by_role }}：{{ rc.signed_by }}）</dd>
            <dt>签收时原河段范围</dt><dd class="pw-scope-snapshot" data-testid="`pw-receipt-scope-${rc.id}`">{{ rc.scope_snapshot }}</dd>
            <dt>关联调查单</dt><dd>{{ rc.linked_survey_ids.join('、') || '—' }}</dd>
            <dt>备注</dt><dd>{{ rc.remark || '—' }}</dd>
          </dl>
        </article>
        <p v-if="!snap.receipts.length" class="pw-muted">尚无消除凭证。</p>
      </div>

      <!-- 三、交界双入口 -->
      <h4 class="pw-section-title">三、交界处同一结论：旧单补报 + 工作台另一入口新调查（合并为一项当前跟进）</h4>
      <div class="analysis-form pw-form">
        <label>结论键（去重依据）
          <input v-model="conclusionKey" data-testid="pw-conclusion-key" placeholder="如 JUNCTION-CONCL-01" />
        </label>
        <label class="pw-grow">交界结论
          <input v-model="conclusion" data-testid="pw-conclusion-text" placeholder="填写交界处核查 / 补报结论" />
        </label>
        <label>覆盖河段键（逗号分隔）
          <input v-model="coverageText" data-testid="pw-coverage" placeholder="junction 或 east,junction" />
        </label>
        <label>值班员 / 操作人
          <input v-model="operator" data-testid="pw-operator" />
        </label>
        <label>事件经办人
          <input v-model="handler" data-testid="pw-handler" />
        </label>
        <label>复核员
          <input v-model="reviewer" data-testid="pw-reviewer" />
        </label>
      </div>
      <div class="pw-btn-row">
        <button class="btn primary" type="button" data-testid="pw-old-submit" :disabled="busy !== '' || !oldSurveyId"
                @click="submitOldOrder">
          ① 用调查员持有的东段旧单提交交界补报
        </button>
        <button class="btn" type="button" data-testid="pw-new-investigation" :disabled="busy !== ''"
                @click="openNewInvestigation">
          ② 事件工作台另一入口开办新交界处调查
        </button>
        <button class="btn primary" type="button" data-testid="pw-reconcile" :disabled="busy !== ''"
                @click="doReconcile">
          ③ 下一笔处置：核对哪份结果真能结掉交界待办
        </button>
      </div>

      <!-- 调查单流转 -->
      <h4 class="pw-section-title">流域调查单流转（提交报告 → 复核通过回写覆盖）</h4>
      <div class="table-scroll">
        <table class="data-table pw-table" data-testid="pw-survey-table">
          <thead>
            <tr><th>调查单</th><th>入口 / 范围</th><th>调查人</th><th>状态</th><th>交界路由</th><th>操作</th></tr>
          </thead>
          <tbody>
            <tr v-for="s in snap.surveys" :key="s.id" :data-testid="`pw-survey-${s.id}`">
              <td>
                #{{ s.id }} {{ s.workflow.order_no }}<br />
                <span class="pw-muted">{{ s.调查内容 }}</span>
              </td>
              <td>
                <span :class="s.workflow.channel === 'old_order' ? 'pw-channel-old' : 'pw-channel-new'">
                  {{ s.workflow.channel === 'old_order' ? '东段复查旧单' : '工作台新入口' }}
                </span>
                <br /><span class="pw-muted">{{ (s.workflow.scope_keys || []).join(',') }}</span>
              </td>
              <td>{{ s.调查人 }}</td>
              <td><span class="pw-badge" :class="surveyStatusClass(s.status)">{{ s.status }}</span></td>
              <td>
                <span v-if="s.workflow.junction_route"
                      class="pw-verdict" :class="verdictClass(s.workflow.junction_route.verdict)">
                  {{ verdictText(s.workflow.junction_route.verdict) }}
                </span>
                <span v-else class="pw-muted">—</span>
              </td>
              <td class="row-actions">
                <button v-if="s.status === '待调查'" class="link" type="button"
                        :data-testid="`pw-start-survey-${s.id}`" :disabled="busy !== ''"
                        @click="startSurvey(s)">开始调查</button>
                <button v-if="s.status === '调查中'" class="link" type="button"
                        :data-testid="`pw-submit-survey-${s.id}`" :disabled="busy !== ''"
                        @click="submitSurvey(s)">提交报告</button>
                <button v-if="s.status === '已报告'" class="link" type="button"
                        :data-testid="`pw-review-survey-${s.id}`" :disabled="busy !== ''"
                        @click="reviewSurveyRow(s)">复核通过并回写</button>
                <span v-if="s.status === '已复核'" class="pw-muted">已复核回写</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="snap.last_submission_worklist" class="pw-worklist" data-testid="pw-worklist">
        最近一次提交时从回执取得的尚未覆盖河段：
        <strong v-if="snap.last_submission_worklist.uncovered_before.length">
          {{ snap.last_submission_worklist.uncovered_before.map((u) => u.segment_name).join('、') }}
        </strong>
        <span v-else>无（回执河段均已有调查覆盖）</span>
      </p>

      <!-- 四、跟进与核对结论 -->
      <h4 class="pw-section-title">四、当前交界跟进（同结论仅一项）与核对结论</h4>
      <div v-for="fu in snap.follow_ups" :key="fu.id" class="pw-fu" :data-testid="`pw-followup-${fu.id}`">
        <header>
          <strong>跟进 #{{ fu.id }} · {{ fu.segment_name }} · {{ fu.conclusion_key }}</strong>
          <span class="pw-badge" :class="fu.status === '已办结' ? 'pw-badge-done' : 'pw-badge-open'">{{ fu.status }}</span>
          <span v-if="fu.closed_by_survey_id" class="pw-muted">核销调查单 #{{ fu.closed_by_survey_id }}</span>
        </header>
        <p class="pw-fu-conclusion">结论：{{ fu.conclusion }}</p>
        <ul class="pw-source-list">
          <li v-for="src in fu.source_results" :key="`${fu.id}-${src.survey_id}`">
            调查单 #{{ src.survey_id }}（{{ src.order_no }} / {{ channelText(src.channel) }}）
            <template v-if="src.verdict">
              → <span class="pw-verdict" :class="verdictClass(src.verdict)">{{ verdictText(src.verdict) }}</span>
              <span class="pw-muted">：{{ src.decision_reason }}</span>
            </template>
          </li>
        </ul>
      </div>
      <p v-if="!snap.follow_ups.length" class="pw-muted">尚未形成交界跟进；提交交界结果或开办新调查后自动合并生成。</p>

      <div v-if="snap.last_reconciliation" class="pw-recon" data-testid="pw-reconciliation">
        <h5>最近一笔核对（{{ snap.last_reconciliation.at }} · {{ snap.last_reconciliation.operator }}）</h5>
        <table class="data-table pw-table">
          <thead><tr><th>结果</th><th>提交</th><th>复核</th><th>覆盖交界</th><th>核对判定</th><th>理由</th></tr></thead>
          <tbody>
            <tr v-for="d in snap.last_reconciliation.decisions" :key="`${d.follow_up_id}-${d.survey_id}`"
                :data-testid="`pw-decision-${d.survey_id}`">
              <td>#{{ d.survey_id }} {{ d.order_no }}</td>
              <td>{{ d.submitted ? '是' : '否' }}</td>
              <td>{{ d.reviewed ? '是' : '否' }}</td>
              <td>{{ d.covers_junction ? '是' : '否' }}</td>
              <td><span class="pw-verdict" :class="verdictClass(d.verdict)">{{ verdictText(d.verdict) }}（{{ d.action }}）</span></td>
              <td class="pw-reason">{{ d.reason }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- 五、日志 -->
      <h4 class="pw-section-title">五、分段处置与联动流转日志</h4>
      <ul class="pw-logs" data-testid="pw-logs">
        <li v-for="log in reversedLogs" :key="log.id">
          <span class="pw-log-ts">{{ log.ts }}</span>
          <span class="pw-log-actor">{{ log.role || '' }}·{{ log.actor }}</span>
          <span class="pw-log-action">{{ log.action }}</span>
          <span class="pw-log-detail">{{ log.detail }}</span>
        </li>
      </ul>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { runAction } from '@/api/backend-service'
import {
  bootstrapScenario,
  closeCase,
  eliminateSegment,
  getScenarioSnapshot,
  getWorkflow,
  openJunctionInvestigation,
  progressSegment,
  reconcileJunction,
  reviewSurvey,
  submitSupplement,
  type WorkflowSegment,
  type WorkflowSnapshot,
} from '@/api/workflow'
import { listEntries } from '@/api/backend-service'

interface SegmentedEventOption {
  id: number
  code: string
}

const snap = ref<WorkflowSnapshot | null>(null)
const eventId = ref<number>(9)
const segmentedEvents = ref<SegmentedEventOption[]>([])
const loading = ref(false)
const busy = ref('')
const errorMessage = ref('')
const notice = ref('')

const conclusionKey = ref('JUNCTION-CONCL-01')
const conclusion = ref('交界断面核查结论：污染带止于东西交界断面，交界水质达标，交界处风险可控。')
const coverageText = ref('junction')
const operator = ref('刘值（值班员）')
const handler = ref('周监察（事件经办人）')
const reviewer = ref('赵核（复核员）')

const oldSurveyId = computed<number | null>(() => {
  const old = snap.value?.surveys.find((s) => s.workflow.channel === 'old_order')
  return old ? old.id : null
})

const reversedLogs = computed(() => [...(snap.value?.logs ?? [])].reverse())

function parseCoverage(): string[] {
  return coverageText.value
    .split(/[,，\s]+/)
    .map((item) => item.trim())
    .filter(Boolean)
}

function segmentStatusClass(status: string): string {
  if (status === '已解除') return 'pw-badge-done'
  if (status === '处置中') return 'pw-badge-open'
  if (status === '已核对') return 'pw-badge-done'
  return 'pw-badge-neutral'
}

function surveyStatusClass(status: string): string {
  if (status === '已复核' || status === '已报告') return 'pw-badge-done'
  if (status === '需补充') return 'pw-badge-warn'
  return 'pw-badge-open'
}

function verdictText(verdict?: string | null): string {
  switch (verdict) {
    case 'closer':
      return '真能结掉待办'
    case 'returned':
      return '转回'
    case 'continued':
      return '接续处理'
    default:
      return verdict || '—'
  }
}

function verdictClass(verdict?: string | null): string {
  return `pw-verdict-${verdict || 'none'}`
}

function channelText(channel?: string): string {
  if (channel === 'old_order') return '东段复查旧单'
  if (channel === 'workbench_followup') return '工作台新入口'
  return channel || '—'
}

function scrollToReceipt(receiptId: number): void {
  document.getElementById(`pw-receipt-card-${receiptId}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

async function load(): Promise<void> {
  loading.value = true
  errorMessage.value = ''
  try {
    snap.value = await getWorkflow(eventId.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '工作流状态读取失败'
  } finally {
    loading.value = false
  }
}

async function runBusy(label: string, task: () => Promise<{ ok?: boolean; message?: string }>): Promise<void> {
  if (busy.value) return
  busy.value = label
  errorMessage.value = ''
  notice.value = ''
  try {
    const result = await task()
    if (result && result.ok === false) {
      throw new Error(result.message || '操作未成功')
    }
    notice.value = result?.message || '操作完成，状态已刷新'
    await load()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  } finally {
    busy.value = ''
  }
}

function doEliminate(seg: WorkflowSegment): void {
  void runBusy(`eliminate-${seg.id}`, () =>
    eliminateSegment(eventId.value, seg.id, { operator: operator.value, actor_role: '值班员' }))
}

function doProgress(seg: WorkflowSegment): void {
  void runBusy(`progress-${seg.id}`, () =>
    progressSegment(eventId.value, seg.id, {
      operator: operator.value,
      remark: '值班员持续处置并加密监测',
    }))
}

function doCloseCase(): void {
  void runBusy('close-case', () => closeCase(eventId.value, { operator: handler.value }))
}

function submitOldOrder(): void {
  const sid = oldSurveyId.value
  if (sid === null) {
    errorMessage.value = '未找到调查员持有的东段复查旧单'
    return
  }
  void runBusy('old-submit', () =>
    submitSupplement(sid, {
      conclusion_key: conclusionKey.value.trim(),
      conclusion: conclusion.value,
      segment_key: 'junction',
      coverage_keys: ['east', 'junction'],
      actual_coverage: '整个东段复查并补测交界处断面',
      investigator: '陈查（调查员）',
      operator: operator.value,
    }))
}

function openNewInvestigation(): void {
  void runBusy('new-investigation', () =>
    openJunctionInvestigation(eventId.value, {
      conclusion_key: conclusionKey.value.trim(),
      conclusion: conclusion.value,
      handler: handler.value,
      reason: '事件工作台交界处跟进入口办理新一轮跟进请求',
    }))
}

function doReconcile(): void {
  void runBusy('reconcile', () => reconcileJunction(eventId.value, { operator: operator.value }))
}

function startSurvey(s: WorkflowSnapshot['surveys'][number]): void {
  void runBusy(`start-${s.id}`, () => runAction('basin_survey', s.id, '开始调查'))
}

function submitSurvey(s: WorkflowSnapshot['surveys'][number]): void {
  const coverage = parseCoverage().length ? parseCoverage() : (s.workflow.scope_keys ?? ['junction'])
  void runBusy(`submit-${s.id}`, () =>
    submitSupplement(s.id, {
      conclusion_key: conclusionKey.value.trim(),
      conclusion: conclusion.value,
      segment_key: s.workflow.segment_key || 'junction',
      coverage_keys: coverage,
      investigator: s.调查人,
    }))
}

function reviewSurveyRow(s: WorkflowSnapshot['surveys'][number]): void {
  const reportCoverage = (s.workflow.report?.coverage_keys as string[] | undefined) ?? []
  const coverage = parseCoverage().length ? parseCoverage() : (reportCoverage.length ? reportCoverage : s.workflow.scope_keys ?? [])
  void runBusy(`review-${s.id}`, () =>
    reviewSurvey(s.id, { reviewer: reviewer.value, coverage_keys: coverage }))
}

function resetScenario(): void {
  void runBusy('reset', async () => {
    const result = await bootstrapScenario(true)
    if (typeof result.event_id === 'number') {
      eventId.value = result.event_id
    }
    return result
  })
}

onMounted(async () => {
  try {
    const page = await listEntries('pollution_event', {})
    segmentedEvents.value = page.items
      .map((row) => {
        const wf = (row as unknown as { workflow?: { segments?: unknown[] } }).workflow
        return { id: Number(row.id), code: String(row['事件编号'] ?? `事件#${row.id}`), has: Array.isArray(wf?.segments) && (wf?.segments?.length ?? 0) > 0 }
      })
      .filter((item) => item.has)
      .map(({ id, code }) => ({ id, code }))
  } catch {
    // 选择器失败不阻塞主面板（标准场景固定为 POLL-2026-009 / id=9）。
  }
  try {
    const scenario = await getScenarioSnapshot()
    eventId.value = scenario.event.id
  } catch {
    // 场景尚未引导时，load() 会展示错误并可通过「复位标准场景」初始化。
  }
  await load()
})
</script>

<style scoped>
.pw-panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px;
  margin: 12px 0 18px;
}
.pw-head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; flex-wrap: wrap; }
.pw-head h3 { margin: 0 0 4px; font-size: 16px; }
.pw-sub { margin: 0; color: var(--muted); font-size: 12.5px; max-width: 760px; line-height: 1.6; }
.pw-head-actions { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.pw-select { padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; font-size: 13px; background: #fff; }
.pw-hint { color: var(--muted); font-size: 13px; }
.pw-banner { padding: 8px 12px; border-radius: 6px; font-size: 13px; }
.pw-notice { background: #ecfdf3; color: #067647; border: 1px solid #abefc6; }
.pw-gate {
  display: flex; justify-content: space-between; align-items: center; gap: 12px;
  border: 1px solid #abefc6; background: #f0fdf4; border-radius: 8px; padding: 10px 14px; margin: 12px 0;
}
.pw-gate.blocked { border-color: #fecdca; background: #fef3f2; }
.pw-gate-text { display: flex; flex-direction: column; gap: 4px; font-size: 13px; }
.pw-gate-ok { color: #067647; }
.pw-gate-block { color: #b42318; }
.pw-section-title { font-size: 14px; margin: 18px 0 8px; padding-left: 8px; border-left: 3px solid var(--brand); }
.pw-table { font-size: 12.5px; }
.pw-mini { padding: 3px 8px; font-size: 12px; }
.pw-muted { color: var(--muted); font-size: 12px; }
.pw-scope { min-width: 220px; line-height: 1.5; }
.pw-badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; white-space: nowrap; }
.pw-badge-done { background: #dcfce7; color: #166534; }
.pw-badge-open { background: #ffedd5; color: #9a3412; }
.pw-badge-warn { background: #fee2e2; color: #991b1b; }
.pw-badge-neutral { background: #eef2f7; color: #475569; }
.pw-badge-immutable { background: #e0e7ff; color: #3730a3; margin-left: 8px; }
.pw-receipt-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); gap: 10px; }
.pw-receipt { border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; background: #fbfcfe; }
.pw-receipt header { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 6px; }
.pw-receipt dl { margin: 0; display: grid; grid-template-columns: 92px 1fr; gap: 4px 8px; font-size: 12.5px; }
.pw-receipt dt { color: var(--muted); }
.pw-receipt dd { margin: 0; line-height: 1.5; }
.pw-scope-snapshot { font-weight: 600; color: #1e3a8a; }
.pw-form { margin: 8px 0; }
.pw-form label { min-width: 150px; }
.pw-form .pw-grow { flex: 1; min-width: 240px; }
.pw-form input { width: 100%; }
.pw-btn-row { display: flex; gap: 10px; flex-wrap: wrap; margin: 10px 0 4px; }
.pw-worklist { font-size: 12.5px; color: var(--muted); background: #f8fafc; border: 1px dashed var(--border); border-radius: 6px; padding: 8px 10px; }
.pw-channel-old { color: #92400e; background: #fef3c7; padding: 1px 6px; border-radius: 4px; font-size: 12px; }
.pw-channel-new { color: #1d4ed8; background: #dbeafe; padding: 1px 6px; border-radius: 4px; font-size: 12px; }
.pw-verdict { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 12px; font-weight: 600; }
.pw-verdict-closer { background: #dcfce7; color: #166534; }
.pw-verdict-returned { background: #fef3c7; color: #92400e; }
.pw-verdict-continued { background: #e0e7ff; color: #3730a3; }
.pw-verdict-none { background: #eef2f7; color: #475569; }
.pw-fu { border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; margin-bottom: 10px; background: #fbfcfe; }
.pw-fu header { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.pw-fu-conclusion { font-size: 13px; margin: 6px 0; }
.pw-source-list { margin: 0; padding-left: 18px; font-size: 12.5px; line-height: 1.9; }
.pw-recon { margin-top: 10px; }
.pw-recon h5 { margin: 0 0 6px; font-size: 13px; }
.pw-reason { min-width: 260px; line-height: 1.5; }
.pw-logs { list-style: none; margin: 0; padding: 0; max-height: 320px; overflow-y: auto; border: 1px solid var(--border); border-radius: 8px; }
.pw-logs li { display: grid; grid-template-columns: 140px 150px 110px 1fr; gap: 8px; padding: 6px 10px; font-size: 12px; border-bottom: 1px solid #f0f2f5; line-height: 1.5; }
.pw-logs li:last-child { border-bottom: none; }
.pw-log-ts { color: var(--muted); }
.pw-log-actor { color: #334155; }
.pw-log-action { color: var(--brand); font-weight: 600; }
.pw-log-detail { color: #374151; }
@media (max-width: 900px) {
  .pw-logs li { grid-template-columns: 1fr; gap: 2px; }
}
</style>
