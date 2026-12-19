import { EventEmitter } from 'node:events'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ClientLogEntry } from '../../shared/client-log'
import type { probeRawMachineCode } from '../../electron/device-id'

let userData: string
let start: () => Promise<void>
const sender = {
  mainFrame: {},
  isDestroyed: () => false,
  on: vi.fn(),
  send: vi.fn(),
  setWindowOpenHandler: vi.fn(),
}
const handlers = new Map<string, (event: unknown, value?: unknown) => unknown>()
const engineEvents = new EventEmitter()
const mainEvents = new EventEmitter()
const rendererEvents = new EventEmitter()
const getUrl = vi.fn<() => string | null>()
const send = vi.fn()
const probe = vi.fn<typeof probeRawMachineCode>()
const setStderr = vi.fn()
const syncLogging = vi.fn(async () => true)

vi.mock('electron', () => ({
  app: {
    isPackaged: true,
    getPath: () => userData,
    getVersion: () => 'test',
    requestSingleInstanceLock: () => true,
    whenReady: () => ({
      then: (callback: typeof start) => {
        start = callback
      },
    }),
    on: vi.fn(),
  },
  BrowserWindow: class {
    webContents = sender
    isDestroyed = () => false
    loadFile = vi.fn()
    on = vi.fn()
  },
  ipcMain: { handle: handlers.set.bind(handlers), on: mainEvents.on.bind(mainEvents) },
  ipcRenderer: {
    invoke: async (channel: string, value?: unknown) => invoke(channel, value),
    on: rendererEvents.on.bind(rendererEvents),
    send,
  },
  contextBridge: {
    exposeInMainWorld: (key: string, value: unknown) => vi.stubGlobal(key, value),
  },
  powerMonitor: { on: vi.fn() },
  protocol: { registerSchemesAsPrivileged: vi.fn(), handle: vi.fn() },
  safeStorage: {
    isAsyncEncryptionAvailable: async () => true,
    encryptStringAsync: async (text: string) => Buffer.from(text),
    decryptStringAsync: async (bytes: Buffer) => ({ result: bytes.toString() }),
  },
  session: { defaultSession: { webRequest: { onHeadersReceived: vi.fn() } } },
}))
vi.mock('../../electron/process-manager', () => ({
  ProcessManager: class {
    on = engineEvents.on.bind(engineEvents)
    start = vi.fn()
    getUrl = getUrl
    fetchEngineJson = vi.fn()
    setStderrLoggingEnabled = setStderr
    syncLoggingToEngine = syncLogging
  },
}))
vi.mock('../../electron/editors', () => ({ resolveEditors: vi.fn() }))
vi.mock('../../electron/system-profile', () => ({
  collectSystemProfile: async () => ({ os: {}, cpu: {}, memory: {}, gpus: [], disks: [] }),
  saveSystemProfileCache: vi.fn(),
}))
vi.mock('../../electron/device-id', async (importOriginal) => {
  const device = await importOriginal<typeof import('../../electron/device-id')>()
  return {
    ...device,
    resolveDeviceId: (dir: string, options: Parameters<typeof device.resolveDeviceId>[1]) =>
      device.resolveDeviceId(dir, { ...options, probe }),
  }
})

function invoke(channel: string, value?: unknown) {
  return handlers.get(channel)!({ sender, senderFrame: sender.mainFrame }, value)
}

beforeEach(async () => {
  vi.resetModules()
  vi.clearAllMocks()
  handlers.clear()
  engineEvents.removeAllListeners()
  mainEvents.removeAllListeners()
  rendererEvents.removeAllListeners()
  sender.send.mockImplementation((channel, value) => rendererEvents.emit(channel, {}, value))
  getUrl.mockReturnValue('http://127.0.0.1')
  probe.mockReset()
  userData = mkdtempSync(join(tmpdir(), 'plumelens-desktop-prefs-'))
  // Keep main's signal and shutdown listeners out of the test runner.
  vi.stubGlobal(
    'process',
    Object.create(process, {
      on: { value: vi.fn() },
      resourcesPath: { value: userData },
    }),
  )
  await import('../../electron/main')
  await start()
})

afterEach(async () => {
  const { getClientLogger } = await import('../../electron/logger')
  await getClientLogger()?.drain()
  vi.unstubAllGlobals()
  rmSync(userData, { recursive: true, force: true })
})

describe('desktop preferences IPC', () => {
  it('syncs the latest choice on READY and stays paused if READY arrives during clear', async () => {
    probe.mockResolvedValue({ raw: 'machine', source: 'macos_ioreg' })
    getUrl.mockReturnValue(null)
    await invoke('logs:set-consent', true)
    await invoke('logs:set-enabled', false)
    expect(syncLogging).not.toHaveBeenCalled()
    getUrl.mockReturnValue('http://127.0.0.1')
    engineEvents.emit('ready', getUrl())
    await vi.waitFor(() =>
      expect(syncLogging).toHaveBeenCalledWith(expect.objectContaining({ enabled: false })),
    )

    getUrl.mockReturnValue(null)
    await invoke('logs:set-enabled', true)
    syncLogging.mockClear()
    const closing = Promise.withResolvers<void>()
    setStderr.mockReturnValueOnce(closing.promise)
    const clearing = invoke('logs:clear')
    await Promise.resolve()
    getUrl.mockReturnValue('http://127.0.0.1')
    engineEvents.emit('ready', getUrl())
    await vi.waitFor(() =>
      expect(syncLogging).toHaveBeenCalledWith(expect.objectContaining({ enabled: false })),
    )
    expect(syncLogging).not.toHaveBeenCalledWith(expect.objectContaining({ enabled: true }))
    closing.resolve()
    await expect(clearing).resolves.toMatchObject({ ok: true })
    expect(syncLogging).toHaveBeenLastCalledWith(
      expect.objectContaining({ enabled: true, reopen: true }),
    )
  })

  it('drops revoked, disabled and cleared renderer batches, including delayed IPC', async () => {
    probe.mockResolvedValue({ raw: 'machine', source: 'macos_ioreg' })
    await import('../../electron/preload')
    const { getClientLogger } = await import('../../electron/logger')
    const { createLogger, flushRendererLogs, installGlobalErrorLogging } =
      await import('@/lib/logger')
    const log = createLogger('test')
    const deliver = () => {
      for (const [channel, ...args] of send.mock.calls) {
        mainEvents.emit(channel, { sender, senderFrame: sender.mainFrame }, ...args)
      }
      send.mockClear()
    }
    const read = async () => {
      await getClientLogger()?.drain()
      return readFileSync(join(userData, 'logs/client.jsonl'), 'utf8')
    }
    installGlobalErrorLogging()
    await window.plumelens!.getLoggingStatus!()
    log.info('startup_queued')
    await invoke('logs:set-consent', true)
    flushRendererLogs()
    deliver()
    expect(await read()).toContain('startup_queued')

    log.error('old_in_flight')
    expect(send).toHaveBeenCalledOnce()
    for (let i = 0; i < 6; i++) log.info('repeat', { phase: 'old_queued' })
    const disabling = invoke('logs:set-enabled', false)
    log.error('disabled_immediate')
    await disabling
    log.info('disabled_queued')
    await invoke('logs:set-enabled', true)
    log.info('repeat', { phase: 'new_allowed' })
    flushRendererLogs()
    expect(send).toHaveBeenCalledTimes(2)
    deliver()
    const logs = await read()
    expect(logs).toContain('new_allowed')
    expect(logs).not.toMatch(/old_in_flight|old_queued|disabled_immediate|disabled_queued/)

    log.error('before_clear_in_flight')
    log.info('before_clear_queued')
    await expect(invoke('logs:clear')).resolves.toMatchObject({ ok: true })
    log.error('after_clear_allowed')
    deliver()
    const cleared = await read()
    expect(cleared).toContain('after_clear_allowed')
    expect(cleared).not.toMatch(/before_clear|new_allowed/)
  })

  it('writes the startup buffer and logging_enabled with the first approved device ID', async () => {
    const { deriveDeviceId } = await import('../../electron/device-id')
    const deviceId = deriveDeviceId('test-machine')
    probe.mockResolvedValueOnce({ raw: 'test-machine', source: 'macos_ioreg' })
    const enabling = invoke('logs:set-consent', true)
    await expect(enabling).resolves.toMatchObject({ enabled: true, deviceId })
    const entries: ClientLogEntry[] = readFileSync(join(userData, 'logs/client.jsonl'), 'utf8')
      .trim()
      .split('\n')
      .map((line) => JSON.parse(line))
    for (const event of ['app_ready', 'logging_enabled']) {
      expect(entries.find((entry) => entry.event === event)?.deviceId).toBe(deviceId)
    }
    expect(JSON.parse(readFileSync(join(userData, 'device-id.json'), 'utf8')).deviceId).toBe(
      deviceId,
    )
    expect(syncLogging).toHaveBeenCalledWith(expect.objectContaining({ enabled: true, deviceId }))
  })

  it('revokes immediately and ignores a late first grant without writing any files for it', async () => {
    const pending = Promise.withResolvers<Awaited<ReturnType<typeof probe>>>()
    probe.mockReturnValueOnce(pending.promise)
    const enabling = invoke('logs:set-consent', true)
    expect(probe).toHaveBeenCalledOnce()
    const disabling = invoke('logs:set-enabled', false)
    expect(setStderr).toHaveBeenLastCalledWith(false)
    await expect(disabling).resolves.toMatchObject({ enabled: false })
    pending.resolve({ raw: 'stale-machine', source: 'macos_ioreg' })
    await expect(enabling).resolves.toMatchObject({ enabled: false, deviceId: null })
    expect(existsSync(join(userData, 'device-id.json'))).toBe(false)
    expect(existsSync(join(userData, 'logs'))).toBe(false)
    expect(setStderr).not.toHaveBeenCalledWith(true)
    expect(syncLogging).not.toHaveBeenCalledWith(expect.objectContaining({ enabled: true }))
  })

  it('keeps a newer grant and level when a revoked probe finishes last', async () => {
    const { deriveDeviceId } = await import('../../electron/device-id')
    const pending = Promise.withResolvers<Awaited<ReturnType<typeof probe>>>()
    probe.mockReturnValueOnce(pending.promise)
    const first = invoke('logs:set-consent', true)
    await invoke('logs:set-enabled', false)
    probe.mockResolvedValueOnce({ raw: 'new-machine', source: 'macos_ioreg' })
    const latest = invoke('logs:set-enabled', true)
    await invoke('logs:set-level', 'debug')
    const deviceId = deriveDeviceId('new-machine')
    await expect(latest).resolves.toMatchObject({ enabled: true, level: 'debug', deviceId })
    pending.resolve({ raw: 'old-machine', source: 'macos_ioreg' })
    await expect(first).resolves.toMatchObject({ enabled: true, level: 'debug', deviceId })
    expect(JSON.parse(readFileSync(join(userData, 'device-id.json'), 'utf8')).deviceId).toBe(
      deviceId,
    )
    expect(setStderr.mock.calls).toEqual([[false], [true]])
  })

  it('distinguishes missing settings from file read errors without disclosing the path', async () => {
    const { readUserSettings } = await import('../../electron/user-settings')
    await expect(invoke('get-user-settings')).resolves.toEqual({})
    const path = join(userData, 'settings.json')
    mkdirSync(path)
    await expect(invoke('get-user-settings')).rejects.toThrow(/^Cannot read existing settings$/)
    await expect(readUserSettings()).resolves.toEqual({})

    // After a transient read error, merge with the recovered file instead of a blank form.
    rmSync(path, { recursive: true })
    writeFileSync(path, JSON.stringify({ amapKey: 'untouched', baiduAk: 'old' }))
    const settings = { amapKey: 'untouched', baiduAk: 'edited' }
    await expect(invoke('save-user-settings', { baiduAk: 'edited' })).resolves.toEqual({
      ok: true,
      settings,
    })
    await expect(invoke('get-user-settings')).resolves.toEqual(settings)
  })

  it.each(['{"amapKey":"private-sample",', '[]', '{"amapKey":{"enc":42}}'])(
    'protects corrupt settings (case %#)',
    async (corrupt) => {
      const { readUserSettings } = await import('../../electron/user-settings')
      const path = join(userData, 'settings.json')
      writeFileSync(path, corrupt)
      await expect(invoke('get-user-settings')).rejects.toThrow(/^Cannot read existing settings$/)
      await expect(readUserSettings()).resolves.toEqual({})
      await expect(invoke('save-user-settings', { baiduAk: 'edited' })).resolves.toMatchObject({
        ok: false,
        message: 'Cannot read existing settings',
      })
      expect(readFileSync(path, 'utf8')).toBe(corrupt)
    },
  )
})
