import type { EngineRunSummary } from '@/types'

export function endedByHuman(state: string | null | undefined, termination: EngineRunSummary['termination']): boolean {
  return state === 'ABANDONED' && termination?.kind === 'human_termination'
}
