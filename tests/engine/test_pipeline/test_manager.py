"""Unit tests for PipelineManager._analyze_sync orchestration and gating."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest
from engine.core.config import Settings
from engine.pipeline import manager
from engine.pipeline.manager import PipelineManager, _select_best_detection
from engine.pipeline.models import (
    BirdAnalysis,
    BoundingBox,
    Keypoint,
    PoseInfo,
    QualityGrade,
    QualityScores,
    SpeciesCandidate,
)
from PIL import Image
from pydantic import ValidationError


def _make_pose(
    *,
    head_visible: bool = True,
    eye_visible: bool = True,
    posture: str = "perched",
) -> PoseInfo:
    kp = Keypoint(x=10.0, y=10.0, confidence=0.9 if head_visible else 0.05)
    eye = Keypoint(x=12.0, y=10.0, confidence=0.9 if eye_visible else 0.05)
    return PoseInfo(
        bill=kp,
        crown=kp,
        nape=kp,
        left_eye=eye,
        right_eye=eye,
        head_visible=head_visible,
        eye_visible=eye_visible,
        posture=posture,
    )


def _save_image(tmp_path: Path, name: str = "bird.jpg") -> Path:
    path = tmp_path / name
    Image.fromarray(np.full((200, 300, 3), 128, dtype=np.uint8)).save(path, "JPEG")
    return path


def _make_detection(grade: QualityGrade, score: float) -> BirdAnalysis:
    return BirdAnalysis(
        bbox=BoundingBox(x1=10, y1=10, x2=80, y2=80, confidence=0.9),
        quality=QualityScores(clipiqa=0.5, hyperiqa=0.5, combined=score),
        grade=grade,
    )


def test_select_best_detection_empty_and_single() -> None:
    bird = _make_detection(QualityGrade.REJECT, 0.2)
    assert _select_best_detection(()) is None
    assert _select_best_detection((bird,)) is bird


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("clipiqa_weight", "NaN"),
        ("hyperiqa_weight", "Infinity"),
        ("crop_expand_ratio", "0"),
        ("iqa_expand_ratio", "-1"),
        ("iqa_max_aspect_ratio", "0"),
    ],
)
def test_invalid_inference_parameters_fail_before_grading(monkeypatch, field, value):
    monkeypatch.setenv(f"PLUMELENS_{field.upper()}", value)
    with pytest.raises(ValidationError, match=field):
        Settings()


def test_inflight_analysis_uses_species_snapshot_after_close(tmp_path: Path) -> None:
    pm = PipelineManager(Settings(data_dir=tmp_path))
    pm._detector = MagicMock()
    classifier = pm._species = MagicMock()
    classifier.classify.return_value = []

    def detect(*args, **kwargs):
        pm.close()
        return [BoundingBox(x1=10, y1=10, x2=80, y2=80, confidence=0.9)]

    pm._detector.detect.side_effect = detect
    result = pm._analyze_sync(_save_image(tmp_path), "p-close")
    assert not pm.is_ready and not pm.species_available
    assert result.stage_outcomes["species"].reason == "species_rejected"
    classifier.classify.assert_called_once()


def test_lazy_fallback_does_not_repopulate_closed_pipeline(tmp_path, monkeypatch):
    pm = PipelineManager(Settings(data_dir=tmp_path))
    pm._detector_cpu_fallback_path = tmp_path / "model.onnx"
    pm._detector_cpu_fallback_path.touch()

    def create_session(*args, **kwargs):
        pm.close()
        return MagicMock()

    monkeypatch.setattr(manager, "create_session", create_session)
    assert pm._get_or_load_detector_cpu_fallback() is not None
    assert pm._detector_cpu_fallback is None
    assert pm._get_or_load_detector_cpu_fallback() is None


@pytest.mark.parametrize(
    ("ratio", "expected_origin"),
    [(1.0, (40, 40)), (2.0, (20, 20)), (0.5, (50, 50)), (4.0, (0, 0))],
)
def test_pose_origin_matches_actual_crop_after_expansion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ratio: float, expected_origin: tuple[int, int]
) -> None:
    image = np.zeros((120, 120, 3), dtype=np.uint8)
    image[:, :, 0] = np.arange(120)
    image[:, :, 1] = np.arange(120)[:, None]
    monkeypatch.setattr(manager, "load_image_u8", lambda _: image)
    pm = PipelineManager(
        Settings(data_dir=tmp_path, crop_padding_ratio=0.0, crop_expand_ratio=ratio)
    )
    pm._detector = MagicMock()
    pm._detector.detect.return_value = [BoundingBox(x1=40, y1=40, x2=80, y2=80, confidence=0.9)]
    pm._pose = MagicMock()
    pm._pose.detect.return_value = None
    pm._analyze_sync(tmp_path / "bird.jpg", "p-origin")
    call = pm._pose.detect.call_args
    assert call.kwargs["crop_origin"] == tuple(call.args[0][0, 0, :2]) == expected_origin


@pytest.mark.parametrize("box", [(40, 40, 80, 80), (10, 10, 12, 12)])
def test_species_crops_share_read_only_pixels_without_copying_entire_image(tmp_path, box):
    from engine.pipeline.species import preprocess_for_dinov3

    pm = PipelineManager(Settings(data_dir=tmp_path))
    image = np.random.default_rng(0).integers(0, 256, size=(120, 120, 3), dtype=np.uint8)
    crop = pm._prepare_species_crop(image, *box, 120, 120)
    assert np.shares_memory(crop, image)
    assert not crop.flags.writeable and image.flags.writeable
    np.testing.assert_array_equal(
        preprocess_for_dinov3(crop, 32).numpy(), preprocess_for_dinov3(crop.copy(), 32).numpy()
    )


@pytest.mark.parametrize(
    ("higher_grade", "lower_grade"),
    [
        (QualityGrade.SELECT, QualityGrade.USABLE),
        (QualityGrade.USABLE, QualityGrade.RECORD),
        (QualityGrade.RECORD, QualityGrade.REJECT),
    ],
)
def test_select_best_detection_prefers_grade(
    higher_grade: QualityGrade, lower_grade: QualityGrade
) -> None:
    higher_scored = _make_detection(lower_grade, 0.9)
    higher_graded = _make_detection(higher_grade, 0.5)
    assert _select_best_detection([higher_scored, higher_graded]) is higher_graded


def test_select_best_detection_prefers_combined_score_and_keeps_first_tie() -> None:
    lower_scored = _make_detection(QualityGrade.USABLE, 0.6)
    first = _make_detection(QualityGrade.USABLE, 0.7)
    second = _make_detection(QualityGrade.USABLE, 0.7)
    assert _select_best_detection([lower_scored, first, second]) is first
    assert _select_best_detection([lower_scored, second, first]) is second


@pytest.mark.parametrize(
    ("scores", "poses", "grades", "best_index"),
    [
        pytest.param(
            (0.90, 0.65),
            (_make_pose(head_visible=False, eye_visible=False), _make_pose()),
            (QualityGrade.RECORD, QualityGrade.USABLE),
            1,
            id="invisible-head-and-eye-downgrade",
        ),
        pytest.param(
            (0.72, 0.65),
            (_make_pose(), _make_pose(posture="flying")),
            (QualityGrade.USABLE, QualityGrade.SELECT),
            1,
            id="flying-upgrade",
        ),
        pytest.param(
            (0.72, 0.65),
            (_make_pose(), _make_pose()),
            (QualityGrade.USABLE, QualityGrade.USABLE),
            0,
            id="same-grade",
        ),
    ],
)
def test_analyze_sync_selects_best_by_pose_adjusted_grade_then_score(
    tmp_path: Path,
    scores: tuple[float, float],
    poses: tuple[PoseInfo, PoseInfo],
    grades: tuple[QualityGrade, QualityGrade],
    best_index: int,
) -> None:
    pm = PipelineManager(Settings(data_dir=tmp_path))
    pm._detector = MagicMock()
    pm._detector.detect.return_value = [
        BoundingBox(x1=10, y1=10, x2=80, y2=80, confidence=0.9),
        BoundingBox(x1=120, y1=20, x2=240, y2=160, confidence=0.85),
    ]
    pm._assessor = MagicMock()
    pm._assessor.assess.side_effect = [
        QualityScores(clipiqa=score, hyperiqa=score, combined=score) for score in scores
    ]
    pm._pose = MagicMock()
    pm._pose.detect.side_effect = poses

    result = pm._analyze_sync(_save_image(tmp_path), photo_id="p-best")

    assert result.bird_count == 2
    assert tuple(bird.grade for bird in result.detections) == grades
    assert tuple(bird.quality.combined for bird in result.detections) == scores
    assert result.best is result.detections[best_index]


def test_analyze_sync_single_bird_preserves_adjusted_grade_and_species(tmp_path: Path) -> None:
    pm = PipelineManager(Settings(data_dir=tmp_path))
    pm._detector = MagicMock()
    pm._detector.detect.return_value = [BoundingBox(x1=20, y1=20, x2=150, y2=150, confidence=0.95)]
    pm._assessor = MagicMock()
    pm._assessor.assess.return_value = QualityScores(clipiqa=0.65, hyperiqa=0.65, combined=0.65)
    pm._pose = MagicMock()
    pm._pose.detect.return_value = _make_pose(posture="flying")
    pm._species = MagicMock()
    candidate = SpeciesCandidate(
        canonical_sci="Alcedo atthis",
        canonical_zh="普通翠鸟",
        confidence=0.92,
        recognition_state="recognized",
    )
    pm._species.classify.return_value = [candidate]

    result = pm._analyze_sync(_save_image(tmp_path), photo_id="p-single")

    assert result.bird_count == 1
    (bird,) = result.detections
    assert result.best is bird
    assert bird.grade == QualityGrade.SELECT
    assert bird.species == "普通翠鸟"
    assert bird.species_candidates == [candidate]


def test_compute_version_changes_with_best_detection_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pm = PipelineManager(Settings(data_dir=tmp_path))
    checksums = {"yolo": "test-checksum"}
    version = pm._compute_version(checksums)
    rules_digest = pm.version_descriptor["rules_digest"]

    assert version.startswith("v2-")
    assert pm._compute_version(checksums) == version
    assert pm.version_descriptor["rules_digest"] == rules_digest

    monkeypatch.setattr(manager, "_ALGORITHM_VERSION", b"alg:v9-iqa-weights-040-060")
    assert pm._compute_version(checksums) != version
    assert pm.version_descriptor["rules_digest"] != rules_digest


def test_analyze_sync_zero_birds_returns_empty_result(tmp_path: Path) -> None:
    pm = PipelineManager(Settings(data_dir=tmp_path))
    pm._detector = MagicMock()
    pm._detector.detect.return_value = []
    pm._pipeline_version = "v2-unit"

    res = pm._analyze_sync(_save_image(tmp_path), photo_id="p-empty")
    assert res.bird_count == 0
    assert res.best is None
    assert res.detections == []
    assert (res.image_width, res.image_height) == (300, 200)


def test_compute_version_changes_with_head_eye_sharpness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pm = PipelineManager(Settings(data_dir=tmp_path))
    checksums = {"yolo": "test-checksum"}

    assert manager._ALGORITHM_VERSION.startswith(b"alg:v11")
    version = pm._compute_version(checksums)
    rules_digest = pm.version_descriptor["rules_digest"]
    assert pm._compute_version(checksums) == version
    assert pm.version_descriptor["rules_digest"] == rules_digest

    monkeypatch.setattr(manager, "_ALGORITHM_VERSION", b"alg:v10-best-final-grade")
    assert pm._compute_version(checksums) != version
    assert pm.version_descriptor["rules_digest"] != rules_digest


@pytest.mark.parametrize("with_assessor", [True, False])
@pytest.mark.parametrize("eye_visible", [True, False])
def test_analyze_sync_records_local_sharpness_per_detection(
    tmp_path: Path, with_assessor: bool, eye_visible: bool
) -> None:
    pm = PipelineManager(
        Settings(data_dir=tmp_path, pose_eye_threshold=0.7, pose_head_threshold=0.35)
    )
    pm._detector = MagicMock()
    pm._detector.detect.return_value = [
        BoundingBox(x1=20, y1=y - 20, x2=100, y2=y + 20, confidence=0.9) for y in (210, 250, 290)
    ]
    pm._pose = MagicMock()
    eye_pose = _make_pose(posture="flying")
    eye = Keypoint(x=50, y=210, confidence=0.9)
    eye_pose.left_eye = eye_pose.right_eye = eye
    head_pose = _make_pose(eye_visible=eye_visible)
    head = Keypoint(x=50, y=250, confidence=0.4)
    head_pose.bill = head_pose.crown = head_pose.nape = head
    head_pose.left_eye = head_pose.right_eye = head.model_copy(update={"confidence": 0.6})
    pm._pose.detect.side_effect = [eye_pose, head_pose, None]
    combined = 0.65 if with_assessor else 0.5
    if with_assessor:
        pm._assessor = MagicMock()
        pm._assessor.assess.return_value = QualityScores(
            clipiqa=combined, hyperiqa=combined, combined=combined
        )

    # The landmarks are below the original height and inside the oriented image.
    path = tmp_path / "oriented.jpg"
    image = Image.fromarray(np.full((120, 320, 3), 128, dtype=np.uint8))
    exif = image.getexif()
    exif[274] = 6
    image.save(path, exif=exif)
    result = pm._analyze_sync(path, photo_id="local-sharpness")

    assert (result.image_width, result.image_height) == (120, 320)
    assert result.bird_count == 3
    eye_bird, head_bird, no_pose_bird = result.detections
    assert (eye_bird.quality.eye_sharpness, eye_bird.quality.sharpness_source) == (0.0, "eye")
    assert (head_bird.quality.eye_sharpness, head_bird.quality.sharpness_source) == (0.0, "head")
    assert (no_pose_bird.quality.eye_sharpness, no_pose_bird.quality.sharpness_source) == (
        None,
        "none",
    )
    assert [bird.quality.combined for bird in result.detections] == [combined] * 3
    base_grade = QualityGrade.USABLE if with_assessor else QualityGrade.RECORD
    flying_grade = QualityGrade.SELECT if with_assessor else QualityGrade.USABLE
    head_grade = (
        base_grade
        if eye_visible
        else (QualityGrade.RECORD if with_assessor else QualityGrade.REJECT)
    )
    assert [bird.grade for bird in result.detections] == [flying_grade, head_grade, base_grade]
    assert result.best is eye_bird


def test_analyze_sync_falls_back_to_cpu_detector_and_picks_highest_combined_bird(
    tmp_path: Path,
) -> None:
    pm = PipelineManager(Settings(data_dir=tmp_path, species_min_grade="record"))
    pm._pipeline_version = "v2-unit"
    pm._detector = MagicMock()
    pm._detector.detect.side_effect = RuntimeError("CoreML GatherElements crash")

    box_low = BoundingBox(x1=10, y1=10, x2=80, y2=80, confidence=0.9)
    box_high = BoundingBox(x1=120, y1=20, x2=240, y2=160, confidence=0.85)
    pm._detector_cpu_fallback = MagicMock()
    pm._detector_cpu_fallback.detect.return_value = [box_low, box_high]

    pm._assessor = MagicMock()
    pm._assessor.assess.side_effect = [
        QualityScores(clipiqa=0.4, hyperiqa=0.4, combined=0.4),
        QualityScores(clipiqa=0.85, hyperiqa=0.85, combined=0.85),
    ]
    pm._pose = MagicMock()
    pm._pose.detect.side_effect = [
        RuntimeError("pose model transient failure"),
        _make_pose(head_visible=True, eye_visible=True, posture="flying"),
    ]
    pm._species = MagicMock()
    pm._species.classify.return_value = [
        SpeciesCandidate(
            canonical_sci="Alcedo atthis",
            canonical_zh="普通翠鸟",
            confidence=0.92,
            recognition_state="recognized",
        )
    ]

    res = pm._analyze_sync(_save_image(tmp_path), photo_id="p-multi")
    assert res.bird_count == 2
    assert res.best is not None
    assert res.best.bbox == box_high
    assert res.best.grade == QualityGrade.SELECT
    assert res.best.species == "普通翠鸟"
    # First bird survived pose exception cleanly and did not run species (grade REJECT < RECORD)
    assert res.detections[0].pose is None
    assert res.detections[0].grade == QualityGrade.REJECT
    assert pm._species.classify.call_count == 1


def test_analyze_sync_missing_iqa_uses_neutral_score_and_handles_uncertain_species(
    tmp_path: Path,
) -> None:
    pm = PipelineManager(Settings(data_dir=tmp_path))
    pm._pipeline_version = "v2-unit"
    pm._detector = MagicMock()
    pm._detector.detect.return_value = [BoundingBox(x1=20, y1=20, x2=150, y2=150, confidence=0.95)]
    pm._assessor = None
    pm._pose = None
    pm._species = MagicMock()
    pm._species.classify.return_value = [
        SpeciesCandidate(
            canonical_sci="Egretta garzetta",
            canonical_zh="白鹭",
            confidence=0.41,
            recognition_state="uncertain",
        )
    ]

    res = pm._analyze_sync(_save_image(tmp_path), photo_id="p-no-iqa")
    assert res.best is not None
    assert res.best.quality.combined == pytest.approx(0.5)
    assert res.best.grade == QualityGrade.RECORD
    # Uncertain species preserves candidates for review without populating confirmed species name
    assert res.best.species is None
    assert len(res.best.species_candidates) == 1


def test_analyze_sync_isolates_species_exception_and_rejects_closed_pipeline(
    tmp_path: Path,
) -> None:
    pm = PipelineManager(Settings(data_dir=tmp_path))
    pm._detector = MagicMock()
    pm._detector.detect.return_value = [BoundingBox(x1=20, y1=20, x2=150, y2=150, confidence=0.95)]
    pm._species = MagicMock()
    pm._species.classify.side_effect = RuntimeError("MPS OOM")

    res = pm._analyze_sync(_save_image(tmp_path), photo_id="p-sp-err")
    assert res.best is not None
    assert res.best.species is None
    assert res.best.species_candidates == []

    pm.close()
    with pytest.raises(RuntimeError, match="Pipeline closed"):
        pm._analyze_sync(_save_image(tmp_path, "b.jpg"), photo_id="p-closed")
