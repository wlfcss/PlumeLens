/**
 * 羽迹页 — 物种墙 (collection board) + 地理分布 (ECharts 三级穿透) 两个 Tab。
 *
 * 历史:之前住在 App.tsx,本次随大 refactor 外迁。物种墙是虚拟滚动 + 响应式
 * 网格,1591 种全部渲染时性能压力主要在这里。
 */

import { Shield, Trophy, X } from 'lucide-react'
import {
  Suspense,
  lazy,
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import type { useTranslation } from 'react-i18next'
import { useVirtualizer } from '@tanstack/react-virtual'

import { IconButton } from '@/components/common/icon-button'
import { SectionLabel } from '@/components/common/section-label'
import { StatRow } from '@/components/common/stat-row'
import { StatusPill } from '@/components/common/status-pill'
import { ThumbnailImage } from '@/components/thumbnail-image'
import {
  buildSpeciesCollectionGroups,
  photoMatchesSpecies,
  speciesArtworkStyle,
  speciesCollectionGroupId,
  speciesCollectionGroupTone,
  useSpeciesArtworkAspect,
  type CollectionVirtualRow,
  type SpeciesCollectionFilter,
  type SpeciesCollectionGroup,
} from '@/lib/archive-collection'
import { openExternalLink } from '@/lib/external-link'
import { archiveTabLabelKey } from '@/lib/i18n-keys'
import type { ArchiveTab, PhotoRecord, SpeciesRecord } from '@/lib/workspace-types'
import { formatRatio, formatScore, type Tone } from '@/lib/photo-helpers'
import { speciesArtworkAssetUrl } from '@/lib/species-artwork'
import { formatSpeciesPinyin } from '@/lib/species-pinyin'
import { useSpeciesWikiBody } from '@/lib/species-wiki'
import { cn } from '@/lib/utils'
import { useModalDialog } from '@/hooks/use-modal-dialog'
import {
  useResponsiveGridLayout,
  useVirtualScrollMargin,
  virtualGridStyle,
} from '@/lib/virtual-grid'

const ArchiveGeoMap = lazy(() =>
  import('@/components/archive-geo-map').then((module) => ({ default: module.ArchiveGeoMap })),
)

const archiveTabs: ArchiveTab[] = ['species', 'map']

const COLLECTION_GRID_MIN_COLUMN_WIDTH = 150
const COLLECTION_GRID_GAP = 8
const COLLECTION_HEADING_ESTIMATED_HEIGHT = 52
const COLLECTION_CARD_ROW_ESTIMATED_HEIGHT = 204

// memo:1591 个物种卡虚拟滚动时同一 species 引用稳定,memo 防止滚动期间
// 不在 viewport 的卡片重渲染。
const CollectionSpeciesCard = memo(function CollectionSpeciesCard({
  active,
  onSelectSpecies,
  species,
  t,
}: {
  active: boolean
  onSelectSpecies: (speciesId: string | null) => void
  species: SpeciesRecord
  t: ReturnType<typeof useTranslation>['t']
}) {
  const pinyinText = formatSpeciesPinyin(species.name)
  return (
    <button
      className={cn(
        'collection-card',
        species.collected ? 'collection-card--lit' : 'collection-card--locked',
        !species.imageUrl && 'collection-card--empty-art',
        active && 'collection-card--active',
      )}
      onClick={() => onSelectSpecies(species.id)}
      style={speciesArtworkStyle(species.imageUrl, species.coverGradient)}
      type="button"
    >
      <span className="collection-card__signal">
        {species.collected ? <Trophy className="h-3.5 w-3.5" /> : <span aria-hidden="true" />}
        {species.collected ? t('archive.collection.collected') : t('archive.collection.locked')}
      </span>
      <strong
        title={
          pinyinText ? t('speciesDetail.tooltipWithPinyin', { pinyin: pinyinText }) : undefined
        }
      >
        {species.name}
      </strong>
      <small>{species.latinName}</small>
      <span className="collection-card__meta">
        <span>{species.familyName ?? t('archive.collection.unknownFamily')}</span>
        <b>
          {species.collected
            ? t('archive.collection.photoCount', { count: species.photoCount })
            : species.catalogSource === 'model_extra'
              ? t('archive.collection.modelExtraBadge')
              : (species.protectLevel ?? species.iucn ?? '--')}
        </b>
      </span>
    </button>
  )
})

function VirtualizedCollectionBoard({
  activeSpeciesId,
  groups,
  onSelectSpecies,
  scrollElement,
  t,
}: {
  activeSpeciesId: string | null
  groups: SpeciesCollectionGroup[]
  onSelectSpecies: (speciesId: string | null) => void
  scrollElement: HTMLElement | null
  t: ReturnType<typeof useTranslation>['t']
}) {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const [containerElement, setContainerElement] = useState<HTMLDivElement | null>(null)
  const setContainerNode = useCallback((node: HTMLDivElement | null) => {
    containerRef.current = node
    setContainerElement(node)
  }, [])
  const gridLayout = useResponsiveGridLayout(
    containerElement,
    COLLECTION_GRID_MIN_COLUMN_WIDTH,
    COLLECTION_GRID_GAP,
  )
  const columns = gridLayout.columns
  const scrollMargin = useVirtualScrollMargin(containerRef, scrollElement, containerElement)
  const rows = useMemo<CollectionVirtualRow[]>(() => {
    const nextRows: CollectionVirtualRow[] = []
    groups.forEach((group, groupIndex) => {
      nextRows.push({
        type: 'heading',
        group,
        litCount: group.litCount,
        firstGroup: groupIndex === 0,
      })
      for (let start = 0; start < group.species.length; start += columns) {
        nextRows.push({
          type: 'cards',
          groupId: group.id,
          species: group.species.slice(start, start + columns),
        })
      }
    })
    return nextRows
  }, [columns, groups])
  const virtualizer = useVirtualizer({
    count: rows.length,
    getItemKey: (index) => {
      const row = rows[index]
      if (!row) return index
      if (row.type === 'heading') return `heading:${row.group.id}`
      return `cards:${row.groupId}:${row.species[0]?.id ?? index}`
    },
    getScrollElement: () => scrollElement,
    estimateSize: (index) =>
      rows[index]?.type === 'heading'
        ? COLLECTION_HEADING_ESTIMATED_HEIGHT
        : COLLECTION_CARD_ROW_ESTIMATED_HEIGHT,
    overscan: 7,
    scrollMargin,
  })

  useLayoutEffect(() => {
    virtualizer.measure()
  }, [columns, rows, scrollMargin, virtualizer])

  if (groups.length === 0) return null

  return (
    <div className="collection-virtual-board" ref={setContainerNode}>
      <div
        className="collection-virtual-board__spacer"
        style={{ height: virtualizer.getTotalSize() }}
      >
        {virtualizer.getVirtualItems().map((virtualRow) => {
          const row = rows[virtualRow.index]
          if (!row) return null
          return (
            <div
              className={cn(
                'collection-virtual-row',
                row.type === 'heading' && 'collection-virtual-row--heading',
                row.type === 'heading' && row.firstGroup && 'collection-virtual-row--first',
              )}
              data-index={virtualRow.index}
              key={virtualRow.key}
              ref={virtualizer.measureElement}
              style={{ transform: `translateY(${virtualRow.start - scrollMargin}px)` }}
            >
              {row.type === 'heading' ? (
                <div className="collection-section__heading">
                  <span>
                    <Shield className="h-4 w-4" />
                    {t(`archive.collection.groups.${row.group.id}`)}
                  </span>
                  <small>{formatRatio(row.litCount, row.group.species.length)}</small>
                </div>
              ) : (
                <div
                  className="collection-grid collection-grid--virtual-row"
                  style={virtualGridStyle(columns)}
                >
                  {row.species.map((species) => (
                    <CollectionSpeciesCard
                      active={activeSpeciesId === species.id}
                      key={species.id}
                      onSelectSpecies={onSelectSpecies}
                      species={species}
                      t={t}
                    />
                  ))}
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}

function SpeciesPhotosModal({
  onClose,
  onOpenReview,
  photos,
  species,
  t,
}: {
  onClose: () => void
  onOpenReview: (photoId: string, scope: string[]) => void
  photos: PhotoRecord[]
  species: SpeciesRecord
  t: ReturnType<typeof useTranslation>['t']
}) {
  const dialogRef = useModalDialog()
  const [selectedPhotoId, setSelectedPhotoId] = useState<string | null>(photos[0]?.id ?? null)

  useEffect(() => {
    setSelectedPhotoId(photos[0]?.id ?? null)
  }, [photos])

  const selectedPhoto = photos.find((photo) => photo.id === selectedPhotoId) ?? photos[0] ?? null

  return (
    <dialog
      ref={dialogRef}
      aria-label={`${species.name} — ${t('archive.photos.label')}`}
      className="overlay-backdrop"
      onCancel={(event) => {
        event.preventDefault()
        event.stopPropagation()
        onClose()
      }}
      onPointerDown={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <div className="species-photo-panel" onPointerDown={(event) => event.stopPropagation()}>
        <div className="modal-heading">
          <div>
            <SectionLabel label={t('archive.photos.label')} />
            <h2>{species.name}</h2>
            <small>
              {species.latinName} · {t('archive.photos.count', { count: photos.length })}
            </small>
          </div>
          <div className="action-row">
            {selectedPhoto ? (
              <button
                className="button-ghost button-compact"
                onClick={() =>
                  onOpenReview(
                    selectedPhoto.id,
                    photos.map((photo) => photo.id),
                  )
                }
                type="button"
              >
                {t('archive.photos.openReview')}
              </button>
            ) : null}
            <IconButton label={t('common.close')} onClick={onClose}>
              <X className="h-4 w-4" />
            </IconButton>
          </div>
        </div>

        {selectedPhoto ? (
          <div className="species-photo-browser">
            <section className="species-photo-browser__preview">
              <div
                className="species-photo-browser__image"
                style={{
                  backgroundImage:
                    selectedPhoto.placeholderGradient ?? selectedPhoto.previewGradient,
                }}
              >
                <ThumbnailImage
                  alt={selectedPhoto.fileName}
                  className="species-photo-browser__preview-img"
                  src={selectedPhoto.thumbPreviewUrl ?? selectedPhoto.thumbGridUrl}
                />
              </div>
              <div className="species-photo-browser__meta">
                <div>
                  <strong>{selectedPhoto.fileName}</strong>
                  <small>{selectedPhoto.shotAt.replace('T', ' ').slice(0, 16)}</small>
                </div>
                <b>{formatScore(selectedPhoto.finalScore)}</b>
              </div>
            </section>
            <section className="species-photo-browser__rail selection-scroll">
              {photos.map((photo) => (
                <button
                  className={cn(
                    'species-photo-thumb',
                    photo.id === selectedPhoto.id && 'species-photo-thumb--active',
                  )}
                  key={photo.id}
                  onClick={() => setSelectedPhotoId(photo.id)}
                  style={{ backgroundImage: photo.placeholderGradient ?? photo.previewGradient }}
                  type="button"
                >
                  <ThumbnailImage
                    alt={photo.fileName}
                    className="species-photo-thumb__image"
                    src={photo.thumbGridUrl}
                  />
                  <span>
                    <strong>{formatScore(photo.finalScore)}</strong>
                    <small>{photo.fileName}</small>
                  </span>
                </button>
              ))}
            </section>
          </div>
        ) : (
          <p className="archive-map-empty">{t('archive.photos.empty')}</p>
        )}
      </div>
    </dialog>
  )
}

function ArchiveMetricCell({
  active,
  filterId,
  label,
  onClick,
  signal,
  t,
  tone,
  value,
}: {
  active: boolean
  filterId: SpeciesCollectionFilter
  label: string
  onClick: () => void
  signal: string
  t: ReturnType<typeof useTranslation>['t']
  tone: Tone
  value: number | string
}) {
  return (
    <button
      aria-pressed={active}
      className={cn(
        'metric-cell',
        'archive-filter-cell',
        `archive-filter-cell--${filterId}`,
        active && 'archive-filter-cell--active',
      )}
      onClick={onClick}
      title={signal}
      type="button"
    >
      <span>{label}</span>
      <strong>{value}</strong>
      <i
        aria-label={t('archive.summarySignalAria', { label, signal })}
        className={cn('status-dot', 'archive-filter-cell__signal', `status-dot--${tone}`)}
        role="img"
      />
    </button>
  )
}

export function ArchiveScreen({
  activeSpecies,
  archivePhotos,
  archiveSpecies,
  archiveTab,
  archiveSearchKey,
  onOpenReview,
  onSelectSpecies,
  onSetArchiveTab,
  t,
}: {
  activeSpecies: SpeciesRecord | null
  archivePhotos: PhotoRecord[]
  archiveSpecies: SpeciesRecord[]
  archiveTab: ArchiveTab
  archiveSearchKey: string
  onOpenReview: (photoId: string, scope: string[]) => void
  onSelectSpecies: (speciesId: string | null) => void
  onSetArchiveTab: (tab: ArchiveTab) => void
  t: ReturnType<typeof useTranslation>['t']
}) {
  const archiveScrollRef = useRef<HTMLElement | null>(null)
  const [archiveScrollElement, setArchiveScrollElement] = useState<HTMLElement | null>(null)
  const setArchiveScrollNode = useCallback((node: HTMLElement | null) => {
    archiveScrollRef.current = node
    setArchiveScrollElement(node)
  }, [])
  const collectedSpeciesCount = archiveSpecies.filter((species) => species.collected).length
  const [userSelectedFilter, setUserSelectedFilter] = useState<SpeciesCollectionFilter | null>(null)
  const collectionFilter: SpeciesCollectionFilter =
    userSelectedFilter ?? (collectedSpeciesCount > 0 ? 'collected' : 'all')
  const [speciesPhotosOpen, setSpeciesPhotosOpen] = useState(false)
  const collectionGroupStats = useMemo(() => {
    return buildSpeciesCollectionGroups(archiveSpecies)
  }, [archiveSpecies])
  const archiveMetricFilters = useMemo(
    () => [
      {
        id: 'collected' as const,
        label: t('archive.summary.collected'),
        signal: t('archive.summarySignals.collected'),
        tone: 'success' as Tone,
        value: collectedSpeciesCount,
      },
      {
        id: 'all' as const,
        label: t('archive.summary.species'),
        signal: t('archive.summarySignals.species'),
        tone: 'neutral' as Tone,
        value: archiveSpecies.length,
      },
      ...collectionGroupStats.map((group) => ({
        id: group.id,
        label: t(`archive.collection.groups.${group.id}`),
        signal: t(`archive.summarySignals.${group.id}`),
        tone: speciesCollectionGroupTone(group.id),
        value: formatRatio(group.litCount, group.species.length),
      })),
    ],
    [archiveSpecies.length, collectedSpeciesCount, collectionGroupStats, t],
  )
  const filteredArchiveSpecies = useMemo(() => {
    if (collectionFilter === 'collected') {
      return archiveSpecies.filter((species) => species.collected)
    }
    if (collectionFilter !== 'all') {
      return archiveSpecies.filter(
        (species) => speciesCollectionGroupId(species) === collectionFilter,
      )
    }
    return archiveSpecies
  }, [archiveSpecies, collectionFilter])
  const displayedActiveSpecies = useMemo(() => {
    if (!activeSpecies) return null
    return filteredArchiveSpecies.some((species) => species.id === activeSpecies.id)
      ? activeSpecies
      : null
  }, [activeSpecies, filteredArchiveSpecies])
  useEffect(() => {
    if (archiveTab !== 'species' || filteredArchiveSpecies.length === 0) return
    if (displayedActiveSpecies) return
    onSelectSpecies(
      filteredArchiveSpecies.find((species) => species.collected)?.id ??
        filteredArchiveSpecies[0]?.id ??
        null,
    )
  }, [archiveTab, displayedActiveSpecies, filteredArchiveSpecies, onSelectSpecies])
  const { body: activeSpeciesWikiBody, loading: activeSpeciesWikiLoading } = useSpeciesWikiBody(
    displayedActiveSpecies?.latinName,
  )
  const activeSpeciesImageUrl = speciesArtworkAssetUrl(displayedActiveSpecies?.latinName)
  const activeSpeciesArtworkAspect = useSpeciesArtworkAspect(activeSpeciesImageUrl)
  const activeSpeciesPhotos = useMemo(() => {
    if (!displayedActiveSpecies) return []
    return archivePhotos.filter((photo) => photoMatchesSpecies(photo, displayedActiveSpecies))
  }, [displayedActiveSpecies, archivePhotos])
  useEffect(() => {
    setSpeciesPhotosOpen(false)
  }, [displayedActiveSpecies?.id])
  const collectionGroups = useMemo(() => {
    return buildSpeciesCollectionGroups(filteredArchiveSpecies)
  }, [filteredArchiveSpecies])
  useEffect(() => {
    archiveScrollRef.current?.scrollTo({ top: 0 })
  }, [archiveSearchKey, archiveTab, collectionFilter])

  return (
    <main className={cn('archive-screen', archiveTab === 'map' && 'archive-screen--map')}>
      <section
        className={cn('archive-main selection-scroll', archiveTab === 'map' && 'archive-main--map')}
        ref={setArchiveScrollNode}
      >
        <div className="archive-heading">
          <div>
            <SectionLabel label={t('archive.label')} />
            <h1>{t('archive.title')}</h1>
          </div>
          <div className="mini-segment">
            {archiveTabs.map((tab) => (
              <button
                aria-pressed={archiveTab === tab}
                className={cn(archiveTab === tab && 'is-active')}
                key={tab}
                onClick={() => onSetArchiveTab(tab)}
                type="button"
              >
                {t(archiveTabLabelKey(tab))}
              </button>
            ))}
          </div>
        </div>

        {archiveTab === 'species' ? (
          <section className="metric-strip metric-strip--archive">
            {archiveMetricFilters.map((item) => (
              <ArchiveMetricCell
                active={collectionFilter === item.id}
                filterId={item.id}
                key={item.id}
                label={item.label}
                onClick={() => setUserSelectedFilter(item.id)}
                signal={item.signal}
                t={t}
                tone={item.tone}
                value={item.value}
              />
            ))}
          </section>
        ) : null}

        {archiveTab === 'species' ? (
          <div className="collection-board">
            <VirtualizedCollectionBoard
              activeSpeciesId={displayedActiveSpecies?.id ?? null}
              groups={collectionGroups}
              onSelectSpecies={onSelectSpecies}
              scrollElement={archiveScrollElement}
              t={t}
            />
            {collectionGroups.length === 0 ? (
              <p className="collection-empty">{t('archive.collection.empty')}</p>
            ) : null}
          </div>
        ) : (
          <div className="archive-map-layout archive-map-layout--echarts">
            <section className="china-map-card">
              <div className="china-map-card__heading">
                <div>
                  <SectionLabel label={t('archive.map.label')} />
                  <h2>{t('archive.map.title')}</h2>
                </div>
              </div>
              <Suspense
                fallback={
                  <div className="archive-map-empty">{t('archive.geo.loadingProvince')}</div>
                }
              >
                <ArchiveGeoMap onOpenPhoto={onOpenReview} />
              </Suspense>
            </section>
          </div>
        )}
      </section>

      {archiveTab === 'species' ? (
        <aside
          className={cn(
            'archive-detail',
            displayedActiveSpecies && 'archive-detail--species',
            displayedActiveSpecies && `archive-detail--art-${activeSpeciesArtworkAspect}`,
            displayedActiveSpecies && !activeSpeciesImageUrl && 'archive-detail--empty',
          )}
          style={
            displayedActiveSpecies
              ? speciesArtworkStyle(activeSpeciesImageUrl, displayedActiveSpecies.coverGradient)
              : undefined
          }
        >
          {displayedActiveSpecies ? (
            (() => {
              const wiki = activeSpeciesWikiBody
              const extract = activeSpeciesWikiLoading
                ? t('archive.detail.loadingExtract')
                : (wiki?.zh_extract ?? wiki?.en_extract ?? t('archive.detail.noChineseExtract'))
              const sourceUrl = wiki?.zh_url ?? wiki?.en_url ?? null
              const sourceLabel = wiki?.zh_url
                ? t('archive.detail.source')
                : t('speciesDetail.sourceEn')
              const pinyinText = formatSpeciesPinyin(displayedActiveSpecies.name)
              return (
                <div className="archive-detail__content">
                  <div className="archive-detail__heading">
                    <SectionLabel label={t('archive.detail.label')} />
                    <h2>{displayedActiveSpecies.name}</h2>
                    {pinyinText ? (
                      <span className="archive-detail__pinyin" data-testid="archive-species-pinyin">
                        {pinyinText}
                      </span>
                    ) : null}
                    <small>{displayedActiveSpecies.latinName}</small>
                    <StatusPill
                      label={
                        displayedActiveSpecies.collected
                          ? t('archive.collection.collected')
                          : t('archive.collection.locked')
                      }
                      tone={displayedActiveSpecies.collected ? 'success' : 'muted'}
                    />
                  </div>
                  <div className="archive-detail__body">
                    <p className="archive-detail__extract">{extract}</p>
                    {sourceUrl ? (
                      <a
                        className="archive-detail__source"
                        href={sourceUrl}
                        onClick={(event) => openExternalLink(event, sourceUrl)}
                        target="_blank"
                        rel="noreferrer"
                      >
                        {sourceLabel}
                      </a>
                    ) : null}
                    <div className="stat-stack">
                      <StatRow
                        label={t('archive.species.photoCount')}
                        onValueClick={
                          activeSpeciesPhotos.length > 0
                            ? () => setSpeciesPhotosOpen(true)
                            : undefined
                        }
                        valueAriaLabel={t('archive.species.openPhotos', {
                          count: activeSpeciesPhotos.length,
                          species: displayedActiveSpecies.name,
                        })}
                        value={displayedActiveSpecies.photoCount}
                      />
                      <StatRow
                        label={t('archive.species.firstSeen')}
                        value={
                          displayedActiveSpecies.firstSeenAt
                            ? displayedActiveSpecies.firstSeenAt.slice(0, 10)
                            : '--'
                        }
                      />
                      <StatRow
                        label={t('archive.species.lastSeen')}
                        value={
                          displayedActiveSpecies.lastSeenAt
                            ? displayedActiveSpecies.lastSeenAt.slice(0, 10)
                            : '--'
                        }
                      />
                      <StatRow
                        label={t('archive.species.bestScore')}
                        value={formatScore(displayedActiveSpecies.bestScore)}
                      />
                      <StatRow
                        label={t('archive.species.rarity')}
                        value={
                          displayedActiveSpecies.protectLevel ?? displayedActiveSpecies.iucn ?? '--'
                        }
                      />
                    </div>
                  </div>
                </div>
              )
            })()
          ) : (
            <div className="archive-detail__empty">
              <SectionLabel label={t('archive.detail.label')} />
              <p>{t('archive.detail.empty')}</p>
            </div>
          )}
        </aside>
      ) : null}
      {speciesPhotosOpen && displayedActiveSpecies ? (
        <SpeciesPhotosModal
          onClose={() => setSpeciesPhotosOpen(false)}
          onOpenReview={onOpenReview}
          photos={activeSpeciesPhotos}
          species={displayedActiveSpecies}
          t={t}
        />
      ) : null}
    </main>
  )
}
