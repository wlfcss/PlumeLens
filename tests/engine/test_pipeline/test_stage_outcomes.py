"""Contract tests for per-photo stage outcomes."""

from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest
from engine.core.config import Settings
from engine.pipeline import (
    BoundingBox,
    Keypoint,
    PipelineManager,
    PipelineResult,
    PoseInfo,
    QualityGrade,
    QualityScores,
    SpeciesCandidate,
    StageOutcome,
    manager,
)
from engine.pipeline.quality import QualityAssessor
from engine.pipeline.species import SpeciesClassifier
from pydantic import ValidationError


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    checkerboard = (np.indices((200, 300)).sum(axis=0) % 2 * 255).astype(np.uint8)
    image = np.repeat(checkerboard[:, :, None], 3, axis=2)
    monkeypatch.setattr(manager, "load_image_u8", lambda _: image)
    pipeline = PipelineManager(Settings(data_dir=tmp_path))
    pipeline._detector = MagicMock()
    pipeline._detector.detect.return_value = [
        BoundingBox(x1=20, y1=20, x2=80, y2=80, confidence=0.9)
    ]
    return pipeline


def analyze(pipeline):
    result = pipeline._analyze_sync(Path("bird.jpg"), "photo")
    assert result.stage_outcomes.keys() == {"detection", "pose", "quality", "species"}
    return result


def add_second_bird(pipeline):
    pipeline._detector.detect.return_value.append(
        BoundingBox(x1=120, y1=20, x2=180, y2=80, confidence=0.9)
    )


def make_pose(x=40, *, eye_visible=True, posture="perched"):
    point = Keypoint(x=x, y=40, confidence=0.95)
    return PoseInfo(
        bill=point,
        crown=point,
        nape=point,
        left_eye=point,
        right_eye=point,
        head_visible=True,
        eye_visible=eye_visible,
        posture=posture,
    )


def test_stage_outcome_defaults_and_validation():
    assert StageOutcome(status="ok", reason="detected").retryable is False
    with pytest.raises(ValidationError, match="status"):
        StageOutcome(status="invalid", reason="detected")


def test_legacy_json_and_outcomes_round_trip():
    result = PipelineResult.model_validate_json(
        '{"photo_id":"p","detections":[],"best":null,"bird_count":0,'
        '"pipeline_version":"v","duration_ms":1}'
    )
    assert result.stage_outcomes == {}
    result.stage_outcomes = {
        "detection": StageOutcome(status="ok", reason="detected"),
        "pose": StageOutcome(status="failed", reason="stage_error", retryable=True),
        "quality": StageOutcome(status="unavailable", reason="model_unavailable"),
        "species": StageOutcome(status="skipped", reason="gated_out"),
    }
    assert PipelineResult.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("has_birds", [False, True])
def test_detection_and_missing_models(pipeline, fallback, has_birds):
    boxes = pipeline._detector.detect.return_value if has_birds else []
    if fallback:
        pipeline._detector.detect.side_effect = RuntimeError("primary detector failed")
        pipeline._detector_cpu_fallback = MagicMock()
        pipeline._detector_cpu_fallback.detect.return_value = boxes
    else:
        pipeline._detector.detect.return_value = boxes

    result = analyze(pipeline)
    assert result.yolo_cpu_fallback is fallback
    if has_birds:
        assert result.stage_outcomes["detection"] == StageOutcome(
            status="ok", reason="cpu_fallback" if fallback else "detected"
        )
        downstream = StageOutcome(status="unavailable", reason="model_unavailable")
    else:
        assert result.stage_outcomes["detection"] == StageOutcome(status="ok", reason="no_bird")
        downstream = StageOutcome(status="skipped", reason="no_bird")
    for stage in ("pose", "quality", "species"):
        assert result.stage_outcomes[stage] == downstream


@pytest.mark.parametrize("bird_count", [1, 2])
def test_pose_failure_preserves_other_birds_and_downstream_stages(pipeline, bird_count):
    if bird_count == 2:
        add_second_bird(pipeline)
    pose = make_pose(140)
    pipeline._pose = MagicMock()
    pipeline._pose.detect.side_effect = [RuntimeError("pose failed"), pose][:bird_count]
    pipeline._assessor = MagicMock()
    pipeline._assessor.assess.return_value = QualityScores(clipiqa=0.8, hyperiqa=0.8, combined=0.8)
    pipeline._species = MagicMock()
    pipeline._species.classify.return_value = []

    result = analyze(pipeline)

    assert result.stage_outcomes["pose"] == StageOutcome(
        status="failed", reason="stage_error", retryable=True
    )
    assert [bird.pose for bird in result.detections] == [None, pose][:bird_count]
    assert pipeline._assessor.assess.call_count == bird_count
    assert pipeline._species.classify.call_count == bird_count
    assert result.stage_outcomes["quality"] == StageOutcome(status="ok", reason="ok")
    assert result.stage_outcomes["species"] == StageOutcome(status="ok", reason="species_rejected")


@pytest.mark.parametrize("has_pose", [False, True])
def test_pose_success(pipeline, has_pose):
    add_second_bird(pipeline)
    pipeline._pose = MagicMock()
    pipeline._pose.detect.side_effect = [None, make_pose(140) if has_pose else None]
    assert analyze(pipeline).stage_outcomes["pose"] == StageOutcome(
        status="ok", reason="ok" if has_pose else "no_pose"
    )


def test_species_gated_out(pipeline):
    pipeline._settings.species_min_grade = "select"
    pipeline._species = MagicMock()
    assert analyze(pipeline).stage_outcomes["species"] == StageOutcome(
        status="skipped", reason="gated_out"
    )
    pipeline._species.classify.assert_not_called()
    pipeline._species.classify_batch.assert_not_called()


@pytest.mark.parametrize("mode", ["single", "sequential", "batch"])
def test_species_failure_is_retryable(pipeline, mode):
    if mode != "single":
        add_second_bird(pipeline)
    candidate = SpeciesCandidate(canonical_sci="Alcedo atthis", confidence=0.9)
    failure = RuntimeError("classification failed")
    if mode == "batch":
        pipeline._species = MagicMock(spec=SpeciesClassifier)
        pipeline._species.classify_batch.side_effect = failure
    else:
        pipeline._species = MagicMock()
        pipeline._species.classify.side_effect = [failure, [candidate]]

    result = analyze(pipeline)

    assert result.stage_outcomes["species"] == StageOutcome(
        status="failed", reason="stage_error", retryable=True
    )
    assert result.bird_count == (1 if mode == "single" else 2)
    assert result.detections[0].species_candidates == []
    if mode == "sequential":
        assert result.detections[1].species_candidates == [candidate]
    if mode == "batch":
        pipeline._species.classify_batch.assert_called_once()
        pipeline._species.classify.assert_not_called()


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize(
    ("states", "reason"),
    [
        (["recognized"], "recognized"),
        ([None], "recognized"),
        (["uncertain"], "species_uncertain"),
        ([], "species_rejected"),
    ],
)
def test_species_success(pipeline, batch, states, reason):
    candidates = [
        SpeciesCandidate(canonical_sci="Alcedo atthis", confidence=0.9, recognition_state=state)
        for state in states
    ]
    if batch:
        add_second_bird(pipeline)
        pipeline._species = MagicMock(spec=SpeciesClassifier)
        other_candidates = (
            [candidates[0].model_copy(update={"recognition_state": "uncertain"})]
            if candidates
            else []
        )
        pipeline._species.classify_batch.return_value = [other_candidates, candidates]
    else:
        pipeline._species = MagicMock()
        pipeline._species.classify.return_value = candidates

    result = analyze(pipeline)

    assert result.detections[-1].species_candidates == candidates
    assert result.stage_outcomes["species"] == StageOutcome(status="ok", reason=reason)


def test_outcomes_preserve_multibird_quality_and_best_selection(pipeline):
    add_second_bird(pipeline)
    pipeline._pose = MagicMock()
    pipeline._pose.detect.side_effect = [
        make_pose(40, eye_visible=False),
        make_pose(140, posture="flying"),
    ]
    clipiqa = MagicMock()
    clipiqa.run.side_effect = [[np.array([[0.8]])], [np.array([[0.5]])]]
    hyperiqa = MagicMock()
    hyperiqa.run.side_effect = [[np.array([[0.9]])], [np.array([[0.75]])]]
    pipeline._assessor = QualityAssessor(clipiqa, hyperiqa)

    result = analyze(pipeline)

    assert manager._ALGORITHM_VERSION == b"alg:v11-head-eye-local-sharpness"
    assert result.stage_outcomes["quality"] == StageOutcome(status="ok", reason="ok")
    assert result.stage_outcomes["pose"] == StageOutcome(status="ok", reason="ok")
    first, second = result.detections
    assert [first.quality.clipiqa, second.quality.clipiqa] == [0.8, 0.5]
    assert [first.quality.hyperiqa, second.quality.hyperiqa] == [0.9, 0.75]
    assert [first.quality.combined, second.quality.combined] == pytest.approx([0.86, 0.65])
    assert (first.grade, second.grade) == (QualityGrade.USABLE, QualityGrade.SELECT)
    assert (first.quality.sharpness_source, second.quality.sharpness_source) == ("head", "eye")
    # A checkerboard alternating between 0 and 255 has a Laplacian of ±1020.
    sharpness = 1020**2 / (1020**2 + 100)
    assert [first.quality.eye_sharpness, second.quality.eye_sharpness] == pytest.approx(
        [sharpness, sharpness]
    )
    assert result.best is second
