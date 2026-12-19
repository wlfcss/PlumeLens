import { spawn } from 'node:child_process'
import { EventEmitter } from 'node:events'
import { mkdtempSync, readFileSync, readdirSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { getClientLogger, initClientLogger } from '../../electron/logger'
import { ProcessManager } from '../../electron/process-manager'
import { readUserSettings } from '../../electron/user-settings'

let userData: string
vi.mock('electron', () => ({ app: { getPath: () => userData, isPackaged: false } }))
vi.mock('node:child_process', async (importOriginal) => {
  const original = await importOriginal<typeof import('node:child_process')>()
  const spawn = vi.fn()
  return { ...original, default: { ...original, spawn }, spawn }
})
vi.mock('../../electron/user-settings', () => ({ readUserSettings: vi.fn() }))

let child: EventEmitter & { stdout: EventEmitter; stderr: EventEmitter }
let manager: ProcessManager

beforeEach(() => {
  userData = mkdtempSync(join(tmpdir(), 'plumelens-engine-log-'))
  initClientLogger({ logsDir: join(userData, 'logs'), consent: 'enabled', enabled: true })
  child = Object.assign(new EventEmitter(), {
    stdout: new EventEmitter(),
    stderr: new EventEmitter(),
  })
  vi.mocked(spawn)
    .mockReset()
    .mockReturnValue(child as unknown as ReturnType<typeof spawn>)
  vi.mocked(readUserSettings).mockResolvedValue({ amapKey: 'test-map-value' })
  manager = new ProcessManager()
})

afterEach(async () => {
  const stopped = manager.stop()
  child.emit('close')
  await stopped
  await getClientLogger()?.drain()
  rmSync(userData, { recursive: true, force: true })
})

describe('engine logging lifecycle', () => {
  it('keeps Python file logging off before READY even with prior consent', async () => {
    await manager.start()
    expect(manager.getUrl()).toBeNull()
    expect(vi.mocked(spawn).mock.calls[0]?.[2]?.env?.PLUMELENS_LOGGING_ENABLED).toBe('0')
    child.stderr.emit('data', Buffer.from('approved startup line\n'))
    getClientLogger()?.configure({ consent: 'disabled', enabled: false })
    await manager.setStderrLoggingEnabled(false)
    child.stderr.emit('data', Buffer.from('after revocation\n'))
    const dir = join(userData, 'logs')
    const name = readdirSync(dir).find((file) => file.startsWith('engine.stderr.'))!
    const output = readFileSync(join(dir, name), 'utf8')
    expect(output).toContain('approved startup line')
    expect(output).not.toContain('after revocation')
  })

  it('waits for trailing output and file close before completing shutdown', async () => {
    await manager.start()
    const stopped = manager.stop()
    setImmediate(() => {
      child.stderr.emit('data', Buffer.from('last shutdown line'))
      child.emit('close')
    })
    await stopped
    const dir = join(userData, 'logs')
    const name = readdirSync(dir).find((file) => file.startsWith('engine.stderr.'))!
    expect(readFileSync(join(dir, name), 'utf8')).toContain('last shutdown line')
  })

  it('uses the latest consent when a pending settings read completes', async () => {
    const started = manager.start()
    getClientLogger()?.configure({ consent: 'disabled', enabled: false })
    await started
    expect(vi.mocked(spawn).mock.calls[0]?.[2]?.env?.PLUMELENS_LOGGING_ENABLED).toBe('0')
    expect(
      readdirSync(join(userData, 'logs')).some((name) => name.startsWith('engine.stderr.')),
    ).toBe(false)
  })

  it('redacts complete output lines across stream boundaries before closing the log', async () => {
    await manager.start()
    child.stderr.emit('data', Buffer.from('warning test-map-'))
    child.stdout.emit('data', Buffer.from('PLUMELENS_STARTUP database\n'))
    child.stderr.emit('data', Buffer.from('value /Volumes/Field Trip/private.CR3\n'))
    await manager.setStderrLoggingEnabled(false)
    const dir = join(userData, 'logs')
    const name = readdirSync(dir).find((file) => file.startsWith('engine.stderr.'))!
    const text = readFileSync(join(dir, name), 'utf8')
    expect(text).toContain('warning [REDACTED]')
    expect(text).toContain('PLUMELENS_STARTUP database')
    expect(text).not.toMatch(/test-map-|Field Trip|private\.CR3/)
  })
})
