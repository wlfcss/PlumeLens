/**
 * 导出面板(sidecar 形态) — 用户筛选出"入选/可用/记录"组合 + 评分范围,
 * 把照片复制到目标文件夹,可选附 XMP sidecar / 仅 XMP / 按 grade 分目录布局。
 *
 * 状态机:idle → starting → running → succeeded | cancelled | failed。
 * 锁定状态:开始导出后 source 和 options 都被 snapshot 锁,UI 进 read-only,
 * 避免运行中改源数据。
 *
 * **导出是后台任务**:POST 只启动并返回 job_id,进度经 SSE 推回来,用户可随时
 * 取消。历史 bug —— 导出曾经是一次性同步请求,964 张 / 80 GB 要跑两小时,前端
 * 60s 超时后 UI 报"导出失败",后端却毫不知情地继续复制;用户以为失败去重试,
 * 又叠一个后台导出抢同一个卷的 IO,越跑越慢。
 *
 * 边界:plumelens preload 暴露 selectExportDirectory + openPathInFinder + SSE 桥;
 * 后端负责全部文件操作与取消。
 */

import {
  ArrowLeft,
  ArrowRight,
  Check,
  Clock3,
  Download,
  FolderOpen,
  PencilLine,
  RefreshCw,
  TriangleAlert,
  Trophy,
  X,
} from 'lucide-react'
import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'
import type { useTranslation } from 'react-i18next'

import { MetricCell } from '@/components/common/metric-cell'
import { SectionLabel } from '@/components/common/section-label'
import {
  ApiError,
  api,
  type ExportErrorDetail,
  type ExportFormatStat,
  type ExportJobSnapshot,
  type ExportLibraryResponse,
  type SelectionQuery,
} from '@/lib/api-client'
import { buildPhotoRecordFromRow } from '@/lib/backend-adapter'
import { formatBytes } from '@/lib/format-bytes'
import { gradeLabelKey } from '@/lib/i18n-keys'
import {
  BUILTIN_EXPORT_PRESETS,
  loadCustomExportPresets,
  matchesExportPreset,
  saveCustomExportPresets,
  type ExportPreset,
} from '@/lib/export-presets'
import { logger } from '@/lib/logger'
import type { FolderRecord, PhotoGrade, PhotoRecord } from '@/lib/workspace-types'
import { effectivePhotoGrade, type FolderSummary } from '@/lib/photo-helpers'
import { cn } from '@/lib/utils'
import './export-drawer.css'

export type ExportLayout = 'merged' | 'by_grade'
export type ExportContentMode = 'files' | 'files_xmp' | 'xmp_only'

type ExportPhase = 'idle' | 'starting' | 'running' | 'succeeded' | 'cancelled' | 'failed'

export type ExportSourceSnapshot = {
  selection?: {
    query: SelectionQuery
    revision: string
    photoIds: string[]
    photos: PhotoRecord[]
    defaultSelected: boolean
    labels: string[]
  }
  folder: FolderRecord
  photos: PhotoRecord[]
  summary: FolderSummary
}

type ExportOptionsSnapshot = {
  scope: 'library' | 'selection'
  grades: PhotoGrade[]
  min: number | null
  max: number | null
  layout: ExportLayout
  contentMode: ExportContentMode
  formats: string[]
  targetDir: string
}

/** 文件名 → 大写扩展名（不含点）。与后端 `_ext_key` 保持一致。 */
function extOf(name: string | null | undefined): string | null {
  if (!name) return null
  const dot = name.lastIndexOf('.')
  if (dot < 0 || dot === name.length - 1) return null
  return name.slice(dot + 1).toUpperCase()
}

/**
 * 这张照片在给定格式白名单下会不会产出文件。
 *
 * 必须与后端 `_plan_files` 同构 —— 面板上"将导出 N 张"和实际导出量对不上是
 * 比少一个功能更糟的体验。
 */
function photoMatchesFormats(
  photo: PhotoRecord,
  allowed: Set<string>,
  copyFiles: boolean,
): boolean {
  if (!copyFiles) return true
  const mainExt = extOf(photo.fileName)
  const companionExt = photo.companionFormat
    ? photo.companionFormat.replace(/^\./, '').toUpperCase()
    : null
  const wantMain = mainExt !== null && allowed.has(mainExt)
  const wantCompanion = companionExt !== null && allowed.has(companionExt)
  return wantMain || wantCompanion
}

/** 后端 error code → i18n key。未收录的 code 回落到 export.error.unknown + 原始 message。 */
const ERROR_KEYS: Record<string, string> = {
  insufficient_space: 'export.error.insufficientSpace',
  target_inside_source: 'export.error.targetInsideSource',
  target_contains_source: 'export.error.targetContainsSource',
  library_not_found: 'export.error.libraryNotFound',
  source_path_missing: 'export.error.sourcePathMissing',
  export_already_running: 'export.error.alreadyRunning',
  job_not_found: 'export.error.jobNotFound',
  internal_error: 'export.error.internal',
  selection_changed: 'export.error.selectionChanged',
  source_changed: 'export.error.sourceChanged',
  all_sources_missing: 'export.error.allSourcesMissing',
  partial_export: 'export.error.partialExport',
  job_interrupted: 'export.error.jobInterrupted',
  snapshot_write_failed: 'export.error.snapshotWriteFailed',
}

function exportCounts(job: ExportJobSnapshot) {
  const { result } = job
  const main = result?.exported_count ?? job.exported ?? 0
  const companions = result?.companion_count ?? job.companions ?? 0
  const xmp = result?.xmp_count ?? job.xmp ?? 0
  const failed = result?.failed_count ?? job.failed ?? 0
  const selected = result?.selected_count ?? job.total
  const skipped = result?.skipped_missing ?? job.missing
  const missing = skipped ?? (job.error?.code === 'all_sources_missing' ? selected : 0)
  // 旧引擎在全部缺失时也会保存 succeeded 快照。
  const allMissing = missing > 0 && missing === selected

  // 主文件、RAW 同伴和 XMP 可属于同一张照片。取消或中断时只统计已处理的照片。
  const processed =
    job.status === 'succeeded'
      ? (result?.selected_count ?? job.processed ?? job.total)
      : job.processed
  const completed = allMissing
    ? 0
    : processed == null || skipped == null
      ? Math.max(main, companions, xmp)
      : Math.max(0, processed - missing - failed)
  return { main, companions, xmp, failed, missing, completed, allMissing }
}

/**
 * 从 ApiError 里剥出后端的结构化 detail。
 *
 * FastAPI 会把 HTTPException 的 detail 再包一层 ``{detail: {...}}``,所以这里
 * 要往里剥一层才能拿到 ``{code, ...}``。
 */
function parseExportError(err: unknown): ExportErrorDetail | null {
  if (!(err instanceof ApiError)) return null
  const raw: unknown = err.detail
  const inner =
    raw && typeof raw === 'object' && 'detail' in raw ? (raw as { detail: unknown }).detail : raw
  if (inner && typeof inner === 'object' && 'code' in inner) {
    return inner as ExportErrorDetail
  }
  return null
}

function ExportOption({ title, value }: { title: string; value: string }) {
  return (
    <div className="export-option">
      <SectionLabel label={title} />
      <strong>{value}</strong>
    </div>
  )
}

export function ExportDrawer({
  onClose,
  source,
  t,
}: {
  onClose: () => void
  source: ExportSourceSnapshot
  t: ReturnType<typeof useTranslation>['t']
}) {
  const [grades, setGrades] = useState<PhotoGrade[]>(['select', 'usable', 'record'])
  const [scope, setScope] = useState<'library' | 'selection'>(
    source.selection?.defaultSelected ? 'selection' : 'library',
  )
  const scopeName = useId()
  const [selection, setSelection] = useState(source.selection)
  const [minScore, setMinScore] = useState('')
  const [maxScore, setMaxScore] = useState('')
  const [layout, setLayout] = useState<ExportLayout>('merged')
  const [contentMode, setContentMode] = useState<ExportContentMode>('files_xmp')
  const [customPresets, setCustomPresets] = useState<ExportPreset[]>(() =>
    loadCustomExportPresets(),
  )
  const [savingPreset, setSavingPreset] = useState(false)
  const [presetNameInput, setPresetNameInput] = useState('')
  const [availableFormats, setAvailableFormats] = useState<ExportFormatStat[] | null>(null)
  const [formatError, setFormatError] = useState(false)
  const [formatRetry, setFormatRetry] = useState(0)
  const [formats, setFormats] = useState<string[]>([])
  const [targetDir, setTargetDir] = useState('')
  const [collapsed, setCollapsed] = useState(false)
  const [phase, setPhase] = useState<ExportPhase>('idle')
  const [job, setJob] = useState<ExportJobSnapshot | null>(null)
  const [result, setResult] = useState<ExportLibraryResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [cancelRequested, setCancelRequested] = useState(false)
  const [streamLost, setStreamLost] = useState(false)
  const [lockedSource, setLockedSource] = useState<ExportSourceSnapshot | null>(null)
  const [lockedOptions, setLockedOptions] = useState<ExportOptionsSnapshot | null>(null)

  const jobIdRef = useRef<string | null>(null)
  const unsubscribeRef = useRef<(() => void) | null>(null)

  const sourceFolder = lockedSource?.folder ?? source.folder
  const sourcePhotos = lockedSource?.photos ?? source.photos
  const sourceSummary = lockedSource?.summary ?? source.summary
  const sourceMissing = sourceFolder?.status === 'path_missing'
  const running = phase === 'starting' || phase === 'running'

  const min = minScore.trim() === '' ? null : Number(minScore)
  const max = maxScore.trim() === '' ? null : Number(maxScore)
  const activeOptions = lockedOptions ?? {
    scope,
    grades,
    min,
    max,
    layout,
    contentMode,
    formats,
    targetDir,
  }
  const controlsLocked = lockedOptions !== null
  const invalidScoreRange =
    activeOptions.scope === 'library' &&
    ((min !== null && (!Number.isFinite(min) || min < 0 || min > 100)) ||
      (max !== null && (!Number.isFinite(max) || max < 0 || max > 100)) ||
      (min !== null && max !== null && min > max))

  // 源文件夹里实际有哪些格式 —— 面板打开时拉一次,默认全选。
  const libraryId = sourceFolder?.id
  useEffect(() => {
    if (!libraryId) return
    let cancelled = false
    setFormatError(false)
    setAvailableFormats(null)
    void api
      .exportFormats(libraryId)
      .then(({ formats: stats }) => {
        if (cancelled) return
        setAvailableFormats(stats)
        setFormats(stats.map((stat) => stat.ext))
      })
      .catch((e: unknown) => {
        if (cancelled) return
        logger.warn('拉取源文件夹格式列表失败:', e)
        setFormatError(true)
        setAvailableFormats([])
      })
    return () => {
      cancelled = true
    }
  }, [libraryId, formatRetry])

  const exportPhotos = useMemo(() => {
    const activeGrades = new Set(activeOptions.grades)
    const allowedFormats = new Set(activeOptions.formats)
    const copyFiles = activeOptions.contentMode !== 'xmp_only'
    const selectedSnapshot = lockedSource?.selection ?? selection
    const selectedIds = new Set(selectedSnapshot?.photoIds ?? [])
    const photos =
      activeOptions.scope === 'selection' ? (selectedSnapshot?.photos ?? []) : sourcePhotos
    return photos.filter((photo) => {
      if (copyFiles && availableFormats !== null && activeOptions.formats.length === 0) return false
      if (activeOptions.scope === 'selection') {
        if (!selectedIds.has(photo.id)) return false
      } else if (!activeGrades.has(effectivePhotoGrade(photo))) return false
      if (allowedFormats.size > 0 && !photoMatchesFormats(photo, allowedFormats, copyFiles)) {
        return false
      }
      const score = photo.finalScore === null ? null : photo.finalScore * 100
      if (
        activeOptions.scope !== 'selection' &&
        score !== null &&
        activeOptions.min !== null &&
        Number.isFinite(activeOptions.min) &&
        score < activeOptions.min
      ) {
        return false
      }
      if (
        activeOptions.scope !== 'selection' &&
        score !== null &&
        activeOptions.max !== null &&
        Number.isFinite(activeOptions.max) &&
        score > activeOptions.max
      ) {
        return false
      }
      return true
    })
  }, [
    activeOptions.contentMode,
    activeOptions.formats,
    activeOptions.grades,
    activeOptions.max,
    activeOptions.min,
    activeOptions.scope,
    availableFormats,
    lockedSource,
    selection,
    sourcePhotos,
  ])

  const describeError = useCallback(
    (detail: ExportErrorDetail | null, fallback: string): string => {
      if (!detail) return fallback
      const key = ERROR_KEYS[detail.code]
      if (!key) {
        return t('export.error.unknown', { message: detail.message ?? fallback })
      }
      if (detail.code === 'insufficient_space') {
        const required = detail.required_bytes ?? 0
        const free = detail.free_bytes ?? 0
        return t(key, {
          required: formatBytes(required),
          free: formatBytes(free),
          shortfall: formatBytes(Math.max(0, required - free)),
        })
      }
      return t(key)
    },
    [t],
  )

  const teardownStream = useCallback(() => {
    unsubscribeRef.current?.()
    unsubscribeRef.current = null
  }, [])

  // 组件卸载只断开进度流，**不取消导出** —— 后台任务继续跑到底。
  useEffect(() => teardownStream, [teardownStream])

  const applySnapshot = useCallback(
    (snapshot: ExportJobSnapshot) => {
      if (snapshot.job_id !== jobIdRef.current) return
      setJob(snapshot)
      if (snapshot.status === 'running') {
        setPhase('running')
        return
      }
      // A terminal frame must win over any older progress or cancellation response.
      jobIdRef.current = null
      teardownStream()
      setResult(snapshot.result)
      const allMissing = snapshot.status === 'succeeded' && exportCounts(snapshot).allMissing
      if (snapshot.status === 'succeeded' && !allMissing) {
        setPhase('succeeded')
        setError(null)
      } else if (snapshot.status === 'cancelled') {
        setPhase('cancelled')
        setError(null)
      } else {
        setPhase('failed')
        setCollapsed(false)
        setError(
          allMissing
            ? t('export.error.allSourcesMissing')
            : describeError(snapshot.error, t('export.status.error')),
        )
      }
    },
    [describeError, t, teardownStream],
  )

  const subscribe = useCallback(
    (jobId: string) => {
      teardownStream()
      const handleFrame = (raw: string) => {
        try {
          applySnapshot(JSON.parse(raw) as ExportJobSnapshot)
        } catch (e) {
          logger.warn('导出进度帧解析失败:', e)
        }
      }

      if (typeof window !== 'undefined' && window.plumelens?.engineSseSubscribe) {
        unsubscribeRef.current = window.plumelens.engineSseSubscribe(
          `/export/jobs/${jobId}/events`,
          (bridgeEvent) => {
            if (jobIdRef.current !== jobId) return
            if (bridgeEvent.type === 'message') {
              handleFrame(bridgeEvent.data)
              return
            }
            if (bridgeEvent.type === 'error') {
              // The recovery effect starts its first read immediately.
              setStreamLost(true)
            }
          },
        )
        return
      }

      // vite-only / 无 preload 的兜底路径
      let streamCancelled = false
      let activeSource: EventSource | null = null
      unsubscribeRef.current = () => {
        streamCancelled = true
        activeSource?.close()
        activeSource = null
      }
      void api
        .exportJobEventsUrl(jobId)
        .then((url) => {
          if (streamCancelled) return
          const es = new EventSource(url)
          activeSource = es
          es.onmessage = (msg) => handleFrame(msg.data)
          es.onerror = () => {
            es.close()
            if (streamCancelled) return
            setStreamLost(true)
          }
        })
        .catch((e: unknown) => {
          if (streamCancelled) return
          setStreamLost(true)
          logger.warn('导出进度流订阅失败:', e)
        })
    },
    [applySnapshot, teardownStream],
  )

  // Poll only after losing SSE. A single snapshot may still be running; keep
  // recovering until a terminal snapshot, including a persisted interrupted job.
  useEffect(() => {
    if (!streamLost || phase !== 'running') return
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const recover = async () => {
      const id = jobIdRef.current
      if (!id || cancelled) return
      try {
        const snapshot = await api.exportJobSnapshot(id)
        if (cancelled) return
        applySnapshot(snapshot)
        if (snapshot.status !== 'running') return
      } catch (err) {
        if (cancelled || jobIdRef.current !== id) return
        if (err instanceof ApiError && err.status === 404) {
          jobIdRef.current = null
          teardownStream()
          setPhase('failed')
          setCollapsed(false)
          setError(t('export.error.jobInterrupted'))
          return
        }
        logger.warn('Retrying export snapshot recovery:', err)
      }
      if (!cancelled)
        timer = setTimeout(() => {
          void recover()
        }, 2_000)
    }
    void recover()
    return () => {
      cancelled = true
      if (timer) clearTimeout(timer)
    }
  }, [applySnapshot, phase, streamLost, t, teardownStream])

  const toggleGrade = (grade: PhotoGrade) => {
    setGrades((current) =>
      current.includes(grade) ? current.filter((item) => item !== grade) : [...current, grade],
    )
  }

  const toggleFormat = (ext: string) => {
    setFormats((current) =>
      current.includes(ext) ? current.filter((item) => item !== ext) : [...current, ext],
    )
  }

  const chooseTargetDir = async () => {
    if (controlsLocked) return
    const selected = await window.plumelens?.selectExportDirectory?.()
    if (selected) {
      setTargetDir(selected)
      setResult(null)
      setError(null)
      if (!running) setPhase('idle')
    }
  }

  const startExport = async () => {
    if (!sourceFolder || !targetDir || running) return
    if (sourceFolder.status === 'path_missing') {
      setError(t('selection.sourceMissing.exportDisabled'))
      setPhase('failed')
      return
    }
    const exportOptions: ExportOptionsSnapshot = {
      scope,
      grades: [...grades],
      min: scope === 'library' && min !== null && Number.isFinite(min) ? min : null,
      max: scope === 'library' && max !== null && Number.isFinite(max) ? max : null,
      layout,
      contentMode,
      formats: [...formats],
      targetDir,
    }
    const exportSource = {
      folder: sourceFolder,
      photos: sourcePhotos,
      summary: sourceSummary,
      selection,
    }
    setLockedSource(exportSource)
    setLockedOptions(exportOptions)
    setPhase('starting')
    setCollapsed(true)
    setResult(null)
    setJob(null)
    setError(null)
    setCancelRequested(false)
    setStreamLost(false)
    try {
      const started = await api.exportLibrary(exportSource.folder.id, {
        scope: exportOptions.scope,
        selection_query: exportOptions.scope === 'selection' ? selection?.query : null,
        projection_revision: exportOptions.scope === 'selection' ? selection?.revision : null,
        target_dir: exportOptions.targetDir,
        grades: exportOptions.grades,
        min_score: exportOptions.min,
        max_score: exportOptions.max,
        copy_files: exportOptions.contentMode !== 'xmp_only',
        // 同伴文件是否复制由格式白名单决定 —— 勾了 CR3 才会带上 RAW。
        include_companions: true,
        include_xmp_sidecars: exportOptions.contentMode !== 'files',
        formats:
          availableFormats && exportOptions.formats.length < availableFormats.length
            ? exportOptions.formats
            : null,
        layout: exportOptions.layout,
        preserve_structure: true,
        include_manifest: true,
      })
      jobIdRef.current = started.job_id
      setJob({
        job_id: started.job_id,
        library_id: started.library_id,
        status: 'running',
        total: started.total,
        processed: 0,
        exported: 0,
        companions: 0,
        xmp: 0,
        missing: 0,
        failed: 0,
        total_bytes: started.total_bytes,
        copied_bytes: 0,
        current_file: null,
        output_dir: null,
        result: null,
        error: null,
      })
      setPhase('running')
      subscribe(started.job_id)
    } catch (err) {
      const fallback = err instanceof Error ? err.message : String(err)
      const detail = parseExportError(err)
      setCollapsed(false)
      if (detail?.code === 'selection_changed' && selection) {
        try {
          const latest = await api.libraryDetail(sourceFolder.id, {
            view: 'summary',
            includeSelectionSnapshot: true,
          })
          const revision = latest.projection_revision
          if (!revision || latest.library.id !== sourceFolder.id) {
            throw new Error('Missing export preview revision')
          }
          const fresh = await api.querySelection(
            sourceFolder.id,
            selection.query,
            undefined,
            revision,
          )
          if (fresh.library_id !== sourceFolder.id || fresh.projection_revision !== revision) {
            throw new Error('Mismatched export preview revision')
          }
          const matchedIds = new Set(fresh.matched_photo_ids)
          setSelection({
            ...selection,
            revision,
            photoIds: fresh.matched_photo_ids,
            photos: latest.photos
              .filter((row) => matchedIds.has(row.id))
              .map((row) => buildPhotoRecordFromRow(row, sourceFolder.id, '', t)),
          })
          setError(describeError(detail, fallback))
        } catch (refreshError) {
          logger.warn('Failed to refresh export selection:', refreshError)
          setError(t('selection.speciesFilter.error'))
        }
      } else {
        setError(describeError(detail, fallback))
      }
      // Pre-flight failure never started a job — keep controls unlocked so user can
      // immediately fix the target directory / formats / filters and retry.
      setLockedOptions(null)
      setLockedSource(null)
      setPhase('idle')
    }
  }

  const cancelExport = async () => {
    const jobId = jobIdRef.current
    if (!jobId || !running || cancelRequested) return
    setCancelRequested(true)
    try {
      await api.cancelExportJob(jobId)
    } catch (err) {
      if (jobIdRef.current !== jobId) return
      setCancelRequested(false)
      const fallback = err instanceof Error ? err.message : String(err)
      setError(describeError(parseExportError(err), fallback))
    }
  }

  const closePanel = () => {
    if (!running) onClose()
  }

  const openExportOutput = async () => {
    const outputDir = result?.output_dir ?? job?.output_dir
    if (!outputDir) return
    const openResult = await window.plumelens?.openPathInFinder?.(outputDir)
    if (openResult && !openResult.ok) {
      setError(t('export.result.openFailed'))
    }
  }

  const resetExport = () => {
    teardownStream()
    jobIdRef.current = null
    setLockedSource(null)
    setLockedOptions(null)
    setResult(null)
    setJob(null)
    setError(null)
    setCancelRequested(false)
    setStreamLost(false)
    setPhase('idle')
    setCollapsed(false)
  }

  const canStart = Boolean(
    sourceFolder &&
    !sourceMissing &&
    targetDir &&
    exportPhotos.length > 0 &&
    !invalidScoreRange &&
    (activeOptions.contentMode === 'xmp_only' ||
      (availableFormats !== null && !formatError && formats.length > 0)) &&
    phase === 'idle' &&
    !controlsLocked,
  )
  const counts = job && job.status !== 'running' ? exportCounts(job) : null
  const hasMissing = (counts?.missing ?? 0) > 0
  const partial = phase === 'succeeded' && hasMissing
  const summaryText = counts
    ? t(hasMissing ? 'export.summary.withMissing' : 'export.summary.completed', counts)
    : running || phase === 'idle'
      ? t('export.summary.count', { count: exportPhotos.length })
      : null
  const statusText = running
    ? cancelRequested
      ? t('export.cancelling')
      : t('export.status.running')
    : phase === 'succeeded'
      ? t(partial ? 'export.status.missing' : 'export.status.success')
      : phase === 'cancelled'
        ? t('export.status.cancelled')
        : phase === 'failed'
          ? t('export.status.error')
          : t('export.status.ready')

  const progressTotal = job?.total ?? exportPhotos.length
  const progressPercent =
    job && job.total > 0 ? Math.min(100, Math.round((job.processed / job.total) * 100)) : 0
  // phase 值与既有的 .export-status--* 配色类名不同名,这里做一次映射,避免改动样式表。
  const statusTone = running
    ? 'running'
    : partial || phase === 'cancelled'
      ? 'cancelled'
      : phase === 'succeeded'
        ? 'success'
        : phase === 'failed'
          ? 'error'
          : 'idle'

  const allPresets = useMemo(() => [...BUILTIN_EXPORT_PRESETS, ...customPresets], [customPresets])

  if (collapsed) {
    return (
      <aside className="export-sidecar export-sidecar--collapsed" aria-label={t('export.label')}>
        <button
          className="export-sidecar__collapsed-main"
          onClick={() => setCollapsed(false)}
          type="button"
        >
          {running ? (
            <RefreshCw className="h-4 w-4 animate-spin" />
          ) : hasMissing ? (
            <TriangleAlert className="h-4 w-4" />
          ) : phase === 'succeeded' ? (
            <Check className="h-4 w-4" />
          ) : (
            <Download className="h-4 w-4" />
          )}
          <span>
            <strong>{statusText}</strong>
            <small title={counts ? (summaryText ?? undefined) : undefined}>
              {running && job
                ? t('export.progress.photos', { processed: job.processed, total: job.total })
                : summaryText}
            </small>
          </span>
        </button>
        <button
          aria-label={t('common.expand')}
          className="icon-button"
          onClick={() => setCollapsed(false)}
          type="button"
        >
          <ArrowLeft className="h-4 w-4" />
        </button>
        {!running ? (
          <button
            aria-label={t('common.close')}
            className="icon-button"
            onClick={onClose}
            type="button"
          >
            <X className="h-4 w-4" />
          </button>
        ) : null}
      </aside>
    )
  }

  const applyPreset = (preset: ExportPreset) => {
    if (controlsLocked) return
    setGrades([...preset.grades])
    setLayout(preset.layout)
    setContentMode(preset.contentMode)
    setMinScore(preset.minScore)
    setMaxScore(preset.maxScore)
  }

  const handleSaveCustomPreset = () => {
    const trimmed = presetNameInput.trim()
    if (!trimmed || grades.length === 0) return
    const next: ExportPreset = {
      id: `custom:${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
      name: trimmed,
      builtin: false,
      grades: [...grades],
      layout,
      contentMode,
      minScore: minScore.trim(),
      maxScore: maxScore.trim(),
    }
    const updated = [...customPresets.filter((item) => item.name !== trimmed), next]
    setCustomPresets(updated)
    saveCustomExportPresets(updated)
    setPresetNameInput('')
    setSavingPreset(false)
  }

  const handleDeleteCustomPreset = (presetId: string) => {
    if (controlsLocked) return
    const updated = customPresets.filter((item) => item.id !== presetId)
    setCustomPresets(updated)
    saveCustomExportPresets(updated)
  }

  return (
    <aside className="export-sidecar" aria-label={t('export.label')}>
      <div className="export-sidecar__head">
        <div>
          <SectionLabel label={t('export.label')} />
          <h2>{t('export.title')}</h2>
          <p>{sourceFolder ? `${sourceFolder.displayName} · ${sourceFolder.rootPath}` : '--'}</p>
        </div>
        <div className="export-sidecar__actions">
          <button
            aria-label={t('common.collapse')}
            className="icon-button"
            onClick={() => setCollapsed(true)}
            type="button"
          >
            <ArrowRight className="h-4 w-4" />
          </button>
          <button
            aria-label={t('common.close')}
            className="icon-button"
            disabled={running}
            onClick={closePanel}
            type="button"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </div>

      <div className="export-sidecar__body">
        <div className="export-target">
          <SectionLabel label={t('export.target.label')} />
          <button
            className="button-ghost export-target__button"
            disabled={controlsLocked}
            onClick={chooseTargetDir}
            type="button"
          >
            <FolderOpen className="h-4 w-4" />
            {activeOptions.targetDir ? t('export.target.change') : t('export.target.choose')}
          </button>
          <p title={activeOptions.targetDir || undefined}>
            {activeOptions.targetDir || t('export.target.empty')}
          </p>
        </div>

        <div className="export-grid">
          <ExportOption
            title={t('export.scope.label')}
            value={
              activeOptions.scope === 'selection'
                ? t('export.scope.current', { count: selection?.photoIds.length ?? 0 })
                : activeOptions.grades.map((grade) => t(gradeLabelKey(grade))).join(' / ')
            }
          />
          <ExportOption
            title={t('export.content.label')}
            value={t(`export.content.${activeOptions.contentMode}.short`)}
          />
          <ExportOption
            title={t('export.structure.label')}
            value={
              activeOptions.layout === 'merged'
                ? t('export.layout.merged.short')
                : t('export.layout.byGrade.short')
            }
          />
          <ExportOption title={t('export.bundle.label')} value={t('export.bundle.report')} />
        </div>

        <div className="export-control-block">
          <div className="export-presets__head">
            <SectionLabel label={t('export.presets.label')} />
            {!controlsLocked ? (
              <button
                className="button-ghost button-compact"
                onClick={() => setSavingPreset((open) => !open)}
                type="button"
              >
                {t('export.presets.saveCurrent')}
              </button>
            ) : null}
          </div>
          <div className="export-preset-chips" role="group" aria-label={t('export.presets.label')}>
            {allPresets.map((preset) => {
              const active = matchesExportPreset(preset, {
                grades: activeOptions.grades,
                layout: activeOptions.layout,
                contentMode: activeOptions.contentMode,
                minScore,
                maxScore,
              })
              const label = preset.builtin ? t(preset.name) : preset.name
              return (
                <div className="export-preset-chip" key={preset.id}>
                  <button
                    aria-pressed={active}
                    className={cn('chip', active && 'chip--active')}
                    disabled={controlsLocked}
                    onClick={() => applyPreset(preset)}
                    type="button"
                  >
                    {label}
                  </button>
                  {!preset.builtin && !controlsLocked ? (
                    <button
                      aria-label={t('export.presets.deleteAria', { name: label })}
                      className="export-preset-chip__delete"
                      onClick={() => handleDeleteCustomPreset(preset.id)}
                      type="button"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  ) : null}
                </div>
              )
            })}
          </div>
          {savingPreset && !controlsLocked ? (
            <div className="export-preset-form">
              <input
                aria-label={t('export.presets.namePlaceholder')}
                onChange={(event) => setPresetNameInput(event.target.value)}
                onKeyDown={(event) => {
                  if (event.nativeEvent.isComposing || event.keyCode === 229) return
                  if (event.key === 'Enter') {
                    event.preventDefault()
                    handleSaveCustomPreset()
                  } else if (event.key === 'Escape') {
                    setSavingPreset(false)
                  }
                }}
                placeholder={t('export.presets.namePlaceholder')}
                type="text"
                value={presetNameInput}
              />
              <button
                className="button-ghost button-compact"
                disabled={!presetNameInput.trim() || grades.length === 0}
                onClick={handleSaveCustomPreset}
                type="button"
              >
                {t('export.presets.confirmSave')}
              </button>
            </div>
          ) : null}
        </div>

        <div className="export-control-block">
          <SectionLabel label={t('export.content.label')} />
          <div className="export-layout-grid" role="group" aria-label={t('export.content.label')}>
            {(['files', 'files_xmp', 'xmp_only'] as ExportContentMode[]).map((mode) => (
              <button
                aria-pressed={activeOptions.contentMode === mode}
                className={cn(
                  'export-layout-button',
                  activeOptions.contentMode === mode && 'is-active',
                )}
                disabled={controlsLocked}
                key={mode}
                onClick={() => setContentMode(mode)}
                type="button"
              >
                {mode === 'xmp_only' ? (
                  <PencilLine className="h-4 w-4" />
                ) : (
                  <Download className="h-4 w-4" />
                )}
                <span>
                  <strong>{t(`export.content.${mode}.label`)}</strong>
                  <small>{t(`export.content.${mode}.hint`)}</small>
                </span>
              </button>
            ))}
          </div>
        </div>

        {/* 照片格式多选 —— 按源文件夹里实际存在的格式展示。此前同伴文件是硬编码
            的 include_companions: true,只想导 25 GB 的 JPG 会被强制搭上 56 GB 的
            CR3,预检直接判定磁盘空间不足。 */}
        {formatError ? (
          <div role="alert" className="export-error">
            <p>{t('export.error.formatsFailed')}</p>
            <button
              type="button"
              className="button-ghost"
              disabled={controlsLocked}
              onClick={() => setFormatRetry((value) => value + 1)}
            >
              {t('common.retry')}
            </button>
          </div>
        ) : null}
        {availableFormats === null || availableFormats.length > 0 ? (
          <div className="export-control-block">
            <SectionLabel label={t('export.formats.label')} />
            {availableFormats === null ? (
              <p className="export-hint">{t('export.formats.loading')}</p>
            ) : (
              <>
                <div
                  className="export-format-grid"
                  role="group"
                  aria-label={t('export.formats.label')}
                >
                  {availableFormats.map((stat) => (
                    <label className="export-check export-format" key={stat.ext}>
                      <input
                        checked={activeOptions.formats.includes(stat.ext)}
                        disabled={controlsLocked || activeOptions.contentMode === 'xmp_only'}
                        onChange={() => toggleFormat(stat.ext)}
                        type="checkbox"
                      />
                      <span>
                        <strong>{stat.ext}</strong>
                        <small>
                          {t('export.formats.stat', {
                            count: stat.count,
                            size: formatBytes(stat.bytes),
                          })}
                        </small>
                      </span>
                    </label>
                  ))}
                </div>
                <p className="export-hint">
                  {activeOptions.contentMode === 'xmp_only'
                    ? t('export.formats.xmpOnlyHint')
                    : t('export.formats.hint')}
                </p>
              </>
            )}
          </div>
        ) : null}

        <div className="export-control-block">
          <SectionLabel label={t('export.layout.label')} />
          <div className="export-layout-grid" role="group" aria-label={t('export.layout.label')}>
            <button
              aria-pressed={activeOptions.layout === 'merged'}
              className={cn(
                'export-layout-button',
                activeOptions.layout === 'merged' && 'is-active',
              )}
              disabled={controlsLocked}
              onClick={() => setLayout('merged')}
              type="button"
            >
              <FolderOpen className="h-4 w-4" />
              <span>
                <strong>{t('export.layout.merged.label')}</strong>
                <small>{t('export.layout.merged.hint')}</small>
              </span>
            </button>
            <button
              aria-pressed={activeOptions.layout === 'by_grade'}
              className={cn(
                'export-layout-button',
                activeOptions.layout === 'by_grade' && 'is-active',
              )}
              disabled={controlsLocked}
              onClick={() => setLayout('by_grade')}
              type="button"
            >
              <Trophy className="h-4 w-4" />
              <span>
                <strong>{t('export.layout.byGrade.label')}</strong>
                <small>{t('export.layout.byGrade.hint')}</small>
              </span>
            </button>
          </div>
        </div>

        <fieldset className="export-scope-picker" disabled={controlsLocked}>
          <legend>{t('export.scope.label')}</legend>
          <label>
            <input
              type="radio"
              name={scopeName}
              checked={activeOptions.scope === 'library'}
              onChange={() => setScope('library')}
            />
            {t('export.scope.library')}
          </label>
          {selection ? (
            <label>
              <input
                type="radio"
                name={scopeName}
                checked={activeOptions.scope === 'selection'}
                onChange={() => setScope('selection')}
              />
              {t('export.scope.current', { count: selection.photoIds.length })}
            </label>
          ) : null}
        </fieldset>
        {activeOptions.scope === 'selection' && selection ? (
          <div className="export-scope-summary">
            <p>
              {t('export.scope.selectionSummary', {
                species:
                  selection.labels.join(t('common.listSeparator')) ||
                  t('selection.speciesFilter.all'),
                flight: t(
                  selection.query.only_flying
                    ? 'selection.featureFilters.onlyFlying'
                    : 'export.scope.allPostures',
                ),
                review: t(
                  selection.query.include_review
                    ? 'selection.speciesFilter.includeReview'
                    : 'export.scope.confirmedOnly',
                ),
                grades: selection.query.grades
                  .map((grade) => t(gradeLabelKey(grade)))
                  .join(t('common.listSeparator')),
              })}
            </p>
            {selection.query.max_per_group ? (
              <p data-testid="export-per-group-summary">
                {t('export.scope.perGroupSummary', { count: selection.query.max_per_group })}
              </p>
            ) : null}
            <p>{t('export.scope.selectionHint')}</p>
          </div>
        ) : (
          <>
            <div className="export-control-block">
              <SectionLabel label={t('export.scope.manual')} />
              <div className="export-grade-grid">
                {(['select', 'usable', 'record', 'reject'] as PhotoGrade[]).map((grade) => (
                  <label className="export-check" key={grade}>
                    <input
                      checked={activeOptions.grades.includes(grade)}
                      disabled={controlsLocked}
                      onChange={() => toggleGrade(grade)}
                      type="checkbox"
                    />
                    <span>{t(gradeLabelKey(grade))}</span>
                  </label>
                ))}
              </div>
            </div>

            <div className="export-control-block">
              <SectionLabel label={t('export.scoreRange.label')} />
              <div className="export-range">
                <input
                  aria-invalid={invalidScoreRange}
                  aria-label={t('export.scoreRange.min')}
                  inputMode="decimal"
                  disabled={controlsLocked}
                  max="100"
                  min="0"
                  onChange={(event) => setMinScore(event.target.value)}
                  placeholder={t('export.scoreRange.min')}
                  type="number"
                  value={minScore}
                />
                <span>–</span>
                <input
                  aria-invalid={invalidScoreRange}
                  aria-label={t('export.scoreRange.max')}
                  inputMode="decimal"
                  disabled={controlsLocked}
                  max="100"
                  min="0"
                  onChange={(event) => setMaxScore(event.target.value)}
                  placeholder={t('export.scoreRange.max')}
                  type="number"
                  value={maxScore}
                />
              </div>
              {invalidScoreRange ? (
                <p className="export-error" role="alert">
                  {t('export.error.invalidScoreRange')}
                </p>
              ) : null}
            </div>
          </>
        )}

        <div className="metric-strip">
          <MetricCell
            label={t('selection.metrics.selectPhotos')}
            tone="success"
            value={sourceSummary.gradeCounts.select}
          />
          <MetricCell
            label={t('selection.metrics.usablePhotos')}
            value={sourceSummary.gradeCounts.usable}
          />
          <MetricCell
            label={t('selection.metrics.recordPhotos')}
            tone="warning"
            value={sourceSummary.gradeCounts.record}
          />
          <MetricCell
            label={t('selection.metrics.rejectCount')}
            tone="accent"
            value={sourceSummary.gradeCounts.reject}
          />
        </div>

        {summaryText ? <div className="export-result-count">{summaryText}</div> : null}

        <div className={cn('export-status', `export-status--${statusTone}`)}>
          {running ? <RefreshCw className="h-4 w-4 animate-spin" /> : null}
          {partial ? (
            <TriangleAlert className="h-4 w-4" />
          ) : phase === 'succeeded' ? (
            <Check className="h-4 w-4" />
          ) : null}
          {phase === 'idle' ? <Clock3 className="h-4 w-4" /> : null}
          {phase === 'failed' || phase === 'cancelled' ? <X className="h-4 w-4" /> : null}
          <span>{statusText}</span>
        </div>

        {job && (running || phase === 'cancelled') ? (
          <div className="export-progress">
            <progress
              aria-label={t('export.status.running')}
              className="export-progress__bar"
              max={100}
              value={progressPercent}
            />
            <small>
              {t('export.progress.photos', { processed: job.processed, total: progressTotal })}
              {' · '}
              {t('export.progress.bytes', {
                copied: formatBytes(job.copied_bytes),
                total: formatBytes(job.total_bytes),
              })}
            </small>
            {job.current_file ? (
              <small title={job.current_file}>
                {t('export.progress.current', { name: job.current_file })}
              </small>
            ) : null}
          </div>
        ) : null}

        {result && counts ? (
          <div className="export-output">
            <small>{t('export.result.output')}</small>
            <p title={result.output_dir}>{result.output_dir}</p>
            <small>
              {counts.main === counts.completed
                ? t('export.result.stats', { ...counts, exported: counts.main })
                : t('export.result.fileStats', counts)}
            </small>
            {phase === 'cancelled' ? <small>{t('export.result.cancelledHint')}</small> : null}
          </div>
        ) : null}
        {error ? (
          <p role="alert" className="export-error">
            {error}
          </p>
        ) : null}

        {controlsLocked && !running ? (
          <div className="export-completion-actions">
            {result ? (
              <button className="button-ghost" onClick={openExportOutput} type="button">
                <FolderOpen className="h-4 w-4" />
                {t('export.result.openFolder')}
              </button>
            ) : null}
            <button className="button-ghost" onClick={resetExport} type="button">
              <RefreshCw className="h-4 w-4" />
              {t('export.result.reset')}
            </button>
          </div>
        ) : null}

        <div className="action-row">
          {running ? (
            <button
              className="button-primary"
              disabled={cancelRequested}
              onClick={cancelExport}
              type="button"
            >
              <X className="h-4 w-4" />
              {cancelRequested ? t('export.cancelling') : t('export.cancel')}
            </button>
          ) : (
            <button
              className="button-primary"
              disabled={!canStart}
              onClick={startExport}
              type="button"
            >
              <Download className="h-4 w-4" />
              {t('export.confirm')}
            </button>
          )}
          <button className="button-ghost" onClick={() => setCollapsed(true)} type="button">
            {t('common.collapse')}
          </button>
        </div>
      </div>
    </aside>
  )
}
