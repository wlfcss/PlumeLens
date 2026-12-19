import { app, safeStorage } from 'electron'
import { readFileSync } from 'fs'
import { join } from 'path'
import type { UserSettings } from '../shared/ipc'
import { writeJsonAtomicSync } from './atomic-file'
import { getScopedLogger } from './logger'

const log = () => getScopedLogger('user-settings')

/**
 * 用户设置(reverse geocoding 第三方 API keys)的持久化层。
 *
 * **存储格式**:userData/settings.json
 * 历史(0.6.0 及之前):key 字段直接存 plain text
 * 现行(0.6.1+):每个 key 走 Electron safeStorage 加密 + base64。
 * Electron 45+ 优先使用异步 safeStorage API（isAsyncEncryptionAvailable /
 * encryptStringAsync / decryptStringAsync），并在 shouldReEncrypt=true 时自动重加密。
 */

export type { UserSettings }

type EncryptedField = { enc: string }
type SettingsOnDisk = Partial<Record<keyof UserSettings, string | EncryptedField>>

type AsyncSafeStorage = typeof safeStorage & {
  isAsyncEncryptionAvailable?: () => Promise<boolean>
  encryptStringAsync?: (plainText: string) => Promise<Buffer>
  decryptStringAsync?: (encrypted: Buffer) => Promise<{ result: string; shouldReEncrypt?: boolean }>
}

const SETTINGS_KEYS: (keyof UserSettings)[] = ['amapKey', 'baiduAk', 'tencentKey']

function settingsPath(): string {
  return join(app.getPath('userData'), 'settings.json')
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isEncryptedField(value: unknown): value is EncryptedField {
  return isPlainObject(value) && typeof value['enc'] === 'string' && value['enc'].length > 0
}

/** 错误类:saveUserSettings 加密失败时主动抛,IPC handler 让 UI surface 给用户。 */
export class SafeStorageUnavailableError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'SafeStorageUnavailableError'
  }
}

async function isSafeStorageAvailable(): Promise<boolean> {
  const storage = safeStorage as AsyncSafeStorage
  if (typeof storage.isAsyncEncryptionAvailable === 'function') {
    try {
      return await storage.isAsyncEncryptionAvailable()
    } catch {
      return false
    }
  }
  return safeStorage.isEncryptionAvailable()
}

async function encryptValue(plain: string): Promise<EncryptedField> {
  if (!(await isSafeStorageAvailable())) {
    throw new SafeStorageUnavailableError(
      'Secure storage is not available on this platform — install gnome-keyring / ' +
        'libsecret on Linux, or upgrade to a supported macOS/Windows release. ' +
        'Refusing to write API keys in plain text.',
    )
  }
  const storage = safeStorage as AsyncSafeStorage
  const buf =
    typeof storage.encryptStringAsync === 'function'
      ? await storage.encryptStringAsync(plain)
      : safeStorage.encryptString(plain)
  return { enc: buf.toString('base64') }
}

async function decryptValue(
  value: unknown,
): Promise<{ plain?: string; shouldReEncrypt: boolean; undecryptable: boolean }> {
  if (value === undefined) return { shouldReEncrypt: false, undecryptable: false }
  if (typeof value === 'string') {
    return { plain: value, shouldReEncrypt: value !== '', undecryptable: false }
  }
  if (!isEncryptedField(value)) return { shouldReEncrypt: false, undecryptable: false }
  if (!(await isSafeStorageAvailable())) {
    log().warn('safe_storage_unavailable_on_decrypt')
    return { shouldReEncrypt: false, undecryptable: true }
  }
  try {
    const buf = Buffer.from(value.enc, 'base64')
    // Buffer.from accepts truncated or non-base64 input. Our writer always
    // stores canonical base64, so never migrate a silently repaired value.
    if (buf.toString('base64') !== value.enc) throw new Error('Invalid encrypted field')
    const storage = safeStorage as AsyncSafeStorage
    if (typeof storage.decryptStringAsync === 'function') {
      const decrypted = await storage.decryptStringAsync(buf)
      return {
        plain: decrypted.result,
        shouldReEncrypt: Boolean(decrypted.shouldReEncrypt),
        undecryptable: false,
      }
    }
    return {
      plain: safeStorage.decryptString(buf),
      shouldReEncrypt: false,
      undecryptable: false,
    }
  } catch {
    log().warn('safe_storage_decrypt_failed')
    return { shouldReEncrypt: false, undecryptable: true }
  }
}

function readRawSettingsOnDisk(strict = false): SettingsOnDisk {
  const path = settingsPath()
  try {
    const parsed: unknown = JSON.parse(readFileSync(path, 'utf-8'))
    if (!isPlainObject(parsed)) throw new Error('Invalid settings format')
    const out: SettingsOnDisk = {}
    for (const key of SETTINGS_KEYS) {
      const raw = parsed[key]
      if (typeof raw === 'string' || isEncryptedField(raw)) {
        out[key] = raw
      } else if (raw !== undefined) {
        // Never drop a malformed key on the next migration or partial save.
        throw new Error('Invalid settings field')
      }
    }
    return out
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code === 'ENOENT') return {}
    // JSON parse errors can include fragments of the original settings.
    log().warn('settings_json_read_failed')
    if (strict) throw new Error('Cannot read existing settings')
    return {}
  }
}

function writeRawSettingsAtomically(onDisk: SettingsOnDisk): void {
  writeJsonAtomicSync(settingsPath(), onDisk)
}

// A read may migrate old keys and write them back. Keep the whole operation,
// including asynchronous OS storage calls, ordered with saves.
let pendingSettings = Promise.resolve()
function withSettingsLock<T>(operation: () => Promise<T>): Promise<T> {
  const result = pendingSettings.then(operation)
  pendingSettings = result.then(
    () => undefined,
    () => undefined,
  )
  return result
}

export function readUserSettings({ strict = false } = {}): Promise<UserSettings> {
  return withSettingsLock(() => readAndMigrateSettings(strict))
}

export function writeUserSettings(settings: UserSettings): Promise<void> {
  return withSettingsLock(() => replaceSettings(settings))
}

export function mergeUserSettings(partial: unknown): Promise<UserSettings> {
  return withSettingsLock(() => mergeSettings(partial))
}

/** 读 userData/settings.json,decrypt 出 in-memory plain text。
 *  遇到旧明文或 safeStorage 提示 shouldReEncrypt 时自动重加密写回。 */
async function readAndMigrateSettings(strict: boolean): Promise<UserSettings> {
  const parsed = readRawSettingsOnDisk(strict)
  const out: UserSettings = {}
  const preservedRaw: SettingsOnDisk = {}
  let needsRewrite = false

  for (const key of SETTINGS_KEYS) {
    const raw = parsed[key]
    if (raw === undefined) continue
    const { plain, shouldReEncrypt, undecryptable } = await decryptValue(raw)
    if (undecryptable) {
      if (strict) throw new Error('Cannot read existing settings')
      preservedRaw[key] = raw
      continue
    }
    if (shouldReEncrypt) needsRewrite = true
    if (plain !== undefined && plain !== '') {
      out[key] = plain
    }
  }

  if (needsRewrite && (await isSafeStorageAvailable())) {
    try {
      const nextOnDisk: SettingsOnDisk = { ...preservedRaw }
      for (const key of SETTINGS_KEYS) {
        const value = out[key]
        if (value !== undefined && value !== '') {
          nextOnDisk[key] = await encryptValue(value)
        }
      }
      writeRawSettingsAtomically(nextOnDisk)
    } catch (err) {
      log().warn('settings_reencrypt_failed', undefined, err)
    }
  }
  return out
}

/** 写盘前对所有 key 做 encrypt,并保证 userData 存在。 */
async function replaceSettings(settings: UserSettings): Promise<void> {
  const onDisk: SettingsOnDisk = {}
  for (const key of SETTINGS_KEYS) {
    const value = settings[key]
    if (value === undefined || value === '') continue
    onDisk[key] = await encryptValue(value)
  }
  writeRawSettingsAtomically(onDisk)
}

/**
 * Merge:partial 中传 `''` 视为清掉该 key,`undefined` 视为不动,其他视为更新。
 * 对当前机器暂时无法解密的未改动字段保留原密文，避免误删。
 */
async function mergeSettings(partial: unknown): Promise<UserSettings> {
  if (!isPlainObject(partial)) {
    throw new TypeError('Settings payload must be a plain object')
  }
  const rawOnDisk = readRawSettingsOnDisk(true)
  const current: UserSettings = {}
  const preservedRaw: SettingsOnDisk = {}

  for (const key of SETTINGS_KEYS) {
    const raw = rawOnDisk[key]
    if (raw === undefined) continue
    const { plain, undecryptable } = await decryptValue(raw)
    if (undecryptable) {
      preservedRaw[key] = raw
    } else if (plain !== undefined && plain !== '') {
      current[key] = plain
    }
  }

  const merged: UserSettings = { ...current }
  for (const key of SETTINGS_KEYS) {
    const value = partial[key]
    if (value === undefined) continue
    if (typeof value !== 'string') {
      throw new TypeError(`Setting ${key} must be a string`)
    }
    delete preservedRaw[key]
    if (value === '') delete merged[key]
    else merged[key] = value
  }

  const nextOnDisk: SettingsOnDisk = { ...preservedRaw }
  for (const key of SETTINGS_KEYS) {
    const value = merged[key]
    if (value === undefined || value === '') continue
    nextOnDisk[key] = await encryptValue(value)
  }
  writeRawSettingsAtomically(nextOnDisk)
  return merged
}
