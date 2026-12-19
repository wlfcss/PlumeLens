/**
 * E2E: 选片页 decision 切换行为 + 物种百科面板渲染。
 *
 * 后端 /library + /decisions 全 mock，保证测试只聚焦前端 UX 行为。
 */
import { expect, test, type Page, type Route } from '@playwright/test'

interface DecisionRecord {
  photo_id: string
  decision: 'select' | 'usable' | 'record' | 'reject' | null
}

interface TestPhotoFixture {
  id: string
  file_name: string
  species: string
  latin: string
  grade: 'select' | 'usable' | 'record' | 'reject'
  score: number
  analysisStatus?: 'done' | 'failed'
  birdCount?: number
  bbox?: { x1: number; y1: number; x2: number; y2: number; confidence: number }
  posture?: 'flying' | 'perched' | 'unknown'
  sceneId?: number
  shotAt?: string
}

const TEST_LIB = {
  id: 'lib-test',
  display_name: '测试库',
  parent_path: '/tmp',
  root_path: '/tmp/lib-test',
  status: 'ready',
  total_count: 4,
  analyzed_count: 4,
  recursive: true,
  last_opened_at: '2026-04-23T07:00:00+00:00',
  last_scanned_at: '2026-04-23T07:00:00+00:00',
  last_analyzed_at: '2026-04-23T07:00:00+00:00',
}

const TEST_LIB_2 = {
  id: 'lib-other',
  display_name: '备用库',
  parent_path: '/tmp',
  root_path: '/tmp/lib-other',
  status: 'ready',
  total_count: 1,
  analyzed_count: 1,
  recursive: true,
  last_opened_at: '2026-04-22T07:00:00+00:00',
  last_scanned_at: '2026-04-22T07:00:00+00:00',
  last_analyzed_at: '2026-04-22T07:00:00+00:00',
}

const TEST_PHOTOS: TestPhotoFixture[] = [
  {
    id: 'p1',
    file_name: 'IMG_0001.JPG',
    species: '须浮鸥',
    latin: 'Chlidonias hybrida',
    grade: 'select',
    score: 0.91,
  },
  {
    id: 'p2',
    file_name: 'IMG_0002.JPG',
    species: '翠鸟',
    latin: 'Alcedo atthis',
    grade: 'usable',
    score: 0.72,
  },
  {
    id: 'p3',
    file_name: 'IMG_0003.JPG',
    species: '池鹭',
    latin: 'Ardeola bacchus',
    grade: 'record',
    score: 0.45,
  },
  {
    id: 'p4',
    file_name: 'IMG_0004.JPG',
    species: '白鹭',
    latin: 'Egretta garzetta',
    grade: 'reject',
    score: 0.2,
  },
]

const TEST_PHOTOS_OTHER: TestPhotoFixture[] = [
  {
    id: 'q1',
    file_name: 'OTHER_0001.JPG',
    species: '红嘴蓝鹊',
    latin: 'Urocissa erythroryncha',
    grade: 'select',
    score: 0.88,
  },
]

const TEST_STACK_PHOTOS: TestPhotoFixture[] = [
  {
    id: 's1',
    file_name: 'STACK_0001.JPG',
    species: '印度寿带',
    latin: 'Terpsiphone paradisi',
    grade: 'record',
    score: 0.567,
    bbox: { x1: 1700, y1: 800, x2: 2200, y2: 2200, confidence: 0.93 },
  },
  {
    id: 's2',
    file_name: 'STACK_0002.JPG',
    species: '印度寿带',
    latin: 'Terpsiphone paradisi',
    grade: 'record',
    score: 0.577,
    bbox: { x1: 1710, y1: 800, x2: 2210, y2: 2200, confidence: 0.93 },
  },
  {
    id: 's3',
    file_name: 'STACK_0003.JPG',
    species: '白鹭',
    latin: 'Egretta garzetta',
    grade: 'usable',
    score: 0.681,
    bbox: { x1: 2700, y1: 780, x2: 3220, y2: 2180, confidence: 0.91 },
  },
  {
    id: 's4',
    file_name: 'STACK_0004.JPG',
    species: '白鹭',
    latin: 'Egretta garzetta',
    grade: 'usable',
    score: 0.693,
    bbox: { x1: 2710, y1: 780, x2: 3230, y2: 2180, confidence: 0.91 },
  },
]

const TEST_BURST_RANKING_PHOTOS: TestPhotoFixture[] = [
  {
    id: 'br-1',
    file_name: 'TIE_0001.JPG',
    species: '白鹭',
    latin: 'Egretta garzetta',
    grade: 'usable',
    score: 0.75,
    posture: 'perched',
    bbox: { x1: 1700, y1: 800, x2: 2200, y2: 2200, confidence: 0.94 },
  },
  {
    id: 'br-2',
    file_name: 'TIE_0002.JPG',
    species: '白鹭',
    latin: 'Egretta garzetta',
    grade: 'usable',
    score: 0.75,
    posture: 'flying',
    bbox: { x1: 1710, y1: 800, x2: 2210, y2: 2200, confidence: 0.94 },
  },
  {
    id: 'br-3',
    file_name: 'TIE_0003.JPG',
    species: '白鹭',
    latin: 'Egretta garzetta',
    grade: 'select',
    score: 0.88,
    posture: 'perched',
    bbox: { x1: 1720, y1: 800, x2: 2220, y2: 2200, confidence: 0.95 },
  },
  {
    id: 'br-4',
    file_name: 'TIE_0004.JPG',
    species: '白鹭',
    latin: 'Egretta garzetta',
    grade: 'usable',
    score: 0.75,
    posture: 'flying',
    bbox: { x1: 1730, y1: 800, x2: 2230, y2: 2200, confidence: 0.94 },
  },
]

const TEST_SINGLE_BURST_PHOTOS: TestPhotoFixture[] = Array.from({ length: 12 }, (_, idx) => ({
  id: `burst-${idx + 1}`,
  file_name: `5Y3A${String(8091 + idx)}.JPG`,
  species: '东亚石䳭',
  latin: 'Saxicola stejnegeri',
  grade: idx % 4 === 0 ? 'select' : 'usable',
  score: Math.max(0.61, 0.772 - idx * 0.014),
}))

const TEST_DRIFT_STACK_PHOTOS: TestPhotoFixture[] = Array.from({ length: 6 }, (_, idx) => ({
  id: `drift-${idx + 1}`,
  file_name: `DRIFT_${String(idx + 1).padStart(4, '0')}.JPG`,
  species: idx === 3 ? '寿带' : '印度寿带',
  latin: idx === 3 ? 'Terpsiphone incei' : 'Terpsiphone paradisi',
  grade: idx === 0 ? 'select' : 'usable',
  score: Math.max(0.65, 0.754 - idx * 0.008),
  bbox: {
    x1: 900 + idx * 290,
    y1: 800,
    x2: 1400 + idx * 290,
    y2: 2200,
    confidence: 0.93,
  },
}))

const TEST_MANY_GROUP_PHOTOS: TestPhotoFixture[] = Array.from({ length: 64 }, (_, idx) => {
  const grade = (['select', 'usable', 'record', 'reject'] as const)[idx % 4]
  const species = (['白鹭', '东亚石䳭', '印度寿带'] as const)[idx % 3]
  const latin =
    species === '白鹭'
      ? 'Egretta garzetta'
      : species === '东亚石䳭'
        ? 'Saxicola stejnegeri'
        : 'Terpsiphone paradisi'

  return {
    id: `many-${idx + 1}`,
    file_name: `MANY_${String(idx + 1).padStart(4, '0')}.JPG`,
    species,
    latin,
    grade,
    score: Math.max(0.42, 0.88 - idx * 0.006),
    posture: idx % 5 === 0 ? 'flying' : 'perched',
  }
})

function makeRealisticScene(
  sceneId: number,
  count: number,
  hhmm: string,
  startFileNo: number,
): TestPhotoFixture[] {
  const [hour, minute] = hhmm.split(':').map(Number)
  return Array.from({ length: count }, (_, idx) => {
    const drift = Math.min(idx, 8) * 6
    const grade = idx % 11 === 4 ? 'usable' : idx % 13 === 6 ? 'record' : 'select'
    return {
      id: `real-${sceneId}-${idx + 1}`,
      file_name: `5Y3A${String(startFileNo + idx).padStart(4, '0')}.JPG`,
      species: '纯色山鹪莺',
      latin: 'Prinia inornata',
      grade,
      score: Math.max(0.55, 0.792 - idx * 0.004),
      sceneId,
      shotAt: `2026-05-10T${String(hour).padStart(2, '0')}:${String(minute).padStart(2, '0')}:${String(idx).padStart(2, '0')}+08:00`,
      bbox: {
        x1: 1800 + drift,
        y1: 760,
        x2: 2320 + drift,
        y2: 2160,
        confidence: 0.93,
      },
      posture: idx % 17 === 0 ? 'flying' : 'perched',
    }
  })
}

const TEST_REALISTIC_STACK_PHOTOS: TestPhotoFixture[] = [
  ...makeRealisticScene(22, 31, '10:21', 1508),
  ...makeRealisticScene(21, 5, '10:21', 1503),
  ...makeRealisticScene(20, 12, '10:20', 1491),
  ...makeRealisticScene(19, 9, '10:19', 1482),
  ...makeRealisticScene(18, 18, '10:18', 1464),
  ...makeRealisticScene(17, 7, '10:17', 1457),
  ...makeRealisticScene(16, 14, '10:16', 1443),
  ...makeRealisticScene(15, 21, '10:15', 1422),
  ...makeRealisticScene(14, 6, '10:14', 1416),
  ...makeRealisticScene(13, 16, '10:13', 1400),
  ...makeRealisticScene(12, 11, '10:12', 1389),
  ...makeRealisticScene(11, 20, '10:11', 1369),
]

function makePose(posture: 'flying' | 'perched' | 'unknown') {
  const flying = posture === 'flying'
  return {
    bill: { x: 1920, y: 1180, confidence: 0.9 },
    crown: { x: 1900, y: 1100, confidence: 0.88 },
    nape: { x: 1840, y: 1160, confidence: 0.86 },
    left_eye: { x: 1910, y: 1140, confidence: 0.82 },
    right_eye: { x: 1960, y: 1145, confidence: flying ? 0.78 : 0.36 },
    belly: { x: 1990, y: 1540, confidence: 0.82 },
    breast: { x: 1960, y: 1420, confidence: 0.84 },
    back: { x: 1860, y: 1460, confidence: 0.8 },
    tail: { x: 1760, y: 1800, confidence: flying ? 0.64 : 0.52 },
    left_wing: { x: 1690, y: 1360, confidence: flying ? 0.8 : 0.22 },
    right_wing: { x: 2240, y: 1370, confidence: flying ? 0.82 : 0.24 },
    head_visible: true,
    eye_visible: true,
    body_visible: true,
    tail_visible: true,
    wings_visible: flying,
    view_angle: flying ? 'side' : 'frontal',
    facing: flying ? 'right' : 'unknown',
    posture,
    posture_confidence: flying ? 0.86 : 0.08,
    posture_method: 'classifier',
  }
}

const EXPORT_JOB_ID = 'job-e2e'
const EXPORT_OUTPUT_DIR = '/tmp/plumelens-export/lib-test-20260505-120000'

/** 导出 job 的终态快照 —— SSE 末帧与 GET /export/jobs/{id} 都用它。 */
function exportTerminalSnapshot(): Record<string, unknown> {
  return {
    job_id: EXPORT_JOB_ID,
    library_id: 'lib-test',
    status: 'succeeded',
    total: 2,
    processed: 2,
    exported: 2,
    companions: 0,
    xmp: 2,
    missing: 0,
    failed: 0,
    total_bytes: 2048,
    copied_bytes: 2048,
    current_file: null,
    output_dir: EXPORT_OUTPUT_DIR,
    result: {
      library_id: 'lib-test',
      output_dir: EXPORT_OUTPUT_DIR,
      selected_count: 2,
      exported_count: 2,
      companion_count: 0,
      xmp_count: 2,
      skipped_missing: 0,
      failed_count: 0,
      manifest: {
        json: `${EXPORT_OUTPUT_DIR}/鉴翎导出报告.json`,
        csv: `${EXPORT_OUTPUT_DIR}/鉴翎导出清单.csv`,
      },
    },
    error: null,
  }
}

/** 一个 running 帧 + 一个终态帧,模拟真实进度流。 */
function exportSseBody(): string {
  const running = {
    ...exportTerminalSnapshot(),
    status: 'running',
    processed: 1,
    exported: 1,
    copied_bytes: 1024,
    current_file: 'IMG_0001.JPG',
    output_dir: null,
    result: null,
  }
  return `data: ${JSON.stringify(running)}\n\ndata: ${JSON.stringify(exportTerminalSnapshot())}\n\n`
}

async function mockBackend(
  page: Page,
  options: {
    burstRankingCases?: boolean
    driftingStack?: boolean
    includeFailed?: boolean
    manyGroups?: boolean
    realisticStacks?: boolean
    singleBurstScene?: boolean
    stackedBursts?: boolean
  } = {},
): Promise<void> {
  const primaryPhotosBase = options.realisticStacks
    ? TEST_REALISTIC_STACK_PHOTOS
    : options.manyGroups
      ? TEST_MANY_GROUP_PHOTOS
      : options.driftingStack
        ? TEST_DRIFT_STACK_PHOTOS
        : options.singleBurstScene
          ? TEST_SINGLE_BURST_PHOTOS
          : options.burstRankingCases
            ? TEST_BURST_RANKING_PHOTOS
            : options.stackedBursts
              ? TEST_STACK_PHOTOS
              : TEST_PHOTOS
  const failedPhoto: TestPhotoFixture = {
    id: 'failed-1',
    file_name: 'BROKEN_0005.JPG',
    species: '未识别',
    latin: 'Unknown',
    grade: 'reject',
    score: 0,
    analysisStatus: 'failed',
    birdCount: 0,
  }
  const primaryPhotos: TestPhotoFixture[] = options.includeFailed
    ? [...primaryPhotosBase, failedPhoto]
    : primaryPhotosBase
  const decisionStore: DecisionRecord[] = []
  const reviewRows = new Map<string, { library_id: string; photo: unknown }>()
  const speciesOverrides = new Map<
    string,
    { canonical_sci: string | null; canonical_zh: string | null; canonical_en: string | null }
  >()
  let libraryState = {
    ...TEST_LIB,
    analyzed_count: primaryPhotos.length,
    total_count: primaryPhotos.length,
  }
  let libraryState2 = { ...TEST_LIB_2 }

  await page.addInitScript(() => {
    const openedFinderPaths: string[] = []
    const openedExternalUrls: string[] = []
    ;(window as unknown as { __openedFinderPaths: string[] }).__openedFinderPaths =
      openedFinderPaths
    ;(window as unknown as { __openedExternalUrls: string[] }).__openedExternalUrls =
      openedExternalUrls
    ;(window as unknown as { plumelens: Record<string, unknown> }).plumelens = {
      getBackendUrl: async () => 'http://127.0.0.1:8000',
      // playwright e2e 走 vite-served renderer,无 preload engineRequest;
      // api-client 自动走 fallback fetch,本测试不验证 preload 内部。
      getAppVersion: async () => '0.1.0',
      checkForUpdates: async () => ({
        ok: true,
        currentVersion: '0.1.0',
        latestVersion: '0.1.0',
        hasUpdate: false,
        releaseUrl: 'https://github.com/wlfcss/PlumeLens/releases/tag/v0.1.0',
        releaseName: 'v0.1.0',
        publishedAt: '2026-04-01T00:00:00Z',
      }),
      openFolder: async () => null,
      selectExportDirectory: async () => '/tmp/plumelens-export',
      openLogsDir: async () => '',
      openPathInFinder: async (path: string) => {
        openedFinderPaths.push(path)
        return { ok: true }
      },
      openExternalUrl: async (url: string) => {
        openedExternalUrls.push(url)
        return { ok: true }
      },
      onBackendReady: () => {},
      onBackendError: () => {},
      onEngineStatus: (callback: (payload: { kind: 'ready'; url: string }) => void) => {
        window.setTimeout(() => callback({ kind: 'ready', url: 'http://127.0.0.1:8000' }), 0)
        return () => {}
      },
      listEditors: async () => ({ topaz: null, photoshop: null }),
      openInEditor: async () => ({ ok: false, reason: 'not_installed' }),
      getUserSettings: async () => ({}),
      saveUserSettings: async (partial: Record<string, unknown>) => ({
        ok: true,
        settings: partial,
      }),
      restartEngine: async () => true,
    }
  })
  await page.route('**/health', (route: Route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        status: 'ok',
        version: '0.1.0',
        pipeline: {
          ready: true,
          version: 'v1-mock',
          quality_available: true,
          pose_available: true,
          species_available: true,
          models: {
            yolo: { loaded: true, provider: 'CoreMLExecutionProvider' },
            bird_visibility: { loaded: true, provider: 'CoreMLExecutionProvider' },
            clipiqa: { loaded: true, provider: 'CoreMLExecutionProvider' },
            hyperiqa: { loaded: true, provider: 'CoreMLExecutionProvider' },
            dinov3_species_v4: { loaded: true, provider: 'torch:mps:torch.bfloat16' },
          },
        },
      }),
    }),
  )
  await page.route('**/archive/geo/summary', (route: Route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        total_with_gps: 2,
        resolved: 2,
        pending: 0,
        photos_without_gps: 2,
      }),
    }),
  )
  await page.route('**/archive/geo/provinces', (route: Route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify([{ province: '上海市', photo_count: 2, species_count: 2 }]),
    }),
  )
  await page.route('**/archive/geo/cities?*', (route: Route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify([{ city: '上海市', photo_count: 2, species_count: 2 }]),
    }),
  )
  await page.route('**/archive/geo/spots?*', (route: Route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify([
        {
          lat: 31.23,
          lon: 121.47,
          place: '测试湿地',
          photo_count: 2,
          species_count: 2,
          species: [
            {
              name: '须浮鸥',
              latin_name: 'Chlidonias hybrida',
              english_name: 'whiskered tern',
              photo_count: 1,
            },
            { name: '翠鸟', latin_name: 'Alcedo atthis', english_name: null, photo_count: 1 },
          ],
          photos: [
            {
              photo_id: 'p1',
              file_name: 'IMG_0001.JPG',
              species: [
                {
                  name: '须浮鸥',
                  latin_name: 'Chlidonias hybrida',
                  english_name: 'whiskered tern',
                  photo_count: 1,
                },
              ],
              species_latin: 'Chlidonias hybrida',
              species_zh: '须浮鸥',
              thumb_grid: null,
              grade: 'select',
              quality_score: 0.91,
            },
          ],
        },
      ]),
    }),
  )
  await page.route('**/settings/models', (route: Route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        pipeline_version: 'v1-mock',
        manifest_generated_at: '2026-05-10T00:00:00Z',
        models: [
          {
            id: 'yolo',
            label: 'YOLOv26l-bird-det',
            version: 'v1.1',
            revision: 'abcdef123456',
            assets: ['yolo26l-bird-det.onnx'],
            loaded: true,
            provider: 'CoreMLExecutionProvider',
          },
          {
            id: 'dinov3_species_v4',
            label: 'DINOv3 species',
            version: 'v4',
            revision: '123456abcdef',
            assets: ['species/v4/seed42_adapter.pt'],
            loaded: true,
            provider: 'torch:mps',
          },
        ],
      }),
    }),
  )
  await page.route('**/settings/history/clear', (route: Route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        libraries_deleted: 2,
        photos_deleted: 8,
        analysis_results_deleted: 8,
        decisions_deleted: 1,
        species_overrides_deleted: 1,
        tasks_deleted: 0,
        thumbnails_deleted: true,
      }),
    }),
  )
  await page.route('**/library', (route: Route) => {
    if (route.request().method() === 'GET') {
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([libraryState, libraryState2]),
      })
    } else {
      route.fallback()
    }
  })
  await page.route(
    (url) => url.pathname === '/library/lib-test',
    async (route: Route) => {
      if (route.request().method() === 'PATCH') {
        const body = JSON.parse(route.request().postData() ?? '{}')
        libraryState = {
          ...libraryState,
          display_name: String(body.display_name ?? '').trim(),
        }
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify(libraryState),
        })
        return
      }
      const photos = primaryPhotos.map((p, idx) => {
        const burstSecond =
          options.driftingStack || options.singleBurstScene || options.burstRankingCases
            ? idx
            : options.stackedBursts
              ? idx + (idx >= 2 ? 3 : 0)
              : idx < 2
                ? idx
                : idx * 20
        const manyGroupHour = 7 + Math.floor(idx / 60)
        const manyGroupMinute = idx % 60
        const shotAt = p.shotAt
          ? p.shotAt
          : options.manyGroups
            ? `2026-04-23T${String(manyGroupHour).padStart(2, '0')}:${String(manyGroupMinute).padStart(2, '0')}:00+00:00`
            : options.driftingStack ||
                options.singleBurstScene ||
                options.stackedBursts ||
                options.burstRankingCases
              ? `2026-04-23T07:00:${String(burstSecond).padStart(2, '0')}+00:00`
              : `2026-04-23T07:0${idx}:00+00:00`
        const bbox = p.bbox ?? { x1: 1700, y1: 800, x2: 2200, y2: 2200, confidence: 0.93 }
        const pose =
          (options.manyGroups || options.realisticStacks || options.burstRankingCases) && p.posture
            ? makePose(p.posture)
            : null

        return {
          id: p.id,
          file_path: `/tmp/lib-test/${p.file_name}`,
          file_name: p.file_name,
          format: 'jpg',
          width: 4000,
          height: 3000,
          thumb_grid: null,
          thumb_preview: `preview/${p.id}.jpg`,
          created_at: shotAt,
          shot_at: shotAt,
          exif:
            idx < 2
              ? {
                  GPSInfo: {
                    '1': 'N',
                    '2': [
                      [31, 1],
                      [37, 1],
                      [idx, 1],
                    ],
                    '3': 'E',
                    '4': [
                      [121, 1],
                      [30, 1],
                      [idx, 1],
                    ],
                  },
                }
              : null,
          scene_id:
            p.sceneId ??
            (options.driftingStack ||
            options.singleBurstScene ||
            options.stackedBursts ||
            options.burstRankingCases
              ? 111
              : idx),
          pipeline_version: 'v1-mock',
          grade: p.grade,
          quality_score: p.score,
          bird_count: p.birdCount ?? 1,
          analysis_status: p.analysisStatus ?? 'done',
          analysis_error_code: p.analysisStatus === 'failed' ? 'decode_error' : null,
          analysis_error: p.analysisStatus === 'failed' ? 'mock decode error' : null,
          species: p.species,
          species_latin: p.latin,
          decision: decisionStore.find((entry) => entry.photo_id === p.id)?.decision ?? null,
          best_detection:
            p.analysisStatus === 'failed'
              ? null
              : {
                  index: 0,
                  bbox,
                  pose,
                  quality: { clipiqa: p.score, hyperiqa: p.score, combined: p.score },
                  species: p.species,
                  species_latin: p.latin,
                  manual_species: false,
                  species_candidates: [
                    {
                      canonical_sci: p.latin,
                      canonical_zh: p.species,
                      canonical_en: p.species === '须浮鸥' ? 'whiskered tern' : null,
                      confidence: p.score,
                    },
                  ],
                },
          detections:
            p.analysisStatus === 'failed'
              ? null
              : p.id === 'p1'
                ? [
                    {
                      index: 0,
                      is_best: true,
                      bbox: { x1: 1700, y1: 800, x2: 2200, y2: 2200, confidence: 0.93 },
                      pose: null,
                      quality: { clipiqa: p.score, hyperiqa: p.score, combined: p.score },
                      species: p.species,
                      species_latin: p.latin,
                      manual_species: false,
                      species_candidates: [
                        {
                          canonical_sci: p.latin,
                          canonical_zh: p.species,
                          canonical_en: 'whiskered tern',
                          confidence: p.score,
                        },
                      ],
                    },
                    {
                      index: 1,
                      is_best: false,
                      bbox: { x1: 2300, y1: 900, x2: 2750, y2: 2100, confidence: 0.82 },
                      pose: null,
                      quality: { clipiqa: 0.76, hyperiqa: 0.71, combined: 0.73 },
                      species: '翠鸟',
                      species_latin: 'Alcedo atthis',
                      manual_species: false,
                      species_candidates: [
                        {
                          canonical_sci: 'Alcedo atthis',
                          canonical_zh: '翠鸟',
                          canonical_en: 'common kingfisher',
                          confidence: 0.82,
                        },
                      ],
                    },
                  ]
                : null,
        }
      })
      for (const photo of photos) {
        for (const bird of photo.detections ??
          (photo.best_detection ? [photo.best_detection] : [])) {
          const override = speciesOverrides.get(`${photo.id}:${bird.index}`)
          if (!override?.canonical_sci) continue
          bird.species = override.canonical_zh ?? override.canonical_sci
          bird.species_latin = override.canonical_sci
          bird.manual_species = true
          if (bird.index === photo.best_detection?.index) {
            photo.species = bird.species
            photo.species_latin = bird.species_latin
          }
        }
        reviewRows.set(photo.id, { library_id: libraryState.id, photo })
      }
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ library: libraryState, photos }),
      })
    },
  )
  await page.route(
    (url) => url.pathname === '/library/lib-other',
    async (route: Route) => {
      if (route.request().method() === 'PATCH') {
        const body = JSON.parse(route.request().postData() ?? '{}')
        libraryState2 = {
          ...libraryState2,
          display_name: String(body.display_name ?? '').trim(),
        }
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify(libraryState2),
        })
        return
      }
      const photos = TEST_PHOTOS_OTHER.map((p, idx) => ({
        id: p.id,
        file_path: `/tmp/lib-other/${p.file_name}`,
        file_name: p.file_name,
        format: 'jpg',
        width: 4000,
        height: 3000,
        thumb_grid: null,
        thumb_preview: `preview/${p.id}.jpg`,
        created_at: `2026-04-22T07:0${idx}:00+00:00`,
        shot_at: `2026-04-22T07:0${idx}:00+00:00`,
        exif: null,
        scene_id: idx,
        pipeline_version: 'v1-mock',
        grade: p.grade,
        quality_score: p.score,
        bird_count: 1,
        species: p.species,
        species_latin: p.latin,
        decision: null,
        best_detection: {
          index: 0,
          bbox: { x1: 1700, y1: 800, x2: 2200, y2: 2200, confidence: 0.93 },
          pose: null,
          quality: { clipiqa: p.score, hyperiqa: p.score, combined: p.score },
          species: p.species,
          species_latin: p.latin,
          manual_species: false,
          species_candidates: [
            {
              canonical_sci: p.latin,
              canonical_zh: p.species,
              canonical_en: 'red-billed blue magpie',
              confidence: p.score,
            },
          ],
        },
        detections: null,
      }))
      for (const photo of photos) {
        reviewRows.set(photo.id, { library_id: libraryState2.id, photo })
      }
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ library: libraryState2, photos }),
      })
    },
  )
  await page.route('**/library/photo/*/review', (route: Route) => {
    const photoId = new URL(route.request().url()).pathname.split('/').at(-2)!
    const review = reviewRows.get(photoId)
    return route.fulfill({
      status: review ? 200 : 404,
      json: review ?? { detail: 'Photo not found' },
    })
  })
  await page.route('**/library/*/selection/query', (route: Route) => {
    const libraryId = route.request().url().split('/library/')[1].split('/')[0]
    const query = JSON.parse(route.request().postData() ?? '{}')
    const source = libraryId === 'lib-other' ? TEST_PHOTOS_OTHER : primaryPhotos
    const keyword = String(query.photo_query ?? '')
      .trim()
      .toLowerCase()
    const base = source.filter((photo) => {
      if (
        keyword &&
        ![photo.file_name, photo.species, photo.latin].some((value) =>
          value.toLowerCase().includes(keyword),
        )
      )
        return false
      if (photo.analysisStatus === 'failed') return query.include_failed && !query.only_flying
      if (photo.birdCount === 0) return query.include_no_bird && !query.only_flying
      return (query.grades ?? []).includes(
        decisionStore.find((entry) => entry.photo_id === photo.id)?.decision ?? photo.grade,
      )
    })
    const selected = new Set<string>(query.species_keys ?? [])
    const matchesBird = (photo: TestPhotoFixture, key?: string) =>
      (!key || key === `sci:${photo.latin}`) && (!query.only_flying || photo.posture === 'flying')
    const matched = base.filter((photo) =>
      selected.size
        ? photo.analysisStatus !== 'failed' && [...selected].some((key) => matchesBird(photo, key))
        : !query.only_flying || matchesBird(photo),
    )
    const metadata = new Map(
      source
        .filter((photo) => photo.analysisStatus !== 'failed')
        .map((photo) => [photo.latin, photo]),
    )
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        library_id: libraryId,
        projection_revision: 'decisions-1',
        query,
        matched_photo_ids: matched.map((photo) => photo.id),
        matched_count: matched.length,
        total_count: source.length,
        pending_count: 0,
        failed_count: source.filter((photo) => photo.analysisStatus === 'failed').length,
        no_bird_count: source.filter(
          (photo) => photo.birdCount === 0 && photo.analysisStatus !== 'failed',
        ).length,
        facets: [...metadata.values()].map((photo) => ({
          key: `sci:${photo.latin}`,
          name: photo.species,
          latin_name: photo.latin,
          english_name: null,
          search_aliases: [],
          review_photo_count: 0,
          photo_count: base.filter((row) => matchesBird(row, `sci:${photo.latin}`)).length,
        })),
      }),
    })
  })
  // 导出是后台任务:POST 只返回 job 句柄,进度/结果走 SSE。
  await page.route('**/export/library/**', (route: Route) => {
    const libraryId = route.request().url().split('/export/library/')[1]
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        job_id: EXPORT_JOB_ID,
        library_id: libraryId,
        total: 2,
        total_bytes: 2048,
      }),
    })
  })
  // 注册在 **/export/library/** 之后 —— Playwright 按注册逆序匹配,后注册的优先,
  // 否则 GET .../formats 会被上面那条 POST mock 吞掉。
  await page.route('**/export/library/*/formats', (route: Route) => {
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        formats: [
          { ext: 'CR3', count: 4, bytes: 240_000_000, is_raw: true },
          { ext: 'JPG', count: 4, bytes: 40_000_000, is_raw: false },
        ],
      }),
    })
  })
  // 先注册快照兜底,再注册 events —— Playwright 按注册逆序匹配,后注册的优先。
  await page.route('**/export/jobs/**', (route: Route) => {
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(exportTerminalSnapshot()),
    })
  })
  await page.route('**/export/jobs/*/events', (route: Route) => {
    route.fulfill({
      status: 200,
      contentType: 'text/event-stream',
      body: exportSseBody(),
    })
  })
  // /decisions 端点：内存里记录被 PUT 的 decision
  await page.route('**/decisions/photo/**', async (route: Route) => {
    const url = route.request().url()
    const photoId = url.split('/decisions/photo/')[1]
    const method = route.request().method()
    if (url.includes('/species/')) {
      const [id, birdIndexRaw] = photoId.split('/species/')
      const body = JSON.parse(route.request().postData() ?? '{}')
      speciesOverrides.set(`${id}:${birdIndexRaw}`, body)
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          photo_id: id,
          bird_index: Number(birdIndexRaw),
          canonical_sci: body.canonical_sci ?? null,
          canonical_zh: body.canonical_zh ?? null,
          canonical_en: body.canonical_en ?? null,
        }),
      })
      return
    }
    if (method === 'PUT') {
      const body = JSON.parse(route.request().postData() ?? '{}')
      const idx = decisionStore.findIndex((d) => d.photo_id === photoId)
      if (idx >= 0) decisionStore[idx].decision = body.decision
      else decisionStore.push({ photo_id: photoId, decision: body.decision })
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ photo_id: photoId, decision: body.decision }),
      })
    } else {
      const existing = decisionStore.find((d) => d.photo_id === photoId)
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          photo_id: photoId,
          decision: existing?.decision ?? null,
        }),
      })
    }
  })
}

async function waitForSelectionScrollSettled(page: Page): Promise<void> {
  await page.locator('.selection-main.selection-scroll').evaluate((node) => {
    const scroller = node as HTMLElement
    return new Promise<void>((resolve) => {
      let previousTop = scroller.scrollTop
      let stableFrames = 0
      let frameCount = 0

      const tick = () => {
        const currentTop = scroller.scrollTop
        stableFrames = Math.abs(currentTop - previousTop) < 0.5 ? stableFrames + 1 : 0
        previousTop = currentTop
        frameCount += 1

        if (stableFrames >= 2 || frameCount >= 12) {
          resolve()
          return
        }

        requestAnimationFrame(tick)
      }

      requestAnimationFrame(tick)
    })
  })
}

async function expectVirtualListHasNoLargeVisibleGap(page: Page, maxTopGap = 340): Promise<void> {
  const metrics = await page.locator('.selection-main.selection-scroll').evaluate((node) => {
    const scroller = node as HTMLElement
    const scrollerRect = scroller.getBoundingClientRect()
    const groups = Array.from(scroller.querySelectorAll<HTMLElement>('.photo-group'))
      .map((group) => {
        const rect = group.getBoundingClientRect()
        return { bottom: rect.bottom, height: rect.height, top: rect.top }
      })
      .filter((rect) => rect.bottom > scrollerRect.top && rect.top < scrollerRect.bottom)
      .sort((left, right) => left.top - right.top)

    let maxInterGroupGap = 0
    for (let index = 1; index < groups.length; index += 1) {
      maxInterGroupGap = Math.max(
        maxInterGroupGap,
        Math.max(0, groups[index].top - groups[index - 1].bottom),
      )
    }

    return {
      maxInterGroupGap,
      // The visible full filter header is intentional content, not a virtual-list gap.
      // Once scrolled past it, photo-flow.top is above the viewport and this is unchanged.
      topGap:
        groups.length > 0
          ? Math.max(
              0,
              groups[0].top -
                Math.max(
                  scrollerRect.top,
                  scroller.querySelector('.photo-flow')?.getBoundingClientRect().top ??
                    scrollerRect.top,
                ),
            )
          : scrollerRect.height,
      visibleCount: groups.length,
    }
  })

  expect(metrics.visibleCount).toBeGreaterThan(0)
  expect(metrics.topGap).toBeLessThan(maxTopGap)
  expect(metrics.maxInterGroupGap).toBeLessThan(140)
}

async function scrollSelectionToRatio(page: Page, ratio: number): Promise<number> {
  const top = await page
    .locator('.selection-main.selection-scroll')
    .evaluate((node, targetRatio) => {
      const scroller = node as HTMLElement
      const maxScroll = Math.max(0, scroller.scrollHeight - scroller.clientHeight)
      const nextTop = maxScroll * targetRatio
      scroller.scrollTo({ top: nextTop })
      scroller.dispatchEvent(new Event('scroll', { bubbles: true }))
      return nextTop
    }, ratio)
  await waitForSelectionScrollSettled(page)
  return top
}

test.describe('Photo stack interactions (mock backend)', () => {
  test('stack action hints only reveal on hover and expanded stacks can collapse', async ({
    page,
  }) => {
    await mockBackend(page, { stackedBursts: true })
    await page.goto('/')
    await page.getByRole('button', { name: '选片', exact: true }).click()

    const stackGroup = page.locator('.photo-group').first()
    const expand = page.getByRole('button', { name: '展开 2 张连拍' }).first()
    // A moving tile can make Playwright align the button under the compact header.
    // Wait for the tile transform and button width, excluding looping thumbnail effects.
    const waitForStackMotion = () =>
      stackGroup.locator('.photo-tile, .photo-stack-action').evaluateAll(async (elements) => {
        const animations = elements.flatMap((element) => element.getAnimations())
        await Promise.all(animations.map((animation) => animation.finished))
      })
    await expect(expand).toBeVisible()
    await expect(stackGroup.locator('.photo-tile')).toHaveCount(2)
    await expect(page.getByRole('button', { name: '展开 1 张连拍' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: '收起 1 张连拍' })).toHaveCount(0)
    await expect(
      page.locator('.photo-stack-action__count').filter({ hasText: /×\s*1/ }),
    ).toHaveCount(0)
    await expect(expand.locator('.photo-stack-action__hint')).toHaveCSS('opacity', '0')

    await waitForStackMotion()
    await expand.hover()
    await expect(expand.locator('.photo-stack-action__hint')).toHaveCSS('opacity', '1')
    await expand.click()

    const collapse = page.getByRole('button', { name: '收起 2 张连拍' }).first()
    await expect(collapse).toBeVisible()
    await expect(stackGroup.locator('.photo-tile')).toHaveCount(3)
    await waitForSelectionScrollSettled(page)
    // Move pointer away from the expand click coordinates so collapse starts unhovered.
    await page.mouse.move(10, 10)
    await expect(collapse.locator('.photo-stack-action__hint')).toHaveCSS('opacity', '0')

    await waitForStackMotion()
    await collapse.hover()
    await expect(collapse.locator('.photo-stack-action__hint')).toHaveCSS('opacity', '1')
    await collapse.click()

    await expect(page.getByRole('button', { name: '展开 2 张连拍' }).first()).toBeVisible()
    await expect(stackGroup.locator('.photo-tile')).toHaveCount(2)
    await expect(page.getByRole('button', { name: '收起 2 张连拍' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: '展开 1 张连拍' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: '收起 1 张连拍' })).toHaveCount(0)

    await stackGroup.locator('.photo-preview--stack').first().click()
    await page.keyboard.press('Space')
    await expect(page.locator('.review-panel')).toBeVisible()
    await expect(page.locator('.review-heading h2')).toContainText('STACK_0002.JPG')
  })

  test('single-stack scenes start expanded while keeping the stack affordance', async ({
    page,
  }) => {
    await mockBackend(page, { singleBurstScene: true })
    await page.goto('/')
    await page.getByRole('button', { name: '选片', exact: true }).click()

    const collapse = page.getByRole('button', { name: '收起 12 张连拍' })
    await expect(collapse).toBeVisible()
    await expect(page.getByRole('button', { name: '展开 12 张连拍' })).toHaveCount(0)
    await expect(
      page.locator('.photo-stack-action__count').filter({ hasText: /×\s*12/ }),
    ).toHaveCount(1)
    await expect(page.locator('.photo-tile')).toHaveCount(12)

    await collapse.click()
    await expect(page.getByRole('button', { name: '展开 12 张连拍' })).toBeVisible()
    await expect(page.locator('.photo-tile')).toHaveCount(1)
  })

  test('large default-expanded burst stacks collapse without stale virtual height gaps', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 2048, height: 1152 })
    await mockBackend(page, { realisticStacks: true })
    await page.goto('/')
    await page.getByRole('button', { name: '选片', exact: true }).click()

    const groups = page.locator('.photo-group')
    const largeStackGroup = groups.filter({
      has: page.getByRole('button', { name: '收起 31 张连拍' }),
    })
    await expect(page.getByRole('button', { name: '收起 31 张连拍' })).toBeVisible()
    await expect(largeStackGroup).toContainText('31 张照片')
    await expect(largeStackGroup.locator('.photo-tile')).toHaveCount(31)

    await page.getByRole('button', { name: '收起 31 张连拍' }).click()
    await waitForSelectionScrollSettled(page)

    const collapsedLargeStackGroup = groups.filter({
      has: page.getByRole('button', { name: '展开 31 张连拍' }),
    })
    await expect(page.getByRole('button', { name: '展开 31 张连拍' })).toBeVisible()
    await expect(collapsedLargeStackGroup.locator('.photo-tile')).toHaveCount(1)

    const layout = await groups.evaluateAll((nodes) =>
      nodes.map((node) => {
        const rect = node.getBoundingClientRect()
        return {
          bottom: rect.bottom,
          height: rect.height,
          text: node.textContent ?? '',
          top: rect.top,
        }
      }),
    )
    const collapsedIndex = layout.findIndex((item) => item.text.includes('31 张照片'))
    expect(collapsedIndex).toBeGreaterThanOrEqual(0)
    expect(layout[collapsedIndex].height).toBeLessThan(360)
    if (layout[collapsedIndex + 1]) {
      const nextGap = layout[collapsedIndex + 1].top - layout[collapsedIndex].bottom
      expect(nextGap).toBeGreaterThanOrEqual(24)
      expect(nextGap).toBeLessThan(90)
    }
    await expectVirtualListHasNoLargeVisibleGap(page)
  })

  test('collapsed burst stacks survive virtual remounts and scroll sweeps', async ({ page }) => {
    await page.setViewportSize({ width: 2048, height: 1152 })
    await mockBackend(page, { realisticStacks: true })
    await page.goto('/')
    await page.getByRole('button', { name: '选片', exact: true }).click()

    const scroller = page.locator('.selection-main.selection-scroll')
    await page.getByRole('button', { name: '收起 31 张连拍' }).click()
    await waitForSelectionScrollSettled(page)

    const maxScroll = await scroller.evaluate((node) => {
      const scrollerElement = node as HTMLElement
      return Math.max(0, scrollerElement.scrollHeight - scrollerElement.clientHeight)
    })
    expect(maxScroll).toBeGreaterThan(2200)

    for (const ratio of [0.22, 0.5, 0.78]) {
      await scrollSelectionToRatio(page, ratio)
      await expectVirtualListHasNoLargeVisibleGap(page, 260)
    }

    await scroller.evaluate((node) => {
      const scrollerElement = node as HTMLElement
      scrollerElement.scrollTo({ top: 0 })
      scrollerElement.dispatchEvent(new Event('scroll', { bubbles: true }))
    })
    await waitForSelectionScrollSettled(page)

    await expect(page.getByRole('button', { name: '展开 31 张连拍' })).toBeVisible()
    await expect(page.getByRole('button', { name: '收起 31 张连拍' })).toHaveCount(0)
    await expect(
      page.locator('.photo-group').filter({
        has: page.getByRole('button', { name: '展开 31 张连拍' }),
      }),
    ).toHaveCount(1)
    await expect(
      page
        .locator('.photo-group')
        .filter({ has: page.getByRole('button', { name: '展开 31 张连拍' }) })
        .locator('.photo-tile'),
    ).toHaveCount(1)
  })

  test('compact filtering and back-to-top stay stable after collapsing a default stack', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 2048, height: 1152 })
    await mockBackend(page, { realisticStacks: true })
    await page.goto('/')
    await page.getByRole('button', { name: '选片', exact: true }).click()

    const scroller = page.locator('.selection-main.selection-scroll')
    await page.getByRole('button', { name: '收起 31 张连拍' }).click()
    await waitForSelectionScrollSettled(page)
    await scrollSelectionToRatio(page, 0.42)

    const beforeFilterTop = await scroller.evaluate((node) => (node as HTMLElement).scrollTop)
    expect(beforeFilterTop).toBeGreaterThan(1200)
    await expect(page.locator('.selection-compact-header--visible')).toBeVisible()

    await page
      .locator('.selection-compact-filter-row')
      .getByRole('button', { name: '可用', exact: true })
      .click()
    await waitForSelectionScrollSettled(page)

    const afterFilterTop = await scroller.evaluate((node) => (node as HTMLElement).scrollTop)
    expect(afterFilterTop).toBeGreaterThan(Math.max(1, beforeFilterTop - 700))
    await expectVirtualListHasNoLargeVisibleGap(page, 260)

    await page.getByRole('button', { name: '回到顶部' }).click()
    await expect
      .poll(async () => scroller.evaluate((node) => (node as HTMLElement).scrollTop), {
        timeout: 2500,
      })
      .toBeLessThan(2)
    await expect(page.locator('.folder-topline h1')).toBeVisible()
    await expectVirtualListHasNoLargeVisibleGap(page)
  })

  test('slowly drifting subjects stay in one burst stack despite species label jitter', async ({
    page,
  }) => {
    await mockBackend(page, { driftingStack: true })
    await page.goto('/')
    await page.getByRole('button', { name: '选片', exact: true }).click()

    const stackGroup = page.locator('.photo-group').first()
    const collapse = page.getByRole('button', { name: '收起 6 张连拍' })

    await expect(collapse).toBeVisible()
    await expect(stackGroup.locator('.photo-tile')).toHaveCount(6)
    await expect(
      page.locator('.photo-stack-action__count').filter({ hasText: /×\s*[2345]/ }),
    ).toHaveCount(0)
    await expect(stackGroup).toContainText('DRIFT_0006.JPG')

    await collapse.click()
    await expect(page.getByRole('button', { name: '展开 6 张连拍' })).toBeVisible()
    await expect(stackGroup.locator('.photo-tile')).toHaveCount(1)
  })

  test('deep review navigation leaves the active burst stack', async ({ page }) => {
    await mockBackend(page, { stackedBursts: true })
    await page.goto('/')
    await page.getByRole('button', { name: '选片', exact: true }).click()

    const stackGroup = page.locator('.photo-group').first()
    await page.getByRole('button', { name: '展开 2 张连拍' }).first().click()
    await stackGroup.locator('.photo-tile').nth(1).locator('.photo-preview').dblclick()

    await expect(page.locator('.review-panel')).toBeVisible()
    await expect(page.locator('.review-heading h2')).toContainText('STACK_0002.JPG')
    await expect(page.locator('.review-sequence--stack')).toBeVisible()
    await expect(page.locator('.review-filmstrip__item')).toHaveCount(4)
    await expect(page.locator('.review-filmstrip__meta small')).toHaveText([
      'STACK_0001.JPG',
      'STACK_0002.JPG',
      'STACK_0003.JPG',
      'STACK_0004.JPG',
    ])

    await page.keyboard.press('ArrowRight')
    await expect(page.locator('.review-heading h2')).toContainText('STACK_0003.JPG')
  })

  test('manual grade upgrade keeps stack cover, review best, burst rank and export aligned', async ({
    page,
  }) => {
    await mockBackend(page, { stackedBursts: true })
    await page.goto('/')
    await page.getByRole('button', { name: '选片', exact: true }).click()

    const stackGroup = page.locator('.photo-group').first()
    const firstStack = stackGroup.locator('.photo-tile--stack').first()
    await expect(firstStack).toHaveAttribute('data-photo-id', 's2')

    await page.getByRole('button', { name: '展开 2 张连拍' }).first().click()
    await stackGroup.locator('.photo-tile[data-photo-id="s1"] .photo-preview').dblclick()

    await expect(page.locator('.review-panel')).toBeVisible()
    await expect(page.locator('.review-heading h2')).toContainText('STACK_0001.JPG')
    await expect(page.locator('.review-sequence__meta')).toContainText('排名 #2')
    await expect(page.locator('.review-sequence__meta')).not.toContainText('本组最佳')
    await expect(page.locator('.review-filmstrip__best')).toHaveCount(1)

    await page.keyboard.press('1')
    await expect(page.locator('.review-sequence__meta')).toContainText('排名 #1')
    await expect(page.locator('.review-sequence__meta')).toContainText('本组最佳')
    await expect(page.locator('.review-detail')).toContainText('本组 2 张 · 排名 #1 · 最佳 56.7')
    await expect(page.locator('.review-filmstrip__best')).toHaveCount(1)

    await page.keyboard.press('ArrowRight')
    await expect(page.locator('.review-heading h2')).toContainText('STACK_0002.JPG')
    await expect(page.locator('.review-sequence__meta')).toContainText('排名 #2')
    await expect(page.locator('.review-sequence__meta')).not.toContainText('本组最佳')

    await page.keyboard.press('Escape')
    await expect(page.locator('.review-panel')).toHaveCount(0)

    await page.getByRole('button', { name: '收起 2 张连拍' }).first().click()
    await expect(stackGroup.locator('.photo-tile--stack').first()).toHaveAttribute(
      'data-photo-id',
      's1',
    )
    await expect(stackGroup.locator('.photo-preview--stack').first()).toHaveAttribute(
      'aria-label',
      /封面 STACK_0001\.JPG/,
    )

    const exportRequest = page.waitForRequest(
      (req) => req.url().includes('/export/library/lib-test') && req.method() === 'POST',
    )
    await page.locator('.folder-actions').getByRole('button', { name: '导出' }).click()
    await page.getByRole('radio', { name: /当前筛选/ }).click()
    await expect(page.locator('.export-sidecar')).toContainText('4')
    await page.getByRole('button', { name: '选择位置' }).click()
    await page.getByRole('button', { name: '开始导出' }).click()
    const payload = JSON.parse((await exportRequest).postData() ?? '{}')
    expect(payload.selection_query.grades).toEqual(['select', 'usable', 'record'])
    expect(payload.projection_revision).toBe('decisions-1')
  })

  test('ties and filter member changes stay aligned across grid, review and selection export', async ({
    page,
  }) => {
    await mockBackend(page, { burstRankingCases: true })
    await page.goto('/')
    await page.getByRole('button', { name: '选片', exact: true }).click()

    const stackGroup = page.locator('.photo-group').first()
    await expect(stackGroup.locator('.photo-tile')).toHaveCount(4)
    await page.getByRole('button', { name: '收起 4 张连拍' }).click()
    await expect(stackGroup.locator('.photo-tile--stack')).toHaveAttribute('data-photo-id', 'br-3')

    // Filter down to flying-only: remaining members are tied usable 75.0 frames [br-2, br-4].
    // The stack stays collapsed and its cover updates to the earlier tied frame (br-2).
    await page.getByRole('button', { name: '仅飞版', exact: true }).click()
    await expect(page.getByRole('button', { name: '展开 2 张连拍' })).toBeVisible()
    await expect(stackGroup.locator('.photo-tile--stack')).toHaveAttribute('data-photo-id', 'br-2')
    await expect(stackGroup.locator('.photo-preview--stack')).toHaveAttribute(
      'aria-label',
      /封面 TIE_0002\.JPG/,
    )

    // Open review on the tied cover: filtered scope, #1 and best must match the grid cover.
    await stackGroup.locator('.photo-preview--stack').dblclick()
    await expect(page.locator('.review-panel')).toBeVisible()
    await expect(page.locator('.review-heading h2')).toContainText('TIE_0002.JPG')
    await expect(page.locator('.review-sequence__label')).toHaveText('当前筛选连拍')
    await expect(page.locator('.review-sequence__meta')).toContainText('排名 #1')
    await expect(page.locator('.review-sequence__meta')).toContainText('本组最佳')
    await expect(page.locator('.review-detail')).toContainText(
      '当前筛选 2/4 张 · 排名 #1 · 最佳 75.0',
    )

    await page.keyboard.press('ArrowRight')
    await expect(page.locator('.review-heading h2')).toContainText('TIE_0004.JPG')
    await expect(page.locator('.review-sequence__meta')).toContainText('排名 #2')
    await expect(page.locator('.review-sequence__meta')).not.toContainText('本组最佳')

    // Rejecting br-2 from review moves it outsideSelection and removes any stale burst best/rank.
    await page.keyboard.press('ArrowLeft')
    await expect(page.locator('.review-heading h2')).toContainText('TIE_0002.JPG')
    await page.keyboard.press('4')
    await expect(page.locator('.review-scope-notice')).toBeVisible()
    await expect(page.locator('.review-sequence__label')).toHaveText('已移出当前筛选')
    await expect(page.locator('.review-sequence__meta')).not.toContainText('本组最佳')
    await expect(page.locator('.review-sequence__meta')).not.toContainText('排名 #')

    await page.keyboard.press('ArrowRight')
    await expect(page.locator('.review-heading h2')).toContainText('TIE_0004.JPG')
    await expect(page.locator('.review-sequence__label')).toHaveText('当前筛选 1/4 张')
    await expect(page.locator('.review-filmstrip__item')).toHaveCount(1)

    await page.keyboard.press('Escape')
    await expect(stackGroup.locator('.photo-tile')).toHaveCount(1)
    await expect(stackGroup.locator('.photo-tile')).toHaveAttribute('data-photo-id', 'br-4')

    const exportRequest = page.waitForRequest(
      (req) => req.url().includes('/export/library/lib-test') && req.method() === 'POST',
    )
    await page.locator('.folder-actions').getByRole('button', { name: '导出' }).click()
    await page.getByRole('radio', { name: /当前筛选/ }).click()
    await expect(page.locator('.export-sidecar')).toContainText('1')
    await page.getByRole('button', { name: '选择位置' }).click()
    await page.getByRole('button', { name: '开始导出' }).click()
    const payload = JSON.parse((await exportRequest).postData() ?? '{}')
    expect(payload.selection_query.only_flying).toBe(true)
    expect(payload.projection_revision).toBe('decisions-1')
  })

  test('grouped scenes stay time-ordered and never overlap', async ({ page }) => {
    await mockBackend(page)
    await page.goto('/')
    await page.getByRole('button', { name: '选片', exact: true }).click()

    const groups = page.locator('.photo-group')
    await expect(groups).toHaveCount(3)
    await expect(groups.first()).toContainText('IMG_0003.JPG')

    await page.getByRole('button', { name: '文件名' }).click()
    await expect(groups.first()).toContainText('IMG_0003.JPG')

    const groupRects = await groups.evaluateAll((nodes) =>
      nodes.map((node) => {
        const rect = node.getBoundingClientRect()
        return { bottom: rect.bottom, top: rect.top }
      }),
    )
    for (let index = 1; index < groupRects.length; index += 1) {
      expect(groupRects[index].top).toBeGreaterThanOrEqual(groupRects[index - 1].bottom + 24)
    }
  })

  test('compact quick filters preserve the current scroll position', async ({ page }) => {
    await page.setViewportSize({ width: 1680, height: 1040 })
    await mockBackend(page, { manyGroups: true })
    await page.goto('/')
    await page.getByRole('button', { name: '选片', exact: true }).click()

    const scroller = page.locator('.selection-main.selection-scroll')
    await expect(page.locator('.photo-group').first()).toBeVisible()
    await scroller.evaluate((node) => {
      const scrollerElement = node as HTMLElement
      scrollerElement.scrollTo({ top: 1200 })
      scrollerElement.dispatchEvent(new Event('scroll', { bubbles: true }))
    })
    await waitForSelectionScrollSettled(page)

    const before = await scroller.evaluate((node) => (node as HTMLElement).scrollTop)
    expect(before).toBeGreaterThan(900)

    const compactFilters = page.locator('.selection-compact-filter-row')
    await expect(page.locator('.selection-compact-header--visible')).toBeVisible()
    await expect(compactFilters).toBeVisible()
    await compactFilters.getByRole('button', { name: '可用', exact: true }).click()
    await waitForSelectionScrollSettled(page)

    const after = await scroller.evaluate((node) => (node as HTMLElement).scrollTop)
    expect(after).toBeGreaterThan(before - 120)
  })

  test('flying-only filter narrows results without changing grade filter semantics', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1680, height: 1040 })
    await mockBackend(page, { manyGroups: true })
    await page.goto('/')
    await page.getByRole('button', { name: '选片', exact: true }).click()
    await page.getByRole('button', { name: '平铺', exact: true }).click()

    const filters = page.locator('.filter-row')
    const flyingOnly = filters.getByRole('button', { name: '仅飞版', exact: true })
    await expect(flyingOnly).toBeVisible()
    await expect(page.locator('.photo-tile').filter({ hasText: 'MANY_0002.JPG' })).toBeVisible()

    await flyingOnly.click()
    await expect(flyingOnly).toHaveAttribute('aria-pressed', 'true')
    await expect(page.locator('.photo-tile').filter({ hasText: 'MANY_0001.JPG' })).toBeVisible()
    await expect(page.locator('.photo-tile').filter({ hasText: 'MANY_0002.JPG' })).toHaveCount(0)
    await expect(page.locator('.photo-tile').filter({ hasText: 'MANY_0006.JPG' })).toBeVisible()

    await filters.getByRole('button', { name: '精选', exact: true }).click()
    await expect(page.locator('.photo-tile').filter({ hasText: 'MANY_0001.JPG' })).toHaveCount(0)
    await expect(page.locator('.photo-tile').filter({ hasText: 'MANY_0006.JPG' })).toBeVisible()
  })

  test('compact flying-only filter preserves the current scroll position', async ({ page }) => {
    await page.setViewportSize({ width: 1680, height: 1040 })
    await mockBackend(page, { manyGroups: true })
    await page.goto('/')
    await page.getByRole('button', { name: '选片', exact: true }).click()

    const scroller = page.locator('.selection-main.selection-scroll')
    await expect(page.locator('.photo-group').first()).toBeVisible()
    await scroller.evaluate((node) => {
      const scrollerElement = node as HTMLElement
      scrollerElement.scrollTo({ top: 1400 })
      scrollerElement.dispatchEvent(new Event('scroll', { bubbles: true }))
    })
    await waitForSelectionScrollSettled(page)

    const before = await scroller.evaluate((node) => (node as HTMLElement).scrollTop)
    expect(before).toBeGreaterThan(1000)

    const compactFilters = page.locator('.selection-compact-filter-row')
    const flyingOnly = compactFilters.getByRole('button', { name: '仅飞版', exact: true })
    await expect(page.locator('.selection-compact-header--visible')).toBeVisible()
    await expect(flyingOnly).toBeVisible()
    await flyingOnly.click()
    await waitForSelectionScrollSettled(page)

    const after = await scroller.evaluate((node) => (node as HTMLElement).scrollTop)
    expect(after).toBeGreaterThan(600)
    await expect(flyingOnly).toHaveAttribute('aria-pressed', 'true')
  })

  test('back-to-top returns the virtualized selection list to the absolute top', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1680, height: 1040 })
    await mockBackend(page, { manyGroups: true })
    await page.goto('/')
    await page.getByRole('button', { name: '选片', exact: true }).click()

    const scroller = page.locator('.selection-main.selection-scroll')
    await expect(page.locator('.photo-group').first()).toBeVisible()
    await scroller.evaluate((node) => {
      const scrollerElement = node as HTMLElement
      const maxScroll = Math.max(0, scrollerElement.scrollHeight - scrollerElement.clientHeight)
      scrollerElement.scrollTo({ top: Math.max(2400, maxScroll * 0.45) })
      scrollerElement.dispatchEvent(new Event('scroll', { bubbles: true }))
    })
    await waitForSelectionScrollSettled(page)

    const before = await scroller.evaluate((node) => (node as HTMLElement).scrollTop)
    expect(before).toBeGreaterThan(1800)
    await expect(page.locator('.selection-scroll-top--visible')).toBeVisible()

    await page.getByRole('button', { name: '回到顶部' }).click()

    await expect
      .poll(async () => scroller.evaluate((node) => (node as HTMLElement).scrollTop), {
        timeout: 2500,
      })
      .toBeLessThan(2)
    await expect(page.locator('.folder-topline h1')).toBeVisible()
    await expect(page.locator('.selection-compact-header--visible')).toHaveCount(0)
  })
})

test.describe('Selection metric layout (mock backend)', () => {
  test.use({ viewport: { width: 1080, height: 720 } })

  test('keeps the failed metric in the first row at default window width', async ({ page }) => {
    await mockBackend(page, { includeFailed: true })
    await page.goto('/')
    await page.getByRole('button', { name: '选片', exact: true }).click()

    const strip = page.locator('.metric-strip--selection')
    const cells = strip.locator('.metric-cell')

    await expect(strip).toBeVisible()
    await expect(cells).toHaveCount(7)

    const cellRects = await cells.evaluateAll((nodes) =>
      nodes.map((node) => {
        const rect = node.getBoundingClientRect()
        return { height: rect.height, left: rect.left, top: Math.round(rect.top) }
      }),
    )
    expect(new Set(cellRects.map((rect) => rect.top)).size).toBe(1)
    expect(cellRects[6].left).toBeGreaterThan(cellRects[5].left)

    const stripBox = await strip.boundingBox()
    expect(stripBox?.height).toBeLessThan(90)
  })
})

test.describe('Photo decision flow (mock backend)', () => {
  test.beforeEach(async ({ page }) => {
    await mockBackend(page)
    await page.goto('/')
    await page.getByRole('button', { name: '选片', exact: true }).click()
    // 等文件夹列表渲染
    await expect(page.getByText(/当前工作集|文件夹导航/).first()).toBeVisible()
  })

  test('settings retain edits during a slow read and only submit explicitly changed fields', async ({
    page,
  }) => {
    await page.evaluate(() => {
      const bridge = (window as unknown as { plumelens: Record<string, unknown> }).plumelens
      const stored = { amapKey: 'initial', baiduAk: 'unchanged' }
      const writes: Record<string, string>[] = []
      const pending = new Promise((resolve) => {
        window.addEventListener('finish-settings-read', () => resolve(stored), { once: true })
      })
      bridge.getUserSettings = () => pending
      bridge.saveUserSettings = async (changes: Record<string, string>) => {
        writes.push(changes)
        Object.assign(stored, changes)
        return { ok: true, settings: stored }
      }
      Object.assign(window, { __settingsWrites: writes })
    })
    await page.getByLabel('设置').click()
    const fields = page.locator('.settings-section--geocoding input')
    await fields.nth(0).fill('updated')
    await page.evaluate(() => window.dispatchEvent(new Event('finish-settings-read')))
    await expect(fields.nth(1)).toHaveValue('unchanged')
    await expect(fields.nth(0)).toHaveValue('updated')
    const save = page.getByRole('button', { name: '保存', exact: true })
    await save.click()
    await expect(page.locator('.settings-panel__saved')).toBeVisible()
    await fields.nth(1).clear()
    await save.click()
    const writes = await page.evaluate(
      () => (window as unknown as { __settingsWrites: unknown[] }).__settingsWrites,
    )
    expect(writes).toEqual([{ amapKey: 'updated' }, { baiduAk: '' }])
  })

  test('settings panel shows ownership, updates, model versions, and confirms history clear', async ({
    page,
  }) => {
    await page.getByLabel('设置').click()
    const panel = page.locator('.settings-panel')
    await expect(panel).toBeVisible()
    const panelBox = await panel.boundingBox()
    expect(panelBox?.width).toBeGreaterThan(800)
    expect(panelBox?.height).toBeLessThan(760)

    const navBox = await panel.locator('.settings-nav').boundingBox()
    const contentBox = await panel.locator('.settings-content').boundingBox()
    expect(navBox?.x ?? 0).toBeLessThan(contentBox?.x ?? 0)
    await expect(panel.locator('.settings-section--geocoding')).toBeVisible()

    // 日志与诊断分栏
    await panel.getByRole('tab', { name: '日志与诊断' }).click()
    await expect(panel).toContainText('隐私保护说明')
    await expect(panel).toContainText('诊断日志包')

    // 模型与数据分栏：模型版本与清理本地记录二次确认
    await panel.getByRole('tab', { name: '模型与数据' }).click()
    await expect(panel.locator('.settings-model-list')).toBeVisible()
    await expect(panel).toContainText('YOLOv26l-bird-det')
    await expect(panel).toContainText('DINOv3 species')

    const clearButton = panel.getByRole('button', { name: '清理本地记录' })
    await clearButton.scrollIntoViewIfNeeded()
    await clearButton.click()
    const confirm = panel.locator('.settings-confirm')
    await expect(confirm).toContainText('确认清理本地识别记录')
    await confirm.getByRole('button', { name: '取消' }).click()
    await expect(confirm).toHaveCount(0)

    await clearButton.click()
    await panel.getByRole('button', { name: '确认清理' }).click()
    await expect(panel).toContainText('已清理')

    // 关于与更新分栏
    await panel.getByRole('tab', { name: '关于与更新' }).click()
    await expect(panel.locator('.settings-section--about')).toBeVisible()
    await expect(panel).toContainText('汪淼 wlfcss')
    await expect(panel).toContainText('wlfcss@gmail.com')
    await expect(panel).toContainText('github.com/wlfcss/PlumeLens')
    const authorLink = panel.getByRole('button', { name: '打开作者个人博客' })
    await expect(authorLink).toBeVisible()
    await authorLink.click()
    await expect
      .poll(() =>
        page.evaluate(
          () => (window as unknown as { __openedExternalUrls: string[] }).__openedExternalUrls,
        ),
      )
      .toContain('https://www.wlfcss.com')
    await expect(panel).toContainText('当前已是最新版本')
  })

  test('inspector defaults to shooting report and blank list click restores it', async ({
    page,
  }) => {
    const report = page.getByTestId('shooting-report')
    await expect(report).toBeVisible()
    await expect(report).toContainText('成就清单')
    await expect(report).toContainText('04/23 共拍摄')
    await expect(report).toContainText('照片平均分')
    await expect(report).toContainText('新增鸟种')
    await expect(report).toContainText('最高分')
    await expect(report).toContainText('张照片')
    await expect(report).not.toContainText('刷新 0 个历史最高分')
    const shootingTimeMetric = report.locator('.shooting-report-metric').filter({
      hasText: '拍摄时间',
    })
    await expect(shootingTimeMetric.locator('strong')).toHaveText('04/23')
    await expect(shootingTimeMetric).toHaveAttribute(
      'title',
      /2026\/04\/23 15:00 - 2026\/04\/23 15:03/,
    )
    await expect(report.locator('.shooting-achievement-card__photo img').first()).toHaveAttribute(
      'src',
      /^plumelens:/,
    )
    const filter = report.getByRole('button', { name: '按 须浮鸥 筛选左侧照片' })
    await filter.focus()
    await filter.press('Space')
    await expect(filter).toHaveAttribute('aria-pressed', 'true')
    await expect(page.locator('.photo-preview')).toHaveCount(1)
    await expect(page.getByRole('dialog', { name: '须浮鸥 鸟种资料' })).toBeHidden()

    const info = report.getByRole('button', { name: '须浮鸥 鸟种资料' })
    await info.focus()
    await info.press('Enter')
    const dialog = page.getByRole('dialog', { name: '须浮鸥 鸟种资料' })
    await expect(dialog).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(dialog).toBeHidden()
    await expect(info).toBeFocused()
    await report.getByRole('button', { name: '清除筛选' }).click()
    await expect(filter).toHaveAttribute('aria-pressed', 'false')
    await expect(page.locator('.photo-preview')).toHaveCount(3)

    await page.locator('.photo-preview').first().click()
    await expect(page.locator('.inspector-species')).toContainText('池鹭')
    await expect(page.getByTestId('shooting-report')).toHaveCount(0)

    await page.getByTestId('selection-photo-flow').click({ position: { x: 12, y: 12 } })
    await expect(page.getByTestId('shooting-report')).toBeVisible()
  })

  test('selection inspector species name opens wiki-backed species popover', async ({ page }) => {
    await page.locator('.photo-preview').first().click()
    const speciesButton = page.locator('.inspector-species').getByRole('button', { name: /池鹭/ })
    await expect(speciesButton).toHaveAttribute('title', /chí lù/)
    await speciesButton.click()

    const popover = page.getByTestId('species-detail-popover')
    await expect(popover).toBeVisible()
    await expect(popover.locator('.species-detail-popover')).toHaveJSProperty('nodeType', 1)
    const popoverWidth = await popover.locator('.species-detail-popover').evaluate((node) => {
      return node.getBoundingClientRect().width
    })
    expect(popoverWidth).toBeGreaterThan(600)
    await expect(popover.getByTestId('species-pinyin')).toContainText('chí lù')
    await expect(popover.locator('.species-detail-popover__extract')).toContainText('池鹭')
    await expect(popover.locator('.species-detail-popover__art img')).toHaveAttribute(
      'src',
      /^plumelens:\/\/species-artwork\//,
    )
  })

  test('deep review species name opens the same species profile', async ({ page }) => {
    await page.locator('.photo-preview').first().dblclick()
    await expect(page.locator('.review-panel')).toBeVisible()

    await page.locator('.score-header__species').getByRole('button', { name: /池鹭/ }).click()
    await expect(page.getByTestId('species-detail-popover')).toBeVisible()
    await expect(page.getByTestId('species-pinyin')).toContainText('chí lù')
  })

  test('folder alias can be edited and used by export drawer', async ({ page }) => {
    await expect(page.locator('.folder-topline h1')).toContainText('测试库')

    await page.getByRole('button', { name: '编辑文件夹别名' }).click()
    await page.getByRole('textbox', { name: '文件夹别名' }).fill('洋湖湿地早晨')
    const updateRequest = page.waitForRequest(
      (request) => request.method() === 'PATCH' && request.url().endsWith('/library/lib-test'),
    )
    await page.getByRole('button', { name: '保存文件夹别名' }).click()

    expect(JSON.parse((await updateRequest).postData() ?? '{}')).toEqual({
      display_name: '洋湖湿地早晨',
    })
    await expect(page.locator('.folder-topline h1')).toContainText('洋湖湿地早晨')
    await expect(page.locator('.folder-rail-item--active')).toContainText('洋湖湿地早晨')

    await page.locator('.folder-actions').getByRole('button', { name: '导出' }).click()
    await expect(page.locator('.export-sidecar')).toContainText('洋湖湿地早晨')
  })

  test('folder context menu can open Finder from start and selection lists', async ({ page }) => {
    await page.locator('.folder-rail-item--active').click({ button: 'right' })
    await page.getByRole('menuitem', { name: '在文件管理器中打开' }).click()
    await expect
      .poll(() =>
        page.evaluate(
          () => (window as unknown as { __openedFinderPaths: string[] }).__openedFinderPaths,
        ),
      )
      .toContain('/tmp/lib-test')

    await page.getByRole('button', { name: '开始', exact: true }).click()
    await page.locator('.folder-line').first().click({ button: 'right' })
    await page.getByRole('menuitem', { name: '在文件管理器中打开' }).click()
    await expect
      .poll(() =>
        page.evaluate(
          () => (window as unknown as { __openedFinderPaths: string[] }).__openedFinderPaths,
        ),
      )
      .toContain('/tmp/lib-test')
  })

  test('export drawer supports manual grade and score range', async ({ page }) => {
    await page.locator('.folder-actions').getByRole('button', { name: '导出' }).click()
    await expect(page.locator('.export-sidecar')).toBeVisible()
    await expect(page.getByText('当前范围将导出 3 张')).toBeVisible()
    await expect(page.getByRole('button', { name: /合并导出/ })).toBeVisible()
    await page.getByRole('button', { name: /按评级分类/ }).click()
    await expect(page.getByText('文件夹 / 评级 / 照片')).toBeVisible()

    await page.getByLabel('淘汰').check()
    await expect(page.getByText('当前范围将导出 4 张')).toBeVisible()

    await page.getByPlaceholder('最低').fill('50')
    await expect(page.getByText('当前范围将导出 2 张')).toBeVisible()

    await page.getByRole('button', { name: '选择位置' }).click()
    await expect(page.getByText('/tmp/plumelens-export')).toBeVisible()

    await page.getByRole('button', { name: '收起' }).first().click()
    await expect(page.locator('.export-sidecar--collapsed')).toBeVisible()
    await page.getByRole('button', { name: '展开' }).click()

    const requestPromise = page.waitForRequest('**/export/library/lib-test')
    await page.getByRole('button', { name: '开始导出' }).click()
    expect(JSON.parse((await requestPromise).postData() ?? '{}')).toMatchObject({
      layout: 'by_grade',
    })
    await expect(page.locator('.export-sidecar--collapsed')).toBeVisible()
    await expect(page.getByText('导出完成')).toBeVisible()
    await page.getByRole('button', { name: '展开' }).click()
    await expect(
      page.getByText('已导出 2 张，附带 0 个同伴文件，写入 2 条 XMP 元数据，失败 0 张'),
    ).toBeVisible()
  })

  test('export running collapses and does not block space review shortcut', async ({ page }) => {
    const { promise: exportRelease, resolve: releaseExport } = Promise.withResolvers<void>()

    // 任务化后 POST 立刻返回,"导出中"状态由 SSE 决定 —— 所以这里挂住进度流
    // (以及快照兜底),让 UI 停在 running。
    await page.unroute('**/export/jobs/*/events')
    await page.unroute('**/export/jobs/**')
    await page.route('**/export/jobs/**', async (route: Route) => {
      await exportRelease
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(exportTerminalSnapshot()),
      })
    })
    await page.route('**/export/jobs/*/events', async (route: Route) => {
      await exportRelease
      await route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: exportSseBody(),
      })
    })

    await page.locator('.folder-actions').getByRole('button', { name: '导出' }).click()
    await page.getByRole('button', { name: '选择位置' }).click()
    await page.getByRole('button', { name: '开始导出' }).click()

    await expect(page.locator('.export-sidecar--collapsed')).toBeVisible()
    await expect(page.getByText('正在导出')).toBeVisible()

    await page.getByRole('button', { name: /IMG_0001\.JPG/ }).click()
    await page.keyboard.press('Space')
    await expect(page.locator('.review-panel')).toBeVisible()
    await expect(page.locator('.review-heading h2')).toContainText('IMG_0001.JPG')

    releaseExport()
    await expect(page.getByText('导出完成')).toBeVisible()
  })

  test('export format picker lists source formats and filters the request', async ({ page }) => {
    await page.locator('.folder-actions').getByRole('button', { name: '导出' }).click()
    await page.getByRole('button', { name: '选择位置' }).click()

    // 按源文件夹里实际存在的格式展示,并带上各自的张数与体积
    const rawBox = page.getByRole('checkbox', { name: /CR3/ })
    const jpgBox = page.getByRole('checkbox', { name: /JPG/ })
    await expect(rawBox).toBeChecked()
    await expect(jpgBox).toBeChecked()
    await expect(page.locator('.export-format-grid')).toContainText('228.9 MB')

    // 取消 RAW —— 这正是"磁盘装不下"时的自救操作
    await rawBox.uncheck()

    const requestPromise = page.waitForRequest('**/export/library/lib-test')
    await page.getByRole('button', { name: '开始导出' }).click()
    expect(JSON.parse((await requestPromise).postData() ?? '{}')).toMatchObject({
      formats: ['JPG'],
    })
  })

  test('unchecking every source format leaves nothing to export', async ({ page }) => {
    await page.locator('.folder-actions').getByRole('button', { name: '导出' }).click()
    await page.getByRole('button', { name: '选择位置' }).click()
    await expect(page.getByText('当前范围将导出 3 张')).toBeVisible()

    // fixture 里的照片都是 JPG 主文件、无 RAW 同伴 —— 只留 CR3 就一张都导不了
    await page.getByRole('checkbox', { name: /JPG/ }).uncheck()

    await expect(page.getByText('当前范围将导出 0 张')).toBeVisible()
    await expect(page.getByRole('button', { name: '开始导出' })).toBeDisabled()
  })

  test('folder can be removed from the workspace via context menu', async ({ page }) => {
    let deletedId: string | null = null
    await page.route('**/library/lib-test', async (route: Route) => {
      if (route.request().method() === 'DELETE') {
        deletedId = 'lib-test'
        await route.fulfill({ status: 204, body: '' })
        return
      }
      await route.fallback()
    })

    await page.locator('.folder-rail-item').first().click({ button: 'right' })
    await page.getByRole('menuitem', { name: '移除文件夹' }).click()

    // 名字容易被误读成"删除照片" —— 弹窗必须把"不动源文件"说清楚
    const dialog = page.getByRole('dialog')
    await expect(dialog).toContainText('源文件夹和照片原文件不会被删除')
    await dialog.getByRole('button', { name: '移除', exact: true }).click()

    await expect(dialog).toBeHidden()
    expect(deletedId).toBe('lib-test')
  })

  test('insufficient space error renders in full Chinese without clipping', async ({ page }) => {
    await page.unroute('**/export/library/**')
    await page.route('**/export/library/lib-test', (route: Route) => {
      route.fulfill({
        status: 400,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'insufficient_space',
            message: 'Export target does not have enough free space',
            required_bytes: 91_100_000_000,
            free_bytes: 89_350_000_000,
          },
        }),
      })
    })

    await page.locator('.folder-actions').getByRole('button', { name: '导出' }).click()
    await page.getByRole('button', { name: '选择位置' }).click()
    await page.getByRole('button', { name: '开始导出' }).click()
    // Failures now expand automatically so the error is immediately readable.
    const error = page.locator('.export-error')
    await expect(error).toBeVisible()
    await expect(error).toContainText('目标磁盘空间不足')
    await expect(error).toContainText('还差')
    await expect(error).not.toContainText('Bad Request')

    // 历史 bug:`.export-sidecar p` 的单行省略(max-width 300px + nowrap + hidden)
    // 罩住了错误提示,用户只看得到 `400 Bad Request: {"detail":"Export` 半句。
    const clipped = await error.evaluate(
      (el) => el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1,
    )
    expect(clipped).toBe(false)
  })

  test('running export can be cancelled from the drawer', async ({ page }) => {
    // 挂住进度流,让导出停在 running
    await page.unroute('**/export/jobs/*/events')
    await page.unroute('**/export/jobs/**')
    await page.route('**/export/jobs/*/events', async () => {
      await new Promise(() => {})
    })
    let cancelled = false
    await page.route('**/export/jobs/*/cancel', (route: Route) => {
      cancelled = true
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ job_id: EXPORT_JOB_ID, status: 'running' }),
      })
    })

    await page.locator('.folder-actions').getByRole('button', { name: '导出' }).click()
    await page.getByRole('button', { name: '选择位置' }).click()
    await page.getByRole('button', { name: '开始导出' }).click()
    await page.getByRole('button', { name: '展开' }).click()

    // 按名字定位不稳:点击后文案会变成"正在取消…"。用主操作按钮的位置来定位。
    const primaryAction = page.locator('.export-sidecar .action-row .button-primary')
    await expect(primaryAction).toHaveText(/取消导出/)
    await primaryAction.click()

    await expect(page.locator('.export-status')).toContainText('正在取消…')
    await expect(primaryAction).toBeDisabled()
    expect(cancelled).toBe(true)
  })

  test('multiple folders can keep independent export sessions', async ({ page }) => {
    await page.locator('.folder-actions').getByRole('button', { name: '导出' }).click()
    await expect(page.locator('.export-sidecar')).toHaveCount(1)
    await expect(page.locator('.export-sidecar').first()).toContainText('测试库')
    await expect(page.locator('.export-sidecar').first()).toContainText('当前范围将导出 3 张')

    await page.getByRole('button', { name: /备用库/ }).click()
    await expect(page.locator('.folder-topline h1')).toContainText('备用库')
    await page.locator('.folder-actions').getByRole('button', { name: '导出' }).click()

    const sidecars = page.locator('.export-sidecar')
    await expect(sidecars).toHaveCount(2)
    await expect(sidecars.nth(0)).toContainText('测试库')
    await expect(sidecars.nth(0)).toContainText('当前范围将导出 3 张')
    await expect(sidecars.nth(1)).toContainText('备用库')
    await expect(sidecars.nth(1)).toContainText('当前范围将导出 1 张')

    await sidecars.nth(0).getByRole('button', { name: '选择位置' }).click()
    await sidecars.nth(1).getByRole('button', { name: '选择位置' }).click()

    const requests: Promise<string>[] = [
      page.waitForRequest('**/export/library/lib-test').then((request) => request.url()),
      page.waitForRequest('**/export/library/lib-other').then((request) => request.url()),
    ]
    await sidecars.nth(0).getByRole('button', { name: '开始导出' }).click()
    await sidecars.nth(1).getByRole('button', { name: '开始导出' }).click()

    await expect(page.locator('.export-sidecar--collapsed')).toHaveCount(2)
    expect(await Promise.all(requests)).toHaveLength(2)
  })

  test('deep review closes after attempted internal scroll', async ({ page }) => {
    await page.locator('.photo-preview').first().dblclick()
    await expect(page.locator('.review-panel')).toBeVisible()

    await page.locator('.review-stage').evaluate((element) => {
      element.scrollTop = 900
    })

    const closeButton = page.locator('.review-panel__close')
    await expect(closeButton).toBeVisible()
    const switcherButtons = page.locator('.review-heading__switcher .icon-button')
    await expect(switcherButtons).toHaveCount(3)
    const controlRects = await switcherButtons.evaluateAll((buttons) =>
      buttons.map((button) => {
        const rect = button.getBoundingClientRect()
        return { height: rect.height, top: rect.top }
      }),
    )
    expect(
      Math.max(...controlRects.map((rect) => rect.top)) -
        Math.min(...controlRects.map((rect) => rect.top)),
    ).toBeLessThanOrEqual(1)
    expect(
      Math.max(...controlRects.map((rect) => rect.height)) -
        Math.min(...controlRects.map((rect) => rect.height)),
    ).toBeLessThanOrEqual(1)
    const box = await closeButton.boundingBox()
    expect(box?.y ?? -1).toBeGreaterThanOrEqual(0)
    expect(box).not.toBeNull()
    if (!box) return

    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2)
    await expect(page.locator('.review-panel')).toHaveCount(0)
  })

  test('deep review uses 90 percent modal and preserves image aspect ratio', async ({ page }) => {
    await page.locator('.photo-preview').first().dblclick()
    await expect(page.locator('.review-panel')).toBeVisible()

    const poseChips = page.locator('.review-pose-chips')
    await expect(poseChips).toBeVisible()
    await expect(poseChips).toContainText('可见性')
    await expect(poseChips.locator('.review-pose-chips__chip--muted')).toHaveCount(1)
    await expect(poseChips).toContainText('暂无结果')
    await expect(page.locator('.compact-kv').filter({ hasText: '姿态' })).toContainText('暂无结果')

    const backdropRect = await page.locator('.overlay-backdrop').evaluate((element) => {
      const rect = element.getBoundingClientRect()
      return { width: rect.width, height: rect.height }
    })
    const panelRect = await page.locator('.review-panel').evaluate((element) => {
      const style = window.getComputedStyle(element)
      return {
        width: Number.parseFloat(style.width),
        height: Number.parseFloat(style.height),
      }
    })
    expect(panelRect.width / backdropRect.width).toBeCloseTo(0.9, 2)
    expect(panelRect.height / backdropRect.height).toBeCloseTo(0.9, 2)

    const detailLayout = await page.locator('.review-detail').evaluate((element) => {
      const detailRect = element.getBoundingClientRect()
      const footerRect = element.querySelector('.review-detail__footer')?.getBoundingClientRect()
      const actionsRect = element
        .querySelector('.inspector-actions--compact')
        ?.getBoundingClientRect()
      const scoreChildren = Array.from(element.querySelector('.score-header')?.children ?? []).map(
        (child) => {
          const rect = child.getBoundingClientRect()
          return { bottom: rect.bottom, top: rect.top }
        },
      )
      const scoreHasOverlap = scoreChildren.some(
        (rect, index) => index > 0 && rect.top < scoreChildren[index - 1].bottom - 0.5,
      )
      return {
        actionsBottom: actionsRect?.bottom ?? 0,
        detailBottom: detailRect.bottom,
        footerBottom: footerRect?.bottom ?? 0,
        scoreHasOverlap,
      }
    })
    expect(detailLayout.scoreHasOverlap).toBe(false)
    expect(Math.abs(detailLayout.detailBottom - detailLayout.footerBottom)).toBeLessThanOrEqual(1)
    expect(detailLayout.actionsBottom).toBeLessThanOrEqual(detailLayout.detailBottom + 1)

    await expect
      .poll(async () =>
        page.locator('.review-image').evaluateAll((elements) =>
          elements.map((element) => {
            const rect = element.getBoundingClientRect()
            return rect.width / rect.height
          }),
        ),
      )
      .toHaveLength(2)

    const imageRects = await page.locator('.review-image').evaluateAll((elements) =>
      elements.map((element) => {
        const imageRect = element.getBoundingClientRect()
        const frameRect = element.parentElement?.getBoundingClientRect()
        return {
          imageHeight: imageRect.height,
          imageWidth: imageRect.width,
          frameHeight: frameRect?.height ?? 0,
          frameWidth: frameRect?.width ?? 0,
        }
      }),
    )
    expect(imageRects[0].imageWidth / imageRects[0].imageHeight).toBeCloseTo(4 / 3, 1)
    expect(imageRects[1].imageWidth / imageRects[1].imageHeight).toBeCloseTo(1750 / 3000, 1)
    for (const rect of imageRects) {
      expect(rect.imageWidth).toBeLessThanOrEqual(rect.frameWidth + 1)
      expect(rect.imageHeight).toBeLessThanOrEqual(rect.frameHeight + 1)
    }
  })

  test('deep review opens GPS coordinates through the external URL bridge', async ({ page }) => {
    await page.getByRole('button', { name: /IMG_0001\.JPG/ }).dblclick()
    await expect(page.locator('.review-panel')).toBeVisible()

    const gpsLink = page.locator('a.compact-kv__value--link[href*="maps.apple.com"]').first()
    await expect(gpsLink).toBeVisible()
    await gpsLink.click()

    await expect
      .poll(() =>
        page.evaluate(
          () => (window as unknown as { __openedExternalUrls: string[] }).__openedExternalUrls,
        ),
      )
      .toContainEqual(expect.stringContaining('https://maps.apple.com/'))
    await expect
      .poll(() =>
        page.evaluate(
          () => (window as unknown as { __openedExternalUrls: string[] }).__openedExternalUrls,
        ),
      )
      .toContainEqual(expect.stringContaining('q=31.61667%2C121.50000'))
  })

  test('deep review exposes zoom scale controls and fullscreen viewer', async ({ page }) => {
    await page.locator('.photo-preview').first().dblclick()
    await expect(page.locator('.review-panel')).toBeVisible()

    const primaryPane = page.locator('.review-stage__pane').first()
    await expect(primaryPane.getByRole('button', { name: '1.5 倍放大' })).toBeVisible()
    await primaryPane.getByRole('button', { name: '4 倍放大' }).click()
    await expect(primaryPane.getByRole('button', { name: '4 倍放大' })).toHaveClass(
      /review-zoom-control__item--active/,
    )

    const primaryImage = primaryPane.locator('.review-image')
    const primaryBox = await primaryImage.boundingBox()
    expect(primaryBox).not.toBeNull()
    await page.mouse.move(primaryBox!.x + 120, primaryBox!.y + 120)
    await page.mouse.down()
    await expect(primaryImage).toHaveClass(/review-image--loupe-active/)
    await page.mouse.up()
    await expect(primaryImage).not.toHaveClass(/review-image--loupe-active/)

    await primaryPane.getByRole('button', { name: '全屏查看' }).click()
    const fullscreen = page.locator('.review-fullscreen')
    await expect(fullscreen).toBeVisible()
    await expect(fullscreen.locator('.detect-box, .af-area, .af-point, .pose-point')).toHaveCount(0)

    const fullscreenImage = fullscreen.locator('.review-image')
    await fullscreen.getByRole('button', { name: '2.5 倍放大' }).click()
    const fullscreenBox = await fullscreenImage.boundingBox()
    expect(fullscreenBox).not.toBeNull()
    await page.mouse.move(fullscreenBox!.x + 240, fullscreenBox!.y + 180)
    await page.mouse.down()
    await expect(fullscreenImage).toHaveClass(/review-image--loupe-active/)
    await page.mouse.up()

    await page.keyboard.press('Escape')
    await expect(fullscreen).toHaveCount(0)
    await expect(page.locator('.review-panel')).toBeVisible()
  })

  test('deep review supports keyboard/photo strip navigation', async ({ page }) => {
    await page.locator('.photo-preview').first().dblclick()
    await expect(page.locator('.review-panel')).toBeVisible()
    await expect(page.locator('.review-heading h2')).toContainText('IMG_0003.JPG')
    await expect(page.locator('.review-sequence--single')).toBeVisible()
    // 默认筛选只展示精选 / 可用 / 记录，淘汰照片不进入当前复审胶片条。
    await expect(page.locator('.review-filmstrip__item')).toHaveCount(3)

    await page.keyboard.press('ArrowRight')
    await expect(page.locator('.review-heading h2')).toContainText('IMG_0002.JPG')

    await page.locator('.review-filmstrip__item').nth(2).click()
    await expect(page.locator('.review-heading h2')).toContainText('IMG_0001.JPG')

    await page.keyboard.press('Escape')
    await expect(page.locator('.review-panel')).toHaveCount(0)
  })

  test('deep review can override species per bird detection', async ({ page }) => {
    await page.getByRole('button', { name: /IMG_0001\.JPG/ }).dblclick()
    await expect(page.locator('.review-panel')).toBeVisible()

    await expect(page.locator('.species-editor__bird')).toHaveCount(2)
    await page.getByRole('button', { name: '鸟 2' }).click()
    await page.locator('.species-editor__current--toggle').click()
    await page.getByPlaceholder('搜索中文名、英文名或拉丁名').fill('暗绿绣眼鸟')
    await page.getByRole('button', { name: /暗绿绣眼鸟/ }).click()

    await expect(page.locator('.species-editor__manual')).toContainText('人工')
    await expect(page.locator('.species-editor__current')).toContainText('暗绿绣眼鸟')
  })
})

test.describe('Archive species panel (local wiki data)', () => {
  test.beforeEach(async ({ page }) => {
    await mockBackend(page)
    await page.goto('/')
  })

  test('archive tab renders species cards', async ({ page }) => {
    await page.getByRole('button', { name: '羽迹', exact: true }).click()
    await page.getByRole('button', { name: '物种', exact: true }).click()
    await page
      .getByRole('button', { name: /已点亮/ })
      .first()
      .click()
    await expect(page.locator('.collection-card--lit').first()).toBeVisible({
      timeout: 5000,
    })
    await expect(page.locator('.collection-toolbar')).toHaveCount(0)

    await page
      .getByRole('button', { name: /国家一级保护/ })
      .first()
      .click()
    await expect(page.locator('.archive-filter-cell--protected1')).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    await expect(page.locator('.collection-section__heading')).toHaveCount(1)
    await expect(page.locator('.collection-section__heading')).toContainText('国家一级保护')
    await expect(page.locator('.archive-detail')).toContainText('等级一级')

    await page.getByRole('button', { name: /图鉴总数/ }).click()
    await expect(page.locator('.archive-filter-cell--all')).toHaveAttribute('aria-pressed', 'true')

    const initialMaxVirtualRow = await page
      .locator('.collection-virtual-row')
      .evaluateAll((rows) =>
        Math.max(...rows.map((row) => Number(row.getAttribute('data-index') ?? 0))),
      )
    const archiveMain = page.locator('.archive-main')
    await archiveMain.evaluate((node) => {
      node.scrollTop = node.scrollHeight
    })
    await expect
      .poll(async () =>
        page
          .locator('.collection-virtual-row')
          .evaluateAll((rows) =>
            Math.max(...rows.map((row) => Number(row.getAttribute('data-index') ?? 0))),
          ),
      )
      .toBeGreaterThan(initialMaxVirtualRow + 5)

    const visibleCardCount = await archiveMain.evaluate((node) => {
      const scrollerRect = node.getBoundingClientRect()
      return Array.from(node.querySelectorAll('.collection-card')).filter((card) => {
        const cardRect = card.getBoundingClientRect()
        return cardRect.bottom > scrollerRect.top && cardRect.top < scrollerRect.bottom
      }).length
    })
    expect(visibleCardCount).toBeGreaterThan(0)

    await page
      .getByRole('searchbox', { name: '搜索鸟种或个人记录', exact: true })
      .fill('Alcedo atthis')
    await expect(page.locator('.collection-card--active')).toContainText('翠鸟')
    await expect(page.locator('.archive-detail h2')).toContainText('翠鸟')
    await expect
      .poll(async () => page.locator('.archive-main').evaluate((node) => node.scrollTop))
      .toBe(0)
  })

  test('species detail panel shows Wikipedia link when available', async ({ page }) => {
    await page.getByRole('button', { name: '羽迹', exact: true }).click()
    await page.getByRole('button', { name: '物种', exact: true }).click()
    await page
      .getByRole('button', { name: /已点亮/ })
      .first()
      .click()
    await page.locator('.collection-card--lit').first().click()
    // fixture workspace 里首选物种（按分数排序）应是须浮鸥或翠鸟（Wikipedia 都有对应页）
    // 等待右侧详情面板出现 Wikipedia 外链
    await expect(page.getByText('中文维基百科 →')).toBeVisible({ timeout: 5000 })
    const link = page.getByText('中文维基百科 →')
    const href = await link.getAttribute('href')
    expect(href).toMatch(/wikipedia\.org/)
    await expect(page.getByTestId('archive-species-pinyin')).toBeVisible()
    await expect(page.getByTestId('archive-species-pinyin')).toContainText(
      /[a-zāáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜ]/,
    )
  })

  test('archive map renders ECharts geo data', async ({ page }) => {
    await page.getByRole('button', { name: '羽迹', exact: true }).click()
    await page.getByRole('searchbox').fill('Alcedo atthis')
    await page.getByRole('button', { name: '地理分布', exact: true }).click()
    await expect(page.locator('.china-map-card')).toBeVisible()
    await expect(page.locator('.archive-geo__chart canvas')).toBeVisible()
    await expect(page.getByText('1 个省份有照片')).toBeVisible()
    const rank = page.locator('.archive-geo__rank-item')
    await rank.filter({ hasText: '上海市' }).click()
    await expect(page.locator('.archive-geo__crumb')).toHaveCount(2)
    await rank.filter({ hasText: '上海市' }).click()
    await rank.filter({ hasText: '测试湿地' }).click()
    await page.locator('.archive-geo__spot-thumb').click()
    await expect(page.locator('.review-heading h2')).toHaveText('IMG_0001.JPG')
    await expect(page.locator('.review-filmstrip__item')).toHaveCount(1)
    await page.keyboard.press('ArrowRight')
    await expect(page.locator('.review-heading h2')).toHaveText('IMG_0001.JPG')
  })
})
