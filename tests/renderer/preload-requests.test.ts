import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const ipc = vi.hoisted(() => ({
  invoke: vi.fn(),
  send: vi.fn(),
  on: vi.fn(),
  expose: vi.fn(),
}))

vi.mock('electron', () => ({
  contextBridge: { exposeInMainWorld: ipc.expose },
  ipcRenderer: ipc,
}))

let bridge: Required<NonNullable<Window['plumelens']>>
const backend = 'http://127.0.0.1:12345'

beforeEach(async () => {
  vi.resetModules()
  vi.resetAllMocks()
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => new Response('ok')),
  )
  ipc.invoke.mockImplementation(async (channel: string) =>
    channel === 'get-backend-url' ? backend : 'test-credential',
  )
  await import('../../electron/preload')
  bridge = ipc.expose.mock.calls[0]![1]
})

afterEach(() => vi.unstubAllGlobals())

describe('desktop preload request lifetime', () => {
  it('ignores stale logging initialization and tags renderer and preload batches with the active revision', async () => {
    const update = ipc.on.mock.calls.find(([channel]) => channel === 'logging-state-changed')![1]
    const initial = Promise.withResolvers<{ logBatchRevision: number }>()
    ipc.invoke.mockReturnValueOnce(initial.promise)
    const reading = bridge.getLoggingStatus()
    update({}, { logBatchRevision: null })
    initial.resolve({ logBatchRevision: 0 })
    await reading
    const entries = [{ level: 'info' as const, scope: 'test', event: 'delayed_batch' }]
    bridge.logBatch(entries, 0)
    vi.mocked(fetch).mockImplementation(async () => new Response('', { status: 500 }))
    await bridge.engineRequest('/health')
    expect(ipc.send).not.toHaveBeenCalled()

    update({}, { logBatchRevision: 1 })
    bridge.logBatch(entries, 0)
    expect(ipc.send).not.toHaveBeenCalled()
    bridge.logBatch(entries, 1)
    expect(ipc.send).toHaveBeenCalledWith('client-log:batch', entries, 'renderer', 1)
    await bridge.engineRequest('/health')
    expect(ipc.send).toHaveBeenLastCalledWith(
      'client-log:batch',
      [expect.objectContaining({ event: 'engine_http_error' })],
      'preload',
      1,
    )
  })

  it('honors cancellation during connection setup, without affecting another caller', async () => {
    const first = bridge.engineRequest('/library', { requestId: 'first' })
    const second = bridge.engineRequest('/health', { requestId: 'second' })
    bridge.engineCancelRequest('first')
    await expect(first).rejects.toMatchObject({ name: 'AbortError' })
    await expect(second).resolves.toMatchObject({ body: 'ok' })
    expect(fetch).toHaveBeenCalledExactlyOnceWith(backend + '/health', expect.anything())
    expect(ipc.send).not.toHaveBeenCalled()
  })

  it('stops an unsubscribed SSE listener before connection setup finishes', async () => {
    const receive = vi.fn()
    const unsubscribe = bridge.engineSseSubscribe('/events', receive)
    unsubscribe()
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(fetch).not.toHaveBeenCalled()
    expect(receive).not.toHaveBeenCalled()
  })

  it('does not deliver a late SSE error after cancellation', async () => {
    let finish!: (response: Response) => void
    const fetched = new Promise<void>((resolve) => {
      vi.mocked(fetch).mockImplementationOnce(
        () =>
          new Promise<Response>((done) => {
            finish = done
            resolve()
          }),
      )
    })
    const receive = vi.fn()
    const unsubscribe = bridge.engineSseSubscribe('/events', receive)
    await fetched
    unsubscribe()
    finish(new Response('closed', { status: 503 }))
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(receive).not.toHaveBeenCalled()
  })
})
