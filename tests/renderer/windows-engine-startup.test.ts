import { spawn } from 'node:child_process'
import { EventEmitter } from 'node:events'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ProcessManager } from '../../electron/process-manager'

vi.mock('electron', () => ({ app: { getPath: () => '/unused', isPackaged: false } }))
vi.mock('node:child_process', async (importOriginal) => {
  const original = await importOriginal<typeof import('node:child_process')>()
  const spawn = vi.fn()
  return { ...original, default: { ...original, spawn }, spawn }
})
vi.mock('../../electron/user-settings', () => ({ readUserSettings: async () => ({}) }))

class EngineChild extends EventEmitter {
  pid = 12345
  exitCode: number | null = null
  signalCode = null
  stdout = new EventEmitter()
  stderr = new EventEmitter()
  stdin = { writable: true, end: vi.fn(), on: vi.fn() }

  report(message: string) {
    this.stdout.emit('data', Buffer.from(`${message}\n`))
  }

  exit(code: number) {
    this.exitCode = code
    this.emit('exit', code, null)
    this.emit('close')
  }
}

const providerKeys = ['YOLO', 'POSE', 'IQA', 'SPECIES'].map((name) => `PLUMELENS_${name}_PROVIDER`)
const originalPlatform = Object.getOwnPropertyDescriptor(process, 'platform')!

beforeEach(() => {
  Object.defineProperty(process, 'platform', { ...originalPlatform, value: 'win32' })
  vi.useFakeTimers({
    toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'performance'],
  })
  vi.mocked(spawn).mockReset()
  for (const key of providerKeys) vi.stubEnv(key, undefined)
})

afterEach(() => {
  vi.clearAllTimers()
  vi.useRealTimers()
  vi.unstubAllEnvs()
  Object.defineProperty(process, 'platform', originalPlatform)
})

function managerWith(...children: EngineChild[]) {
  for (const child of children)
    vi.mocked(spawn).mockReturnValueOnce(child as unknown as ReturnType<typeof spawn>)
  const manager = new ProcessManager()
  const error = vi.fn()
  manager.on('error', error)
  return { manager, error }
}

describe('Windows engine startup supervision', () => {
  it('keeps a progressing cold start alive beyond the former 180-second deadline', async () => {
    const child = new EngineChild()
    const { manager, error } = managerWith(child)
    await manager.start()
    expect(spawn).toHaveBeenCalledOnce()
    expect(child.stdout.listenerCount('data')).toBe(1)
    child.report('PLUMELENS_STARTUP server_import')
    await vi.advanceTimersByTimeAsync(147_000)
    child.report('PLUMELENS_STARTUP database')
    await vi.advanceTimersByTimeAsync(5_000)
    child.report('PLUMELENS_STARTUP species')
    await vi.advanceTimersByTimeAsync(60_000)
    expect(manager.getUrl()).toBeNull()
    expect(error).not.toHaveBeenCalled()
    expect(child.stdin.end).not.toHaveBeenCalled()

    child.report('PLUMELENS_PORT 45678\nPLUMELENS_READY')
    expect(manager.getUrl()).toBe('http://127.0.0.1:45678')
  })

  it('bounds a stalled boot, even if the child repeats the same progress message', async () => {
    const child = new EngineChild()
    const { manager, error } = managerWith(child)
    await manager.start()
    child.report('PLUMELENS_STARTUP server_import')
    await vi.advanceTimersByTimeAsync(200_000)
    child.report('PLUMELENS_STARTUP server_import')
    await vi.advanceTimersByTimeAsync(40_000)
    expect(error).toHaveBeenCalledWith(expect.stringContaining('server_import'))
    expect(child.stdin.end).toHaveBeenCalledWith('PLUMELENS_SHUTDOWN\n')
    expect(spawn).toHaveBeenCalledOnce()
    child.exit(0)
  })

  it('uses all CPU providers for one retry after a native crash while starting a model', async () => {
    const gpuChild = new EngineChild()
    const cpuChild = new EngineChild()
    const { manager, error } = managerWith(gpuChild, cpuChild)
    const fallback = vi.fn()
    manager.on('cpu-fallback', fallback)
    await manager.start()
    gpuChild.report('PLUMELENS_STARTUP species')
    gpuChild.exit(0xc0000005)
    expect(fallback).toHaveBeenCalledOnce()
    expect(error).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(2_000)

    const retryEnv = vi.mocked(spawn).mock.calls[1]?.[2]?.env
    for (const key of providerKeys) expect(retryEnv?.[key]).toBe('cpu')
    cpuChild.report('PLUMELENS_STARTUP onnx_models')
    cpuChild.exit(1)
    await vi.advanceTimersByTimeAsync(10_000)
    expect(error).toHaveBeenCalledWith(expect.stringContaining('onnx_models'))
    expect(spawn).toHaveBeenCalledTimes(2)
  })
})
