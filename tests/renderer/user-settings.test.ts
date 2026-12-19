import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const { mockState, safeStorageMock } = vi.hoisted(() => ({
  mockState: { userDataDir: '' },
  safeStorageMock: {
    isEncryptionAvailable: vi.fn(() => true),
    encryptString: vi.fn((text: string) => Buffer.from(`sync:${text}`, 'utf-8')),
    decryptString: vi.fn((buf: Buffer) => buf.toString('utf-8').replace(/^sync:/, '')),
    isAsyncEncryptionAvailable: vi.fn(async () => true),
    encryptStringAsync: vi.fn(async (text: string) => Buffer.from(`async:${text}`, 'utf-8')),
    decryptStringAsync: vi.fn(async (buf: Buffer) => {
      const raw = buf.toString('utf-8')
      if (raw === 'corrupt') throw new Error('bad keychain item')
      if (raw.startsWith('legacy-enc:')) {
        return { result: raw.replace(/^legacy-enc:/, ''), shouldReEncrypt: true }
      }
      return { result: raw.replace(/^async:/, ''), shouldReEncrypt: false }
    }),
  },
}))

vi.mock('electron', () => ({
  app: { getPath: () => mockState.userDataDir },
  safeStorage: safeStorageMock,
}))

import {
  mergeUserSettings,
  readUserSettings,
  writeUserSettings,
} from '../../electron/user-settings'

beforeEach(() => {
  mockState.userDataDir = mkdtempSync(join(tmpdir(), 'plumelens-settings-test-'))
  vi.clearAllMocks()
})

afterEach(() => {
  if (mockState.userDataDir) rmSync(mockState.userDataDir, { recursive: true, force: true })
})

describe('user-settings async safeStorage (Electron 45+)', () => {
  it('serializes concurrent updates and recovers after a rejected write', async () => {
    const first = mergeUserSettings({ amapKey: 'first-value' })
    const invalid = mergeUserSettings({ baiduAk: 10 })
    const second = mergeUserSettings({ tencentKey: 'second-value' })
    await expect(invalid).rejects.toThrow(TypeError)
    await Promise.all([first, second])
    expect(await readUserSettings()).toEqual({ amapKey: 'first-value', tencentKey: 'second-value' })
  })

  it('does not replace unreadable settings when merging another field', async () => {
    const path = join(mockState.userDataDir, 'settings.json')
    writeFileSync(path, '{"amapKey":')
    await expect(mergeUserSettings({ tencentKey: 'second-value' })).rejects.toThrow()
    expect(readFileSync(path, 'utf-8')).toBe('{"amapKey":')
  })

  it.each([Buffer.from('corrupt').toString('base64'), 'bad!!!base64'])(
    'reports unreadable ciphertext on strict reads and preserves it during startup migration (case %#)',
    async (enc) => {
      const path = join(mockState.userDataDir, 'settings.json')
      const original = JSON.stringify({ amapKey: 'legacy', tencentKey: { enc } })
      writeFileSync(path, original)
      await expect(readUserSettings({ strict: true })).rejects.toThrow(
        /^Cannot read existing settings$/,
      )
      expect(readFileSync(path, 'utf8')).toBe(original)
      await expect(readUserSettings()).resolves.toEqual({ amapKey: 'legacy' })
      expect(JSON.parse(readFileSync(path, 'utf8')).tencentKey).toEqual({ enc })
    },
  )

  it('surfaces unavailable storage on strict reads and can recover the original key later', async () => {
    await writeUserSettings({ baiduAk: 'test-key' })
    safeStorageMock.isAsyncEncryptionAvailable
      .mockResolvedValueOnce(false)
      .mockResolvedValueOnce(false)
    await expect(readUserSettings({ strict: true })).rejects.toThrow(
      /^Cannot read existing settings$/,
    )
    await expect(readUserSettings()).resolves.toEqual({})
    await expect(readUserSettings({ strict: true })).resolves.toEqual({ baiduAk: 'test-key' })
  })

  it('encrypts and decrypts via async safeStorage APIs', async () => {
    await writeUserSettings({ amapKey: 'secret-amap' })
    const raw = JSON.parse(readFileSync(join(mockState.userDataDir, 'settings.json'), 'utf-8'))
    expect(raw.amapKey).toEqual({
      enc: Buffer.from('async:secret-amap', 'utf-8').toString('base64'),
    })
    expect(safeStorageMock.encryptStringAsync).toHaveBeenCalledWith('secret-amap')

    const readBack = await readUserSettings()
    expect(readBack).toEqual({ amapKey: 'secret-amap' })
    expect(safeStorageMock.decryptStringAsync).toHaveBeenCalledOnce()
  })

  it('re-encrypts on read when safeStorage reports shouldReEncrypt=true', async () => {
    writeFileSync(
      join(mockState.userDataDir, 'settings.json'),
      JSON.stringify({
        baiduAk: { enc: Buffer.from('legacy-enc:ak-123', 'utf-8').toString('base64') },
      }),
      'utf-8',
    )
    const readBack = await readUserSettings()
    expect(readBack).toEqual({ baiduAk: 'ak-123' })
    const rewritten = JSON.parse(
      readFileSync(join(mockState.userDataDir, 'settings.json'), 'utf-8'),
    )
    expect(rewritten.baiduAk).toEqual({
      enc: Buffer.from('async:ak-123', 'utf-8').toString('base64'),
    })
  })

  it('preserves untouched undecryptable fields during mergeUserSettings', async () => {
    const corruptEnc = Buffer.from('corrupt', 'utf-8').toString('base64')
    writeFileSync(
      join(mockState.userDataDir, 'settings.json'),
      JSON.stringify({ tencentKey: { enc: corruptEnc } }),
      'utf-8',
    )
    const merged = await mergeUserSettings({ amapKey: 'new-amap' })
    expect(merged).toEqual({ amapKey: 'new-amap' })
    const onDisk = JSON.parse(readFileSync(join(mockState.userDataDir, 'settings.json'), 'utf-8'))
    expect(onDisk.tencentKey).toEqual({ enc: corruptEnc })
    expect(onDisk.amapKey).toEqual({
      enc: Buffer.from('async:new-amap', 'utf-8').toString('base64'),
    })
  })
})
