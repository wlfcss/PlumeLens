import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { readLoggingPreferences, saveLoggingPreferences } from '../../electron/ui-prefs'
import { ClientLogger } from '../../electron/logger'
import { LOG_CONSENT_VERSION } from '../../shared/client-log'

vi.mock('electron', () => ({ app: {} }))

let dir: string
beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), 'plumelens-consent-test-'))
})
afterEach(() => rmSync(dir, { recursive: true, force: true }))

describe('desktop logging consent', () => {
  it.each([
    ['disabled', LOG_CONSENT_VERSION],
    ['enabled', LOG_CONSENT_VERSION - 1],
    ['unset', LOG_CONSENT_VERSION],
  ])(
    'ignores a stale enabled flag for consent %s version %i',
    (loggingConsent, loggingConsentVersion) => {
      const path = join(dir, 'ui-prefs.json')
      writeFileSync(
        path,
        JSON.stringify({ loggingConsent, loggingConsentVersion, loggingEnabled: true }),
      )
      expect(readLoggingPreferences(path).enabled).toBe(false)
      expect(saveLoggingPreferences({ level: 'debug', enabled: true }, path).enabled).toBe(false)
      expect(saveLoggingPreferences({ consent: 'enabled', enabled: true }, path).enabled).toBe(true)
    },
  )

  it('requires explicit consent in the client logger, including crash dumps', () => {
    const logsDir = join(dir, 'logs')
    const logger = new ClientLogger({ logsDir, consent: 'disabled', enabled: true })
    logger.configure({ enabled: true })
    expect(logger.isEnabled()).toBe(false)
    expect(logger.writeCrashDump('test', 'nothing persisted')).toBeNull()
    expect(existsSync(logsDir)).toBe(false)
  })
})
