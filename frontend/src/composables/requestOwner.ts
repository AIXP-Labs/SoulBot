export interface RequestLease {
  generation: number
  signal: AbortSignal
}

export interface LatestRequestOwner {
  begin: () => RequestLease
  cancel: () => void
  owns: (lease: RequestLease) => boolean
}

/** Physical cancellation plus logical ownership for replaceable GET requests. */
export function createLatestRequestOwner(): LatestRequestOwner {
  let generation = 0
  let activeController: AbortController | null = null

  return {
    begin() {
      activeController?.abort()
      activeController = new AbortController()
      generation += 1
      return { generation, signal: activeController.signal }
    },
    cancel() {
      generation += 1
      activeController?.abort()
      activeController = null
    },
    owns(lease) {
      return !lease.signal.aborted
        && generation === lease.generation
        && activeController?.signal === lease.signal
    },
  }
}
