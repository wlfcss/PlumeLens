"""Hash batches must preserve pinned selection and export revisions."""

from __future__ import annotations

import hashlib
import json

import pytest
from engine.api.routes import archive
from engine.api.schemas.library import PhotoRow, PhotoSummary
from engine.pipeline.models import (
    BirdAnalysis,
    BoundingBox,
    PipelineResult,
    QualityGrade,
    QualityScores,
    SpeciesCandidate,
    StageOutcome,
)
from engine.services import library_projection, library_summary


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
    row["library_id"] = "archive"
    archived = archive._project_geo_rows_sync([row], [row], {row["id"]}, {})[0].photo.detections
    assert archived is not None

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


def test_v11_sharpness_source_is_projected_and_compact_streamed_while_legacy_defaults_none() -> (
    None
):
    species = SpeciesCandidate(
        canonical_sci="Egretta garzetta",
        canonical_zh="白鹭",
        canonical_en="Little Egret",
        confidence=0.9,
        recognition_state="recognized",
    )
    iqa_scores = {"clipiqa": 0.8, "hyperiqa": 0.6, "combined": 0.68}
    selected_species = SpeciesCandidate(
        canonical_sci="Alcedo atthis",
        canonical_zh="普通翠鸟",
        canonical_en="Common Kingfisher",
        confidence=0.85,
        recognition_state="recognized",
    )
    detections = [
        BirdAnalysis(
            bbox=BoundingBox(x1=0, y1=0, x2=20, y2=20, confidence=0.95),
            quality=QualityScores(**iqa_scores, eye_sharpness=0.82, sharpness_source="eye"),
            grade=QualityGrade.USABLE,
            species=species.canonical_zh,
            species_candidates=[species],
        ),
        BirdAnalysis(
            bbox=BoundingBox(x1=30, y1=0, x2=50, y2=20, confidence=0.88),
            quality=QualityScores(
                clipiqa=0.7,
                hyperiqa=0.6,
                combined=0.64,
                eye_sharpness=0.51,
                sharpness_source="head",
            ),
            grade=QualityGrade.SELECT,
            species=selected_species.canonical_zh,
            species_candidates=[selected_species],
        ),
        BirdAnalysis(
            bbox=BoundingBox(x1=60, y1=0, x2=80, y2=20, confidence=0.75),
            quality=QualityScores(**iqa_scores, eye_sharpness=None, sharpness_source="none"),
            grade=QualityGrade.RECORD,
            species=species.canonical_zh,
            species_candidates=[species],
        ),
    ]
    v11_result = PipelineResult(
        photo_id="v11-bird",
        detections=detections,
        best=detections[1],
        bird_count=len(detections),
        pipeline_version="v2-sharpness",
        duration_ms=10.0,
    )
    base_row: dict[str, object] = dict.fromkeys(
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
    v11_row = {
        **base_row,
        "id": v11_result.photo_id,
        "file_path": "/photos/v11.jpg",
        "file_name": "v11.jpg",
        "created_at": "2026-11-27",
        "input_revision": 0,
        "pipeline_version": v11_result.pipeline_version,
        "grade": QualityGrade.SELECT.value,
        "quality_score": 0.64,
        "bird_count": len(detections),
        "species": None,
        "result_json": v11_result.model_dump_json(),
    }
    legacy_payload = json.loads(v11_result.model_dump_json())
    legacy_det = legacy_payload["detections"][0]
    legacy_det["quality"].pop("sharpness_source", None)
    legacy_det["quality"].pop("eye_sharpness", None)
    legacy_payload["detections"] = [legacy_det]
    legacy_payload["best"] = legacy_det
    legacy_payload["bird_count"] = 1
    legacy_row = {
        **base_row,
        "id": "v10-bird",
        "file_path": "/photos/v10.jpg",
        "file_name": "v10.jpg",
        "created_at": "2026-11-26",
        "input_revision": 0,
        "pipeline_version": "v2-legacy",
        "grade": QualityGrade.USABLE.value,
        "quality_score": 0.68,
        "bird_count": 1,
        "species": None,
        "result_json": json.dumps(legacy_payload),
    }

    v11_row["library_id"] = "archive"
    archived = archive._project_geo_rows_sync([v11_row], [v11_row], {v11_row["id"]}, {})[0].photo
    assert archived.best_detection is not None
    assert archived.best_detection.index == 1
    assert archived.best_detection.sharpness_source == "head"
    assert archived.species_latin == selected_species.canonical_sci
    assert archived.detections is not None
    assert [bird.sharpness_source for bird in archived.detections] == ["eye", "head", "none"]

    for summary in (True, False):
        projected = library_projection.project_library_photos(
            [v11_row, legacy_row], [v11_row, legacy_row], {}, summary=summary
        )
        v11_photo, legacy_photo = projected
        assert v11_photo.best_detection is not None
        assert v11_photo.best_detection.index == 1
        assert v11_photo.best_detection.sharpness_source == "head"
        assert v11_photo.species_latin == selected_species.canonical_sci
        assert v11_photo.detections is not None
        assert [bird.is_best for bird in v11_photo.detections] == [False, True, False]
        assert [bird.sharpness_source for bird in v11_photo.detections] == ["eye", "head", "none"]
        assert legacy_photo.best_detection is not None
        assert legacy_photo.best_detection.sharpness_source is None
        assert legacy_photo.detections is not None
        assert [bird.sharpness_source for bird in legacy_photo.detections] == [None]

        if summary:
            assert isinstance(v11_photo, PhotoSummary)
            assert isinstance(legacy_photo, PhotoSummary)
            compact_v11 = json.loads(
                library_summary.dump_compact_summary_row(v11_photo, "/photos/")
            )
            assert [d["sharpness_source"] for d in compact_v11["detections"]] == [
                "eye",
                "head",
                "none",
            ]
            assert compact_v11["detections"][0]["quality"]["eye_sharpness"] == 0.82
            assert "eye_sharpness" not in compact_v11["detections"][2]["quality"]

            compact_legacy = json.loads(
                library_summary.dump_compact_summary_row(legacy_photo, "/photos/")
            )
            assert "sharpness_source" not in compact_legacy["detections"][0]


def test_stage_outcomes_projected_on_full_review_row_only_and_malformed_ignored() -> None:
    species = SpeciesCandidate(
        canonical_sci="Egretta garzetta",
        canonical_zh="白鹭",
        canonical_en="Little Egret",
        confidence=0.9,
        recognition_state="recognized",
    )
    bird = BirdAnalysis(
        bbox=BoundingBox(x1=0, y1=0, x2=40, y2=40, confidence=0.95),
        quality=QualityScores(
            clipiqa=0.8,
            hyperiqa=0.7,
            combined=0.74,
            eye_sharpness=0.81,
            sharpness_source="eye",
        ),
        grade=QualityGrade.USABLE,
        species=species.canonical_zh,
        species_candidates=[species],
    )
    outcomes = {
        "detection": StageOutcome(status="ok", reason="cpu_fallback"),
        "pose": StageOutcome(status="failed", reason="stage_error", retryable=True),
        "quality": StageOutcome(status="ok", reason="ok"),
        "species": StageOutcome(status="ok", reason="species_rejected"),
    }
    with_outcomes = PipelineResult(
        photo_id="p-outcomes",
        detections=[bird],
        best=bird,
        bird_count=1,
        pipeline_version="v2-stage",
        duration_ms=15.0,
        stage_outcomes=outcomes,
    )
    malformed_payload = json.loads(with_outcomes.model_dump_json())
    malformed_payload["stage_outcomes"] = {
        "pose": {"status": "failed", "reason": "stage_error", "retryable": True},
        "broken": {"status": "bogus", "reason": "nope"},
    }
    legacy_payload = json.loads(with_outcomes.model_dump_json())
    legacy_payload.pop("stage_outcomes", None)

    base_row: dict[str, object] = dict.fromkeys(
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
    rows = [
        {
            **base_row,
            "id": "p-outcomes",
            "file_path": "/photos/outcomes.jpg",
            "file_name": "outcomes.jpg",
            "created_at": "2026-11-27",
            "input_revision": 0,
            "pipeline_version": "v2-stage",
            "grade": QualityGrade.USABLE.value,
            "quality_score": 0.74,
            "bird_count": 1,
            "species": None,
            "result_json": with_outcomes.model_dump_json(),
        },
        {
            **base_row,
            "id": "p-malformed",
            "file_path": "/photos/malformed.jpg",
            "file_name": "malformed.jpg",
            "created_at": "2026-11-27",
            "input_revision": 0,
            "pipeline_version": "v2-stage",
            "grade": QualityGrade.USABLE.value,
            "quality_score": 0.74,
            "bird_count": 1,
            "species": None,
            "result_json": json.dumps(malformed_payload),
        },
        {
            **base_row,
            "id": "p-legacy",
            "file_path": "/photos/legacy.jpg",
            "file_name": "legacy.jpg",
            "created_at": "2026-11-26",
            "input_revision": 0,
            "pipeline_version": "v2-old",
            "grade": QualityGrade.USABLE.value,
            "quality_score": 0.74,
            "bird_count": 1,
            "species": None,
            "result_json": json.dumps(legacy_payload),
        },
    ]

    full_photos = library_projection.project_library_photos(rows, rows, {}, summary=False)
    assert all(isinstance(photo, PhotoRow) for photo in full_photos)
    assert full_photos[0].stage_outcomes == outcomes
    assert full_photos[1].stage_outcomes == {
        "pose": StageOutcome(status="failed", reason="stage_error", retryable=True)
    }
    assert full_photos[1].best_detection is not None
    assert full_photos[2].stage_outcomes is None

    summary_photos = library_projection.project_library_photos(rows, rows, {}, summary=True)
    assert all(isinstance(photo, PhotoSummary) for photo in summary_photos)
    assert all(not hasattr(photo, "stage_outcomes") for photo in summary_photos)
