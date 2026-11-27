import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'

import { InspectorPanel } from '@/components/inspector/inspector-panel'
import { SpeciesInfoPopover } from '@/components/species/species-detail-popover'
import i18n from '@/i18n'
import type { FolderSummary } from '@/lib/photo-helpers'
import { resolveSpeciesRarity } from '@/lib/species-rarity'
import type { FolderRecord, PhotoGroupRecord, PhotoRecord } from '@/lib/workspace-types'

const t = i18n.getFixedT('zh-CN')

beforeAll(() => {
  if (!HTMLDialogElement.prototype.showModal) {
    HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
      this.setAttribute('open', '')
    }
  }
  if (!HTMLDialogElement.prototype.close) {
    HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
      this.removeAttribute('open')
    }
  }
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

function makeFolder(overrides: Partial<FolderRecord> = {}): FolderRecord {
  return {
    id: 'folder-current',
    displayName: '湿地晨拍',
    parentPath: '/Volumes/Photos',
    rootPath: '/Volumes/Photos/wetland',
    status: 'ready',
    totalCount: 5,
    analyzedCount: 5,
    recursive: true,
    lastOpenedAt: '2026-04-12T08:00:00Z',
    lastScannedAt: '2026-04-12T08:00:00Z',
    lastAnalyzedAt: '2026-04-12T08:05:00Z',
    ...overrides,
  }
}

function makePhoto(
  id: string,
  species: { name: string; latinName: string; englishName?: string },
  overrides: Partial<PhotoRecord> = {},
): PhotoRecord {
  return {
    id,
    folderId: 'folder-current',
    groupId: 'group-1',
    fileName: `${id}.JPG`,
    shotAt: '2026-04-12T07:30:00Z',
    camera: 'Canon EOS R5',
    lens: 'RF 100-500mm',
    speciesName: species.name,
    speciesLatinName: species.latinName,
    speciesEnglishName: species.englishName ?? null,
    speciesSource: 'model',
    modelSpeciesName: species.name,
    modelSpeciesLatinName: species.latinName,
    speciesCandidates: [],
    isNewSpecies: true,
    birdCount: 1,
    grade: 'select',
    decision: null,
    finalScore: 0.88,
    semanticScore: 0.9,
    technicalScore: 0.86,
    poseScore: 0.85,
    analysisStatus: 'done',
    poseTags: [],
    problemTags: [],
    sceneTag: 'perched_portrait',
    caption: '',
    previewGradient: 'linear-gradient(135deg, #10141c, #1d2738)',
    boxes: [],
    ...overrides,
  }
}

const baseGroups: PhotoGroupRecord[] = [
  {
    id: 'group-1',
    folderId: 'folder-current',
    title: '场景 01',
    groupType: 'scene',
    sceneTag: 'perched_portrait',
    primarySpecies: '棕颈犀鸟',
    containsNewSpecies: true,
  },
]

const baseSummary: FolderSummary = {
  newSpeciesCount: 4,
  birdPhotoCount: 5,
  noBirdCount: 0,
  failedCount: 0,
  speciesCount: 4,
  gradeCounts: {
    select: 3,
    usable: 1,
    record: 1,
    reject: 0,
  },
}

function buildFourTierPhotos(): PhotoRecord[] {
  // 故意让常规物种拥有最多张数和最高分，验证新增鸟种展示区仍按「一级金 → 二级紫 → 近危蓝 → 常规白」排序
  return [
    makePhoto(
      'white-1',
      { name: '棕脸鹟莺', latinName: 'Abroscopus albogularis' },
      { finalScore: 0.96 },
    ),
    makePhoto(
      'white-2',
      { name: '棕脸鹟莺', latinName: 'Abroscopus albogularis' },
      { finalScore: 0.94 },
    ),
    makePhoto(
      'blue-1',
      { name: '蒙古沙鸻', latinName: 'Anarhynchus mongolus' },
      { finalScore: 0.84 },
    ),
    makePhoto(
      'purple-1',
      { name: '鸳鸯', latinName: 'Aix galericulata' },
      { finalScore: 0.82 },
    ),
    makePhoto(
      'gold-1',
      { name: '棕颈犀鸟', latinName: 'Aceros nipalensis' },
      { finalScore: 0.8 },
    ),
  ]
}

describe('resolveSpeciesRarity', () => {
  it('maps protection groups to the 4-tier RPG rarity palette', () => {
    expect(resolveSpeciesRarity({ latinName: 'Aceros nipalensis' })).toMatchObject({
      group: 'protected1',
      tier: 'gold',
      rank: 0,
    })
    expect(resolveSpeciesRarity({ latinName: 'Aix galericulata' })).toMatchObject({
      group: 'protected2',
      tier: 'purple',
      rank: 1,
    })
    expect(resolveSpeciesRarity({ latinName: 'Anarhynchus mongolus' })).toMatchObject({
      group: 'threatened',
      tier: 'blue',
      rank: 2,
    })
    expect(resolveSpeciesRarity({ latinName: 'Abroscopus albogularis' })).toMatchObject({
      group: 'regular',
      tier: 'white',
      rank: 3,
    })
    expect(resolveSpeciesRarity({ latinName: 'Agapornis fischeri' })).toMatchObject({
      group: 'modelExtra',
      tier: 'white',
      rank: 4,
    })
  })
})

describe('ShootingReportPanel achievement checklist enhancements', () => {
  it('(a) hides all numeric statistics while folder analysis is in progress', () => {
    const photos = buildFourTierPhotos()
    const { rerender } = render(
      <InspectorPanel
        allPhotos={photos}
        folder={makeFolder({ status: 'analyzing_partial' })}
        folderGroups={baseGroups}
        folderPhotos={photos}
        folderSummary={baseSummary}
        isAnalyzing
        onOpenReview={vi.fn()}
        onSetDecision={vi.fn()}
        photo={null}
        setFocusedPhotoId={vi.fn()}
        sourceMissing={false}
        t={t}
      />,
    )

    const report = screen.getByTestId('shooting-report')
    expect(screen.getByTestId('shooting-report-analyzing')).toBeInTheDocument()
    expect(screen.queryByTestId('shooting-report-metrics')).not.toBeInTheDocument()
    expect(screen.queryByTestId('shooting-report-footnote')).not.toBeInTheDocument()
    // 识别过程中不应暴露拍摄张数、平均分、保留候选或卡片分数等统计数字
    expect(report).not.toHaveTextContent('5 张')
    expect(report).not.toHaveTextContent('87.2')
    expect(report).not.toHaveTextContent('96.0')
    expect(report).not.toHaveTextContent('2 张照片')

    // 识别完成后恢复完整统计展示
    rerender(
      <InspectorPanel
        allPhotos={photos}
        folder={makeFolder({ status: 'ready' })}
        folderGroups={baseGroups}
        folderPhotos={photos}
        folderSummary={baseSummary}
        isAnalyzing={false}
        onOpenReview={vi.fn()}
        onSetDecision={vi.fn()}
        photo={null}
        setFocusedPhotoId={vi.fn()}
        sourceMissing={false}
        t={t}
      />,
    )

    expect(screen.queryByTestId('shooting-report-analyzing')).not.toBeInTheDocument()
    expect(screen.getByTestId('shooting-report-metrics')).toBeInTheDocument()
    expect(screen.getByTestId('shooting-report-footnote')).toBeInTheDocument()
    expect(report).toHaveTextContent('5 张')
    expect(report).toHaveTextContent('87.2')
  })

  it('(b) separates click-to-filter on the card from the dedicated species info button', () => {
    const photos = buildFourTierPhotos()
    const onToggleSpeciesFilter = vi.fn()
    const onClearSpeciesFilter = vi.fn()

    const { rerender } = render(
      <InspectorPanel
        activeSpeciesKeys={[]}
        allPhotos={photos}
        folder={makeFolder()}
        folderGroups={baseGroups}
        folderPhotos={photos}
        folderSummary={baseSummary}
        onClearSpeciesFilter={onClearSpeciesFilter}
        onOpenReview={vi.fn()}
        onSetDecision={vi.fn()}
        onToggleSpeciesFilter={onToggleSpeciesFilter}
        photo={null}
        setFocusedPhotoId={vi.fn()}
        sourceMissing={false}
        t={t}
      />,
    )

    const cards = screen.getAllByTestId('shooting-new-species-card')
    const goldCard = cards[0]
    expect(goldCard).toHaveAttribute('data-species-key', 'sci:Aceros nipalensis')

    // 点击卡片主体触发快捷筛选，不弹出资料弹窗
    fireEvent.click(within(goldCard).getByTestId('shooting-achievement-filter-button'))
    expect(onToggleSpeciesFilter).toHaveBeenCalledTimes(1)
    expect(onToggleSpeciesFilter).toHaveBeenCalledWith('sci:Aceros nipalensis')
    expect(screen.queryByTestId('species-detail-popover')).not.toBeInTheDocument()

    // 筛选激活态应高亮展示并提供清除入口
    rerender(
      <InspectorPanel
        activeSpeciesKeys={['sci:Aceros nipalensis']}
        allPhotos={photos}
        folder={makeFolder()}
        folderGroups={baseGroups}
        folderPhotos={photos}
        folderSummary={baseSummary}
        onClearSpeciesFilter={onClearSpeciesFilter}
        onOpenReview={vi.fn()}
        onSetDecision={vi.fn()}
        onToggleSpeciesFilter={onToggleSpeciesFilter}
        photo={null}
        setFocusedPhotoId={vi.fn()}
        sourceMissing={false}
        t={t}
      />,
    )

    const activeCard = screen.getAllByTestId('shooting-new-species-card')[0]
    expect(activeCard).toHaveClass('shooting-achievement-card--filtered')
    expect(within(activeCard).getByTestId('shooting-achievement-filter-button')).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    expect(activeCard).toHaveTextContent('筛选中')

    fireEvent.click(screen.getByRole('button', { name: '清除筛选' }))
    expect(onClearSpeciesFilter).toHaveBeenCalledTimes(1)

    // 点击右侧独立资料按钮应打开鸟种资料弹窗，且不触发筛选回调
    onToggleSpeciesFilter.mockClear()
    fireEvent.click(within(activeCard).getByTestId('shooting-achievement-info-button'))
    expect(onToggleSpeciesFilter).not.toHaveBeenCalled()
    const popover = screen.getByTestId('species-detail-popover')
    expect(popover).toBeInTheDocument()
    expect(within(popover).getByTestId('species-detail-protection-tier')).toHaveTextContent(
      '国家一级保护',
    )
  })

  it('(d) renders distinct 4-tier RPG rarity styling and sorts new species by rarity first', () => {
    const photos = buildFourTierPhotos()
    render(
      <InspectorPanel
        allPhotos={photos}
        folder={makeFolder()}
        folderGroups={baseGroups}
        folderPhotos={photos}
        folderSummary={baseSummary}
        onOpenReview={vi.fn()}
        onSetDecision={vi.fn()}
        photo={null}
        setFocusedPhotoId={vi.fn()}
        sourceMissing={false}
        t={t}
      />,
    )

    const cards = screen.getAllByTestId('shooting-new-species-card')
    expect(cards).toHaveLength(4)

    expect(cards.map((card) => card.getAttribute('data-rarity-tier'))).toEqual([
      'gold',
      'purple',
      'blue',
      'white',
    ])
    expect(cards[0]).toHaveClass('shooting-achievement-card--rarity-gold')
    expect(cards[1]).toHaveClass('shooting-achievement-card--rarity-purple')
    expect(cards[2]).toHaveClass('shooting-achievement-card--rarity-blue')
    expect(cards[3]).toHaveClass('shooting-achievement-card--rarity-white')

    expect(cards.map((card) => within(card).getByTestId('shooting-rarity-badge').textContent)).toEqual([
      '一级保护',
      '二级保护',
      '受胁近危',
      '常规',
    ])
  })
})

describe('SpeciesInfoPopover explicit protection tier (c)', () => {
  it.each([
    { latinName: 'Aceros nipalensis', expectedLabel: '国家一级保护', expectedTier: 'gold' },
    { latinName: 'Aix galericulata', expectedLabel: '国家二级保护', expectedTier: 'purple' },
    { latinName: 'Anarhynchus mongolus', expectedLabel: '受胁或近危物种', expectedTier: 'blue' },
    { latinName: 'Abroscopus albogularis', expectedLabel: '常规野生鸟种', expectedTier: 'white' },
    { latinName: 'Agapornis fischeri', expectedLabel: '国外观赏鸟种', expectedTier: 'white' },
  ])(
    'displays explicit protection tier for $latinName ($expectedLabel)',
    ({ expectedLabel, expectedTier, latinName }) => {
      render(<SpeciesInfoPopover identity={{ latinName }} onClose={vi.fn()} t={t} />)
      const tierBadge = screen.getByTestId('species-detail-protection-tier')
      expect(tierBadge).toHaveAttribute('data-rarity-tier', expectedTier)
      expect(tierBadge).toHaveClass(`species-detail-popover__tier--${expectedTier}`)
      expect(tierBadge).toHaveTextContent(expectedLabel)
    },
  )
})
