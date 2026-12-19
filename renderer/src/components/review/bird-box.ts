import type { SpeciesOverrideBBox } from '@/lib/api-client'

// The write API checks the exact source coordinates. Confidence and detection order can change.
export function birdBoxKey(box?: SpeciesOverrideBBox | null) {
  if (!box) return null
  const { x1, y1, x2, y2 } = box
  const coords = [x1, y1, x2, y2]
  return x2 > x1 && y2 > y1 && coords.every(Number.isFinite) ? coords.join(',') : null
}
