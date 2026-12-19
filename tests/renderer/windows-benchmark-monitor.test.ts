// @vitest-environment node
import { EventEmitter } from 'node:events'
import { spawn } from 'node:child_process'
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { expect, it, vi } from 'vitest'
import { startMonitor } from '../../scripts/benchmarks/windows-monitor.js'

vi.mock('node:child_process', () => ({ spawn: vi.fn() }))

it.each([0, 1])('observes an early monitor exit with code %i', async (code) => {
  const root = mkdtempSync(join(tmpdir(), 'plumelens-monitor-'))
  const output = join(root, 'report.json')
  const stop = output + '.stop'
  writeFileSync(stop, '')
  vi.stubEnv('PLUMELENS_PYTHON', 'fixture-python')
  const child = Object.assign(new EventEmitter(), { exitCode: code, kill: vi.fn() })
  vi.mocked(spawn).mockReturnValueOnce(child as unknown as ReturnType<typeof spawn>)
  try {
    const monitor = startMonitor('fake-monitor.py', 1, 10, output)
    expect(existsSync(stop)).toBe(false)
    child.emit('close', code, null)
    if (code) await expect(monitor.stop()).rejects.toThrow('monitor failed')
    else await monitor.stop()
    monitor.dispose()
    expect(child.kill).not.toHaveBeenCalled()
    expect(existsSync(stop)).toBe(false)
  } finally {
    vi.unstubAllEnvs()
    rmSync(root, { recursive: true, force: true })
  }
})
