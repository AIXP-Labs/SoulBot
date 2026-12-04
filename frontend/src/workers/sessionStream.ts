import { SessionStreamHub, type StreamIdentity } from '../utils/sessionStreamHub'
import { RunStreamHub } from '../utils/runStreamHub'

const hub = new SessionStreamHub(url => new EventSource(url))
const runs = new RunStreamHub((input, init) => fetch(input, init))
const worker = self as unknown as { onconnect: (event: MessageEvent) => void }
worker.onconnect = event => {
  const port = event.ports[0]
  if (!port) return
  port.onmessage = ({ data }) => {
    if (data?.kind === 'diagnostics' && typeof data.request_id === 'string') {
      port.postMessage({ kind: 'diagnostics', request_id: data.request_id,
        ...hub.diagnostics(), ...runs.diagnostics(), scope: 'this_shared_worker_not_tcp_or_post_owner' })
    }
    else if (data?.kind === 'unsubscribe_run') runs.unsubscribe(port)
    else if (data?.kind === 'subscribe_run' && typeof data.url === 'string'
      && Number.isSafeInteger(data.after) && data.after >= 0) runs.subscribe(port, data.url, data.after)
    else if (data?.kind === 'unsubscribe') hub.unsubscribe(port)
    else if (data?.kind === 'subscribe' && typeof data.url === 'string') {
      const id: StreamIdentity = data.identity
      if (id && [id.app, id.session, id.user].every(value => typeof value === 'string' && value.length > 0)) {
        hub.subscribe(port, id, data.url)
      }
    }
  }
  port.start()
}
