<script setup lang="ts">
import { onActivated, onBeforeUnmount, onDeactivated, ref, shallowReactive, shallowRef, watch } from 'vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import { ApiError } from '@/composables/useApi'
import { SESSION_USER_ID, sessionDeleteErrorMessage, useSessionStore } from '@/stores/session'
import { useAgentStore } from '@/stores/agent'
import type { Session } from '@/types'

const sessionStore = useSessionStore()
const agentStore = useAgentStore()
interface DeleteOwner {
  readonly routeApp: string
  readonly storageApp: string
  readonly userId: string
  readonly sessionId: string
  readonly target: Readonly<Session>
  readonly epoch: number
}
const deleteTarget = shallowRef<DeleteOwner | null>(null)
const endStoppedTarget = shallowRef<DeleteOwner | null>(null)
const endStoppedCache = ref<string | null>(null)
const pendingDeletes = shallowReactive(new Map<string, DeleteOwner>())
const viewActive = ref(true)
let ownerEpoch = 0
let currentOwner: DeleteOwner | null = null

function pendingKey(storageApp: string, userId: string, sessionId: string): string {
  return JSON.stringify([storageApp, userId, sessionId])
}
function keyOf(owner: DeleteOwner): string {
  return pendingKey(owner.storageApp, owner.userId, owner.sessionId)
}
function canBeginDelete(target: Session): boolean {
  const app = agentStore.currentAgent
  return viewActive.value && !!app && sessionStore.currentApp === app
    && target.user_id === SESSION_USER_ID && !!target.app_name && !!target.id
    && !pendingDeletes.has(pendingKey(target.app_name, target.user_id, target.id))
}
function owns(owner: DeleteOwner): boolean {
  return viewActive.value && currentOwner === owner && owner.epoch === ownerEpoch
    && agentStore.currentAgent === owner.routeApp && sessionStore.currentApp === owner.routeApp
    && owner.userId === SESSION_USER_ID
    && sessionStore.sessions.some(session => session.id === owner.sessionId
      && session.app_name === owner.storageApp && session.user_id === owner.userId)
}
function invalidateConfirmation() {
  ownerEpoch += 1
  currentOwner = null
  deleteTarget.value = null
  endStoppedTarget.value = null
  endStoppedCache.value = null
  // An already sent DELETE continues. Only its own finally releases its key.
}
function cancelConfirmation() {
  currentOwner = null
  deleteTarget.value = null
  endStoppedTarget.value = null
  endStoppedCache.value = null
}
function openDelete(target: Session) {
  if (!canBeginDelete(target)) return
  const owner: DeleteOwner = Object.freeze({ routeApp: agentStore.currentAgent!, storageApp: target.app_name,
    userId: SESSION_USER_ID, sessionId: target.id, target: Object.freeze({ ...target }), epoch: ownerEpoch })
  currentOwner = owner
  endStoppedTarget.value = null
  endStoppedCache.value = null
  deleteTarget.value = owner
}
function releaseRequest(owner: DeleteOwner) {
  const key = keyOf(owner)
  if (pendingDeletes.get(key) === owner) pendingDeletes.delete(key)
  if (currentOwner === owner && endStoppedTarget.value !== owner) currentOwner = null
}
watch(() => [agentStore.currentAgent, sessionStore.currentApp], invalidateConfirmation, { flush: 'sync' })
function deactivateView() {
  viewActive.value = false
  invalidateConfirmation()
}
onDeactivated(deactivateView)
onBeforeUnmount(deactivateView)
onActivated(() => { viewActive.value = true })

function formatTime(ts: number | null): string {
  if (!ts) return ''
  const d = new Date(ts * 1000)
  const mm = String(d.getMonth() + 1).padStart(2, '0')
  const dd = String(d.getDate()).padStart(2, '0')
  const hh = String(d.getHours()).padStart(2, '0')
  const mi = String(d.getMinutes()).padStart(2, '0')
  return `${mm}-${dd} ${hh}:${mi}`
}

function selectSession(session: Session) {
  sessionStore.selectSession(session.id)
}

async function createNew() {
  if (agentStore.currentAgent) {
    await sessionStore.createSession(agentStore.currentAgent)
  }
}

async function loadMore() {
  const app = agentStore.currentAgent
  if (!app || !viewActive.value) return
  const epoch = ownerEpoch
  const ownsRequest = () => viewActive.value && ownerEpoch === epoch && agentStore.currentAgent === app
  try {
    await sessionStore.loadMoreSessions(app, ownsRequest)
  } catch (error) {
    if (ownsRequest()) window.alert(sessionDeleteErrorMessage(error))
  }
}

async function confirmDelete() {
  const owner = deleteTarget.value
  deleteTarget.value = null
  if (!owner || !owns(owner) || pendingDeletes.has(keyOf(owner))) return
  pendingDeletes.set(keyOf(owner), owner)
  try {
    await sessionStore.deleteSession(owner.routeApp, owner.sessionId)
  } catch (error) {
    if (!owns(owner)) return
    if (error instanceof ApiError && error.code === 'SESSION_HAS_STOPPED_RUN') {
      const detail = error.detail as { cache_name?: unknown } | null
      endStoppedCache.value = typeof detail?.cache_name === 'string' ? detail.cache_name : null
      endStoppedTarget.value = owner
      return
    }
    window.alert(sessionDeleteErrorMessage(error))
  } finally {
    releaseRequest(owner)
  }
}

async function confirmEndAndDelete() {
  const owner = endStoppedTarget.value
  endStoppedTarget.value = null
  endStoppedCache.value = null
  if (!owner || !owns(owner) || pendingDeletes.has(keyOf(owner))) return
  pendingDeletes.set(keyOf(owner), owner)
  try {
    await sessionStore.deleteSession(owner.routeApp, owner.sessionId, { endStopped: true })
  } catch (error) {
    if (owns(owner)) window.alert(sessionDeleteErrorMessage(error))
  } finally {
    releaseRequest(owner)
  }
}

function sessionTitle(s: Readonly<Session>): string {
  return s.title || s.id.substring(0, 8)
}
</script>

<template>
  <div class="session-list">
    <div class="session-header">
      <span class="session-label">Sessions</span>
      <button class="btn-new" @click="createNew" title="New session">+</button>
    </div>
    <div class="session-items">
      <div
        v-for="s in sessionStore.sessions"
        :key="s.id"
        class="session-item"
        :class="{ active: s.id === sessionStore.currentSessionId }"
        @click="selectSession(s)"
      >
        <div class="session-info">
          <span class="session-title">{{ sessionTitle(s) }}</span>
          <span class="session-time">{{ formatTime(s.last_update_time || s.created_at) }}</span>
        </div>
        <button class="del-btn" :disabled="!canBeginDelete(s)" @click.stop="openDelete(s)" title="Delete">&times;</button>
      </div>
      <div v-if="sessionStore.sessions.length === 0" class="session-empty">
        No sessions yet
      </div>
      <button v-if="sessionStore.nextSessionsCursor" class="btn-load-more" :disabled="sessionStore.loadingMoreSessions" @click="loadMore">
        {{ sessionStore.loadingMoreSessions ? 'Loading...' : 'Load more' }}
      </button>
    </div>
    <ConfirmDialog
      v-if="deleteTarget"
      title="Delete Session"
      :message="`Delete '${sessionTitle(deleteTarget.target)}'? This removes its conversation, completed run journal, and chat history. Running tasks must be stopped first.`"
      confirmText="Delete"
      confirmVariant="danger"
      @confirm="confirmDelete"
      @cancel="cancelConfirmation"
    />
    <ConfirmDialog
      v-if="endStoppedTarget"
      title="结束已停止的运行并删除会话"
      :message="`会话 '${sessionTitle(endStoppedTarget.target)}' 有一场已停止的引擎运行（cache/${endStoppedCache ?? '?'}）。结束它并删除会话？结束后不能再续跑。`"
      confirmText="结束并删除"
      confirmVariant="danger"
      @confirm="confirmEndAndDelete"
      @cancel="cancelConfirmation"
    />
  </div>
</template>

<style scoped>
.session-list {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: var(--bg-secondary);
}

.session-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px;
  border-bottom: 1px solid var(--border);
}

.session-label {
  font-size: 12px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.5px;
  color: var(--text-muted);
}

.btn-new {
  background: var(--bg-card);
  color: var(--accent);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  width: 24px;
  height: 24px;
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 0;
}
.btn-new:hover { background: var(--border); }

.btn-load-more {
  display: flex;
  align-items: center;
  justify-content: center;
  box-sizing: border-box;
  width: 100%;
  min-height: 32px;
  margin: 4px 0;
  padding: 6px 12px;
  background: var(--bg-card);
  color: var(--text-muted);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  font-size: 12px;
  line-height: 1.25;
  white-space: nowrap;
  cursor: pointer;
}
.btn-load-more:hover:not(:disabled) { background: var(--border); color: var(--text); }
.btn-load-more:disabled { opacity: 0.6; cursor: default; }

.session-items {
  flex: 1;
  overflow-y: auto;
  padding: 4px;
}

.session-item {
  padding: 8px 10px;
  margin: 2px 0;
  border-radius: var(--radius-sm);
  font-size: 12px;
  cursor: pointer;
  color: var(--text-muted);
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.session-item:hover { background: var(--bg-card); }
.session-item.active { background: var(--user-bg); color: var(--text); }

.session-info {
  display: flex;
  flex-direction: column;
  gap: 2px;
  flex: 1;
  min-width: 0;
}

.session-title {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.session-time {
  font-size: 10px;
  opacity: 0.7;
}

.del-btn {
  background: none;
  border: none;
  color: var(--text-muted);
  cursor: pointer;
  font-size: 16px;
  padding: 0 4px;
  flex-shrink: 0;
  line-height: 1;
}
.del-btn:hover { color: var(--error); }

.session-empty {
  padding: 16px;
  text-align: center;
  color: var(--text-muted);
  font-size: 12px;
}
</style>
