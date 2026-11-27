/**
 * 鸟种保护级别与稀有度分级解析 — 统一驱动：
 *   1. 选片页成就清单「新增鸟种」的 RPG 四级稀有度视觉（一级金 / 二级紫 / 近危蓝 / 常规白）与排序；
 *   2. 鸟种资料弹窗（SpeciesInfoPopover）中的明确分级徽章展示。
 *
 * 分类逻辑复用 archive-collection.ts 的 speciesCollectionGroupId，保证选片页与羽迹物种墙口径一致。
 */

import { speciesCollectionGroupId } from '@/lib/archive-collection'
import { getSpeciesWiki, resolveSpeciesCanonicalSci } from '@/lib/species-wiki'

export type SpeciesRarityTier = 'gold' | 'purple' | 'blue' | 'white'

export type SpeciesProtectionGroup =
  | 'protected1'
  | 'protected2'
  | 'threatened'
  | 'regular'
  | 'modelExtra'

export type SpeciesRarityIdentity = {
  canonicalSci?: string | null
  englishName?: string | null
  latinName?: string | null
  name?: string | null
}

export type ResolvedSpeciesRarity = {
  canonicalSci: string | null
  group: SpeciesProtectionGroup
  iucn: string | null
  protectLevel: string | null
  rank: number
  tier: SpeciesRarityTier
}

const RARITY_BY_GROUP: Record<
  SpeciesProtectionGroup,
  { rank: number; tier: SpeciesRarityTier }
> = {
  protected1: { rank: 0, tier: 'gold' },
  protected2: { rank: 1, tier: 'purple' },
  threatened: { rank: 2, tier: 'blue' },
  regular: { rank: 3, tier: 'white' },
  modelExtra: { rank: 4, tier: 'white' },
}

export function resolveSpeciesRarity(identity: SpeciesRarityIdentity): ResolvedSpeciesRarity {
  const canonicalSci =
    resolveSpeciesCanonicalSci(identity.canonicalSci) ??
    resolveSpeciesCanonicalSci(identity.latinName) ??
    resolveSpeciesCanonicalSci(identity.name) ??
    resolveSpeciesCanonicalSci(identity.englishName)
  const wiki = canonicalSci ? getSpeciesWiki(canonicalSci) : undefined

  const group: SpeciesProtectionGroup = wiki
    ? speciesCollectionGroupId({
        protectLevel: wiki.protect_level,
        iucn: wiki.iucn,
        inChinaV12: wiki.in_china_v12,
      })
    : 'regular'

  const { rank, tier } = RARITY_BY_GROUP[group]
  return {
    canonicalSci: canonicalSci ?? null,
    group,
    iucn: wiki?.iucn ?? null,
    protectLevel: wiki?.protect_level ?? null,
    rank,
    tier,
  }
}

export function speciesProtectionLabelKey(group: SpeciesProtectionGroup) {
  return `speciesDetail.tiers.${group}` as const
}

export function speciesRarityBadgeKey(group: SpeciesProtectionGroup) {
  return `selection.report.rarityBadge.${group}` as const
}
