/** Upper bound for one engine launch, including the Windows cold load. */
export function engineStartupTimeout(platform?: string): number {
  return platform === 'win32' ? 600_000 : 90_000
}

export function engineStartupDeadline(
  platform: string,
  startedAt: number,
  lastProgressAt: number,
): number {
  const deadline = startedAt + engineStartupTimeout(platform)
  return platform === 'win32' ? Math.min(deadline, lastProgressAt + 240_000) : deadline
}

/** Scanning or verifying RAW files can exceed a minute for a large photo folder. */
export function engineRequestTimeout(path: string): number {
  const route = path.split('?')[0]
  return route === '/analysis/batch' ||
    route === '/library/import' ||
    /^\/library\/[^/]+\/(?:update|relink)$/.test(route)
    ? 30 * 60_000
    : 60_000
}
