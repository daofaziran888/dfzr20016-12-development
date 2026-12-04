<template>
  <section class="page review-queue" data-testid="review-queue">
    <header class="page-head">
      <div>
        <h2>待复核咨询</h2>
        <p class="page-desc">
          集中办理意图预测转出的低置信接续单，按首选主题和入队时间排队；点选咨询即可人工复核。
        </p>
      </div>
      <div class="page-actions">
        <label class="agent-box">
          <span>当前坐席</span>
          <input v-model="agent" data-testid="agent-name" placeholder="输入坐席姓名" />
        </label>
      </div>
    </header>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">仍待领取（含处理中/交接）</span>
        <strong class="stat-value">{{ pendingTotal }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已办结</span>
        <strong class="stat-value">{{ doneTotal }}</strong>
      </article>
    </div>

    <div class="queue-tabs" role="tablist">
      <button
        v-for="tab in tabs"
        :key="tab.value"
        type="button"
        class="queue-tab"
        :class="{ active: view === tab.value }"
        :data-testid="`tab-${tab.value}`"
        @click="switchView(tab.value)"
      >
        {{ tab.label }}
      </button>
    </div>

    <form class="filter-bar" @submit.prevent="reload(1)">
      <label class="filter-item">
        <span>首选主题</span>
        <input v-model="topicFilter" data-testid="filter-topic" placeholder="按首选主题检索" />
      </label>
      <label class="filter-item">
        <span>咨询编号</span>
        <input v-model="inquiryFilter" data-testid="filter-inquiry" placeholder="如 INQU-0007" />
      </label>
      <button class="btn" data-testid="queue-query" type="submit">查询</button>
      <button class="btn ghost" type="button" @click="resetFilters">重置条件</button>
    </form>

    <div class="table-scroll">
      <table class="data-table">
        <thead>
          <tr>
            <th>复核编号</th>
            <th>咨询编号</th>
            <th>咨询内容</th>
            <th>首选主题</th>
            <th>接续轮次</th>
            <th>入队时间</th>
            <th>队列状态</th>
            <th>领取人</th>
            <th>人工判定</th>
            <th>训练样本</th>
            <th>办理</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in rows" :key="String(row.id)" :data-testid="`queue-row-${row.id}`">
            <td>{{ row.复核编号 }}</td>
            <td>{{ row.咨询编号 }}</td>
            <td class="cell-content">{{ row.咨询内容 }}</td>
            <td>{{ row.首选主题 }}</td>
            <td>第 {{ row.接续轮次 }} 轮</td>
            <td>{{ row.入队时间 }}</td>
            <td><span class="queue-state" :data-state="row.队列状态">{{ row.队列状态 }}</span></td>
            <td>{{ row.领取人 || '—' }}</td>
            <td>{{ row.人工判定 || '—' }}</td>
            <td>{{ row.训练样本编号 || '—' }}</td>
            <td>
              <button class="link" type="button" :data-testid="`open-${row.id}`" @click="openTicket(row.id)">
                {{ view === 'done' ? '查看结论' : '办理复核' }}
              </button>
            </td>
          </tr>
          <tr v-if="!rows.length">
            <td colspan="11" class="empty-state">暂无{{ view === 'done' ? '已办结' : '待领取' }}咨询</td>
          </tr>
        </tbody>
      </table>
    </div>

    <footer class="page-foot queue-pager">
      <span>共 {{ total }} 条 · 第 {{ page }} / {{ totalPages }} 页</span>
      <span class="pager-actions">
        <button class="btn" type="button" :disabled="page <= 1" data-testid="prev-page" @click="reload(page - 1)">
          上一页
        </button>
        <button class="btn" type="button" :disabled="page >= totalPages" data-testid="next-page" @click="reload(page + 1)">
          下一页
        </button>
      </span>
    </footer>

    <div v-if="detail" class="modal-backdrop" data-testid="ticket-modal">
      <form class="modal ticket-modal" @submit.prevent>
        <h3>人工复核 · {{ detail.复核编号 }}</h3>
        <p class="ticket-meta">
          咨询 {{ detail.咨询编号 }} · 第 {{ detail.接续轮次 }} 轮接续 · 入队 {{ detail.入队时间 }}
        </p>
        <p class="ticket-content">{{ detail.咨询内容 }}</p>

        <dl class="dag-detail ticket-detail">
          <dt>原预测分类</dt><dd>{{ detail.原预测分类 }}</dd>
          <dt>队列状态</dt><dd>{{ detail.队列状态 }}（{{ detail.领取人 || '无人领取' }}）</dd>
          <dt>办理位置</dt><dd>{{ detail.办理位置 }}</dd>
          <dt>已受理判定</dt>
          <dd>
            <template v-if="detail.已受理判定来源">
              {{ detail.人工判定 || '—' }}（来自 {{ detail.已受理判定来源 }}，可沿用或改判）
            </template>
            <template v-else>无</template>
          </dd>
        </dl>

        <p class="occupy-hint" :class="{ blocked: !detail.可提交 }" data-testid="occupy-hint">
          {{ detail.占用提示 }}
        </p>

        <label class="create-field">
          <span>人工判定（首选主题）</span>
          <input v-model="judgment" data-testid="judgment-input" placeholder="确认或修正后的意图主题" />
        </label>
        <label class="create-field">
          <span>修正原因 / 复核说明</span>
          <input v-model="reason" data-testid="reason-input" placeholder="可选" />
        </label>

        <div v-if="trace" class="trace-box" data-testid="trace-box">
          <strong>样本追溯：</strong>
          <template v-if="trace.已办结">
            生效复核单 {{ trace.生效复核单 }} · 最终判定「{{ trace.最终人工判定 }}」·
            训练样本 {{ trace.训练样本 }}（{{ trace.样本状态 }}）
          </template>
          <template v-else>该咨询尚未有办结的复核结论。</template>
        </div>

        <p v-if="actionMessage" class="action-message" :class="{ error: actionError }" data-testid="action-message">
          {{ actionMessage }}
        </p>

        <div class="page-actions ticket-actions">
          <button class="btn" type="button" @click="detail = null">关闭</button>
          <template v-if="view === 'pending'">
            <button class="btn" type="button" data-testid="btn-claim" :disabled="!agent" @click="doClaim">领取</button>
            <button class="btn" type="button" data-testid="btn-draft" @click="doSaveDraft">保存草稿</button>
            <button class="btn" type="button" data-testid="btn-return" @click="doReturn">退回队列</button>
            <button class="btn" type="button" data-testid="btn-handover" @click="doHandover">交班</button>
            <button class="btn primary" type="button" data-testid="btn-submit" @click="doSubmit">提交复核</button>
          </template>
        </div>
      </form>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  claimTicket,
  getReviewTicket,
  handoverTicket,
  listReviewQueue,
  returnTicket,
  saveTicketDraft,
  submitTicket,
  traceReviewSample,
  type QueueDetail,
  type QueueRow,
  type QueueView,
} from '@/api/review-queue'

const PAGE_SIZE = 10

const tabs: { value: QueueView; label: string }[] = [
  { value: 'pending', label: '仍待领取' },
  { value: 'done', label: '已办结' },
]

const agent = ref('')
const view = ref<QueueView>('pending')
const rows = ref<QueueRow[]>([])
const total = ref(0)
const page = ref(1)
const topicFilter = ref('')
const inquiryFilter = ref('')
const detail = ref<QueueDetail | null>(null)
const judgment = ref('')
const reason = ref('')
const trace = ref<Record<string, unknown> | null>(null)
const actionMessage = ref('')
const actionError = ref(false)
const pendingTotal = ref(0)
const doneTotal = ref(0)

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / PAGE_SIZE)))

function resetFilters() {
  topicFilter.value = ''
  inquiryFilter.value = ''
  void reload(1)
}

function switchView(next: QueueView) {
  view.value = next
  void reload(1)
}

let requestSeq = 0
async function reload(targetPage = page.value) {
  const seq = ++requestSeq
  const result = await listReviewQueue(view.value, {
    topic: topicFilter.value.trim(),
    inquiry: inquiryFilter.value.trim(),
    page: targetPage,
    size: PAGE_SIZE,
  })
  if (seq !== requestSeq) return
  rows.value = result.items
  total.value = result.total
  page.value = result.page
  await loadCounts(seq)
}

async function loadCounts(seq: number) {
  const [pending, done] = await Promise.all([
    listReviewQueue('pending', { size: 1 }),
    listReviewQueue('done', { size: 1 }),
  ])
  if (seq !== requestSeq) return
  pendingTotal.value = pending.total
  doneTotal.value = done.total
}

async function openTicket(id: number) {
  actionMessage.value = ''
  actionError.value = false
  detail.value = await getReviewTicket(id, agent.value.trim())
  judgment.value = detail.value.人工判定 ?? ''
  reason.value = detail.value.修正原因 ?? ''
  trace.value = await traceReviewSample(Number(detail.value.关联咨询ID))
}

function requireAgent(): boolean {
  if (!agent.value.trim()) {
    actionError.value = true
    actionMessage.value = '请先在右上角填写当前坐席姓名'
    return false
  }
  return true
}

async function runAndRefresh(fn: () => Promise<{ ok: boolean; message: string }>) {
  if (!requireAgent() || !detail.value) return
  const result = await fn()
  actionError.value = !result.ok
  actionMessage.value = result.message
  if (result.ok) {
    await openTicket(detail.value.id)
    await reload()
  }
}

function doClaim() {
  if (!detail.value) return
  return runAndRefresh(() => claimTicket(detail.value!.id, agent.value.trim()))
}

function doSaveDraft() {
  if (!detail.value) return
  return runAndRefresh(() =>
    saveTicketDraft(detail.value!.id, agent.value.trim(), judgment.value, reason.value),
  )
}

function doSubmit() {
  if (!detail.value) return
  return runAndRefresh(() =>
    submitTicket(detail.value!.id, agent.value.trim(), judgment.value, reason.value),
  )
}

function doReturn() {
  if (!detail.value) return
  return runAndRefresh(() => returnTicket(detail.value!.id, agent.value.trim()))
}

function doHandover() {
  if (!detail.value) return
  return runAndRefresh(() => handoverTicket(detail.value!.id, agent.value.trim()))
}

onMounted(() => void reload(1))
</script>

<style scoped>
.agent-box {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--muted);
}
.agent-box input {
  padding: 8px;
  border: 1px solid #9eafa4;
  border-radius: 6px;
  min-width: 140px;
}
.queue-tabs {
  display: flex;
  gap: 8px;
  margin: 12px 0;
}
.queue-tab {
  border: 1px solid var(--border);
  background: #fff;
  border-radius: 8px;
  padding: 8px 18px;
  cursor: pointer;
  font: inherit;
}
.queue-tab.active {
  background: #175849;
  border-color: #175849;
  color: #fff;
  font-weight: 700;
}
.queue-state {
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 12px;
  white-space: nowrap;
}
.queue-state[data-state='待领取'] { background: #e2e8f0; color: #334155; }
.queue-state[data-state='处理中'] { background: #dbeafe; color: #1d4ed8; }
.queue-state[data-state='已交接'] { background: #fef3c7; color: #b45309; }
.queue-state[data-state='已办结'] { background: #dcfce7; color: #15803d; }
.cell-content { max-width: 260px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.queue-pager { align-items: center; }
.pager-actions { display: flex; gap: 8px; }
.ticket-modal { width: min(640px, 100%); }
.ticket-meta { color: var(--muted); font-size: 13px; margin: 4px 0; }
.ticket-content {
  background: #f6f8fb;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px;
  font-size: 14px;
}
.ticket-detail { grid-template-columns: 120px 1fr; margin: 12px 0; }
.occupy-hint {
  border-left: 4px solid #15803d;
  background: #f0fdf4;
  padding: 8px 12px;
  border-radius: 4px;
  font-size: 13px;
}
.occupy-hint.blocked {
  border-left-color: #b45309;
  background: #fffbeb;
}
.trace-box {
  background: #eef2ff;
  border: 1px solid #c7d2fe;
  border-radius: 8px;
  padding: 10px;
  font-size: 13px;
  margin: 10px 0;
}
.action-message { font-size: 13px; color: #15803d; }
.action-message.error { color: #b42318; }
.ticket-actions { flex-wrap: wrap; }
</style>
