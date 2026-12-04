/** Transport-only worker proxy: retain event data and journal sequence bytes. */
export function sharedRunResponse(url: string, after: number, signal: AbortSignal): Promise<Response> | null {
  if (typeof SharedWorker === 'undefined') return null
  try {
    const worker = new SharedWorker(new URL('../workers/sessionStream.ts', import.meta.url),
      { type: 'module', name: 'soulbot-session-notifications-v1' })
    let closed = false
    let detached = false
    let cursor = after
    let fallback = false
    const fallbackAbort = new AbortController()
    const detach = () => {
      if (detached) return
      detached = true
      worker.port.postMessage({ kind: 'unsubscribe_run' })
      worker.port.close()
    }
    const release = () => {
      if (closed) return
      closed = true
      fallbackAbort.abort()
      detach()
      signal.removeEventListener('abort', abort)
      window.removeEventListener('pagehide', abort)
    }
    let target: ReadableStreamDefaultController<Uint8Array>
    const abort = () => { if (!closed) { target.error(new DOMException('Aborted', 'AbortError')); release() } }
    const recover = async () => {
      if (closed || fallback) return
      fallback = true
      detach()
      try {
        const response = await fetch(`${url}${url.includes('?') ? '&' : '?'}after_seq=${cursor}`, { signal: fallbackAbort.signal })
        if (!response.ok || !response.body) throw new Error(`Run observer HTTP ${response.status}`)
        const reader = response.body.getReader()
        while (!closed) {
          const { value, done } = await reader.read()
          if (closed) break
          if (done) { target.close(); release(); break }
          target.enqueue(value)
        }
      } catch (error) {
        if (!closed) { target.error(error); release() }
      }
    }
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        target = controller
        worker.port.onmessage = ({ data }) => {
          if (closed || fallback) return
          if (data?.kind === 'run_event') {
            cursor = data.seq
            controller.enqueue(new TextEncoder().encode(`id: ${data.seq}\ndata: ${data.data}\n\n`))
          } else if (data?.kind === 'run_end') {
            if (data.error) void recover()
            else { controller.close(); release() }
          }
        }
        worker.onerror = () => { void recover() }
        worker.port.start()
        signal.addEventListener('abort', abort, { once: true })
        window.addEventListener('pagehide', abort, { once: true })
        if (signal.aborted) abort()
        else worker.port.postMessage({ kind: 'subscribe_run', url, after })
      },
      cancel: release,
    })
    return Promise.resolve(new Response(stream, { status: 200 }))
  } catch { return null }
}
