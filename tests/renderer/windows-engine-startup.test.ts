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
  vi.unstubAllGlobals()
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
  it('bounds a crash loop even if every engine first reports ready', async () => {
    const children = Array.from({ length: 4 }, () => new EngineChild())
    const { manager, error } = managerWith(...children)
    const crashed = vi.fn()
    manager.on('crashed', crashed)
    await manager.start()
    for (const [index, delay] of [2_000, 5_000, 10_000].entries()) {
      children[index]!.report('PLUMELENS_PORT 45678\nPLUMELENS_READY')
      children[index]!.exit(1)
      await vi.advanceTimersByTimeAsync(delay - 1)
      expect(spawn).toHaveBeenCalledTimes(index + 1)
      await vi.advanceTimersByTimeAsync(1)
      expect(spawn).toHaveBeenCalledTimes(index + 2)
    }
    children[3]!.report('PLUMELENS_PORT 45678\nPLUMELENS_READY')
    children[3]!.exit(1)
    expect(crashed.mock.calls.map(([event]) => event.restartCount)).toEqual([1, 2, 3])
    expect(error).toHaveBeenCalledOnce()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('recovers an unexpected clean exit and restores the budget after stable health checks', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true }))
    const first = new EngineChild()
    const second = new EngineChild()
    const { manager } = managerWith(first, second)
    const crashed = vi.fn()
    manager.on('crashed', crashed)
    await manager.start()
    first.report('PLUMELENS_PORT 45678\nPLUMELENS_READY')
    first.exit(0)
    await vi.advanceTimersByTimeAsync(2_000)
    expect(spawn).toHaveBeenCalledTimes(2)
    second.report('PLUMELENS_PORT 45679\nPLUMELENS_READY')
    await vi.advanceTimersByTimeAsync(60_000)
    second.exit(1)
    expect(crashed.mock.calls.map(([event]) => event.restartCount)).toEqual([1, 1])
    await manager.stop()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('retains a running child while a stop error is followed by an actual exit', async () => {
    const child = new EngineChild()
    const { manager } = managerWith(child)
    await manager.start()
    const stopped = manager.stop()
    child.emit('error', new Error('shutdown failed'))
    expect(manager.getEnginePids()).toEqual([child.pid])
    child.exit(0)
    await stopped
    expect(manager.getEnginePids()).toEqual([])
  })

  it('keeps a progressing cold start alive beyond the former 180-second deadline', async () => {
    const child = new EngineChild()
    const { manager, error } = managerWith(child)
    vi.stubEnv('PLUMELENS_HOST', 'localhost')
    await manager.start()
    expect(spawn).toHaveBeenCalledOnce()
    expect(vi.mocked(spawn).mock.calls[0]?.[2]?.env?.PLUMELENS_HOST).toBe('127.0.0.1')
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
