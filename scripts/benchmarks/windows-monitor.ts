import { spawn } from 'node:child_process'
import { mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path'

/** Subscribe at launch. The monitor can exit long before analysis finishes. */
export function startMonitor(script: string, pid: number, seconds: number, output: string) {
  const python = process.env.PLUMELENS_PYTHON
  if (!python) throw new Error('Set PLUMELENS_PYTHON to run the resource monitor')
  const stopFile = output + '.stop'
  mkdirSync(dirname(output), { recursive: true })
  rmSync(stopFile, { force: true })
  const child = spawn(
    python,
    [
      script,
      '--pid',
      String(pid),
      '--seconds',
      String(seconds),
      '--stop-file',
      stopFile,
      '--output',
      output,
    ],
    { windowsHide: true, stdio: 'ignore' },
  )
  // Resolve errors as data until stop() awaits them, avoiding late unhandled rejections.
  const closed = new Promise<Error | null>((resolve) => {
    child.once('error', resolve)
    child.once('close', (code, signal) => {
      resolve(code === 0 ? null : new Error(`Resource monitor failed (${signal ?? code})`))
    })
  })
  return {
    async stop() {
      writeFileSync(stopFile, '')
      const failure = await closed
      if (failure) throw failure
    },
    dispose() {
      if (child.exitCode === null && child.signalCode === null) child.kill()
      rmSync(stopFile, { force: true })
    },
  }
}
