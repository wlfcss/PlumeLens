import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { SelectionScreen } from '@/components/selection-chrome/selection-screen'
import i18n from '@/i18n'
import type { FolderSummary } from '@/lib/photo-helpers'
import type { FolderRecord, PhotoRecord, WorkspaceSnapshot } from '@/lib/workspace-types'

const t = i18n.getFixedT('zh-CN')

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

const folder: FolderRecord = {
  id: 'folder-burst',
  displayName: '连拍测试',
  parentPath: '/Volumes/Photos',
  rootPath: '/Volumes/Photos/burst',
  status: 'ready',
  totalCount: 2,
  analyzedCount: 2,
  recursive: true,
  lastOpenedAt: '2026-04-12T08:00:00Z',
  lastScannedAt: '2026-04-12T08:00:00Z',
  lastAnalyzedAt: '2026-04-12T08:05:00Z',
}

const summary: FolderSummary = {
  newSpeciesCount: 0,
  birdPhotoCount: 2,
  noBirdCount: 0,
  failedCount: 0,
  speciesCount: 1,
  gradeCounts: {
    select: 1,
    usable: 1,
    record: 0,
    reject: 0,
  },
}

const photos: PhotoRecord[] = [
  {
    id: 'p1',
    folderId: folder.id,
    groupId: 'g1',
    fileName: 'IMG_0001.JPG',
    shotAt: '2026-04-12T08:00:01Z',
    camera: 'Canon EOS R5',
    lens: 'RF 100-500mm',
    speciesName: '普通翠鸟',
    speciesLatinName: 'Alcedo atthis',
    speciesSource: 'model',
    speciesCandidates: [],
    isNewSpecies: false,
    birdCount: 1,
    grade: 'select',
    decision: null,
    finalScore: 0.91,
    semanticScore: 0.9,
    technicalScore: 0.92,
    poseScore: 0.88,
    analysisStatus: 'done',
    poseTags: [],
    problemTags: [],
    sceneTag: 'perched_portrait',
    caption: '',
    previewGradient: 'linear-gradient(135deg, #10141c, #1d2738)',
    boxes: [],
  },
]

const workspace: WorkspaceSnapshot = {
  folders: [folder],
  groups: [
    {
      id: 'g1',
      folderId: folder.id,
      title: '场景 01',
      groupType: 'scene',
      sceneTag: 'perched_portrait',
      primarySpecies: '普通翠鸟',
      containsNewSpecies: false,
    },
  ],
  photos,
  species: [],
  exportTasks: [],
}

describe('SelectionScreen per-group Top-N control', () => {
  it('selects Top-1 / Top-2 / Top-3 and toggles off on second click', () => {
    const setMaxPerGroup = vi.fn()
    const baseProps = {
      speciesFilterProps: {
        facets: [],
        filter: { keys: [], includeReview: true },
        onChange: vi.fn(),
        loading: false,
        error: false,
        onRetry: vi.fn(),
      },
      selectionCount: 1,
      selectionPending: 0,
      onClearFilters: vi.fn(),
      onRestoreFilters: vi.fn(),
      filtersAreDefault: true,
      onRefreshFolder: vi.fn(),
      refreshing: false,
      activeFolder: folder,
      activeFolderSummary: summary,
      activeQuickFilters: ['select', 'usable', 'record'] as Array<
        'select' | 'usable' | 'record'
      >,
      onlyFlying: false,
      maxPerGroup: null as number | null,
      activeSort: 'score' as const,
      analysisStarting: false,
      filteredGroups: [{ group: workspace.groups[0], photos }],
      flatPhotos: photos,
      focusedPhoto: null,
      focusedPhotoId: null,
      folderPhotos: photos,
      folders: [folder],
      onOpenExport: vi.fn(),
      onOpenFolderContextMenu: vi.fn(),
      onOpenReview: vi.fn(),
      onRelinkFolder: vi.fn().mockResolvedValue(undefined),
      onRenameFolder: vi.fn().mockResolvedValue(undefined),
      onSelectFolder: vi.fn(),
      onSetDecision: vi.fn(),
      onStartAnalysis: vi.fn(),
      onThumbnailLoadStatus: vi.fn(),
      progressEvent: null,
      relinkingFolderId: null,
      setActiveQuickFilter: vi.fn(),
      setOnlyFlying: vi.fn(),
      setMaxPerGroup,
      setActiveSort: vi.fn(),
      setFocusedPhotoId: vi.fn(),
      setRoute: vi.fn(),
      setViewMode: vi.fn(),
      t,
      viewMode: 'grouped' as const,
      workspace,
    }

    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { rerender } = render(
      <QueryClientProvider client={queryClient}>
        <SelectionScreen {...baseProps} />
      </QueryClientProvider>,
    )

    const control = screen.getByTestId('per-group-filter')
    const opt1 = within(control).getByTestId('per-group-option-1')
    const opt2 = within(control).getByTestId('per-group-option-2')
    expect(opt1).toHaveAttribute('aria-pressed', 'false')

    fireEvent.click(opt1)
    expect(setMaxPerGroup).toHaveBeenCalledWith(1)

    fireEvent.click(opt2)
    expect(setMaxPerGroup).toHaveBeenCalledWith(2)

    // 再次点击当前激活档位恢复不限（null）
    rerender(
      <QueryClientProvider client={queryClient}>
        <SelectionScreen {...baseProps} maxPerGroup={1} />
      </QueryClientProvider>,
    )
    const activeOpt1 = within(screen.getByTestId('per-group-filter')).getByTestId(
      'per-group-option-1',
    )
    expect(activeOpt1).toHaveAttribute('aria-pressed', 'true')
    setMaxPerGroup.mockClear()
    fireEvent.click(activeOpt1)
    expect(setMaxPerGroup).toHaveBeenCalledWith(null)
  })
})
