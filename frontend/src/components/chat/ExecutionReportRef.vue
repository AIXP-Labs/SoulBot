<script setup lang="ts">
import { computed, inject, onBeforeUnmount, ref, watch } from 'vue'
import { api, isAbortError } from '@/composables/useApi'
import { SESSION_USER_ID } from '@/stores/session'
import { REPORT_CONTEXT, type ReportRef } from '@/utils/executionReport'
import { selectorFor } from '@/utils/engineSource'
import { renderAgentMarkdown } from '@/utils/markdown'

const props = defineProps<{ reference: ReportRef }>()
const context = inject(REPORT_CONTEXT, null)
const text = ref('')
const next = ref(0)
const total = ref(0)
const complete = ref(false)
const busy = ref(false)
const message = ref<string | null>(null)
let controller: AbortController | null = null
let epoch = 0
let attempted = false
const html = computed(() => renderAgentMarkdown(text.value))
const statuses: Record<string, string> = {
  CACHE_EXPIRED: '原文已随缓存清理', REPORT_FILE_MISSING: '完整报告文件缺失',
  REPORT_DIGEST_MISMATCH: '原文SHA不匹配，无法核验', REPORT_UNBOUND: '报告身份无法绑定',
  REPORT_UNREADABLE: '完整报告无法读取',
}

function reset() {
  epoch++; controller?.abort(); controller = null
  attempted = false
  text.value = ''; next.value = 0; total.value = 0; complete.value = false; busy.value = false; message.value = null
}
watch(() => [context?.value.app, context?.value.session, context?.value.source?.source_id,
  context?.value.source?.trace_id, context?.value.source?.cache_name, context?.value.source === null, props.reference.sha], reset)
onBeforeUnmount(reset)

async function load() {
  if (busy.value || complete.value) return
  attempted = true
  const app = context?.value.app; const session = context?.value.session
  if (!app || !session) { message.value = '缺少会话绑定，无法读取原文'; return }
  const mine = epoch; controller = new AbortController(); busy.value = true; message.value = null
  const r = props.reference
  if (context?.value.source === null) { message.value = '运行来源存在冲突，无法读取原文'; busy.value = false; return }
  const params = new URLSearchParams({ offset: String(next.value) })
  const selector = selectorFor(r.cache, context?.value.source)
  if (selector?.source_id) params.set('source_id', selector.source_id)
  if (selector?.trace_id) params.set('trace_id', selector.trace_id)
  const url = `/apps/${encodeURIComponent(app)}/users/${encodeURIComponent(SESSION_USER_ID)}/sessions/${encodeURIComponent(session)}/engine/runs/${r.cache}/reports/${r.sha}?${params}`
  try {
    const page = await api<{ status: string; text: string | null; next_offset?: number; total_chars?: number; complete: boolean; sha256?: string }>(url, { signal: controller.signal })
    if (mine !== epoch) return
    if (page.status !== 'OK') { message.value = statuses[page.status] ?? '原文状态未知'; return }
    if (page.sha256 !== r.sha || !Number.isInteger(page.next_offset) || page.next_offset! < next.value ||
      (page.next_offset === next.value && !page.complete)) throw new Error('报告分页身份不匹配')
    text.value += page.text ?? ''; next.value = page.next_offset!; total.value = page.total_chars ?? next.value; complete.value = page.complete
  } catch (error) {
    if (mine === epoch && !isAbortError(error)) message.value = error instanceof Error ? error.message : String(error)
  } finally { if (mine === epoch) busy.value = false }
}
function toggled(event: Event) {
  if ((event.target as HTMLDetailsElement).open && !attempted && !busy.value) void load()
}
</script>

<template>
  <details class="eb-ref-part" data-testid="execution-report-ref" @toggle="toggled">
    <summary class="eb-label">{{ reference.title }}</summary>
    <div v-if="text" class="markdown-body eb-ref-part-body" v-html="html"></div>
    <p v-if="message" role="status">{{ message }}</p>
    <button v-if="message" class="report-load" type="button" :disabled="busy" @click="load">重试读取</button>
    <p v-if="busy" role="status">读取中…</p>
    <div v-if="text && !complete" class="report-progress">已读取 {{ next }} / {{ total }} 字符 <button class="report-load" type="button" :disabled="busy" @click="load">继续读取</button></div>
    <p v-if="complete" class="report-progress">原文读取完成 · SHA {{ reference.sha.slice(0, 12) }}</p>
  </details>
</template>

<style scoped>
.eb-ref-part { margin-top: 6px; border-top: 1px dashed var(--border, #666); padding-top: 4px; }
.eb-ref-part > summary { cursor: pointer; color: var(--text-muted, #999); font-size: 0.88em; }
.eb-ref-part-body { margin-top: 6px; }
.report-progress { margin: 8px 0; color: var(--text-muted); font-size: 0.9em; }
.report-load { margin-left: 4px; padding: 3px 8px; background: transparent; color: var(--text-muted, #999); border: 1px solid var(--border, #666); border-radius: 4px; cursor: pointer; font: inherit; }
.report-load:disabled { opacity: 0.5; cursor: default; }
</style>
