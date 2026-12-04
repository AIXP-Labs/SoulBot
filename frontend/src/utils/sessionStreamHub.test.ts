/** @vitest-environment jsdom */
import { describe, expect, it, vi } from 'vitest'
import { SessionStreamHub } from './sessionStreamHub'

function fixture() {
  const source = { close: vi.fn(), onmessage: null, onopen: null, onerror: null } as unknown as EventSource
  const create = vi.fn(() => source)
  const hub = new SessionStreamHub(create)
  const ports = Array.from({ length: 4 }, () => ({ postMessage: vi.fn() }))
  return { source, create, hub, ports }
}
describe('shared notification ownership', () => {
  it('uses one connection for four pages and preserves each exact event', () => {
    const { hub, create, source, ports } = fixture()
    for (const port of ports) hub.subscribe(port, { app: 'app', session: 's', user: 'u' }, '/stream')
    expect(create).toHaveBeenCalledTimes(1)
    expect(hub.diagnostics()).toMatchObject({ notification_sources: 1, notification_subscribers: 4 })
    const event = { app_name: 'app', session_id: 's', user_id: 'u', text: '原文\nunchanged', timestamp: 4 }
    source.onmessage?.(new MessageEvent('message', { data: JSON.stringify(event) }))
    for (const port of ports) expect(port.postMessage).toHaveBeenLastCalledWith(expect.objectContaining({ kind: 'event', event }))
    for (const port of ports.slice(0, 3)) hub.unsubscribe(port)
    expect(source.close).not.toHaveBeenCalled()
    hub.unsubscribe(ports[3]!)
    expect(source.close).toHaveBeenCalledOnce()
    expect(hub.diagnostics()).toMatchObject({ notification_sources: 0, notification_subscribers: 0 })
  })
  it('does not cross users, sessions or non-CLI apps', () => {
    const { hub, source, ports } = fixture()
    ports.forEach((port, i) => hub.subscribe(port, { app: i === 1 ? 'other' : 'app', session: i === 2 ? 'other' : 's', user: i === 3 ? 'other' : 'u' }, '/stream'))
    source.onmessage?.(new MessageEvent('message', { data: JSON.stringify({ app_name: 'app', session_id: 's', user_id: 'u', text: 'gate' }) }))
    expect(ports[0]!.postMessage).toHaveBeenCalledTimes(2)
    for (const port of ports.slice(1)) expect(port.postMessage).toHaveBeenCalledOnce()
  })
  it('ignores stale callbacks, malformed messages and a conflicting stream URL', () => {
    const { hub, source, ports, create } = fixture()
    hub.subscribe(ports[0]!, { app: 'app', session: 's', user: 'u' }, '/stream')
    const callback = source.onmessage
    hub.subscribe(ports[1]!, { app: 'app', session: 's', user: 'u' }, '/other')
    expect(create).toHaveBeenCalledTimes(1)
    callback?.call(source, new MessageEvent('message', { data: 'broken' }))
    hub.unsubscribe(ports[0]!)
    callback?.call(source, new MessageEvent('message', { data: JSON.stringify({ app_name: 'app', session_id: 's', user_id: 'u' }) }))
    expect(ports[0]!.postMessage).toHaveBeenCalledOnce()
  })
})
