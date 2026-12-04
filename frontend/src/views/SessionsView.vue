<script setup lang="ts">
import { onActivated, onBeforeUnmount, onDeactivated, onMounted, ref, watch } from 'vue'
import { useAgentStore } from '@/stores/agent'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import { ApiError } from '@/composables/useApi'
import { sessionDeleteErrorMessage, useSessionStore } from '@/stores/session'
import type { Session } from '@/types'

const agentStore = useAgentStore()
const sessionStore = useSessionStore()
const loading = ref(true)
const loadError = ref('')
const deleting = ref(false)
const selectedIds = ref<string[]>([])
const showDeleteConfirm = ref(false)
let viewEpoch = 0
let agentsReady = false
let viewActive = true

async function loadAgentSessions() {
  if (!viewActive) return
  const epoch = ++viewEpoch
  let agentName: string | null | undefined
  const ownsRequest = () => viewActive && viewEpoch === epoch
    && (agentName === undefined || agentStore.currentAgent === agentName)
  selectedIds.value = []
  loading.value = true
  loadError.value = ''
  try {
    if (!agentsReady) {
      await agentStore.loadAgents(ownsRequest)
      if (!ownsRequest()) return
      agentsReady = true
    }
    agentName = agentStore.currentAgent
    if (agentName) await sessionStore.loadSessions(agentName, ownsRequest)
    else sessionStore.clearSessions()
  } catch {
    if (ownsRequest()) {
      loadError.value = agentsReady ? 'Could not load sessions.' : 'Could not load agents.'
    }
  } finally {
    if (ownsRequest()) loading.value = false
  }
}

onMounted(loadAgentSessions)

watch(() => agentStore.currentAgent, () => {
  if (agentsReady) void loadAgentSessions()
})

function deactivateView() {
  viewActive = false
  viewEpoch += 1
  sessionStore.cancelPendingReads()
  showDeleteConfirm.value = false
}

onDeactivated(deactivateView)
onBeforeUnmount(deactivateView)
onActivated(() => {
  if (viewActive) return
  viewActive = true
  void loadAgentSessions()
})

function formatDate(ts: number | null): string {
  if (!ts) return '—'
  return new Date(ts * 1000).toLocaleString()
}

function isSelected(id: string): boolean {
  return selectedIds.value.includes(id)
}

function toggleSelect(id: string) {
  const idx = selectedIds.value.indexOf(id)
  if (idx >= 0) {
    selectedIds.value.splice(idx, 1)
  } else {
    selectedIds.value.push(id)
  }
}

function toggleAll() {
  if (selectedIds.value.length === sessionStore.sessions.length) {
    selectedIds.value = []
  } else {
    selectedIds.value = sessionStore.sessions.map(s => s.id)
  }
}

async function deleteSelected() {
  const agentName = agentStore.currentAgent
  if (!agentName || deleting.value) return
  const ids = [...selectedIds.value]
  showDeleteConfirm.value = false
  deleting.value = true
  try {
    await sessionStore.deleteSessions(agentName, ids)
  } catch (error) {
    if (viewActive && agentStore.currentAgent === agentName) {
      // alpha.104 (doc 256 H5, Q15 甲): a bulk delete never ends a stopped engine run - the alert names the session(s) still
      // here so the human can end the run from its chat (engine view) or delete it alone with the confirmation
      const kept = error instanceof ApiError && error.code === 'SESSION_HAS_STOPPED_RUN'
        ? sessionStore.sessions.filter(s => ids.includes(s.id)).map(sessionTitle)
        : []
      window.alert(`Delete failed${kept.length ? ` (${kept.join(', ')})` : ''}: ${sessionDeleteErrorMessage(error)}`)
    }
  } finally {
    if (viewActive && agentStore.currentAgent === agentName) {
      const existingIds = new Set(sessionStore.sessions.map(session => session.id))
      selectedIds.value = selectedIds.value.filter(id => existingIds.has(id))
    }
    deleting.value = false
  }
}

function sessionTitle(s: Session): string {
  return s.title || s.id.substring(0, 12)
}

async function loadMore() {
  const app = agentStore.currentAgent
  if (!app || !viewActive) return
  const epoch = viewEpoch
  const ownsRequest = () => viewActive && viewEpoch === epoch && agentStore.currentAgent === app
  try {
    await sessionStore.loadMoreSessions(app, ownsRequest)
  } catch (error) {
    if (ownsRequest()) window.alert(sessionDeleteErrorMessage(error))
  }
}
</script>

<template>
  <div class="sessions-page">
    <div class="page-header">
      <h2>Sessions</h2>
      <span v-if="!loadError" class="badge">{{ sessionStore.sessions.length }}</span>
      <div class="header-actions" v-if="selectedIds.length > 0">
        <span class="selected-count">{{ selectedIds.length }} selected</span>
        <button class="btn-delete" :disabled="deleting" @click="showDeleteConfirm = true">Delete Selected</button>
      </div>
    </div>

    <div v-if="loading" class="loading">Loading sessions...</div>

    <div v-else-if="loadError" class="load-error">
      <p role="alert">{{ loadError }}</p>
      <button type="button" class="btn-retry" @click="loadAgentSessions">Retry</button>
    </div>

    <div v-else-if="sessionStore.sessions.length === 0" class="empty">No sessions</div>

    <div v-else class="sessions-table-wrap">
      <table class="sessions-table">
        <thead>
          <tr>
            <th class="col-check">
              <input type="checkbox" @change="toggleAll" :checked="selectedIds.length === sessionStore.sessions.length && sessionStore.sessions.length > 0" />
            </th>
            <th>Title</th>
            <th>Session ID</th>
            <th>Last Agent</th>
            <th>Created</th>
            <th>Last Updated</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="s in sessionStore.sessions" :key="s.id" :class="{ selected: isSelected(s.id) }">
            <td class="col-check">
              <input type="checkbox" :checked="isSelected(s.id)" @change="toggleSelect(s.id)" />
            </td>
            <td>{{ sessionTitle(s) }}</td>
            <td class="cell-id">{{ s.id.substring(0, 12) }}...</td>
            <td>{{ s.last_agent || '—' }}</td>
            <td>{{ formatDate(s.created_at) }}</td>
            <td>{{ formatDate(s.last_update_time) }}</td>
          </tr>
        </tbody>
      </table>
      <button v-if="sessionStore.nextSessionsCursor" :disabled="sessionStore.loadingMoreSessions" @click="loadMore">
        {{ sessionStore.loadingMoreSessions ? 'Loading...' : 'Load more' }}
      </button>
    </div>
    <ConfirmDialog
      v-if="showDeleteConfirm"
      title="Delete Sessions"
      :message="`Delete ${selectedIds.length} selected Session${selectedIds.length === 1 ? '' : 's'}? This removes their conversations, completed run journals, and chat history. Running tasks must be stopped first.`"
      confirmText="Delete"
      confirmVariant="danger"
      @confirm="deleteSelected"
      @cancel="showDeleteConfirm = false"
    />
  </div>
</template>

<style scoped>
.sessions-page {
  flex: 1;
  padding: 24px;
  overflow-y: auto;
}

.page-header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 20px;
}

.page-header h2 {
  font-size: 18px;
  font-weight: 600;
}

.header-actions {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 8px;
}

.selected-count {
  font-size: 12px;
  color: var(--text-muted);
}

.btn-delete {
  background: var(--error);
  color: white;
  border: none;
  border-radius: var(--radius-sm);
  padding: 4px 12px;
  font-size: 12px;
  cursor: pointer;
}
.btn-delete:hover { opacity: 0.9; }
.btn-delete:disabled { cursor: default; opacity: 0.6; }

.loading, .empty, .load-error {
  color: var(--text-muted);
  padding: 40px;
  text-align: center;
}

.load-error {
  color: var(--error);
}

.btn-retry {
  margin-top: 12px;
  padding: 6px 14px;
  background: var(--bg-card);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  cursor: pointer;
}

.btn-retry:hover {
  border-color: var(--accent);
}

.sessions-table-wrap {
  overflow-x: auto;
}

.sessions-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.sessions-table th,
.sessions-table td {
  padding: 10px 12px;
  text-align: left;
  border-bottom: 1px solid var(--border);
}

.sessions-table th {
  font-size: 11px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.5px;
  color: var(--text-muted);
  background: var(--bg-card);
}

.sessions-table tr:hover td {
  background: var(--accent-bg);
}

.sessions-table tr.selected td {
  background: var(--accent-bg);
}

.col-check {
  width: 40px;
  text-align: center;
}

.cell-id {
  font-family: var(--mono);
  font-size: 12px;
  color: var(--accent);
}
</style>
