import type { AgentEvent, SessionRun } from '@/types'

export interface RunSnapshotPage {
  run: SessionRun
  through_seq: number
  events: { seq: number; event: AgentEvent }[]
  next_after_seq: number | null
}

/** Freeze one committed high-water mark, not an advertised but unread cursor. */
export async function readRunSnapshot(
  read: (after: number, through?: number) => Promise<RunSnapshotPage>,
): Promise<RunSnapshotPage> {
  let after = 0
  let through: number | undefined
  const events: RunSnapshotPage['events'] = []
  for (;;) {
    const page = await read(after, through)
    if (!Number.isSafeInteger(page.through_seq) || page.through_seq < after
        || (through !== undefined && page.through_seq !== through)) {
      throw new Error('Invalid run snapshot high-water mark')
    }
    through = page.through_seq
    for (const item of page.events) {
      if (item.seq !== after + 1 || item.seq > through) throw new Error('Incomplete run snapshot')
      events.push(item)
      after = item.seq
    }
    if (page.next_after_seq === null) {
      if (after !== through) throw new Error('Unread run snapshot cursor')
      return { ...page, events }
    }
    if (page.next_after_seq !== after || !page.events.length) throw new Error('Run snapshot made no progress')
  }
}
