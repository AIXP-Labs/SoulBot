import type { ComputedRef, InjectionKey } from 'vue'
import type { EngineSource } from '@/types'

export interface ReportContext { app: string | null; session: string | null; source?: EngineSource | null }
export interface ReportRef { cache: string; node: string; visit: number; sha: string; title: string }
export const REPORT_CONTEXT: InjectionKey<ComputedRef<ReportContext>> = Symbol('execution-report-context')
const MARKER = /^\[([^\]\n]+)\]\(engine-report:(\d{1,9})\/(Engine\.execute-report)@([1-9]\d*)\/([a-f0-9]{64})\)\s*$/gm

export function executionReportParts(text: string): { text: string; refs: ReportRef[] } {
  const refs: ReportRef[] = []
  const body = text.replace(MARKER, (_raw, title: string, cache: string, node: string, visit: string, sha: string) => {
    refs.push({ title, cache, node, visit: Number(visit), sha })
    return ''
  })
  return { text: body, refs }
}
