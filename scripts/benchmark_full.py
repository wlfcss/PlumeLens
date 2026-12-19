"""完整管线 benchmark（CPU，含飞版、双裁切画质和物种识别）— 跑指定文件夹的所有图。

用法:
    uv run python scripts/benchmark_full.py /path/to/folder

不写 db，只统计分布。
"""

from __future__ import annotations

import asyncio
import collections
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.core.config import Settings  # noqa: E402
from engine.pipeline.grader import apply_pose_adjustment, grade  # noqa: E402
from engine.pipeline.manager import PipelineManager, _select_best_detection  # noqa: E402
from engine.pipeline.models import BirdAnalysis  # noqa: E402
from engine.pipeline.preprocess import SUPPORTED_EXTENSIONS  # noqa: E402


def compare_grades(
    detections: list[BirdAnalysis], thresholds: tuple[float, float, float]
) -> tuple[str, str]:
    """Re-select the primary bird for each threshold and pose policy."""
    scores = [grade(bird.quality.combined, thresholds) for bird in detections]
    with_pose = _select_best_detection(
        [
            bird.model_copy(update={"grade": apply_pose_adjustment(score, bird.pose)})
            for bird, score in zip(detections, scores, strict=True)
        ]
    )
    if with_pose is None:
        return "no_bird", "no_bird"
    best_iqa = max(bird.quality.combined for bird in detections)
    return grade(best_iqa, thresholds).value, with_pose.grade.value


def hist(name: str, scores: list[float]) -> None:
    if not scores:
        print(f"{name}: 无")
        return
    s = sorted(scores)
    print(f"\n=== {name}（n={len(scores)}） ===")
    print(
        f"  min={s[0]:.3f}  median={statistics.median(s):.3f}  "
        f"mean={statistics.mean(scores):.3f}  max={s[-1]:.3f}"
    )
    buckets: dict[float, int] = collections.Counter()
    for x in scores:
        b = int(x * 10) / 10
        buckets[b] += 1
    for b in sorted(buckets):
        bar = "#" * (buckets[b] // (max(1, len(scores) // 100)))
        print(f"  [{b:.1f}, {b + 0.1:.1f}): {buckets[b]:4}  {bar}")


def pct(value: int, total: int) -> str:
    return f"{100 * value / total:.0f}%" if total else "-"


def collect_images(root: Path) -> list[Path]:
    return sorted(
        p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
    )


async def main(folder: str) -> None:
    files = await asyncio.to_thread(collect_images, Path(folder))
    print(f"扫到 {len(files)} 张")
    if not files:
        return

    with tempfile.TemporaryDirectory(prefix="plumelens-benchmark-") as tmp:
        settings = Settings(
            data_dir=Path(tmp),
            logging_enabled=False,
            require_iqa=True,
            yolo_provider="cpu",
            pose_provider="cpu",
            iqa_provider="cpu",
            species_provider="cpu",
        )
        pipeline = PipelineManager(settings)
        try:
            await pipeline.initialize()
            missing = [name for name, loaded in pipeline.model_status.items() if not loaded]
            if missing:
                raise RuntimeError(f"完整评测需要加载以下模型 {missing}")
            print(f"管线 {pipeline.pipeline_version}，执行后端 {pipeline.model_providers}")
            await benchmark(files, pipeline, settings)
        finally:
            pipeline.close()


async def benchmark(files: list[Path], pipeline: PipelineManager, settings: Settings) -> None:
    thresholds = [
        (f"当前配置 {settings.grade_thresholds}", settings.grade_thresholds),
        ("旧版 (0.33, 0.43, 0.60)", (0.33, 0.43, 0.60)),
        ("对照 (0.20, 0.45, 0.85)", (0.20, 0.45, 0.85)),
        ("对照 (0.30, 0.55, 0.85)", (0.30, 0.55, 0.85)),
        ("对照 (0.50, 0.65, 0.88)", (0.50, 0.65, 0.88)),
    ]

    # 收集统计
    n_no_bird = 0
    n_failed = 0
    clip_scores: list[float] = []
    hyper_scores: list[float] = []
    combined_scores: list[float] = []
    head_visible_n = 0
    eye_visible_n = 0
    no_pose_n = 0
    # 每个 (thresholds_name) → grade_counter
    grade_dist_iqa_only: dict[str, collections.Counter[str]] = {
        name: collections.Counter() for name, _ in thresholds
    }
    grade_dist_with_pose: dict[str, collections.Counter[str]] = {
        name: collections.Counter() for name, _ in thresholds
    }

    start_t = time.time()
    for i, path in enumerate(files):
        try:
            result = await pipeline.analyze(path)
            if any(stage.status == "failed" for stage in result.stage_outcomes.values()):
                raise RuntimeError("pipeline stage failed")
            for name, th in thresholds:
                iqa_label, adjusted_label = compare_grades(result.detections, th)
                grade_dist_iqa_only[name][iqa_label] += 1
                grade_dist_with_pose[name][adjusted_label] += 1

            best = result.best
            if best is None:
                n_no_bird += 1
                continue
            clip_scores.append(best.quality.clipiqa)
            hyper_scores.append(best.quality.hyperiqa)
            combined_scores.append(best.quality.combined)

            if best.pose is None:
                no_pose_n += 1
            else:
                head_visible_n += int(best.pose.head_visible)
                eye_visible_n += int(best.pose.eye_visible)

        except Exception as e:
            n_failed += 1
            print(f"  [skip] #{i + 1} {type(e).__name__}")
            continue

        if (i + 1) % 100 == 0:
            elapsed = time.time() - start_t
            rate = (i + 1) / elapsed
            eta = (len(files) - i - 1) / rate
            print(f"  {i + 1}/{len(files)}  [{rate:.1f} img/s, ETA {eta / 60:.1f} min]")

    print(
        f"\n完成 {len(combined_scores)} 张  |  无鸟 {n_no_bird}  |  "
        f"失败 {n_failed}  |  总耗时 {(time.time() - start_t) / 60:.1f} min"
    )

    # === IQA 分布 ===
    print("\n" + "#" * 70)
    print("# 主鸟 IQA 分布（语义与技术双裁切）")
    print("#" * 70)
    hist("CLIPIQA+", clip_scores)
    hist("HyperIQA", hyper_scores)
    hist(
        f"combined ({settings.clipiqa_weight}*CLIP + {settings.hyperiqa_weight}*Hyper)",
        combined_scores,
    )

    # === 姿态统计 ===
    print("\n" + "#" * 70)
    print("# 姿态可见性")
    print("#" * 70)
    n_pose_total = len(combined_scores) - no_pose_n
    if n_pose_total > 0:
        print(
            f"  has pose:        {n_pose_total} ({100 * n_pose_total / len(combined_scores):.1f}%)"
        )
        print(
            f"  head_visible:    {head_visible_n} "
            f"({100 * head_visible_n / n_pose_total:.1f}% of with-pose)"
        )
        print(f"  eye_visible:     {eye_visible_n} ({100 * eye_visible_n / n_pose_total:.1f}%)")
    print(f"  no pose result:  {no_pose_n}")

    # === 分档对比 ===
    n_total = len(files) - n_failed
    print("\n" + "#" * 70)
    print(f"# 分档分布（n={n_total}，含 {n_no_bird} 张 no_bird）")
    print("#" * 70)

    for name, _ in thresholds:
        print(f"\n{name}")
        print(
            f"  {'':<22}  {'reject':>10} {'record':>10} {'usable':>10} "
            f"{'select':>10} {'no_bird':>10}"
        )
        for label, dist in [
            ("仅 IQA", grade_dist_iqa_only[name]),
            ("IQA+姿态调整", grade_dist_with_pose[name]),
        ]:
            r = dist.get("reject", 0)
            rc = dist.get("record", 0)
            us = dist.get("usable", 0)
            sel = dist.get("select", 0)
            nb = dist.get("no_bird", 0)
            tot = r + rc + us + sel + nb
            print(
                f"  {label:<22}  {r:>4} ({pct(r, tot):>4}) "
                f"{rc:>4} ({pct(rc, tot):>4}) {us:>4} ({pct(us, tot):>4}) "
                f"{sel:>4} ({pct(sel, tot):>4}) {nb:>4} ({pct(nb, tot):>4})"
            )


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: benchmark_full.py /path/to/folder")
        sys.exit(1)
    asyncio.run(main(sys.argv[1]))
