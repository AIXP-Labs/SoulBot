import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api, apiPost, apiDelete, apiPut } from '@/composables/useApi'
import type { AgentInfo, AgentEnvResponse, AisopInfo, AispInfo, TemplateInfo } from '@/types'
import { getLocalStorage, removeLocalStorage, setLocalStorage } from '@/utils/storage'

export const useAgentStore = defineStore('agent', () => {
  const agents = ref<string[]>([])
  const currentAgent = ref<string | null>(getLocalStorage('soulbot:lastAgent'))
  const agentInfo = ref<Record<string, AgentInfo>>({})
  const templates = ref<TemplateInfo[]>([])
  // CLI identity from backend /cli-info — used to partition sessions by
  // provider (claude_cli / codex_cli / gemini_cli / opencode_cli / ...).
  // Updated by loadCliInfo() on startup; cached so badge UI can read it.
  const cliName = ref<string>('')
  const cliDisplay = ref<string>('')   // doc 133: the CLI product name from /cli-info (never "default")
  let agentsEpoch = 0
  let cliInfoEpoch = 0
  let templatesEpoch = 0
  let agentInfoGlobalEpoch = 0
  let agentsController: AbortController | null = null
  let cliInfoController: AbortController | null = null
  let templatesController: AbortController | null = null
  const agentInfoRequestEpoch = new Map<string, number>()
  const agentInfoRequests = new Map<string, {
    controller: AbortController
    globalEpoch: number
    requestEpoch: number
    promise: Promise<AgentInfo | null>
  }>()

  function clearCurrentAgent() {
    currentAgent.value = null
    removeLocalStorage('soulbot:lastAgent')
  }

  function cancelPendingReads() {
    agentsEpoch += 1
    cliInfoEpoch += 1
    templatesEpoch += 1
    agentsController?.abort()
    cliInfoController?.abort()
    templatesController?.abort()
    agentsController = null
    cliInfoController = null
    templatesController = null
    for (const [name, request] of agentInfoRequests) {
      request.controller.abort()
      agentInfoRequestEpoch.set(name, (agentInfoRequestEpoch.get(name) ?? 0) + 1)
    }
    agentInfoRequests.clear()
  }

  function invalidateAgentInfo(name?: string) {
    if (name === undefined) {
      agentInfoGlobalEpoch += 1
      agentInfo.value = {}
      for (const request of agentInfoRequests.values()) request.controller.abort()
      agentInfoRequests.clear()
      return
    }

    agentInfoRequestEpoch.set(name, (agentInfoRequestEpoch.get(name) ?? 0) + 1)
    agentInfoRequests.get(name)?.controller.abort()
    agentInfoRequests.delete(name)
    if (agentInfo.value[name]) {
      const next = { ...agentInfo.value }
      delete next[name]
      agentInfo.value = next
    }
  }

  function applyAgentList(nextAgents: string[]) {
    const activeAgents = new Set(nextAgents)
    agents.value = [...nextAgents]

    const trackedNames = new Set([
      ...Object.keys(agentInfo.value),
      ...agentInfoRequestEpoch.keys(),
      ...agentInfoRequests.keys(),
    ])
    for (const name of trackedNames) {
      if (!activeAgents.has(name)) invalidateAgentInfo(name)
    }

    if (currentAgent.value && activeAgents.has(currentAgent.value)) return
    if (nextAgents.length > 0) {
      selectAgent(nextAgents[0]!)
    } else {
      clearCurrentAgent()
    }
  }

  async function loadCliInfo(ownsRequest: () => boolean = () => true) {
    if (!ownsRequest()) return cliName.value
    cliInfoController?.abort()
    const controller = new AbortController()
    cliInfoController = controller
    const epoch = ++cliInfoEpoch
    try {
      const info = await api<{ cli_name: string; cli_display?: string }>('/cli-info', {
        signal: controller.signal,
      })
      if (epoch === cliInfoEpoch && ownsRequest()) {
        cliName.value = info.cli_name || ''
        cliDisplay.value = info.cli_display || ''
      }
    } catch {
      if (epoch === cliInfoEpoch && ownsRequest()) {
        cliName.value = ''
        cliDisplay.value = ''
      }
    } finally {
      if (cliInfoController === controller) cliInfoController = null
    }
    return cliName.value
  }

  async function loadAgents(ownsRequest: () => boolean = () => true) {
    if (!ownsRequest()) return [...agents.value]
    agentsController?.abort()
    const controller = new AbortController()
    agentsController = controller
    const epoch = ++agentsEpoch
    try {
      const loaded = await api<string[]>('/list-apps', {
        signal: controller.signal,
      })
      if (epoch === agentsEpoch && ownsRequest()) applyAgentList(loaded)
      return loaded
    } catch (error) {
      if (controller.signal.aborted && epoch !== agentsEpoch) {
        return [...agents.value]
      }
      throw error
    } finally {
      if (agentsController === controller) agentsController = null
    }
  }

  async function loadAgentInfo(name: string): Promise<AgentInfo | null> {
    const cached = agentInfo.value[name]
    if (cached) return cached

    const globalEpoch = agentInfoGlobalEpoch
    const requestEpoch = agentInfoRequestEpoch.get(name) ?? 0
    const inFlight = agentInfoRequests.get(name)
    if (
      inFlight
      && inFlight.globalEpoch === globalEpoch
      && inFlight.requestEpoch === requestEpoch
    ) {
      return inFlight.promise
    }

    let request!: Promise<AgentInfo | null>
    const controller = new AbortController()
    request = api<AgentInfo>(`/apps/${name}`, { signal: controller.signal })
      .then((loaded) => {
        if (
          globalEpoch !== agentInfoGlobalEpoch
          || requestEpoch !== (agentInfoRequestEpoch.get(name) ?? 0)
        ) {
          return null
        }
        agentInfo.value = { ...agentInfo.value, [name]: loaded }
        return loaded
      })
      .catch((error) => {
        if (controller.signal.aborted) return null
        throw error
      })
      .finally(() => {
        if (agentInfoRequests.get(name)?.promise === request) {
          agentInfoRequests.delete(name)
        }
      })
    agentInfoRequests.set(name, {
      controller,
      globalEpoch,
      requestEpoch,
      promise: request,
    })
    return request
  }

  /** Current layout capability, without reusing a cached Agent card response. */
  async function readAgentInfo(name: string, signal?: AbortSignal): Promise<AgentInfo> {
    return api<AgentInfo>(`/apps/${encodeURIComponent(name)}`, { signal })
  }

  async function loadTemplates() {
    templatesController?.abort()
    const controller = new AbortController()
    templatesController = controller
    const epoch = ++templatesEpoch
    try {
      const loaded = await api<TemplateInfo[]>('/templates', {
        signal: controller.signal,
      })
      if (epoch === templatesEpoch) templates.value = loaded
      return loaded
    } catch (error) {
      if (controller.signal.aborted && epoch !== templatesEpoch) {
        return [...templates.value]
      }
      throw error
    } finally {
      if (templatesController === controller) templatesController = null
    }
  }

  async function createAgent(name: string, template: string) {
    const created = await apiPost<{ name: string; status: string }>(
      '/agents/create',
      { name, template },
    )
    agentsController?.abort()
    agentsController = null
    agentsEpoch += 1
    invalidateAgentInfo(name)
    if (!agents.value.includes(name)) applyAgentList([...agents.value, name])
    return created
  }

  async function deleteAgent(name: string) {
    const deleted = await apiDelete(`/agents/${name}`)
    agentsController?.abort()
    agentsController = null
    agentsEpoch += 1
    invalidateAgentInfo(name)
    applyAgentList(agents.value.filter(agentName => agentName !== name))
    return deleted
  }

  async function loadAisops(agentName: string, signal?: AbortSignal): Promise<AisopInfo[]> {
    return api<AisopInfo[]>(`/agents/${agentName}/aisops`, { signal })
  }

  async function deleteAisop(agentName: string, path: string) {
    await apiPost(`/agents/${agentName}/aisops/delete`, { path })
  }

  async function loadAisopLibrary(signal?: AbortSignal): Promise<AisopInfo[]> {
    return api<AisopInfo[]>('/aisop-library', { signal })
  }

  async function addAisopFromLibrary(agentName: string, group: string) {
    await apiPost(`/agents/${agentName}/aisops/add-from-library`, { group })
  }

  // --- AISP skills (doc 06; mirrors the aisops functions above) ---
  async function loadAisps(agentName: string, signal?: AbortSignal): Promise<AispInfo[]> {
    return api<AispInfo[]>(`/agents/${agentName}/aisps`, { signal })
  }

  async function deleteAisp(agentName: string, path: string) {
    await apiPost(`/agents/${agentName}/aisps/delete`, { path })
  }

  async function loadAispLibrary(signal?: AbortSignal): Promise<AispInfo[]> {
    return api<AispInfo[]>('/aisp-library', { signal })
  }

  async function addAispFromLibrary(agentName: string, skill: string) {
    await apiPost(`/agents/${agentName}/aisps/add-from-library`, { skill })
  }

  async function loadAgentEnv(agentName: string, signal?: AbortSignal): Promise<AgentEnvResponse> {
    return api<AgentEnvResponse>(
      `/agents/${agentName}/env`,
      { signal },
    )
  }

  async function saveAgentEnv(agentName: string, content: string): Promise<{ status: string; bytes: number; note: string }> {
    return apiPut<{ name: string; status: string; bytes: number; note: string }>(
      `/agents/${agentName}/env`,
      { content },
    )
  }

  async function reloadAgent(agentName: string): Promise<{ name: string; status: string; model: string }> {
    return apiPost<{ name: string; status: string; model: string }>(
      `/agents/${agentName}/reload`,
      {},
    )
  }

  function selectAgent(name: string) {
    currentAgent.value = name
    setLocalStorage('soulbot:lastAgent', name)
  }

  return {
    agents,
    currentAgent,
    agentInfo,
    templates,
    cliName,
    cliDisplay,
    loadCliInfo,
    loadAgents,
    loadAgentInfo,
    readAgentInfo,
    invalidateAgentInfo,
    loadTemplates,
    createAgent,
    deleteAgent,
    loadAisops,
    deleteAisop,
    loadAisopLibrary,
    reloadAgent,
    addAisopFromLibrary,
    loadAisps,
    deleteAisp,
    loadAispLibrary,
    addAispFromLibrary,
    loadAgentEnv,
    saveAgentEnv,
    selectAgent,
    clearCurrentAgent,
    cancelPendingReads,
  }
})
