# pyright: basic
"""Dual-model IQA: CLIPIQA+ and HyperIQA quality assessment."""

from __future__ import annotations

import math
import threading
import time
from typing import Literal, TypeAlias

import cv2
import numpy as np
from numpy.typing import NDArray
from PIL import Image

from engine.pipeline.models import BoundingBox, Keypoint, PoseInfo, QualityScores

# Type alias for ONNX InferenceSession (avoid import at module level for testability)
OrtSession: TypeAlias = object  # onnxruntime.InferenceSession

# pyiqa 的 CLIPIQA+/HyperIQA ONNX 图内部已经做各自的 normalization
# （CLIPIQA+ 用 CLIP mean/std，HyperIQA 用 ImageNet mean/std）。
# 这里仅负责把任意 crop 变成 raw RGB 0-1 的 224×224 tensor。
IQA_INPUT_SIZE = 224
IQA_NONFINITE_FALLBACK_SCORE = 0.5


def compute_head_eye_sharpness(
    image: NDArray[np.uint8],
    bbox: BoundingBox,
    pose: PoseInfo | None,
    *,
    eye_threshold: float = 0.42,
    head_threshold: float = 0.45,
) -> tuple[float | None, Literal["eye", "head", "none"]]:
    """Measure local Laplacian energy around visible landmarks in oriented RGB pixels."""
    try:
        if (
            pose is None
            or not isinstance(image, np.ndarray)
            or image.dtype != np.uint8
            or image.ndim != 3
            or image.shape[2] != 3
            or image.size == 0
        ):
            return None, "none"
        height, width = image.shape[:2]
        x1, y1, x2, y2 = bbox.x1, bbox.y1, bbox.x2, bbox.y2
        if not (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height):
            return None, "none"

        bird_size = min(x2 - x1, y2 - y1)
        if bird_size < 5:
            return None, "none"
        regions: tuple[
            tuple[Literal["eye", "head"], bool, tuple[Keypoint, ...], float, float], ...
        ] = (
            ("eye", pose.eye_visible, (pose.left_eye, pose.right_eye), eye_threshold, 0.10),
            ("head", pose.head_visible, (pose.bill, pose.crown, pose.nape), head_threshold, 0.15),
        )
        for source, visible, points, threshold, fraction in regions:
            if not visible:
                continue
            # Scale the window to the bird, with a minimum patch and a cap for close-ups.
            radius = max(4, min(64, round(bird_size * fraction)))
            energies: list[float] = []
            for point in points:
                if not (
                    math.isfinite(point.confidence)
                    and point.confidence >= threshold
                    and 0 <= point.x < width
                    and 0 <= point.y < height
                ):
                    continue
                x, y = math.floor(point.x), math.floor(point.y)
                crop = image[
                    max(0, y - radius) : min(height, y + radius + 1),
                    max(0, x - radius) : min(width, x + radius + 1),
                ]
                if min(crop.shape[:2]) < 5:
                    continue
                gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
                laplacian = cv2.Laplacian(gray, cv2.CV_32F)
                # Exclude the filter border so the score reflects measured pixels.
                energies.append(float(np.mean(laplacian[1:-1, 1:-1] ** 2)))
            if energies:
                energy = sum(energies) / len(energies)
                return energy / (energy + 100.0), source
    except Exception:
        # Malformed input or an OpenCV failure should leave sharpness unavailable.
        pass
    return None, "none"


def _preprocess_for_iqa(crop: NDArray[np.float32] | NDArray[np.uint8]) -> NDArray[np.float32]:
    """Resize to 224×224 raw RGB 0-1 + CHW + batch → [1, 3, 224, 224]."""
    pil = (
        Image.fromarray(crop)
        if crop.dtype == np.uint8
        else Image.fromarray(np.rint(np.clip(crop, 0.0, 1.0) * 255.0).astype(np.uint8))
    )
    pil = pil.resize((IQA_INPUT_SIZE, IQA_INPUT_SIZE), Image.Resampling.BICUBIC)
    arr = np.asarray(pil, dtype=np.float32) / 255.0
    chw = np.ascontiguousarray(arr.transpose(2, 0, 1))
    return chw[np.newaxis, ...]


def _sanitize_iqa_score(value: float) -> float:
    if not math.isfinite(value):
        return IQA_NONFINITE_FALLBACK_SCORE
    return max(0.0, min(1.0, value))


class QualityAssessor:
    """Wraps CLIPIQA+ and HyperIQA ONNX models for image quality assessment.

    Both models: float32 [1, 3, 224, 224] raw RGB 0-1 → [1, 1] score 0-1.
    Input crops are auto-resized in this class. ImageNet normalization lives inside
    the exported PyIQA ONNX graphs, so callers must not normalize before inference.

    CLIPIQA+ is fed a larger semantic/composition crop; HyperIQA is fed a tighter
    technical crop around the bird subject.
    """

    def __init__(
        self,
        clipiqa_session: OrtSession,
        hyperiqa_session: OrtSession,
        clipiqa_weight: float = 0.40,
        hyperiqa_weight: float = 0.60,
    ) -> None:
        self._clipiqa = clipiqa_session
        self._hyperiqa = hyperiqa_session
        self._clipiqa_weight = clipiqa_weight
        self._hyperiqa_weight = hyperiqa_weight

        # Cache I/O names
        self._clip_in: str = clipiqa_session.get_inputs()[0].name  # type: ignore[union-attr]
        self._clip_out: str = clipiqa_session.get_outputs()[0].name  # type: ignore[union-attr]
        self._hyper_in: str = hyperiqa_session.get_inputs()[0].name  # type: ignore[union-attr]
        self._hyper_out: str = hyperiqa_session.get_outputs()[0].name  # type: ignore[union-attr]
        self._tls = threading.local()

    def last_timings_ms(self) -> tuple[float, float]:
        """Return (clipiqa_ms, hyperiqa_ms) for the most recent `assess()` call on this thread."""
        return (
            float(getattr(self._tls, "clipiqa_ms", 0.0)),
            float(getattr(self._tls, "hyperiqa_ms", 0.0)),
        )

    def assess(
        self,
        semantic_crop: NDArray[np.float32] | NDArray[np.uint8],
        technical_crop: NDArray[np.float32] | NDArray[np.uint8] | None = None,
    ) -> QualityScores:
        """Assess quality using separate semantic and technical crops.

        Args:
            semantic_crop: Larger crop [H, W, 3] for CLIPIQA+.
            technical_crop: Tighter subject crop [H, W, 3] for HyperIQA.
                When omitted, falls back to semantic_crop for backward compatibility.

        Returns:
            QualityScores with individual and combined scores.
        """
        semantic_tensor = _preprocess_for_iqa(semantic_crop)
        technical_tensor = _preprocess_for_iqa(
            technical_crop if technical_crop is not None else semantic_crop
        )

        # CLIPIQA+: semantic / composition quality, output [1, 1]
        t_clip = time.perf_counter()
        clip_out = self._clipiqa.run(  # type: ignore[union-attr]
            [self._clip_out],
            {self._clip_in: semantic_tensor},
        )
        clip_ms = (time.perf_counter() - t_clip) * 1000
        clip_score = float(clip_out[0].flat[0])

        # HyperIQA: technical subject quality, output [1, 1]
        t_hyper = time.perf_counter()
        hyper_out = self._hyperiqa.run(  # type: ignore[union-attr]
            [self._hyper_out],
            {self._hyper_in: technical_tensor},
        )
        hyper_ms = (time.perf_counter() - t_hyper) * 1000
        self._tls.clipiqa_ms = clip_ms
        self._tls.hyperiqa_ms = hyper_ms
        hyper_score = float(hyper_out[0].flat[0])

        # Clamp scores to [0, 1]. NaN/Inf must be handled before max/min:
        # Python comparisons leave NaN untouched, which would poison grading.
        clip_score = _sanitize_iqa_score(clip_score)
        hyper_score = _sanitize_iqa_score(hyper_score)

        combined = self._clipiqa_weight * clip_score + self._hyperiqa_weight * hyper_score

        return QualityScores(
            clipiqa=clip_score,
            hyperiqa=hyper_score,
            combined=combined,
        )
