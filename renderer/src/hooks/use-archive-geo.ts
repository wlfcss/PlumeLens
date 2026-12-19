/**
 * 羽迹三级地图数据 hooks。
 * 后端已经把 reverse_geocoding 持久化到 photos 表,这些 endpoint 都是 SQL 聚合,
 * 响应快(~10ms)。一级数据启动后立即可用,二/三级按用户钻取按需 fetch。
 */
import { useQuery, useQueryClient, type QueryFilters } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'

import { api, type GeoSummary } from '@/lib/api-client'

/**
 * Summary 永远开 5s 轮询太浪费 — backfill 一旦完成(pending=0)就停掉。新照片入
 * 库时 location_backfill 会重新创 pending,届时下一次手动 trigger 或 useGeoSummary
 * 重新挂载会 reset 轮询。
 */
export function useGeoSummary() {
  const client = useQueryClient()
  const summary = useQuery<GeoSummary>({
    queryKey: ['archive', 'geo', 'summary'],
    queryFn: () => api.geoSummary(),
    networkMode: 'always',
    // 数据未拿到(冷启失败 / 首次请求中) → 持续 5s 轮询直到拿到。
    // backfill 进行中(data.pending > 0) → 继续 5s 轮询。
    // 已完成(data 存在且 pending=0) → 停轮询(false)。
    // 如果直接用 `query.state.data?.pending ?? 0` 推 0,query fail 后 data 永远
    // undefined → refetchInterval=false → 永久不重试,只能靠 App 层 invalidate 救。
    refetchInterval: (query) => {
      const data = query.state.data
      if (!data) return 5_000
      return data.pending > 0 ? 5_000 : false
    },
    staleTime: 0,
  })
  const previous = useRef<GeoSummary | undefined>(undefined)
  useEffect(() => {
    const current = summary.data
    if (!current || !summary.isFetchedAfterMount) return
    const before = previous.current
    previous.current = current
    // The very first summary can already see a completed backfill while a
    // parallel map read still holds an older snapshot. Refresh once on arrival
    // at zero, including a cold start, without refetching the summary itself.
    if (
      (current.pending === 0 && before?.pending !== 0) ||
      (before && before.resolved !== current.resolved)
    ) {
      const levels: QueryFilters = {
        queryKey: ['archive', 'geo'],
        predicate: (query) => query.queryKey[2] !== 'summary',
      }
      // Invalidation alone shares an in-flight first fetch when the cache is empty.
      // Cancel it before the final refresh so a pre-completion snapshot cannot win.
      if (current.pending === 0) {
        void client.cancelQueries(levels).then(() => client.invalidateQueries(levels))
      } else {
        void client.invalidateQueries(levels)
      }
    }
  }, [client, summary.data, summary.isFetchedAfterMount])
  return summary
}

/**
 * Provinces 需要在 backfill 期间持续拉(数据还在增长),完成后停止。
 * 入参 pending 由调用方(羽迹页)从 useGeoSummary().data.pending 传进来 — hook 间不
 * 直接耦合,避免做反向 query 订阅。pending 未知时按 backfill 中处理(保守)。
 */
export function useGeoProvinces(pending?: number) {
  const isBackfilling = pending === undefined || pending > 0
  return useQuery({
    queryKey: ['archive', 'geo', 'provinces'],
    queryFn: () => api.geoProvinces(),
    networkMode: 'always',
    // backfill 中 10s 拉一次,完成后停轮询(SSE / window focus 触发刷新即可)
    refetchInterval: isBackfilling ? 10_000 : false,
    refetchOnWindowFocus: true,
    staleTime: isBackfilling ? 5_000 : 60_000,
  })
}

export function useGeoCities(province: string | null) {
  return useQuery({
    queryKey: ['archive', 'geo', 'cities', province],
    queryFn: () => api.geoCities(province!),
    networkMode: 'always',
    enabled: !!province,
    staleTime: 30_000,
  })
}

export function useGeoSpots(province: string | null, city: string | null) {
  return useQuery({
    queryKey: ['archive', 'geo', 'spots', province, city],
    queryFn: () => api.geoSpots(province!, city!),
    networkMode: 'always',
    enabled: !!province && !!city,
    staleTime: 30_000,
  })
}
