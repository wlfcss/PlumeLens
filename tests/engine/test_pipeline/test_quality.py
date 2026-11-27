"""Tests for dual-model IQA quality assessor (mocked ONNX sessions)."""

from unittest.mock import MagicMock

import cv2
import numpy as np
import pytest
from engine.pipeline.models import BoundingBox, Keypoint, PipelineResult, PoseInfo, QualityScores
from engine.pipeline.quality import QualityAssessor, compute_head_eye_sharpness


def _make_iqa_session(output_value: float, output_shape: tuple[int, ...]) -> MagicMock:
    """Create a mock IQA ONNX session."""
    session = MagicMock()
    mock_input = MagicMock()
    mock_input.name = "input"
    mock_output = MagicMock()
    mock_output.name = "output"
    session.get_inputs.return_value = [mock_input]
    session.get_outputs.return_value = [mock_output]
    session.run.return_value = [np.full(output_shape, output_value, dtype=np.float32)]
    return session


class TestQualityAssessor:
    """Test quality scoring with mocked ONNX sessions."""

    def test_combined_score_weighted(self) -> None:
        clipiqa_session = _make_iqa_session(0.8, (1, 1))
        hyperiqa_session = _make_iqa_session(0.6, (1, 1, 1))
        assessor = QualityAssessor(
            clipiqa_session,
            hyperiqa_session,
            clipiqa_weight=0.40,
            hyperiqa_weight=0.60,
        )

        crop = np.random.rand(100, 100, 3).astype(np.float32)
        scores = assessor.assess(crop)

        assert scores.clipiqa == pytest.approx(0.8)
        assert scores.hyperiqa == pytest.approx(0.6)
        assert scores.combined == pytest.approx(0.40 * 0.8 + 0.60 * 0.6)

    def test_scores_clamped(self) -> None:
        # Simulate model returning slightly out of range
        clipiqa_session = _make_iqa_session(1.1, (1, 1))
        hyperiqa_session = _make_iqa_session(-0.1, (1, 1, 1))
        assessor = QualityAssessor(
            clipiqa_session,
            hyperiqa_session,
            clipiqa_weight=0.40,
            hyperiqa_weight=0.60,
        )

        crop = np.random.rand(50, 50, 3).astype(np.float32)
        scores = assessor.assess(crop)

        assert scores.clipiqa == 1.0
        assert scores.hyperiqa == 0.0

    def test_nonfinite_scores_fall_back_to_neutral(self) -> None:
        clipiqa_session = _make_iqa_session(float("nan"), (1, 1))
        hyperiqa_session = _make_iqa_session(float("inf"), (1, 1, 1))
        assessor = QualityAssessor(
            clipiqa_session,
            hyperiqa_session,
            clipiqa_weight=0.40,
            hyperiqa_weight=0.60,
        )

        crop = np.random.rand(50, 50, 3).astype(np.float32)
        scores = assessor.assess(crop)

        assert scores.clipiqa == pytest.approx(0.5)
        assert scores.hyperiqa == pytest.approx(0.5)
        assert scores.combined == pytest.approx(0.5)

    def test_uses_separate_semantic_and_technical_crops(self) -> None:
        clipiqa_session = _make_iqa_session(0.7, (1, 1))
        hyperiqa_session = _make_iqa_session(0.4, (1, 1, 1))
        assessor = QualityAssessor(
            clipiqa_session,
            hyperiqa_session,
            clipiqa_weight=0.40,
            hyperiqa_weight=0.60,
        )

        semantic_crop = np.zeros((120, 180, 3), dtype=np.float32)
        technical_crop = np.ones((60, 60, 3), dtype=np.float32)
        scores = assessor.assess(
            semantic_crop=semantic_crop,
            technical_crop=technical_crop,
        )

        clip_input = clipiqa_session.run.call_args.args[1]["input"]
        hyper_input = hyperiqa_session.run.call_args.args[1]["input"]
        assert not np.allclose(clip_input, hyper_input)
        assert clip_input.min() == pytest.approx(0.0)
        assert clip_input.max() == pytest.approx(0.0)
        assert hyper_input.min() == pytest.approx(1.0)
        assert hyper_input.max() == pytest.approx(1.0)
        assert scores.clipiqa == pytest.approx(0.7)
        assert scores.hyperiqa == pytest.approx(0.4)


def test_quality_scores_defaults_and_legacy_pipeline_result() -> None:
    legacy_scores = {"clipiqa": 0.8, "hyperiqa": 0.6, "combined": 0.68}
    scores = QualityScores.model_validate(legacy_scores)
    assert (scores.eye_sharpness, scores.sharpness_source) == (None, "none")
    bbox = BoundingBox(x1=0, y1=0, x2=64, y2=64, confidence=0.9)
    result = PipelineResult(
        photo_id="legacy",
        detections=[{"bbox": bbox, "quality": scores, "grade": "usable"}],
        best={"bbox": bbox, "quality": scores, "grade": "usable"},
        bird_count=1,
        pipeline_version="v2-legacy",
        duration_ms=10,
    )
    legacy_json = result.model_dump_json(
        exclude={
            "detections": {"__all__": {"quality": {"eye_sharpness", "sharpness_source"}}},
            "best": {"quality": {"eye_sharpness", "sharpness_source"}},
        }
    )
    assert "eye_sharpness" not in legacy_json
    assert "sharpness_source" not in legacy_json
    assert PipelineResult.model_validate_json(legacy_json) == result


@pytest.mark.parametrize(("score", "source"), [(0.25, "eye"), (0.75, "head"), (None, "none")])
def test_quality_scores_sharpness_json_round_trip(score, source) -> None:
    scores = QualityScores(
        clipiqa=0.8, hyperiqa=0.6, combined=0.68, eye_sharpness=score, sharpness_source=source
    )
    assert QualityScores.model_validate_json(scores.model_dump_json()) == scores


@pytest.fixture
def sharpness_inputs():
    pattern = np.indices((64, 64)).sum(axis=0) % 2 * 255
    image = np.repeat(pattern.astype(np.uint8)[..., None], 3, axis=2)
    bbox = BoundingBox(x1=0, y1=0, x2=64, y2=64, confidence=0.9)
    eye = Keypoint(x=32, y=32, confidence=0.8)
    head = Keypoint(x=38, y=28, confidence=0.8)
    pose = PoseInfo(
        bill=head,
        crown=head,
        nape=head,
        left_eye=eye,
        right_eye=eye,
        eye_visible=True,
        head_visible=True,
    )
    return image, bbox, pose


def test_local_sharpness_prefers_eyes_and_distinguishes_blur(sharpness_inputs) -> None:
    image, bbox, pose = sharpness_inputs
    blurred = cv2.GaussianBlur(image, (7, 7), 2)
    sharp_score, sharp_source = compute_head_eye_sharpness(image, bbox, pose)
    blurred_score, blurred_source = compute_head_eye_sharpness(blurred, bbox, pose)
    assert sharp_source == blurred_source == "eye"
    assert 0.0 <= blurred_score < sharp_score <= 1.0


@pytest.mark.parametrize(("eye_visible", "eye_threshold"), [(False, 0.42), (True, 0.81)])
def test_local_sharpness_falls_back_to_head(sharpness_inputs, eye_visible, eye_threshold) -> None:
    image, bbox, pose = sharpness_inputs
    pose.eye_visible = eye_visible
    score, source = compute_head_eye_sharpness(
        image, bbox, pose, eye_threshold=eye_threshold, head_threshold=0.8
    )
    assert source == "head"
    assert 0.0 <= score <= 1.0


def test_local_sharpness_requires_visible_qualifying_keypoints(sharpness_inputs) -> None:
    image, bbox, pose = sharpness_inputs
    assert compute_head_eye_sharpness(image, bbox, None) == (None, "none")
    assert compute_head_eye_sharpness(
        image, bbox, pose, eye_threshold=0.81, head_threshold=0.81
    ) == (None, "none")
    pose.eye_visible = pose.head_visible = False
    assert compute_head_eye_sharpness(image, bbox, pose) == (None, "none")


@pytest.mark.parametrize(
    "update",
    [{"x1": float("nan")}, {"y2": float("inf")}, {"x1": -1}, {"x2": 65}, {"x2": 0}, {"y2": 4}],
)
def test_local_sharpness_rejects_invalid_boxes(sharpness_inputs, update) -> None:
    image, bbox, pose = sharpness_inputs
    assert compute_head_eye_sharpness(image, bbox.model_copy(update=update), pose) == (None, "none")


@pytest.mark.parametrize(
    ("x", "y", "confidence"),
    [
        (float("nan"), 32, 0.9),
        (32, float("inf"), 0.9),
        (64, 32, 0.9),
        (32, -1, 0.9),
        (32, 32, float("inf")),
    ],
)
def test_local_sharpness_rejects_invalid_keypoints(sharpness_inputs, x, y, confidence) -> None:
    image, bbox, pose = sharpness_inputs
    outside = Keypoint(x=x, y=y, confidence=confidence)
    pose.bill = pose.crown = pose.nape = pose.left_eye = pose.right_eye = outside
    assert compute_head_eye_sharpness(image, bbox, pose) == (None, "none")


@pytest.mark.parametrize(
    "image",
    [
        None,
        np.zeros((0, 64, 3), np.uint8),
        np.zeros((64, 64), np.uint8),
        np.zeros((64, 64, 3), np.float32),
        np.zeros((2, 2, 3), np.uint8),
    ],
)
def test_local_sharpness_rejects_invalid_images(sharpness_inputs, image) -> None:
    _, bbox, pose = sharpness_inputs
    assert compute_head_eye_sharpness(image, bbox, pose) == (None, "none")


def test_local_sharpness_ignores_torso_and_low_confidence_keypoints(sharpness_inputs) -> None:
    image, bbox, pose = sharpness_inputs
    pose.belly = Keypoint(x=100, y=100, confidence=0.99)
    pose.right_eye = Keypoint(x=-5, y=100, confidence=0.1)
    score, source = compute_head_eye_sharpness(image, bbox, pose)
    assert source == "eye"
    assert 0.0 <= score <= 1.0
