/**
 * 分析管线阶段诊断（stage_outcomes）提炼器。
 *
 * 将后端 PipelineResult.stage_outcomes 中的非正常/需说明状态（阶段失败可重试、
 * 模型未加载、门控跳过、物种拒识/待审、YOLO CPU 回退、未检出姿态）映射为
 * 面向摄影师的紧凑诊断条，避免拿全绿的 ok/ok 或重复 no_bird 刷屏。
 */
import type { useTranslation } from 'react-i18next'

import type { StageOutcome, StageOutcomeStatus } from '@/lib/workspace-types'

export type PipelineStageKey = 'detection' | 'pose' | 'quality' | 'species'
export type StageNoticeTone = 'warn' | 'muted' | 'info'

export interface StageOutcomeNotice {
  stage: PipelineStageKey
  status: StageOutcomeStatus
  reason: string
  retryable: boolean
  tone: StageNoticeTone
  stageLabel: string
  text: string
  retryLabel: string | null
}

const STAGE_ORDER: readonly PipelineStageKey[] = ['detection', 'pose', 'quality', 'species']

const KNOWN_REASON_KEYS = new Set([
  'cpu_fallback',
  'model_unavailable',
  'stage_error',
  'no_pose',
  'gated_out',
  'species_rejected',
  'species_uncertain',
])

function isRoutineOutcome(outcome: StageOutcome): boolean {
  if (outcome.status === 'ok') {
    return (
      outcome.reason === 'ok' ||
      outcome.reason === 'detected' ||
      outcome.reason === 'recognized' ||
      outcome.reason === 'no_bird'
    )
  }
  if (outcome.status === 'skipped' && outcome.reason === 'no_bird') {
    return true
  }
  return false
}

function noticeToneFor(outcome: StageOutcome): StageNoticeTone {
  if (outcome.status === 'failed') return 'warn'
  if (outcome.status === 'unavailable' || outcome.status === 'skipped') return 'muted'
  if (outcome.reason === 'no_pose') return 'muted'
  return 'info'
}

export function collectNotableStageNotices(
  stageOutcomes: Record<string, StageOutcome> | null | undefined,
  t: ReturnType<typeof useTranslation>['t'],
): StageOutcomeNotice[] {
  if (!stageOutcomes) return []
  const notices: StageOutcomeNotice[] = []
  for (const stage of STAGE_ORDER) {
    const outcome = stageOutcomes[stage]
    if (!outcome || isRoutineOutcome(outcome)) continue
    const stageLabel = t(`selection.review.stageDiagnostics.stages.${stage}`)
    const text = KNOWN_REASON_KEYS.has(outcome.reason)
      ? t(`selection.review.stageDiagnostics.reasons.${outcome.reason}`)
      : t('selection.review.stageDiagnostics.reasons.generic', { reason: outcome.reason })
    notices.push({
      stage,
      status: outcome.status,
      reason: outcome.reason,
      retryable: outcome.retryable,
      tone: noticeToneFor(outcome),
      stageLabel,
      text,
      retryLabel: outcome.retryable ? t('selection.review.stageDiagnostics.retryable') : null,
    })
  }
  return notices
}
