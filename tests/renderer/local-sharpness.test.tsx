import React from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { hydrateCompactSummaryRow } from '../../shared/library-summary-stream'
import { InspectorPanel } from '@/components/inspector/inspector-panel'
import { ReviewModal } from '@/components/review/review-modal'
import i18n from '@/i18n'
import { api, type PhotoRow } from '@/lib/api-client'
import { buildPhotoRecordFromRow } from '@/lib/backend-adapter'
import { formatLocalSharpnessDisplay } from '@/lib/local-sharpness'
import type { FolderRecord, PhotoRecord } from '@/lib/workspace-types'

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

const folder: FolderRecord = {
  id: 'folder-1',
  displayName: '湿地外拍',
  parentPath: '/photos',
  rootPath: '/photos/wetland',
  status: 'ready',
  totalCount: 2,
  analyzedCount: 2,
  recursive: true,
  lastOpenedAt: '2026-11-27T08:00:00Z',
  lastScannedAt: '2026-11-27T08:00:00Z',
  lastAnalyzedAt: '2026-11-27T08:05:00Z',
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
  vi.spyOn(api, 'photoReview').mockImplementation(() => new Promise(() => {}))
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

describe('head-eye local sharpness full-stack mapping and UI', () => {
  it('hydrates compact-v1 summary rows and adapts photo + per-detection local sharpness', () => {
    const compactRow = hydrateCompactSummaryRow<PhotoRow>(
      {
        id: 'p-multi',
        rel_path: 'multi.jpg',
        file_name: 'multi.jpg',
        created_at: '2026-11-27T09:00:00Z',
        shot_at: '2026-11-27T09:00:00Z',
        pipeline_version: 'v2-sharpness',
        grade: 'select',
        quality_score: 0.81,
        bird_count: 3,
        species: '白鹭',
        species_latin: 'Egretta garzetta',
        species_source: 'model',
        analysis_status: 'done',
        detections: [
          {
            index: 0,
            bbox: { x1: 10, y1: 10, x2: 120, y2: 120, confidence: 0.95 },
            quality: { clipiqa: 0.82, hyperiqa: 0.8, combined: 0.81, eye_sharpness: 0.84 },
            sharpness_source: 'eye',
            species: '白鹭',
            species_latin: 'Egretta garzetta',
            species_source: 'model',
            is_best: true,
          },
          {
            index: 1,
            bbox: { x1: 150, y1: 20, x2: 260, y2: 130, confidence: 0.88 },
            quality: { clipiqa: 0.7, hyperiqa: 0.65, combined: 0.67, eye_sharpness: 0.52 },
            sharpness_source: 'head',
            species: '苍鹭',
            species_latin: 'Ardea cinerea',
            species_source: 'model',
            is_best: false,
          },
          {
            index: 2,
            bbox: { x1: 300, y1: 30, x2: 400, y2: 140, confidence: 0.75 },
            quality: { clipiqa: 0.5, hyperiqa: 0.5, combined: 0.5 },
            sharpness_source: 'none',
            species: null,
            species_latin: null,
            species_source: 'none',
            is_best: false,
          },
        ],
      },
      '/photos/',
    )

    expect(compactRow.best_detection?.sharpness_source).toBe('eye')
    expect(compactRow.best_detection?.quality?.eye_sharpness).toBe(0.84)

    const photo = buildPhotoRecordFromRow(compactRow, 'folder-1', 'group-1', t)
    expect(photo.eyeSharpness).toBe(0.84)
    expect(photo.sharpnessSource).toBe('eye')
    expect(photo.birdDetections?.map((d) => [d.eyeSharpness, d.sharpnessSource])).toEqual([
      [0.84, 'eye'],
      [0.52, 'head'],
      [null, 'none'],
    ])

    const legacyCompact = hydrateCompactSummaryRow<PhotoRow>(
      {
        id: 'p-legacy',
        rel_path: 'legacy.jpg',
        file_name: 'legacy.jpg',
        created_at: '2026-11-27T09:00:00Z',
        shot_at: '2026-11-27T09:00:00Z',
        pipeline_version: 'v2-legacy',
        grade: 'usable',
        quality_score: 0.66,
        bird_count: 1,
        detections: [
          {
            index: 0,
            bbox: { x1: 10, y1: 10, x2: 100, y2: 100, confidence: 0.9 },
            quality: { clipiqa: 0.66, hyperiqa: 0.66, combined: 0.66 },
            is_best: true,
          },
        ],
      },
      '/photos/',
    )
    const legacyPhoto = buildPhotoRecordFromRow(legacyCompact, 'folder-1', 'group-1', t)
    expect(legacyPhoto.eyeSharpness).toBeNull()
    expect(legacyPhoto.sharpnessSource).toBeNull()
    expect(formatLocalSharpnessDisplay(legacyPhoto, legacyPhoto.birdDetections?.[0], t)).toMatchObject(
      {
        state: 'unavailable',
        tone: 'muted',
        summaryText: '未计算',
      },
    )
  })

  it('switches local sharpness per bird in ReviewModal without leaking best-bird score', async () => {
    setupModalEnv()
    const multiBird = makePhoto({
      id: 'p-multi',
      fileName: 'MULTI.JPG',
      shotAt: '2026-11-27T09:00:00Z',
      birdCount: 3,
      eyeSharpness: 0.84,
      sharpnessSource: 'eye',
      birdDetections: [
        {
          index: 0,
          bbox: { x1: 10, y1: 10, x2: 120, y2: 120, confidence: 0.95 },
          speciesName: '白鹭',
          speciesLatinName: 'Egretta garzetta',
          speciesCandidates: [],
          manualSpecies: false,
          speciesSource: 'model',
          isBest: true,
          eyeSharpness: 0.84,
          sharpnessSource: 'eye',
        },
        {
          index: 1,
          bbox: { x1: 150, y1: 20, x2: 260, y2: 130, confidence: 0.88 },
          speciesName: '苍鹭',
          speciesLatinName: 'Ardea cinerea',
          speciesCandidates: [],
          manualSpecies: false,
          speciesSource: 'model',
          isBest: false,
          eyeSharpness: 0.42,
          sharpnessSource: 'head',
        },
        {
          index: 2,
          bbox: { x1: 300, y1: 30, x2: 400, y2: 140, confidence: 0.72 },
          speciesName: null,
          speciesLatinName: null,
          speciesCandidates: [],
          manualSpecies: false,
          speciesSource: 'none',
          isBest: false,
          eyeSharpness: null,
          sharpnessSource: 'none',
        },
      ],
    })
    const multiBirdRow: PhotoRow = {
      id: 'p-multi',
      input_revision: 0,
      review_revision: 'rev-p-multi',
      file_path: '/photos/MULTI.JPG',
      file_name: 'MULTI.JPG',
      format: 'JPEG',
      width: 1000,
      height: 800,
      thumb_grid: null,
      thumb_preview: null,
      created_at: '2026-11-27T09:00:00Z',
      shot_at: '2026-11-27T09:00:00Z',
      scene_id: 1,
      pipeline_version: 'v2-sharpness',
      grade: 'usable',
      quality_score: 0.72,
      bird_count: 3,
      species: '白鹭',
      species_latin: 'Egretta garzetta',
      manual_species: false,
      species_source: 'model',
      decision: null,
      analysis_status: 'done',
      exif: null,
      best_detection: {
        index: 0,
        bbox: { x1: 10, y1: 10, x2: 120, y2: 120, confidence: 0.95 },
        pose: null,
        quality: { clipiqa: 0.72, hyperiqa: 0.72, combined: 0.72, eye_sharpness: 0.84 },
        sharpness_source: 'eye',
        species: '白鹭',
        species_latin: 'Egretta garzetta',
        manual_species: false,
        species_source: 'model',
        species_candidates: [],
      },
      detections: [
        {
          index: 0,
          bbox: { x1: 10, y1: 10, x2: 120, y2: 120, confidence: 0.95 },
          pose: null,
          quality: { clipiqa: 0.72, hyperiqa: 0.72, combined: 0.72, eye_sharpness: 0.84 },
          sharpness_source: 'eye',
          species: '白鹭',
          species_latin: 'Egretta garzetta',
          manual_species: false,
          species_source: 'model',
          species_candidates: [],
          is_best: true,
        },
        {
          index: 1,
          bbox: { x1: 150, y1: 20, x2: 260, y2: 130, confidence: 0.88 },
          pose: null,
          quality: { clipiqa: 0.7, hyperiqa: 0.65, combined: 0.67, eye_sharpness: 0.42 },
          sharpness_source: 'head',
          species: '苍鹭',
          species_latin: 'Ardea cinerea',
          manual_species: false,
          species_source: 'model',
          species_candidates: [],
          is_best: false,
        },
        {
          index: 2,
          bbox: { x1: 300, y1: 30, x2: 400, y2: 140, confidence: 0.72 },
          pose: null,
          quality: { clipiqa: 0.5, hyperiqa: 0.5, combined: 0.5 },
          sharpness_source: 'none',
          species: null,
          species_latin: null,
          manual_species: false,
          species_source: 'none',
          species_candidates: [],
          is_best: false,
        },
      ],
    }
    vi.spyOn(api, 'photoReview').mockImplementation(async (photoId) => {
      if (photoId === 'p-multi') return { library_id: 'folder-1', photo: multiBirdRow }
      return new Promise(() => {})
    })

    const compareFrameB = makePhoto({
      id: 'p-b',
      fileName: 'FRAME_B.JPG',
      shotAt: '2026-11-27T09:00:01Z',
      birdCount: 1,
      grade: 'select',
      finalScore: 0.88,
      eyeSharpness: 0.91,
      sharpnessSource: 'eye',
      birdDetections: [
        {
          index: 0,
          bbox: { x1: 20, y1: 20, x2: 140, y2: 140, confidence: 0.96 },
          speciesName: '白鹭',
          speciesLatinName: 'Egretta garzetta',
          speciesCandidates: [],
          manualSpecies: false,
          speciesSource: 'model',
          isBest: true,
          eyeSharpness: 0.91,
          sharpnessSource: 'eye',
        },
      ],
    })

    renderWithQuery(
      <ReviewModal
        detail={{ photo: multiBird, group: null }}
        groupPhotos={[multiBird, compareFrameB]}
        onClose={vi.fn()}
        onSelectPhoto={vi.fn()}
        onSetDecision={vi.fn()}
        onSetSpeciesOverride={vi.fn()}
        onThumbnailLoadStatus={vi.fn()}
        photos={[multiBird, compareFrameB]}
        t={t}
      />,
    )

    const row = screen.getByTestId('review-local-sharpness')
    expect(row.getAttribute('data-sharpness-state')).toBe('eye')
    expect(row.textContent).toContain('84.0 · 眼部')

    fireEvent.click(await screen.findByRole('button', { name: '鸟 2' }))
    expect(screen.getByTestId('review-local-sharpness').getAttribute('data-sharpness-state')).toBe(
      'head',
    )
    expect(screen.getByTestId('review-local-sharpness').textContent).toContain('42.0 · 头部回退')

    fireEvent.click(screen.getByRole('button', { name: '鸟 3' }))
    expect(screen.getByTestId('review-local-sharpness').getAttribute('data-sharpness-state')).toBe(
      'none',
    )
    expect(screen.getByTestId('review-local-sharpness').textContent).toContain('无头眼证据')
    expect(screen.getByTestId('review-local-sharpness').textContent).not.toContain('84.0')

    // Switch into A/B compare and focus pane B -> sharpness tracks compareFrameB
    fireEvent.keyDown(window, { key: 'c' })
    fireEvent.keyDown(window, { key: 'b' })
    expect(screen.getByTestId('review-local-sharpness').getAttribute('data-sharpness-state')).toBe(
      'eye',
    )
    expect(screen.getByTestId('review-local-sharpness').textContent).toContain('91.0 · 眼部')
  })

  it('renders local sharpness in InspectorPanel for bird photos and omits it for no-bird photos', () => {
    const birdPhoto = makePhoto({
      id: 'p-bird',
      fileName: 'BIRD.JPG',
      shotAt: '2026-11-27T09:00:00Z',
      eyeSharpness: 0.25,
      sharpnessSource: 'head',
    })
    const noBirdPhoto = makePhoto({
      id: 'p-empty',
      fileName: 'EMPTY.JPG',
      shotAt: '2026-11-27T09:01:00Z',
      birdCount: 0,
      bestBbox: null,
      birdDetections: [],
      eyeSharpness: null,
      sharpnessSource: null,
    })

    const summary = {
      newSpeciesCount: 0,
      birdPhotoCount: 1,
      noBirdCount: 1,
      failedCount: 0,
      speciesCount: 1,
      gradeCounts: { select: 0, usable: 1, record: 0, reject: 1 },
    }

    const { rerender } = render(
      <InspectorPanel
        allPhotos={[birdPhoto, noBirdPhoto]}
        folder={folder}
        folderGroups={[]}
        folderPhotos={[birdPhoto, noBirdPhoto]}
        folderSummary={summary}
        onOpenReview={vi.fn()}
        onSetDecision={vi.fn()}
        photo={birdPhoto}
        setFocusedPhotoId={vi.fn()}
        sourceMissing={false}
        t={t}
      />,
    )

    const inspectorSharpness = screen.getByTestId('inspector-local-sharpness')
    expect(inspectorSharpness.getAttribute('data-sharpness-state')).toBe('head')
    expect(inspectorSharpness.textContent).toContain('25.0 · 头部回退')

    rerender(
      <InspectorPanel
        allPhotos={[birdPhoto, noBirdPhoto]}
        folder={folder}
        folderGroups={[]}
        folderPhotos={[birdPhoto, noBirdPhoto]}
        folderSummary={summary}
        onOpenReview={vi.fn()}
        onSetDecision={vi.fn()}
        photo={noBirdPhoto}
        setFocusedPhotoId={vi.fn()}
        sourceMissing={false}
        t={t}
      />,
    )

    expect(screen.queryByTestId('inspector-local-sharpness')).toBeNull()
  })
})
