import React from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import i18n from '@/i18n'
import type { EngineSseBridgeEvent } from '@/env'
import { ExportDrawer, type ExportSourceSnapshot } from '@/components/export-drawer'
import { api, type ExportJobSnapshot } from '@/lib/api-client'
import { createInitialWorkspace } from '@/lib/workspace-fixtures'
import { buildFolderSummary } from '@/lib/workspace-projection'

const originalBridge = Object.getOwnPropertyDescriptor(window, 'plumelens')
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  if (originalBridge) Object.defineProperty(window, 'plumelens', originalBridge)
  else Reflect.deleteProperty(window, 'plumelens')
})

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => {
    resolve = done
  })
  return { promise, resolve }
}

function failed(jobId: string, libraryId: string): ExportJobSnapshot {
  return {
    job_id: jobId,
    library_id: libraryId,
    status: 'failed',
    total: 1,
    processed: 1,
    exported: 0,
    companions: 0,
    xmp: 0,
    missing: 0,
    failed: 1,
    total_bytes: 100,
    copied_bytes: 0,
    current_file: null,
    output_dir: null,
    result: null,
    error: { code: 'internal_error' },
  }
}

async function startDrawer(total: number, language = 'zh-CN') {
  const workspace = createInitialWorkspace()
  const folder = workspace.folders[0]
  const photos = workspace.photos.filter((photo) => photo.folderId === folder.id)
  const source: ExportSourceSnapshot = { folder, photos, summary: buildFolderSummary(photos) }
  const callbacks = new Map<string, (event: EngineSseBridgeEvent) => void>()
  const unsubscribes = new Map<string, ReturnType<typeof vi.fn>>()
  Object.defineProperty(window, 'plumelens', {
    configurable: true,
    value: {
      selectExportDirectory: async () => '/tmp/plumelens-export-test',
      engineSseSubscribe: (path: string, callback: (event: EngineSseBridgeEvent) => void) => {
        callbacks.set(path, callback)
        const unsubscribe = vi.fn()
        unsubscribes.set(path, unsubscribe)
        return unsubscribe
      },
    },
  })
  vi.spyOn(api, 'exportFormats').mockResolvedValue({
    formats: [{ ext: 'ORF', count: photos.length, bytes: 100, is_raw: true }],
  })
  const start = vi
    .spyOn(api, 'exportLibrary')
    .mockResolvedValueOnce({ job_id: 'A', library_id: folder.id, total, total_bytes: 100 })
    .mockResolvedValueOnce({ job_id: 'B', library_id: folder.id, total: 1, total_bytes: 100 })
  const t = i18n.getFixedT(language)
  render(<ExportDrawer source={source} onClose={() => undefined} t={t} />)
  fireEvent.click(screen.getByRole('button', { name: t('export.target.choose') }))
  const confirm = screen.getByRole('button', { name: t('export.confirm') })
  await waitFor(() => expect(confirm).toBeEnabled())
  fireEvent.click(confirm)
  await waitFor(() => expect(callbacks.has('/export/jobs/A/events')).toBe(true))
  return { callbacks, unsubscribes, start, folder }
}

async function finishExport(
  overrides: Partial<ExportJobSnapshot>,
  { language = 'zh-CN', legacy = false } = {},
) {
  const total = overrides.total ?? 3
  const { callbacks, folder } = await startDrawer(total, language)
  const job = {
    ...failed('A', folder.id),
    status: 'succeeded',
    error: null,
    failed: 0,
    total,
    processed: total,
    output_dir: '/tmp/plumelens-export-test/result',
    ...overrides,
  }
  const result = {
    library_id: folder.id,
    output_dir: job.output_dir,
    selected_count: legacy ? undefined : total,
    skipped_missing: legacy ? undefined : job.missing,
    exported_count: job.exported,
    companion_count: job.companions,
    xmp_count: legacy ? undefined : job.xmp,
    failed_count: job.failed,
    manifest: { json: null, csv: null },
  }
  act(() =>
    callbacks.get('/export/jobs/A/events')!({
      type: 'message',
      event: 'message',
      data: JSON.stringify({ ...job, result }),
    }),
  )
}

it('shows completed and missing photos in both views without counting related files twice', async () => {
  await finishExport({ exported: 2, companions: 2, xmp: 2, missing: 1 })
  const checkSummary = () => {
    expect(screen.getByText('部分源文件缺失')).toBeVisible()
    expect(screen.getByText('已完成 2 张 · 缺失 1 张')).toBeVisible()
    expect(screen.queryByText(/当前范围将导出|导出完成/)).toBeNull()
  }
  checkSummary()
  fireEvent.click(screen.getByRole('button', { name: '展开' }))
  checkSummary()
})

it('reports all sources missing as a localized failure even after collapsing', async () => {
  await finishExport({ status: 'failed', missing: 3, error: { code: 'all_sources_missing' } })
  expect(screen.getByRole('alert')).toHaveTextContent('所有选中照片都缺少源文件或同伴文件')
  expect(screen.getByText('已完成 0 张 · 缺失 3 张')).toBeVisible()
  fireEvent.click(screen.getByLabelText('收起'))
  expect(screen.getByText('导出失败')).toBeVisible()
  expect(screen.getByText('已完成 0 张 · 缺失 3 张')).toBeVisible()
})

it('excludes unprocessed photos from the completed count after cancellation', async () => {
  await finishExport({ status: 'cancelled', processed: 2, exported: 1, missing: 1 })
  expect(screen.getByText('已取消')).toBeVisible()
  expect(screen.getByText('已完成 1 张 · 缺失 1 张')).toBeVisible()
})

it('recognizes an older successful snapshot where every source was missing', async () => {
  await finishExport({ missing: 3 }, { legacy: true })
  expect(screen.getByText('导出失败')).toBeVisible()
  expect(screen.getByText('已完成 0 张 · 缺失 3 张')).toBeVisible()
  expect(screen.getByRole('alert')).toHaveTextContent('所有选中照片都缺少源文件或同伴文件')
})

it.each([
  { mode: 'RAW', companions: 3, xmp: 0 },
  { mode: 'XMP', companions: 0, xmp: 3 },
])('counts $mode-only deliveries without a main file', async ({ companions, xmp }) => {
  await finishExport({ companions, xmp })
  expect(screen.getByText('导出完成')).toBeVisible()
  expect(screen.getByText('已完成 3 张')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '展开' }))
  expect(screen.getByText('已完成 3 张')).toBeVisible()
  expect(screen.queryByText(/已导出 0 张/)).toBeNull()
  expect(
    screen.getByText(
      `主文件 0 个，同伴文件 ${companions} 个，写入 ${xmp} 条 XMP 元数据，失败 0 张`,
    ),
  ).toBeVisible()
})

it('uses job counters in English when older result fields are absent', async () => {
  await finishExport({ xmp: 1, missing: 2 }, { language: 'en', legacy: true })
  expect(screen.getByText('Some source files are missing')).toBeVisible()
  expect(screen.getByText('1 completed · 2 missing')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: i18n.getFixedT('en')('common.expand') }))
  expect(screen.getByText('1 completed · 2 missing')).toBeVisible()
  expect(screen.getByText(/XMP metadata writes 1/)).toBeVisible()
})

it('keeps the original statistics for a regular export', async () => {
  await finishExport({ total: 2, exported: 2, xmp: 2 })
  expect(screen.getByText('导出完成')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '展开' }))
  expect(
    screen.getByText('已导出 2 张，附带 0 个同伴文件，写入 2 条 XMP 元数据，失败 0 张'),
  ).toBeVisible()
})

it('ignores a previous export recovery snapshot that arrives after a new job starts', async () => {
  const lateRecovery = deferred<ExportJobSnapshot>()
  // A terminal event can arrive while the recovery snapshot is still on the wire.
  const recover = vi.spyOn(api, 'exportJobSnapshot').mockReturnValue(lateRecovery.promise)
  const { callbacks, unsubscribes, start, folder } = await startDrawer(1)
  act(() => callbacks.get('/export/jobs/A/events')!({ type: 'error', message: 'connection lost' }))
  expect(recover).toHaveBeenCalledOnce()
  const finalFrame = {
    type: 'message',
    event: 'message',
    data: JSON.stringify(failed('A', folder.id)),
  } as const
  act(() => callbacks.get('/export/jobs/A/events')!(finalFrame))
  act(() =>
    callbacks.get('/export/jobs/A/events')!({
      ...finalFrame,
      data: JSON.stringify({ ...failed('A', folder.id), status: 'running' }),
    }),
  )
  fireEvent.click(await screen.findByRole('button', { name: '新建导出' }))
  fireEvent.click(screen.getByRole('button', { name: '开始导出' }))
  await waitFor(() => expect(callbacks.has('/export/jobs/B/events')).toBe(true))
  expect(start).toHaveBeenCalledTimes(2)
  await act(async () => lateRecovery.resolve(failed('A', folder.id)))
  expect(unsubscribes.get('/export/jobs/B/events')).not.toHaveBeenCalled()
  expect(screen.getByText('正在导出')).toBeVisible()
})
