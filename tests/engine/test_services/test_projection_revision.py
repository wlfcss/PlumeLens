"""Hash batches must preserve pinned selection and export revisions."""

from __future__ import annotations

import hashlib
import json

import pytest
from engine.api.routes import archive
from engine.api.schemas.library import PhotoSummary
from engine.pipeline.models import (
    BirdAnalysis,
    BoundingBox,
    PipelineResult,
    QualityGrade,
    QualityScores,
    SpeciesCandidate,
)
from engine.services import library_projection


@pytest.mark.parametrize("batch_size", [1, 2, 3, 7])
@pytest.mark.parametrize("photo_count", [0, 1, 4])
def test_projection_revision_preserves_legacy_json_digest(
    monkeypatch: pytest.MonkeyPatch, batch_size: int, photo_count: int
) -> None:
    monkeypatch.setattr(library_projection, "_PROJECTION_REVISION_BATCH_SIZE", batch_size)
    library_id = '观鸟 "2026"🐦'
    photos: list[PhotoSummary] = []
    legacy_rows = []
    for index in range(photo_count):
        name = f'林间景色-{index}"🐦.jpg'
        path = f"照片/{name}"
        photo = PhotoSummary(
            id=f"image-{index}",
            file_path=path,
            file_name=name,
            input_revision=index,
            file_hash=f"hash-{index}",
            format="JPG",
            width=None,
            height=None,
            thumb_grid=None,
            thumb_preview=None,
            companion_path=f"{path}.NEF",
            companion_format="NEF",
            companion_size=1024,
            created_at="2026-07-12",
            shot_at="2026-07-12T08:09:10+00:00",
            scene_id=None,
            pipeline_version="v42",
            grade="usable",
            quality_score=-0.0 if index == 0 else 0.75,
            bird_count=2,
            species="白鹭🐦",
            species_latin="Egretta garzetta",
            species_source="group_consensus",
            decision="select",
            analysis_status="done",
        )
        photo._selection_revision = f"selection-{index}"
        photos.append(photo)
        legacy_rows.append(
            (
                f"image-{index}",
                path,
                name,
                index,
                f"hash-{index}",
                "v42",
                f"{path}.NEF",
                "NEF",
                1024,
                "JPG",
                "2026-07-12T08:09:10+00:00",
                None,
                "done",
                "usable",
                "select",
                -0.0 if index == 0 else 0.75,
                2,
                "白鹭🐦",
                "Egretta garzetta",
                "group_consensus",
                f"selection-{index}",
            )
        )
    legacy_bytes = json.dumps(
        [library_id, legacy_rows], ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    assert library_projection.projection_revision(library_id, photos) == (
        hashlib.sha256(legacy_bytes).hexdigest()
    )


def test_v11_quality_survives_library_projection_and_archive_detail() -> None:
    species = SpeciesCandidate(
        canonical_sci="Egretta garzetta",
        canonical_zh="白鹭",
        canonical_en="Little Egret",
        confidence=0.9,
        recognition_state="recognized",
    )
    iqa_scores = {"clipiqa": 0.8, "hyperiqa": 0.6, "combined": 0.68}
    detections = [
        BirdAnalysis(
            bbox=BoundingBox(x1=x, y1=0, x2=x + 20, y2=20, confidence=0.9),
            quality=QualityScores(**iqa_scores, eye_sharpness=score, sharpness_source=source),
            grade=QualityGrade.USABLE,
            species=species.canonical_zh,
            species_candidates=[species],
        )
        for x, score, source in [(0, None, "none"), (30, 0.75, "eye"), (60, 0.4, "head")]
    ]
    result = PipelineResult(
        photo_id="bird-photo",
        detections=detections,
        best=detections[0],
        bird_count=len(detections),
        pipeline_version="v2-sharpness",
        duration_ms=12.0,
    )
    row = dict.fromkeys(
        (
            "format",
            "width",
            "height",
            "thumb_grid",
            "thumb_preview",
            "file_mtime",
            "exif_json",
            "file_hash",
            "scene_id",
            "companion_path",
            "companion_format",
            "companion_size",
            "country",
            "province",
            "city",
            "district",
            "place",
            "decision",
            "task_status",
            "task_error",
        )
    )
    row.update(
        id=result.photo_id,
        file_path="/photos/birds.jpg",
        file_name="birds.jpg",
        created_at="2026-07-12",
        input_revision=0,
        pipeline_version=result.pipeline_version,
        grade=result.best.grade.value,
        quality_score=result.best.quality.combined,
        bird_count=result.bird_count,
        species=None,
        result_json=result.model_dump_json(),
    )
    expected_quality = [
        iqa_scores,
        {**iqa_scores, "eye_sharpness": 0.75},
        {**iqa_scores, "eye_sharpness": 0.4},
    ]
    raw_detections = json.loads(row["result_json"])["detections"]
    assert [d["quality"]["sharpness_source"] for d in raw_detections] == ["none", "eye", "head"]
    archived = [
        archive._build_detection_detail(i, detection, None, is_best=i == 0)
        for i, detection in enumerate(raw_detections)
    ]

    projected = []
    for summary in (True, False):
        (photo,) = library_projection.project_library_photos([row], [row], {}, summary=summary)
        assert photo.species == species.canonical_zh
        assert photo.best_detection is not None
        assert photo.best_detection.quality == iqa_scores
        assert photo.detections is not None
        projected.append(photo.detections)

    for birds in (archived, *projected):
        assert len(birds) == len(detections)
        for bird, expected in zip(birds, expected_quality, strict=True):
            assert bird.species == species.canonical_zh
            assert bird.species_latin == species.canonical_sci
            assert bird.quality == expected
            assert all(type(value) is float for value in bird.quality.values())
