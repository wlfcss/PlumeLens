import React, { useState } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import {
  act,
  cleanup,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
} from '@testing-library/react'
import i18n from '@/i18n'
import { afterEach, expect, it, vi } from 'vitest'

import { ReviewModal } from '@/components/review/review-modal'
import { PHOTO_REVIEW_KEY, usePhotoReview } from '@/hooks/use-photo-review'
import {
  api,
  ApiError,
  type BirdDetectionDetail,
  type PhotoReviewResponse,
  type PhotoRow,
} from '@/lib/api-client'
import { buildPhotoRecordFromRow } from '@/lib/backend-adapter'
import { getArchiveSpeciesEntries } from '@/lib/photo-display'
import { speciesSourceBadge } from '@/lib/species-source'
import { extractPhotoGps } from '@/lib/workspace-projection'

const libraryId = 'review-test-library'
const groupId = 'review-test-scene'
const t = i18n.getFixedT('en')
const clients: QueryClient[] = []
const dialogMethods = ['showModal', 'close'] as const
const originalDialog = dialogMethods.map((key) =>
  Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, key),
)

function detection(index: number, full: boolean): BirdDetectionDetail {
  const species = index === 0 ? ['喜鹊', 'Pica serica'] : ['白鹭', 'Egretta garzetta']
  const confirmed = { canonical_zh: species[0], canonical_sci: species[1], confidence: 0.9 }
  const alternate = { canonical_zh: '鸳鸯', canonical_sci: 'Aix galericulata', confidence: 0.1 }
  return {
    index,
    is_best: index === 0,
    bbox: { x1: 250 + index * 30, y1: 180, x2: 550 + index * 30, y2: 420, confidence: 0.95 },
    pose: {
      head_visible: true,
      eye_visible: true,
      posture: index === 0 ? 'perched' : 'flying',
      ...(full && { bill: { x: 330 + index * 50, y: 285, confidence: 0.9 } }),
    },
    quality: { clipiqa: 0.8, hyperiqa: 0.9, combined: 0.86 },
    species: species[0],
    species_latin: species[1],
    species_source: 'model',
    manual_species: false,
    ...(full
      ? { species_candidates: [confirmed, alternate] }
      : { candidate_confidence: 0.9, candidate_recognition_state: 'recognized' }),
  }
}

function row(id: string, full: boolean, revision = 1, review = `${id}-${revision}`): PhotoRow {
  return {
    id,
    input_revision: revision,
    review_revision: review,
    file_name: `${id}.jpg`,
    file_path: `/tmp/review/${id}.jpg`,
    format: 'jpg',
    width: 800,
    height: 600,
    thumb_grid: `grid/${id}.jpg`,
    thumb_preview: `preview/${id}.jpg`,
    created_at: '2026-11-17T10:00:00Z',
    shot_at: '2026-11-17T10:00:00Z',
    scene_id: 1,
    pipeline_version: 'analysis-1',
    grade: 'select',
    decision: null,
    quality_score: 0.86,
    bird_count: 2,
    species: '喜鹊',
    species_latin: 'Pica serica',
    species_source: 'model',
    manual_species: false,
    exif: {
      ExposureTime: 0.001,
      GPSInfo: {
        GPSLatitude: [30, 0, 0],
        GPSLatitudeRef: 'N',
        GPSLongitude: [120, 0, 0],
        GPSLongitudeRef: 'E',
      },
      ...(full && { Model: `Camera ${id}`, af_point: { x: 400, y: 300 } }),
    },
    best_detection: detection(0, full),
    detections: [detection(0, full), detection(1, full)],
  }
}

function summary(id: string, revision?: number, review?: string) {
  return buildPhotoRecordFromRow(row(id, false, revision, review), libraryId, groupId, t)
}

function deferred<T>() {
  return Promise.withResolvers<T>()
}

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  clients.push(client)
  const Wrapper = ({ children }: React.PropsWithChildren) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  return { client, Wrapper }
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

function setupModal() {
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

it('keeps the original navigation usable while hydrating only the visibly selected photo', async () => {
  setupModal()
  const first = deferred<PhotoReviewResponse>()
  const second = deferred<PhotoReviewResponse>()
  const requests = vi
    .spyOn(api, 'photoReview')
    .mockImplementation((id) => (id === 'first' ? first : second).promise)
  const { Wrapper } = wrapper()
  const photos = [summary('first'), summary('second')]
  const edit = vi.fn()
  function Harness() {
    const [photo, setPhoto] = useState(photos[0])
    return (
      <ReviewModal
        detail={{ photo, group: null }}
        photos={photos}
        groupPhotos={photos}
        onClose={() => {}}
        onSelectPhoto={(id) => setPhoto(photos.find((item) => item.id === id)!)}
        onSetDecision={() => {}}
        onSetSpeciesOverride={edit}
        onThumbnailLoadStatus={() => {}}
        t={t}
      />
    )
  }
  const view = render(<Harness />, { wrapper: Wrapper })
  expect(await screen.findByText(t('selection.review.loadingDetails'))).toBeVisible()
  expect(screen.getByRole('heading', { name: 'first.jpg' })).toBeVisible()
  expect(view.container.querySelector('.species-editor')).toBeNull()

  fireEvent.click(screen.getByRole('button', { name: t('selection.review.next') }))
  expect(screen.getByRole('heading', { name: 'second.jpg' })).toBeVisible()
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(2))
  expect(requests.mock.calls[0][1]?.aborted).toBe(true)
  await act(async () => first.resolve({ library_id: libraryId, photo: row('first', true) }))
  expect(screen.queryByText('Camera first')).toBeNull()
  expect(screen.getByText(t('selection.review.loadingDetails'))).toBeVisible()

  await act(async () => second.resolve({ library_id: libraryId, photo: row('second', true) }))
  expect(await screen.findByText('Camera second')).toBeVisible()
  expect(view.container.querySelectorAll('.species-editor__bird')).toHaveLength(2)
  const poseToggle = screen.getByRole('checkbox', { name: t('selection.review.togglePose') })
  fireEvent.click(poseToggle)
  expect(view.container.querySelector('.pose-point')).not.toBeNull()
  expect(photos[1].bestPose?.bill).toBeUndefined()
  expect(photos[1].bestAfPoint).toBeNull()

  fireEvent.click(screen.getByRole('button', { name: `${t('selection.speciesEditor.bird')} 2` }))
  fireEvent.click(view.container.querySelector('.species-editor__current--toggle')!)
  fireEvent.click(screen.getByRole('button', { name: /Aix galericulata/ }))
  expect(edit).toHaveBeenCalledWith(
    'second',
    1,
    expect.objectContaining({ canonical_sci: 'Aix galericulata' }),
    { x1: 280, y1: 180, x2: 580, y2: 420 },
    1,
    [expect.objectContaining({ x1: 250 }), expect.objectContaining({ x1: 280 })],
    'second-1',
  )
})

it('edits the chosen detection in B without moving the active bird in A', async () => {
  setupModal()
  const { Wrapper } = wrapper()
  const photos = [summary('first'), summary('second')]
  const edit = vi.fn()
  const grade = vi.fn()
  vi.spyOn(api, 'photoReview').mockImplementation(async (id) => ({
    library_id: libraryId,
    photo: row(id, true),
  }))
  render(
    <ReviewModal
      detail={{ photo: photos[0], group: null }}
      photos={photos}
      groupPhotos={photos}
      onClose={() => {}}
      onSelectPhoto={() => {}}
      onSetDecision={grade}
      onSetSpeciesOverride={edit}
      onThumbnailLoadStatus={() => {}}
      t={t}
    />,
    { wrapper: Wrapper },
  )
  await screen.findByText('Camera first')
  fireEvent.keyDown(window, { key: 'c' })
  fireEvent.keyDown(window, { key: 'b' })
  await screen.findByText('Camera second')
  const secondBird = () =>
    screen.getByRole('button', { name: `${t('selection.speciesEditor.bird')} 2` })
  fireEvent.click(secondBird())
  expect(document.querySelector('[data-compare-pane="b"] .detect-box')).toHaveStyle({ left: '35%' })
  expect(document.querySelector('[data-compare-pane="a"] .detect-box')).toHaveStyle({
    left: '31.25%',
  })
  fireEvent.click(screen.getByRole('button', { name: /Egretta garzetta|Pica serica/ }))
  fireEvent.click(screen.getByRole('button', { name: /Aix galericulata/ }))
  expect(edit).toHaveBeenCalledWith(
    'second',
    1,
    expect.objectContaining({ canonical_sci: 'Aix galericulata' }),
    { x1: 280, y1: 180, x2: 580, y2: 420 },
    1,
    [expect.objectContaining({ x1: 250 }), expect.objectContaining({ x1: 280 })],
    'second-1',
  )
  fireEvent.keyDown(window, { key: 'a' })
  expect(secondBird()).toHaveAttribute('aria-pressed', 'false')
  fireEvent.keyDown(window, { key: 'b' })
  await screen.findByText('Camera second')
  expect(secondBird()).toHaveAttribute('aria-pressed', 'true')
  fireEvent.keyDown(window, { key: '4', isComposing: true })
  fireEvent.keyDown(window, { key: '1', keyCode: 229 })
  expect(grade).not.toHaveBeenCalled()
  fireEvent.keyDown(window, { key: '2' })
  expect(grade).toHaveBeenCalledWith('second', 'usable')
})

it.each(['a', 'b'])('follows the chosen box through reanalysis in pane %s', async (pane) => {
  setupModal()
  const { Wrapper, client } = wrapper()
  let photos = [summary('first'), summary('second')]
  const edit = vi.fn()
  const id = pane === 'a' ? 'first' : 'second'
  const full = row(id, true)
  vi.spyOn(api, 'photoReview').mockImplementation(async (photoId) => ({
    library_id: libraryId,
    photo: row(photoId, true),
  }))
  const modal = () => (
    <ReviewModal
      detail={{ photo: photos[0], group: null }}
      photos={photos}
      groupPhotos={photos}
      saveFeedback={{
        photoId: id,
        requestId: 1,
        birdIndex: 1,
        inputRevision: 1,
        boxKey: '280,180,580,420',
        status: 'saved',
      }}
      onClose={() => {}}
      onSelectPhoto={() => {}}
      onSetDecision={() => {}}
      onSetSpeciesOverride={edit}
      onThumbnailLoadStatus={() => {}}
      t={t}
    />
  )
  const view = render(modal(), { wrapper: Wrapper })
  await screen.findByText('Camera first')
  fireEvent.keyDown(window, { key: 'c' })
  if (pane === 'b') fireEvent.keyDown(window, { key: 'b' })
  await screen.findByText(`Camera ${id}`)
  const bird = (number: number) =>
    screen.getByRole('button', { name: `${t('selection.speciesEditor.bird')} ${number}` })
  fireEvent.click(bird(2))

  function refresh(revision: string) {
    full.review_revision = revision
    photos = photos.map((item) =>
      item.id === id ? buildPhotoRecordFromRow(full, libraryId, groupId, t) : item,
    )
    client.setQueryData([...PHOTO_REVIEW_KEY(id), libraryId, 1, revision], structuredClone(full))
    view.rerender(modal())
  }
  const [best, chosen] = full.detections!
  full.decision = 'usable'
  chosen.species = '鸳鸯'
  refresh('manual')
  expect(bird(2)).toHaveAttribute('aria-pressed', 'true')
  full.detections = [
    { ...chosen, index: 0 },
    { ...best, index: 1 },
  ]
  full.best_detection = full.detections[1]
  refresh('reordered')
  expect(screen.getByText(t('selection.saved'))).toBeVisible()
  expect(bird(1)).toHaveAttribute('aria-pressed', 'true')
  fireEvent.click(view.container.querySelector('.species-editor__current--toggle')!)
  fireEvent.click(screen.getByRole('button', { name: /Aix galericulata/ }))
  expect(edit).toHaveBeenCalledWith(
    id,
    0,
    expect.anything(),
    { x1: 280, y1: 180, x2: 580, y2: 420 },
    1,
    [expect.objectContaining({ x1: 280 }), expect.objectContaining({ x1: 250 })],
    'reordered',
  )

  full.detections[0].bbox = { ...chosen.bbox, x1: 0, x2: 100 }
  refresh('missing')
  expect(screen.queryByText(t('selection.saved'))).toBeNull()
  expect(bird(2)).toHaveAttribute('aria-pressed', 'true')

  full.detections[0].bbox = chosen.bbox
  full.detections[1].bbox = chosen.bbox
  refresh('ambiguous')
  expect(bird(2)).toHaveAttribute('aria-pressed', 'true')
})

it('clears a boxless second bird only within its review snapshot and keeps errors visible', () => {
  setupModal()
  const { Wrapper, client } = wrapper()
  const edit = vi.fn()
  const full = row('legacy', true, 7)
  const placeholder = { x1: 0, y1: 0, x2: 0, y2: 0 }
  Object.assign(full.detections![1], {
    bbox: { ...placeholder, confidence: 0 },
    species_source: 'manual',
    manual_species: true,
  })
  const failure = {
    photoId: full.id,
    requestId: 1,
    birdIndex: 1,
    boxKey: null,
    inputRevision: 7,
    snapshot: 'initial',
    status: 'error' as const,
    message: 'Could not clear species',
  }
  const modal = (revision: string, failed = false) => {
    const photo = summary(full.id, 7, revision)
    client.setQueryData([...PHOTO_REVIEW_KEY(full.id), libraryId, 7, revision], {
      ...full,
      review_revision: revision,
    })
    return (
      <ReviewModal
        detail={{ photo, group: null }}
        photos={[photo]}
        groupPhotos={[photo]}
        speciesFailures={failed ? [failure] : []}
        saveFeedback={{ ...failure, status: 'saved' }}
        onClose={() => {}}
        onSelectPhoto={() => {}}
        onSetDecision={() => {}}
        onSetSpeciesOverride={edit}
        onThumbnailLoadStatus={() => {}}
        t={t}
      />
    )
  }
  const view = render(modal('initial'), { wrapper: Wrapper })
  const bird = (number: number) =>
    screen.getByRole('button', { name: `${t('selection.speciesEditor.bird')} ${number}` })
  fireEvent.click(bird(2))
  expect(bird(2)).toHaveAttribute('aria-pressed', 'true')
  expect(screen.getByText(t('selection.saved'))).toBeVisible()
  expect(view.container.querySelector('.detect-box')).toBeNull()
  fireEvent.click(view.container.querySelector('.species-editor__current--toggle')!)
  expect(screen.getByRole('button', { name: /Aix galericulata/ })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: t('selection.speciesEditor.clear') }))
  expect(edit).toHaveBeenCalledWith(
    full.id,
    1,
    null,
    placeholder,
    7,
    [expect.objectContaining({ x1: 250 }), placeholder],
    'initial',
  )

  fireEvent.click(bird(1))
  expect(screen.queryByText(t('selection.saved'))).toBeNull()
  view.rerender(modal('initial', true))
  expect(screen.getByRole('alert')).toHaveTextContent(
    t('selection.birdSaveError', { bird: 2, message: failure.message }),
  )
  fireEvent.click(bird(2))
  view.rerender(modal('initial', true))
  expect(bird(2)).toHaveAttribute('aria-pressed', 'true')
  view.rerender(modal('reanalyzed', true))
  expect(bird(1)).toHaveAttribute('aria-pressed', 'true')
  expect(screen.getByRole('alert')).toHaveTextContent(failure.message)
  view.rerender(modal('reanalyzed'))
  fireEvent.click(bird(2))
  expect(screen.queryByText(t('selection.saved'))).toBeNull()
  view.rerender(modal('initial'))
  expect(bird(1)).toHaveAttribute('aria-pressed', 'true')
})

it('does not display the main species or pose for an unidentified second bird', async () => {
  setupModal()
  const { Wrapper } = wrapper()
  const photo = summary('first')
  const full = row('first', true)
  Object.assign(full.detections![1], {
    species: null,
    species_latin: null,
    species_candidates: [],
    species_source: 'none',
    pose: null,
  })
  vi.spyOn(api, 'photoReview').mockResolvedValue({ library_id: libraryId, photo: full })
  const view = render(
    <ReviewModal
      detail={{ photo, group: null }}
      photos={[photo]}
      groupPhotos={[photo]}
      saveFeedback={{ photoId: photo.id, requestId: 1, birdIndex: 0, status: 'saved' }}
      onClose={() => {}}
      onSelectPhoto={() => {}}
      onSetDecision={() => {}}
      onSetSpeciesOverride={() => {}}
      onThumbnailLoadStatus={() => {}}
      t={t}
    />,
    { wrapper: Wrapper },
  )
  await screen.findByText('Camera first')
  expect(view.container.querySelector('.score-header__species')).toHaveTextContent('喜鹊')
  expect(view.container.querySelector('.tag-cluster')).not.toBeNull()
  expect(screen.getByText(t('selection.saved'))).toBeVisible()
  fireEvent.click(screen.getByRole('checkbox', { name: t('selection.review.togglePose') }))
  fireEvent.click(screen.getByRole('button', { name: `${t('selection.speciesEditor.bird')} 2` }))
  expect(view.container.querySelector('.score-header__species')).toHaveTextContent(
    t('selection.photo.unidentified'),
  )
  expect(view.container.querySelector('.score-header__species')).not.toHaveTextContent(
    'Pica serica',
  )
  expect(view.container.querySelector('.tag-cluster')).toBeNull()
  expect(view.container.querySelector('.pose-point')).toBeNull()
  expect(view.container.querySelector('.review-pose-chips--missing')).toHaveTextContent(
    t('selection.review.posture.noResult'),
  )
  expect(screen.queryByText(t('selection.saved'))).toBeNull()
})

it('allows retry after a failed request and replaces the same id when input revision advances', async () => {
  const secondInput = deferred<PhotoReviewResponse>()
  const fetch = vi
    .spyOn(api, 'photoReview')
    .mockRejectedValueOnce(new ApiError(503, 'temporary'))
    .mockResolvedValueOnce({ library_id: libraryId, photo: row('first', true) })
    .mockReturnValueOnce(secondInput.promise)
  const { Wrapper, client } = wrapper()
  const view = renderHook(({ source }) => usePhotoReview(source, t), {
    wrapper: Wrapper,
    initialProps: { source: summary('first') },
  })

  await waitFor(() => expect(view.result.current.error).toBe(true))
  act(() => view.result.current.onRetry())
  await waitFor(() => expect(view.result.current.photo?.bestPose?.bill?.x).toBe(330))
  expect(view.result.current.photo?.birdDetections?.[1].speciesCandidates).toHaveLength(2)

  view.rerender({ source: summary('first', 2) })
  expect(view.result.current.loading).toBe(true)
  expect(view.result.current.photo).toBeUndefined()
  await act(async () =>
    secondInput.resolve({ library_id: libraryId, photo: row('first', true, 2) }),
  )
  await waitFor(() => expect(view.result.current.photo?.inputRevision).toBe(2))
  expect(fetch).toHaveBeenCalledTimes(3)
  expect(client.getQueriesData({ queryKey: PHOTO_REVIEW_KEY('first') })).toHaveLength(1)
})

it.each([
  ['other library', { library_id: 'unrelated', photo: row('first', true) }],
  ['other photo', { library_id: libraryId, photo: row('second', true) }],
  ['other input', { library_id: libraryId, photo: row('first', true, 2) }],
  ['updated analysis', { library_id: libraryId, photo: row('first', true, 1, 'different') }],
] as const)('does not cache review data belonging to %s', async (_case, response) => {
  vi.spyOn(api, 'photoReview').mockResolvedValue(response)
  const { Wrapper, client } = wrapper()
  const view = renderHook(() => usePhotoReview(summary('first'), t), { wrapper: Wrapper })
  await waitFor(() => expect(view.result.current.revisionChanged).toBe(true))
  expect(view.result.current.photo).toBeUndefined()
  expect(client.getQueriesData({ queryKey: PHOTO_REVIEW_KEY('first') })[0][1]).toBeUndefined()
})

it('retains compact multi-bird, inspector and map information in summary rows', () => {
  const photo = summary('first')
  expect(getArchiveSpeciesEntries(photo).map((item) => item.latinName)).toEqual([
    'Pica serica',
    'Egretta garzetta',
  ])
  expect(photo.poseTags).toContain('perched')
  expect(photo.exif?.ExposureTime).toBe(0.001)
  expect(extractPhotoGps(photo.exif)).toEqual({ lat: 30, lon: 120 })
  expect(photo.speciesCandidates).toEqual([])
  expect(photo.birdDetections?.[0].speciesCandidates).toEqual([])
  expect(photo.candidateConfidence).toBe(0.9)
  expect(photo.birdDetections?.[0].candidateRecognitionState).toBe('recognized')
  expect(photo.bestPose?.bill).toBeUndefined()

  const unconfirmed: PhotoRow = {
    ...row('first', false),
    species_source: 'model_unconfirmed',
    best_detection: {
      ...detection(0, false),
      species_source: 'model_unconfirmed',
      candidate_recognition_state: 'uncertain',
    },
    detections: null,
  }
  const adapted = buildPhotoRecordFromRow(unconfirmed, libraryId, groupId, t)
  expect(speciesSourceBadge(adapted, t, adapted.birdDetections?.[0])).toBe(
    t('selection.speciesSource.unconfirmedSpecies'),
  )
})
