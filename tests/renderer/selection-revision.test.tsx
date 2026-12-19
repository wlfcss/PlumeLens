import React, { type ComponentProps } from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, onTestFinished, vi } from 'vitest'
import '@/i18n'
import {
  api,
  ApiError,
  type LibraryDetail,
  type LibrarySummary,
  type PhotoRow,
  type SelectionQuery,
  type SelectionQueryResult,
} from '@/lib/api-client'
import type { SelectionScreen } from '@/components/selection-chrome/selection-screen'
import { useUIStore } from '@/stores/ui-store'
import App from '@/App'

vi.mock('@/hooks/use-backend', () => ({
  useBackendHealth: () => ({ data: { pipeline: { ready: true } }, isReady: true, isError: false }),
}))
const { observeSelection } = vi.hoisted(() => ({
  observeSelection: vi.fn<(props: ComponentProps<typeof SelectionScreen>) => void>(),
}))
// Browser/virtual-grid behavior is covered by E2E. Observe App's atomic commitment here.
vi.mock('@/components/selection-chrome/selection-screen', () => ({
  SelectionScreen: (props: ComponentProps<typeof SelectionScreen>) => {
    observeSelection(props)
    return null
  },
}))
vi.mock('@/hooks/use-library', async (original) => ({
  ...(await original<typeof import('@/hooks/use-library')>()),
  useLibraryEvents: () => {},
}))

const initialUI = useUIStore.getState()
const originalScrollTo = HTMLElement.prototype.scrollTo
const clients: QueryClient[] = []
afterEach(() => {
  cleanup()
  observeSelection.mockClear()
  clients.splice(0).forEach((client) => client.clear())
  useUIStore.setState(initialUI)
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  HTMLElement.prototype.scrollTo = originalScrollTo
})

const candidateLibrary: LibrarySummary = {
  id: 'revision-candidate',
  display_name: 'Revision candidate',
  parent_path: '/tmp',
  root_path: '/tmp/candidate',
  status: 'ready',
  total_count: 2,
  analyzed_count: 2,
  recursive: true,
  last_opened_at: '2026-11-17',
  last_scanned_at: null,
  last_analyzed_at: null,
}

function photo(revision: string, id: string): PhotoRow {
  const fileName = `${revision}-${id}.jpg`
  return {
    id,
    file_name: fileName,
    file_path: `${candidateLibrary.root_path}/${fileName}`,
    width: 640,
    height: 480,
    format: 'jpg',
    thumb_grid: null,
    thumb_preview: null,
    created_at: '2026-11-17T10:00:00Z',
    shot_at: '2026-11-17T10:00:00Z',
    scene_id: null,
    pipeline_version: null,
    grade: 'select',
    quality_score: 0.9,
    bird_count: 1,
    species: null,
    species_latin: null,
    manual_species: false,
    decision: null,
    exif: null,
    best_detection: null,
    detections: null,
  }
}

function detail(revision: string): LibraryDetail {
  return {
    library: candidateLibrary,
    photos: [photo(revision, 'shared'), photo(revision, 'other')],
    projection_revision: revision,
  }
}

function result(revision: string, query: SelectionQuery): SelectionQueryResult {
  const ids = query.species_keys.length ? ['shared'] : ['shared', 'other']
  return {
    library_id: candidateLibrary.id,
    projection_revision: revision,
    query,
    matched_photo_ids: ids,
    matched_count: ids.length,
    total_count: 2,
    pending_count: 0,
    failed_count: 0,
    no_bird_count: 0,
    facets: [
      {
        key: 'sci:Test bird',
        name: revision,
        latin_name: 'Test bird',
        english_name: null,
        search_aliases: [],
        photo_count: 1,
        review_photo_count: 0,
      },
    ],
  }
}

function mountWithDetail(snapshot: LibraryDetail, route: 'start' | 'selection' = 'selection') {
  HTMLElement.prototype.scrollTo = vi.fn()
  vi.stubGlobal(
    'EventSource',
    class {
      close() {}
    },
  )
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  })
  clients.push(client)
  client.setQueryData(['libraries'], [candidateLibrary])
  client.setQueryData(['library', candidateLibrary.id], snapshot)
  vi.spyOn(api, 'listLibraries').mockResolvedValue([candidateLibrary])
  const detailReads = vi.spyOn(api, 'libraryDetail').mockResolvedValue(snapshot)
  useUIStore.setState({ route, activeFolderId: candidateLibrary.id })
  render(
    <QueryClientProvider client={client}>
      <App />
    </QueryClientProvider>,
  )
  return { client, detailReads }
}

const displayed = () => observeSelection.mock.lastCall?.[0]
const displayedNames = () =>
  displayed()
    ?.flatPhotos.map((item) => item.fileName)
    .toSorted()

it('opens the imported library even when refreshing the folder list takes longer', async () => {
  const imported = {
    ...candidateLibrary,
    id: 'new-folder',
    display_name: 'New folder',
    root_path: '/tmp/new-folder',
  }
  vi.stubGlobal('plumelens', {
    openFolder: async () => imported.root_path,
    engineSseSubscribe: () => () => {},
  })
  const refresh = Promise.withResolvers<LibrarySummary[]>()
  vi.spyOn(api, 'importLibrary').mockResolvedValue(imported)
  vi.spyOn(api, 'querySelection').mockImplementation(
    async (library_id, query, _signal, revision) => ({
      ...result(revision!, query),
      library_id,
    }),
  )
  const { detailReads } = mountWithDetail(detail('old'), 'start')
  vi.mocked(api.listLibraries).mockReturnValue(refresh.promise)
  detailReads.mockResolvedValue({ ...detail('new'), library: imported })
  fireEvent.click(await screen.findByRole('button', { name: '选择照片文件夹' }))
  await waitFor(() => expect(api.listLibraries).toHaveBeenCalled())
  await act(async () => refresh.resolve([imported, candidateLibrary]))
  await waitFor(() => expect(displayed()?.folders).toHaveLength(2))
  expect(displayed()?.activeFolder?.id).toBe(imported.id)
  await waitFor(() => expect(displayedNames()).toEqual(['new-other.jpg', 'new-shared.jpg']))
})

it('opens the selection screen from a recent folder before its query settles', async () => {
  const pending = Promise.withResolvers<SelectionQueryResult>()
  const query = vi.spyOn(api, 'querySelection').mockReturnValue(pending.promise)
  mountWithDetail(detail('a'), 'start')
  const folder = await screen.findByRole('button', { name: /Revision candidate/ })
  expect(observeSelection).not.toHaveBeenCalled()

  fireEvent.click(folder)
  expect(observeSelection).toHaveBeenCalled()
  expect(displayedNames()).toEqual([])

  await waitFor(() => expect(query).toHaveBeenCalledOnce())
  await act(async () => pending.resolve(result('a', query.mock.calls[0][1])))
  await waitFor(() => expect(displayedNames()).toEqual(['a-other.jpg', 'a-shared.jpg']))
})

it('reuses unchanged photo projections when a refetch publishes a new coherent revision', async () => {
  const first = detail('a')
  first.photos[1] = { ...first.photos[1], exif: { GPSInfo: { GPSLatitude: [30, 0, 0] } } }
  const second = structuredClone(first)
  second.projection_revision = 'b'
  second.photos[0] = { ...second.photos[0], decision: 'usable', scene_id: 7 }

  const pending = Promise.withResolvers<SelectionQueryResult>()
  const selection = vi
    .spyOn(api, 'querySelection')
    .mockImplementation(async (_id, query, _signal, revision) =>
      revision === 'b' ? pending.promise : result('a', query),
    )
  const { client, detailReads } = mountWithDetail(first)
  const key = ['library', candidateLibrary.id]
  const refresh = () => client.invalidateQueries({ queryKey: key, exact: true })
  const shownPhoto = (id: string) => displayed()?.folderPhotos.find((item) => item.id === id)

  detailReads.mockResolvedValueOnce(structuredClone(first))
  await act(refresh)
  await waitFor(() => expect(displayedNames()).toEqual(['a-other.jpg', 'a-shared.jpg']))
  const before = client.getQueryData<LibraryDetail>(key)!
  const changedPhoto = shownPhoto('shared')!
  const unchangedPhoto = shownPhoto('other')!

  detailReads.mockResolvedValueOnce(second)
  await act(refresh)
  const after = client.getQueryData<LibraryDetail>(key)!
  expect(detailReads).toHaveBeenCalledTimes(2)
  expect(after.projection_revision).toBe('b')
  expect(after.photos[1]).toBe(before.photos[1])
  expect(after.photos[1].exif).toBe(before.photos[1].exif)
  expect(after.photos[0]).not.toBe(before.photos[0])
  await waitFor(() => expect(selection.mock.lastCall?.[3]).toBe('b'))
  expect(displayed()?.speciesFilterProps.facets[0]?.name).toBe('a')
  expect(shownPhoto('shared')).toBe(changedPhoto)

  await act(async () => pending.resolve(result('b', selection.mock.lastCall![1])))
  await waitFor(() => expect(displayed()?.speciesFilterProps.facets[0]?.name).toBe('b'))
  expect(shownPhoto('other')).toBe(unchangedPhoto)
  expect(shownPhoto('shared')).not.toBe(changedPhoto)
  expect(shownPhoto('shared')?.decision).toBe('usable')
  expect(shownPhoto('shared')?.groupId).toBe(`${candidateLibrary.id}-scene-7`)
  expect(changedPhoto.decision).toBeNull()
})

it('applies user filters on the visible revision while newer analysis revisions arrive', async () => {
  const pending = new Map<
    string,
    { query: SelectionQuery; resolve: (value: SelectionQueryResult) => void }
  >()
  const selections = vi
    .spyOn(api, 'querySelection')
    .mockImplementation(async (_id, query, _signal, revision) => {
      if (revision === 'a') return result(revision, query)
      const { promise, resolve } = Promise.withResolvers<SelectionQueryResult>()
      pending.set(`${revision}:${query.species_keys.length}`, { query, resolve })
      return promise
    })
  const { client, detailReads } = mountWithDetail(detail('a'))
  await waitFor(() => expect(displayedNames()).toEqual(['a-other.jpg', 'a-shared.jpg']))

  act(() => {
    client.setQueryData(['library', candidateLibrary.id], detail('b'))
  })
  await waitFor(() => expect(pending.has('b:0')).toBe(true))
  expect(displayedNames()).toEqual(['a-other.jpg', 'a-shared.jpg'])
  expect(displayed()?.speciesFilterProps.loading).toBe(false)

  act(() => {
    displayed()?.speciesFilterProps.onChange({ includeReview: true, keys: ['sci:Test bird'] })
  })
  await waitFor(() => expect(displayedNames()).toEqual(['a-shared.jpg']))
  expect(
    selections.mock.calls.some(
      ([, query, , pin]) => pin === 'a' && query.species_keys.length === 1,
    ),
  ).toBe(true)
  await waitFor(() => expect(pending.has('b:1')).toBe(true))

  act(() => {
    client.setQueryData(['library', candidateLibrary.id], detail('c'))
  })
  await waitFor(() => expect(pending.has('c:1')).toBe(true))
  await act(async () => {
    for (const key of ['b:0', 'b:1']) {
      const request = pending.get(key)!
      request.resolve(result('b', request.query))
    }
  })
  expect(displayedNames()).toEqual(['a-shared.jpg'])
  expect(displayed()?.speciesFilterProps.loading).toBe(false)

  await act(async () => {
    const request = pending.get('c:1')!
    request.resolve(result('c', request.query))
  })
  await waitFor(() => expect(displayedNames()).toEqual(['c-shared.jpg']))
  for (const [rendered] of observeSelection.mock.calls) {
    for (const row of rendered.flatPhotos) {
      expect(row.fileName).toMatch(new RegExp(`^${rendered.speciesFilterProps.facets[0]?.name}-`))
    }
  }
  expect(detailReads).not.toHaveBeenCalled()
})

it('rebuilds an expired pin once and retries that exact revision', async () => {
  const revision = 'expired'
  const selections = vi
    .spyOn(api, 'querySelection')
    .mockRejectedValueOnce(
      new ApiError(409, 'Selection snapshot expired', { detail: 'Selection snapshot expired' }),
    )
    .mockImplementation(async (_id, query) => result(revision, query))
  const { detailReads } = mountWithDetail(detail(revision))

  await waitFor(() => expect(displayedNames()).toEqual(['expired-other.jpg', 'expired-shared.jpg']))
  expect(detailReads).toHaveBeenCalledTimes(1)
  expect(selections).toHaveBeenCalledTimes(2)
  expect(selections.mock.calls.map(([, , , pin]) => pin)).toEqual([revision, revision])
  expect(displayed()?.speciesFilterProps.error).toBe(false)
})

it.each([false, 3] as const)(
  'stops revision reconciliation after a failed detail refresh (retry=%s)',
  async (retry) => {
    HTMLElement.prototype.scrollTo = vi.fn()
    vi.stubGlobal(
      'EventSource',
      class {
        addEventListener() {}
        close() {}
      },
    )
    const library: LibrarySummary = {
      id: 'revision-test',
      display_name: 'Revision test',
      parent_path: '/tmp',
      root_path: '/tmp/revision',
      status: 'ready',
      total_count: 0,
      analyzed_count: 0,
      recursive: true,
      last_opened_at: '2026-11-17',
      last_scanned_at: null,
      last_analyzed_at: null,
    }
    const client = new QueryClient({
      defaultOptions: { queries: { retry, gcTime: Infinity } },
    })
    clients.push(client)
    client.setQueryData(['libraries'], [library])
    client.setQueryData(['library', library.id], {
      library,
      photos: [],
      projection_revision: 'old',
    })
    vi.spyOn(api, 'listLibraries').mockResolvedValue([library])
    const details = vi.spyOn(api, 'libraryDetail').mockImplementation(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10))
      throw new Error('HTTP 500')
    })
    const selections = vi.spyOn(api, 'querySelection').mockImplementation(async (_id, query) => {
      await new Promise((resolve) => setTimeout(resolve, 15))
      return {
        library_id: library.id,
        projection_revision: 'new',
        query,
        matched_photo_ids: [],
        matched_count: 0,
        total_count: 0,
        pending_count: 0,
        failed_count: 0,
        no_bird_count: 0,
        facets: [],
      } satisfies SelectionQueryResult
    })
    useUIStore.setState({ route: 'selection', activeFolderId: library.id })
    const view = render(
      <QueryClientProvider client={client}>
        <App />
      </QueryClientProvider>,
    )
    const flushRequests = async () => {
      // Flush React between request completions so a refetch storm cannot hide in batched renders.
      for (let tick = 0; tick < 10; tick += 1) {
        await act(async () => {
          await new Promise((resolve) => setTimeout(resolve, 30))
        })
      }
    }
    await flushRequests()
    const settledSelections = selections.mock.calls.length
    const settledDetails = details.mock.calls.length
    expect(settledSelections).toBeGreaterThan(0)
    expect(settledDetails).toBeGreaterThan(0)
    await flushRequests()
    expect(selections).toHaveBeenCalledTimes(settledSelections)
    expect(details).toHaveBeenCalledTimes(settledDetails)
    expect(settledDetails).toBeLessThanOrEqual(2)
    view.unmount()
    client.clear()
  },
)

async function mountSpeciesReview(boxless = false) {
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  )
  for (const method of ['showModal', 'close'] as const) {
    const original = Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, method)
    Object.defineProperty(HTMLDialogElement.prototype, method, {
      configurable: true,
      value(this: HTMLDialogElement) {
        this.open = method === 'showModal'
      },
    })
    onTestFinished(() => {
      if (original) Object.defineProperty(HTMLDialogElement.prototype, method, original)
      else Reflect.deleteProperty(HTMLDialogElement.prototype, method)
    })
  }
  const snapshot = detail('a')
  const row = snapshot.photos[0]
  row.input_revision = 1
  row.review_revision = 'initial'
  row.bird_count = 2
  row.detections = [0, 1].map((index) => ({
    index,
    is_best: index === 0,
    bbox: boxless
      ? { x1: 0, y1: 0, x2: 0, y2: 0, confidence: 0 }
      : { x1: 200 * index, y1: 10, x2: 200 * index + 100, y2: 110, confidence: 1 },
    pose: null,
    quality: null,
    species: '白鹭',
    species_latin: 'Egretta garzetta',
    manual_species: true,
  }))
  row.best_detection = row.detections[0]
  vi.spyOn(api, 'querySelection').mockImplementation(async (_, query, _signal, revision) =>
    result(revision!, query),
  )
  vi.spyOn(api, 'photoReview').mockResolvedValue({ library_id: candidateLibrary.id, photo: row })
  const first = Promise.withResolvers<never>()
  const save = vi
    .spyOn(api, 'setSpeciesOverride')
    .mockReturnValueOnce(first.promise)
    .mockImplementation(async (photo_id, bird_index) => ({
      photo_id,
      bird_index,
      canonical_sci: null,
      canonical_zh: null,
      canonical_en: null,
    }))
  const { client, detailReads } = mountWithDetail(snapshot)
  await waitFor(() => expect(displayedNames()).toHaveLength(2))
  act(() => displayed()!.onOpenReview(row.id))
  fireEvent.click(await screen.findByRole('button', { name: /Egretta garzetta/ }))
  const clear = () => fireEvent.click(screen.getByRole('button', { name: '清除人工鸟种' }))
  return { first, save, clear, snapshot, client, detailReads }
}

it.each([false, true])(
  'keeps a species failure after switching birds (another save queued=%s)',
  async (queued) => {
    const { first, save, clear } = await mountSpeciesReview()
    clear()
    await waitFor(() => expect(save).toHaveBeenCalledOnce())
    expect(save.mock.calls[0][5]).toEqual([
      { x1: 0, y1: 10, x2: 100, y2: 110 },
      { x1: 200, y1: 10, x2: 300, y2: 110 },
    ])
    fireEvent.click(screen.getByRole('button', { name: '鸟 2' }))
    if (queued) clear()
    await act(async () => first.reject(new ApiError(500, 'save failed')))
    if (!queued) {
      expect(await screen.findByRole('alert')).toHaveTextContent('鸟 1')
      clear()
    }
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('a-shared.jpg')
    expect(alert).toHaveTextContent('鸟 1')
    expect(alert).toHaveTextContent('保存失败')
    expect(screen.queryByText('已保存')).toBeNull()

    save.mockRejectedValueOnce(new ApiError(500, 'second bird failed'))
    clear()
    await waitFor(() => expect(save).toHaveBeenCalledTimes(3))
    fireEvent.click(screen.getByRole('button', { name: '鸟 1' }))
    clear()
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('鸟 2'))
    expect(save.mock.calls.map((call) => call[1])).toEqual([0, 1, 1, 0])
    fireEvent.click(screen.getByRole('alert').querySelector('button')!)
    expect(screen.queryByRole('alert')).toBeNull()
  },
)

it('acknowledges a successful boxless retry only on the original bird', async () => {
  const { first, save, clear } = await mountSpeciesReview(true)
  clear()
  await waitFor(() => expect(save).toHaveBeenCalledOnce())
  await act(async () => first.reject(new ApiError(500, 'save failed')))
  expect(await screen.findByRole('alert')).toHaveTextContent('鸟 1')
  fireEvent.click(screen.getByRole('button', { name: '鸟 2' }))
  clear()
  await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
  expect(screen.getByRole('alert')).toHaveTextContent('鸟 1')
  fireEvent.click(screen.getByRole('button', { name: '鸟 1' }))
  clear()
  expect(await screen.findByText('已保存')).toBeVisible()
  expect(screen.queryByRole('alert')).toBeNull()
  expect(save.mock.calls.map((call) => call[1])).toEqual([0, 1, 0])
})

it.each(['review_revision', 'input_revision'] as const)(
  'preserves a boxless error when the same index is cleared after %s changes',
  async (changed) => {
    const { first, save, clear, snapshot, detailReads, client } = await mountSpeciesReview(true)
    clear()
    await waitFor(() => expect(save).toHaveBeenCalledOnce())
    await act(async () => first.reject(new ApiError(500, 'save failed')))
    expect(await screen.findByRole('alert')).toHaveTextContent('鸟 1')
    const updated = structuredClone(snapshot)
    updated.projection_revision = 'b'
    const row = updated.photos[0]
    if (changed === 'input_revision') row.input_revision = 2
    else row.review_revision = 'reanalysis'
    detailReads.mockResolvedValue(updated)
    vi.mocked(api.photoReview).mockResolvedValue({ library_id: candidateLibrary.id, photo: row })
    act(() => {
      client.setQueryData(['library', candidateLibrary.id], updated)
    })
    await waitFor(() => expect(api.photoReview).toHaveBeenCalledTimes(2))
    fireEvent.click(await screen.findByRole('button', { name: '清除人工鸟种' }))
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(screen.getByRole('alert')).toHaveTextContent('鸟 1')
    expect(screen.queryByText('已保存')).toBeNull()
  },
)
