/**
 * 头眼局部清晰度信号（alg:v11）解析与格式化工具。
 *
 * 区分四种语义状态：
 * - eye: 眼部关键点局部清晰度可用
 * - head: 眼部不可用，回退至头部关键点局部清晰度
 * - none: v11 管线已运行但无有效头/眼局部区域
 * - unavailable: 旧缓存或尚未分析，未产出局部清晰度信号
 */
import type { useTranslation } from 'react-i18next'

import { formatScore } from '@/lib/photo-helpers'
import type { BirdDetectionRecord, PhotoRecord, SharpnessSource } from '@/lib/workspace-types'

export type LocalSharpnessState = 'eye' | 'head' | 'none' | 'unavailable'
export type LocalSharpnessTone = 'ok' | 'warn' | 'muted' | 'neutral'

export interface LocalSharpnessDisplay {
  score: number | null
  source: SharpnessSource | null
  state: LocalSharpnessState
  tone: LocalSharpnessTone
  scoreText: string
  sourceLabel: string
  summaryText: string
}

export function resolveLocalSharpness(
  photo: PhotoRecord,
  detection?: BirdDetectionRecord | null,
): { score: number | null; source: SharpnessSource | null; state: LocalSharpnessState } {
  const hasDetectionSignal =
    detection != null &&
    (detection.eyeSharpness !== undefined || detection.sharpnessSource !== undefined)
  const usePhotoFallback = !detection || (!hasDetectionSignal && detection.isBest)

  const rawScore = hasDetectionSignal
    ? (detection.eyeSharpness ?? null)
    : usePhotoFallback
      ? (photo.eyeSharpness ?? null)
      : null
  const rawSource = hasDetectionSignal
    ? (detection.sharpnessSource ?? null)
    : usePhotoFallback
      ? (photo.sharpnessSource ?? null)
      : null

  const score = typeof rawScore === 'number' && Number.isFinite(rawScore) ? rawScore : null
  const source: SharpnessSource | null =
    rawSource === 'eye' || rawSource === 'head' || rawSource === 'none' ? rawSource : null

  if (score !== null) {
    const state: LocalSharpnessState = source === 'head' ? 'head' : 'eye'
    return { score, source: source ?? 'eye', state }
  }
  if (source === 'none') {
    return { score: null, source: 'none', state: 'none' }
  }
  return { score: null, source: null, state: 'unavailable' }
}

export function formatLocalSharpnessDisplay(
  photo: PhotoRecord,
  detection: BirdDetectionRecord | null | undefined,
  t: ReturnType<typeof useTranslation>['t'],
): LocalSharpnessDisplay {
  const { score, source, state } = resolveLocalSharpness(photo, detection)
  const sourceLabel = t(`selection.sharpness.source.${state}`)
  if (score !== null) {
    const scoreText = formatScore(score)
    const tone: LocalSharpnessTone = score >= 0.55 ? 'ok' : score < 0.3 ? 'warn' : 'neutral'
    return {
      score,
      source,
      state,
      tone,
      scoreText,
      sourceLabel,
      summaryText: t('selection.sharpness.valueWithSource', {
        score: scoreText,
        source: sourceLabel,
      }),
    }
  }
  return {
    score: null,
    source,
    state,
    tone: 'muted',
    scoreText: '--',
    sourceLabel,
    summaryText: sourceLabel,
  }
}
