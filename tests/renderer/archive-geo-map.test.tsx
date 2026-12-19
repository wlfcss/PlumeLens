import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import '@/i18n'
import { ArchiveGeoMap } from '@/components/archive-geo-map'
import { api } from '@/lib/api-client'

const chart = vi.hoisted(() => ({
  setOption: vi.fn(),
  on: vi.fn(),
  off: vi.fn(),
  dispose: vi.fn(),
}))
vi.mock('echarts/core', () => ({ use: vi.fn(), registerMap: vi.fn(), init: () => chart }))

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

async function openJiangsu(names: string[]) {
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      disconnect() {}
    },
  )
  vi.spyOn(api, 'geoSummary').mockResolvedValue({
    total_with_gps: names.length,
    resolved: names.length,
    pending: 0,
    unresolved_count: 0,
    photos_without_gps: 0,
  })
  vi.spyOn(api, 'geoProvinces').mockResolvedValue([
    { province: '江苏省', photo_count: names.length, species_count: 1 },
  ])
  vi.spyOn(api, 'geoCities').mockResolvedValue(
    names.map((city) => ({ city, photo_count: 1, species_count: 1 })),
  )
  const spots = vi.spyOn(api, 'geoSpots').mockResolvedValue([])
  const client = new QueryClient({ defaultOptions: { queries: { gcTime: 0, retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <ArchiveGeoMap />
    </QueryClientProvider>,
  )
  fireEvent.click(await screen.findByRole('button', { name: /江苏省/ }))
  await waitFor(() =>
    expect(document.querySelectorAll('.archive-geo__rank-item')).toHaveLength(names.length),
  )
  const series = chart.setOption.mock.lastCall?.[0].series[0]
  expect(series.name).toBe('cities')
  return { spots, data: series.data, click: chart.on.mock.lastCall?.[1] }
}

it('binds a unique GeoNames city to its Jiangsu boundary and queries its original key', async () => {
  const { spots, data, click } = await openJiangsu([
    'Yancheng Shi',
    'Xuzhou',
    'Huai’an Shi',
    '未知区域',
  ])
  expect(data).toEqual([
    { name: '盐城市', value: 1 },
    { name: '徐州市', value: 1 },
    { name: '淮安市', value: 1 },
  ])
  expect(screen.getByText('照片 4')).toBeInTheDocument()
  act(() => click({ name: '盐城市' }))
  await waitFor(() => expect(spots).toHaveBeenCalledWith('江苏省', 'Yancheng Shi'))
  expect(screen.getByRole('button', { name: '盐城市' })).toBeDisabled()
})

it('keeps unknown areas reachable below the first eight entries', async () => {
  const { spots } = await openJiangsu([
    '南京市',
    '苏州市',
    '无锡市',
    '徐州市',
    '扬州市',
    '镇江市',
    '常州市',
    '盐城市',
    '未知区域',
  ])
  fireEvent.click(screen.getByRole('button', { name: /未知区域/ }))
  await waitFor(() => expect(spots).toHaveBeenCalledWith('江苏省', '未知区域'))
})

it('prefers exact names and leaves competing aliases independently accessible', async () => {
  const { spots, data, click } = await openJiangsu([
    '盐城市',
    'Yancheng Shi',
    'Xuzhou',
    'Xuzhou Shi',
  ])
  expect(data).toEqual([{ name: '盐城市', value: 1 }])
  act(() => click({ name: '徐州市' }))
  expect(spots).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: /Yancheng Shi/ }))
  await waitFor(() => expect(spots).toHaveBeenCalledWith('江苏省', 'Yancheng Shi'))
})
