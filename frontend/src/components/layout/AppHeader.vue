<script setup lang="ts">
import { onMounted, onBeforeUnmount, computed, ref } from 'vue'
import { useTheme } from '@/composables/useTheme'
import { useAgentStore } from '@/stores/agent'
import { cliDisplayName } from '@/utils/cliName'
import { api } from '@/composables/useApi'

const { theme, toggle } = useTheme()
const agentStore = useAgentStore()
const releaseId = ref<string | null>(null)
const releaseTitle = ref('Host 发布身份未记录')
const releaseController = new AbortController()

onMounted(() => {
  agentStore.loadCliInfo()
  void api<{ host_release?: { state?: string; release_id?: string; built_at?: string } }>(
    '/version', { signal: releaseController.signal },
  ).then(data => {
    if (releaseController.signal.aborted || data.host_release?.state !== 'recorded') return
    releaseId.value = data.host_release.release_id ?? null
    releaseTitle.value = `Host ${releaseId.value ?? ''} · 构建于 ${data.host_release.built_at ?? '未记录'}`
  }).catch(() => { /* Publication metadata is optional; keep the ordinary header usable. */ })
})
onBeforeUnmount(() => releaseController.abort())

// Pretty-print cli_name: "claude_cli" → "Claude" / "codex_cli" → "Codex" / ...
const cliLabel = computed(() => cliDisplayName(agentStore.cliName, agentStore.cliDisplay))   // doc 133: "Claude Code" / "Codex", never "default"
</script>

<template>
  <header class="app-header">
    <div class="header-left">
      <button class="theme-toggle" @click="toggle" :title="theme === 'dark' ? 'Switch to light' : 'Switch to dark'">
        {{ theme === 'dark' ? '☀️' : '🌙' }}
      </button>
      <a href="https://www.soulbot.dev" target="_blank" rel="noopener noreferrer" class="logo-link"><h1 class="logo">SoulBot.dev</h1></a>
      <span class="version" :title="releaseTitle">WebUI<span v-if="releaseId"> · {{ releaseId }}</span></span>
      <span v-if="cliLabel" class="cli-badge" :title="`Backend CLI: ${agentStore.cliName}`">{{ cliLabel }}</span>
    </div>
  </header>
</template>

<style scoped>
.app-header {
  display: flex;
  align-items: center;
  justify-content: flex-start;
  padding: 0 16px;
  height: var(--header-height);
  background: var(--bg-secondary);
  border-bottom: 1px solid var(--border);
  flex-shrink: 0;
}

.header-left {
  display: flex;
  align-items: center;
  gap: 8px;
}

.logo {
  font-size: 16px;
  font-weight: 700;
  color: var(--accent);
}

.version {
  font-size: 11px;
  color: var(--text-muted);
  padding: 1px 6px;
  background: var(--bg-card);
  border-radius: var(--radius-sm);
}

.cli-badge {
  font-size: 11px;
  font-weight: 600;
  color: var(--bg);
  background: var(--accent);
  padding: 2px 8px;
  border-radius: var(--radius-sm);
}

.theme-toggle {
  background: none;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  padding: 4px 8px;
  cursor: pointer;
  font-size: 14px;
  line-height: 1;
}
.logo-link {
  text-decoration: none;
  color: inherit;
}

.theme-toggle:hover {
  background: var(--bg-card);
}
</style>
