import React from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ReviewModal } from '@/components/review/review-modal'
import i18n from '@/i18n'
import { api, type PhotoRow } from '@/lib/api-client'
import { buildPhotoRecordFromRow } from '@/lib/backend-adapter'
import { collectNotableStageNotices } from '@/lib/stage-outcomes'
import type { PhotoRecord } from '@/lib/workspace-types'

const t = i18n.getFixedT('zh-CN')
const clients: QueryClient[] = []
const dialogMethods = ['showModal', 'close'] as const
const originalDialog = dialogMethods.map((key) =>
  Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, key),
)

function makePhoto(
  overrides: Partial<PhotoRecord> & { id: string; fileName: string; shotAt: string },
): PhotoRecord {
  const { id, fileName, shotAt, ...rest } = overrides
  return {
    id,
    folderId: 'folder-1',
    groupId: 'group-1',
    fileName,
    shotAt,
    camera: 'Canon EOS R5',
    lens: 'RF 100-500mm',
    speciesName: '白鹭',
    speciesLatinName: 'Egretta garzetta',
    speciesCandidates: [],
    speciesSource: 'model',
    manualSpecies: false,
    isNewSpecies: false,
    birdCount: 1,
    analysisStatus: 'done',
    grade: 'usable',
    decision: null,
    finalScore: 0.72,
    semanticScore: 0.72,
    technicalScore: 0.72,
    poseScore: null,
    poseTags: ['perched'],
    problemTags: [],
    sceneTag: 'perched_portrait',
    bestBbox: { x1: 100, y1: 100, x2: 300, y2: 300, confidence: 0.95 },
    imageWidth: 1000,
    imageHeight: 800,
    thumbPreviewUrl: `plumelens://thumb/preview/${id}.jpg`,
    thumbGridUrl: `plumelens://thumb/grid/${id}.jpg`,
    boxes: [],
    caption: '',
    previewGradient: 'linear-gradient(135deg, #1b2838, #2a475e)',
    reviewRevision: `rev-${id}`,
    ...rest,
  }
}

function makeReviewRow(
  id: string,
  fileName: string,
  stageOutcomes: PhotoRow['stage_outcomes'],
): PhotoRow {
  return {
    id,
    input_revision: 0,
    review_revision: `rev-${id}`,
    file_path: `/photos/${fileName}`,
    file_name: fileName,
    format: 'JPEG',
    width: 1000,
    height: 800,
    thumb_grid: null,
    thumb_preview: null,
    created_at: '2026-11-27T09:00:00Z',
    shot_at: '2026-11-27T09:00:00Z',
    scene_id: 1,
    pipeline_version: 'v2-stage',
    grade: 'usable',
    quality_score: 0.72,
    bird_count: 1,
    species: '白鹭',
    species_latin: 'Egretta garzetta',
    manual_species: false,
    species_source: 'model',
    decision: null,
    analysis_status: 'done',
    exif: null,
    best_detection: {
      index: 0,
      bbox: { x1: 100, y1: 100, x2: 300, y2: 300, confidence: 0.95 },
      pose: null,
      quality: { clipiqa: 0.72, hyperiqa: 0.72, combined: 0.72 },
      sharpness_source: 'none',
      species: '白鹭',
      species_latin: 'Egretta garzetta',
      manual_species: false,
      species_source: 'model',
      species_candidates: [],
    },
    detections: [
      {
        index: 0,
        bbox: { x1: 100, y1: 100, x2: 300, y2: 300, confidence: 0.95 },
        pose: null,
        quality: { clipiqa: 0.72, hyperiqa: 0.72, combined: 0.72 },
        sharpness_source: 'none',
        species: '白鹭',
        species_latin: 'Egretta garzetta',
        manual_species: false,
        species_source: 'model',
        species_candidates: [],
        is_best: true,
      },
    ],
    stage_outcomes: stageOutcomes,
  }
}

function setupModalEnv() {
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  )
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: {
      configurable: true,
      value(this: HTMLDialogElement) {
        this.open = true
      },
    },
    close: {
      configurable: true,
      value(this: HTMLDialogElement) {
        this.open = false
      },
    },
  })
}

function renderWithQuery(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  clients.push(client)
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>)
}

afterEach(() => {
  cleanup()
  clients.splice(0).forEach((client) => client.clear())
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  dialogMethods.forEach((key, index) => {
    const descriptor = originalDialog[index]
    if (descriptor) Object.defineProperty(HTMLDialogElement.prototype, key, descriptor)
    else Reflect.deleteProperty(HTMLDialogElement.prototype, key)
  })
})

describe('pipeline stage_outcomes adaptation and ReviewModal diagnostics', () => {
  it('suppresses routine all-green and no-bird outcomes while surfacing notable diagnostics in canonical order', () => {
    expect(
      collectNotableStageNotices(
        {
          detection: { status: 'ok', reason: 'detected', retryable: false },
          pose: { status: 'ok', reason: 'ok', retryable: false },
          quality: { status: 'ok', reason: 'ok', retryable: false },
          species: { status: 'ok', reason: 'recognized', retryable: false },
        },
        t,
      ),
    ).toEqual([])

    expect(
      collectNotableStageNotices(
        {
          detection: { status: 'ok', reason: 'no_bird', retryable: false },
          pose: { status: 'skipped', reason: 'no_bird', retryable: false },
          quality: { status: 'skipped', reason: 'no_bird', retryable: false },
          species: { status: 'skipped', reason: 'no_bird', retryable: false },
        },
        t,
      ),
    ).toEqual([])

    const row = makeReviewRow('p-mixed', 'MIXED.JPG', {
      species: { status: 'ok', reason: 'species_rejected', retryable: false },
      quality: { status: 'unavailable', reason: 'model_unavailable' },
      pose: { status: 'failed', reason: 'stage_error', retryable: true },
      detection: { status: 'ok', reason: 'cpu_fallback' },
    })
    const adapted = buildPhotoRecordFromRow(row, 'folder-1', 'group-1', t)
    const notices = collectNotableStageNotices(adapted.stageOutcomes, t)

    expect(notices.map((n) => [n.stage, n.status, n.reason, n.retryable, n.tone])).toEqual([
      ['detection', 'ok', 'cpu_fallback', false, 'info'],
      ['pose', 'failed', 'stage_error', true, 'warn'],
      ['quality', 'unavailable', 'model_unavailable', false, 'muted'],
      ['species', 'ok', 'species_rejected', false, 'info'],
    ])
    expect(notices[1].retryLabel).toBe('可重试')
  })

  it('renders hydrated stage diagnostics in ReviewModal and updates when switching A/B compare focus', async () => {
    setupModalEnv()
    const frameA = makePhoto({
      id: 'p-a',
      fileName: 'FRAME_A.JPG',
      shotAt: '2026-11-27T09:00:00Z',
    })
    const frameB = makePhoto({
      id: 'p-b',
      fileName: 'FRAME_B.JPG',
      shotAt: '2026-11-27T09:00:01Z',
      finalScore: 0.85,
      grade: 'select',
    })

    const rowA = makeReviewRow('p-a', 'FRAME_A.JPG', {
      detection: { status: 'ok', reason: 'detected' },
      pose: { status: 'failed', reason: 'stage_error', retryable: true },
      quality: { status: 'ok', reason: 'ok' },
      species: { status: 'skipped', reason: 'gated_out' },
    })
    const rowB = makeReviewRow('p-b', 'FRAME_B.JPG', {
      detection: { status: 'ok', reason: 'detected' },
      pose: { status: 'ok', reason: 'ok' },
      quality: { status: 'ok', reason: 'ok' },
      species: { status: 'ok', reason: 'species_uncertain' },
    })

    vi.spyOn(api, 'photoReview').mockImplementation(async (photoId) => {
      if (photoId === 'p-a') return { library_id: 'folder-1', photo: rowA }
      if (photoId === 'p-b') return { library_id: 'folder-1', photo: rowB }
      return new Promise(() => {})
    })

    renderWithQuery(
      <ReviewModal
        detail={{ photo: frameA, group: null }}
        groupPhotos={[frameA, frameB]}
        onClose={vi.fn()}
        onSelectPhoto={vi.fn()}
        onSetDecision={vi.fn()}
        onSetSpeciesOverride={vi.fn()}
        onThumbnailLoadStatus={vi.fn()}
        photos={[frameA, frameB]}
        t={t}
      />,
    )

    const listA = await screen.findByTestId('review-stage-notices')
    expect(listA.textContent).toContain('姿态')
    expect(listA.textContent).toContain('该阶段运行异常')
    expect(listA.textContent).toContain('可重试')
    expect(listA.textContent).toContain('未满足门控条件，已跳过识别')

    // Toggle A/B compare and focus pane B -> diagnostics switch to frame B
    fireEvent.keyDown(window, { key: 'c' })
    fireEvent.keyDown(window, { key: 'b' })
    expect(await screen.findByText('候选置信度不足，待人工确认')).toBeVisible()
    expect(screen.getByTestId('review-stage-notices').textContent).not.toContain('可重试')
  })
})
