<script setup lang="ts">
import { computed } from 'vue'
import type { ToolActivityGroup } from '@/utils/toolActivities'
import { formatClock, formatStamp } from '@/utils/i18n'

const props = defineProps<{ group: ToolActivityGroup }>()
const label = computed(() => {
  const c = props.group.counts
  const parts: string[] = []
  if (c.running) parts.push(`执行中 ${c.running} 项`)
  if (c.error) parts.push(`返回错误 ${c.error} 项`)
  if (c.unconfirmed) parts.push(`结果未确认 ${c.unconfirmed} 项`)
  if (c.returned) parts.push(`已返回 ${c.returned} 项`)
  return `工具活动 · ${parts.join(' · ')}`
})
function detail(message: ToolActivityGroup['rows'][number]['message']) {
  return message.toolPayload === undefined ? message.text : JSON.stringify(message.toolPayload, null, 2)
}
</script>

<template>
  <section class="tool-activity-group" :class="{ 'has-error': group.counts.error, 'is-running': group.counts.running, 'is-unconfirmed': group.counts.unconfirmed }" data-testid="tool-activity-group">
    <details>
      <summary class="tool-activity-summary">
        <span v-if="group.counts.running" class="tool-activity-pulse" aria-hidden="true"></span>
        <span :role="group.counts.error ? 'alert' : 'status'">{{ label }}</span>
        <span class="tool-activity-hint">详情</span>
      </summary>
      <p v-if="group.counts.unconfirmed" class="tool-activity-note">调用与返回未能完整关联；这不代表执行成功，也不会重新执行。</p>
      <p v-if="group.counts.error" class="tool-activity-note">有工具返回错误，请查看原始返回。普通“已返回”不代表业务成功。</p>
      <div v-for="row in group.rows" :key="row.index" class="msg tool-activity-record" :class="row.message.type">
        <div class="tool-summary">
          {{ row.message.type === 'tool-call' ? '调用' : '返回' }} · {{ row.message.author }} · {{ row.message.toolName || '未知工具' }}
          <span v-if="row.message.timestamp" :title="formatStamp(row.message.timestamp)"> · {{ formatClock(row.message.timestamp) }}</span>
        </div>
        <dl class="tool-activity-identity">
          <template v-if="row.message.toolId"><dt>调用 ID</dt><dd>{{ row.message.toolId }}</dd></template>
          <template v-if="row.message.eventId"><dt>事件 ID</dt><dd>{{ row.message.eventId }}</dd></template>
          <template v-if="row.message.invocationId"><dt>回合</dt><dd>{{ row.message.invocationId }}</dd></template>
          <template v-if="row.message.branch"><dt>分支</dt><dd>{{ row.message.branch }}</dd></template>
        </dl>
        <pre class="tool-detail">{{ detail(row.message) }}</pre>
      </div>
    </details>
  </section>
</template>

<style scoped>
.tool-activity-group { margin: 8px 0; border: 1px solid var(--border); border-radius: 8px; color: var(--text-muted); background: var(--bg-secondary); }
.tool-activity-summary { cursor: pointer; display: flex; align-items: center; flex-wrap: wrap; gap: 8px; padding: 8px 12px; font-size: .9rem; }
.tool-activity-summary::before { content: '▸'; font-size: .8em; }
details[open] > .tool-activity-summary::before { content: '▾'; }
.tool-activity-summary::-webkit-details-marker { display: none; }
.tool-activity-hint { margin-left: auto; font-size: .82em; }
.has-error { color: var(--error, #d33); border-color: var(--error, #d33); }
.is-running { border-color: var(--accent, #4a90e2); }
.is-unconfirmed { border-left: 3px solid var(--warning, #b08300); }
.tool-activity-pulse { width: 7px; height: 7px; border-radius: 50%; background: var(--accent, #4a90e2); animation: pulse 1.4s ease-in-out infinite; }
.tool-activity-note { padding: 0 12px; font-size: .85rem; }
.tool-activity-record { margin: 0 12px 12px; padding: 10px; border-top: 1px solid var(--border); color: var(--text); }
.tool-summary { overflow-wrap: anywhere; font-size: .85rem; }
.tool-activity-identity { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 2px 8px; margin: 6px 0; color: var(--text-muted); font-size: .78rem; }
.tool-activity-identity dt, .tool-activity-identity dd { margin: 0; overflow-wrap: anywhere; }
.tool-detail { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 360px; overflow: auto; font-family: var(--mono, monospace); font-size: .82rem; }
@keyframes pulse { 50% { opacity: .3; } }
@media (prefers-reduced-motion: reduce) { .tool-activity-pulse { animation: none; } }
</style>
