import { describe, expect, it } from 'vitest'
import { engineRequestTimeout, engineStartupDeadline } from '../../shared/engine-request-timeout'

describe('engine request timeout', () => {
  it('allows time to verify a relocated library, including when a query string is present', () => {
    expect(engineRequestTimeout('/library/gallery-id/relink?refresh=1')).toBe(30 * 60_000)
  })

  it('keeps the normal timeout for a library detail request', () => {
    expect(engineRequestTimeout('/library/gallery-id')).toBe(60_000)
  })
})

it('caps Windows startup even when the last phase starts near the overall deadline', () => {
  expect(engineStartupDeadline('win32', 10_000, 590_000)).toBe(610_000)
  expect(engineStartupDeadline('darwin', 10_000, 80_000)).toBe(100_000)
})
