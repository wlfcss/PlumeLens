"""Pydantic schemas for library endpoints."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated, Any, Literal, cast

from pydantic import AfterValidator, BaseModel, Field, PrivateAttr, field_validator, model_validator

from engine.pipeline.models import StageOutcome

# 共用 species_source union：避免 typo 静默通过（schema audit C 修复）
SpeciesSource = Literal[
    "none",
    "model",
    "model_unconfirmed",
    "manual",
    "group_consensus",
    "conflict",
]
SharpnessSource = Literal["eye", "head", "none"]


def _empty_species_candidates() -> list[dict[str, Any]]:
    return []


class LibraryStatus(StrEnum):
    """Library status enum (matches frontend workspace FolderStatus)."""

    IDLE = "idle"
    SCANNING = "scanning"
    HASHING = "hashing"
    ANALYZING_PARTIAL = "analyzing_partial"
    READY = "ready"
    UPDATING = "updating"
    PATH_MISSING = "path_missing"
    EXPORTING = "exporting"
    ERROR = "error"


def _validate_library_root(path: str) -> str:
    if not path.strip() or "\x00" in path:
        raise ValueError("A valid folder path is required")
    return path


LibraryRoot = Annotated[str, AfterValidator(_validate_library_root)]


class ImportLibraryRequest(BaseModel):
    """Request body for POST /library/import."""

    root_path: LibraryRoot = Field(..., description="Absolute path to the folder to import")
    display_name: str | None = Field(
        default=None,
        description="Optional display name; defaults to the folder's base name",
    )
    recursive: bool = Field(default=True, description="Whether to recurse into subdirectories")


class UpdateLibraryRequest(BaseModel):
    """Request body for PATCH /library/{id}."""

    display_name: str = Field(
        ...,
        min_length=1,
        max_length=120,
        description="User-facing folder alias used in the UI and export output folder",
    )


class RelinkLibraryRequest(BaseModel):
    """Request body for POST /library/{id}/relink."""

    root_path: LibraryRoot = Field(
        ..., description="New absolute path for a moved/renamed library folder"
    )


class LibrarySummary(BaseModel):
    """A single library entry as returned by GET /library list."""

    id: str
    display_name: str
    parent_path: str
    root_path: str
    status: LibraryStatus
    total_count: int
    analyzed_count: int
    recursive: bool
    last_opened_at: str
    last_scanned_at: str | None
    last_analyzed_at: str | None


class RelinkLibraryResponse(BaseModel):
    """Result of relinking a moved/renamed source folder."""

    library: LibrarySummary
    previous_root_path: str
    matched_photos: int
    relinked_photos: int
    missing_photos: int
    relinked_companions: int


class BBox(BaseModel):
    """Bounding box in original image coordinates."""

    x1: float
    y1: float
    x2: float
    y2: float
    confidence: float


class Keypoint(BaseModel):
    """Pose keypoint (in original image space)."""

    x: float
    y: float
    confidence: float


class PoseSummary(BaseModel):
    """Visibility and posture used by the library grid and filters."""

    head_visible: bool
    eye_visible: bool
    body_visible: bool = False
    tail_visible: bool = False
    wings_visible: bool = False
    view_angle: str = "unknown"
    facing: str = "unknown"
    posture: str = "unknown"
    posture_confidence: float = 0.0
    posture_method: str = "heuristic"


class PoseDetail(PoseSummary):
    """11 keypoints (5 head + 6 body) + 5 visibility + posture fields.

    v2.1 schema(bird_visibility11 + flight classifier)。所有新字段都有 default,旧 v1 cache JSON
    反序列化时使用默认值,前端拿到 None/false/'unknown',兼容显示。
    """

    # 头部 5 关键点
    bill: Keypoint
    crown: Keypoint
    nape: Keypoint
    left_eye: Keypoint
    right_eye: Keypoint
    # 躯干 6 关键点(v2 新增,默认占位)
    belly: Keypoint = Keypoint(x=0.0, y=0.0, confidence=0.0)
    breast: Keypoint = Keypoint(x=0.0, y=0.0, confidence=0.0)
    back: Keypoint = Keypoint(x=0.0, y=0.0, confidence=0.0)
    tail: Keypoint = Keypoint(x=0.0, y=0.0, confidence=0.0)
    left_wing: Keypoint = Keypoint(x=0.0, y=0.0, confidence=0.0)
    right_wing: Keypoint = Keypoint(x=0.0, y=0.0, confidence=0.0)


class DetectionIdentity(BaseModel):
    """Effective identity and scores shared by library and review birds."""

    index: int = 0
    bbox: BBox
    quality: dict[str, float] | None = None
    sharpness_source: SharpnessSource | None = None
    species: str | None = None
    species_latin: str | None = None
    species_english: str | None = None
    manual_species: bool = False
    species_candidates: list[dict[str, Any]] = Field(default_factory=_empty_species_candidates)
    # 每个 detection 独立的 species_source（多鸟图混合可见性的关键 — 见 routes/library.py
    # 的 _compute_detection_species_source）。photo-level species_source 由 best
    # detection 的 species_source 决定。
    species_source: SpeciesSource = "none"

    @model_validator(mode="before")
    @classmethod
    def _extract_sharpness_source(cls, value: object) -> object:
        if not isinstance(value, Mapping):
            return value
        raw = cast("Mapping[object, object]", value)
        if raw.get("sharpness_source") is not None:
            return raw
        quality = raw.get("quality")
        if not isinstance(quality, Mapping):
            return raw
        raw_source = cast("Mapping[object, object]", quality).get("sharpness_source")
        if raw_source in ("eye", "head", "none"):
            data = dict(raw)
            data["sharpness_source"] = raw_source
            return data
        return raw

    @field_validator("quality", mode="before")
    @classmethod
    def _normalize_quality(cls, value: object) -> object:
        if not isinstance(value, Mapping):
            return value
        raw = cast("Mapping[object, object]", value)
        normalized: dict[object, object] = {}
        for key, score in raw.items():
            if key == "sharpness_source" and score in ("eye", "head", "none"):
                continue
            if key == "eye_sharpness" and score is None:
                continue
            normalized[key] = score
        return normalized


class DetectionSummary(DetectionIdentity):
    pose: PoseSummary | None = None
    candidate_confidence: float | None = None
    candidate_recognition_state: str | None = None
    species_candidates: list[dict[str, Any]] = Field(
        default_factory=_empty_species_candidates, exclude=True
    )


class BirdDetectionSummary(DetectionSummary):
    is_best: bool = False


class BestDetection(DetectionIdentity):
    """Top bird in the photo, including full pose."""

    pose: PoseDetail | None = None


class BirdDetectionDetail(BestDetection):
    """One detected bird, including model candidates and manual species override."""

    is_best: bool = False


class PhotoProjection(BaseModel):
    """Fields shared by the library and deep review."""

    _selection_revision: str | None = PrivateAttr(default=None)
    id: str
    file_path: str
    file_name: str
    input_revision: int = 0
    review_revision: str | None = None
    file_hash: str | None = None
    format: str | None
    width: int | None
    height: int | None
    thumb_grid: str | None
    thumb_preview: str | None
    # JPG/RAW 同名 pair 的 RAW 同伴文件信息(scanner v7 起识别)。无 pair 时全 None。
    # 主 entry 走 file_path,companion 不入 photos 单独 entry,避免重复分析/重复决策。
    companion_path: str | None = None
    companion_format: str | None = None
    companion_size: int | None = None
    country: str | None = None
    province: str | None = None
    city: str | None = None
    district: str | None = None
    place: str | None = None
    created_at: str
    # 拍摄时间 ISO8601，优先级：EXIF DateTimeOriginal > file_mtime > created_at；
    # 用于前端按时间窗口分组（连拍/同场景照片聚合）
    shot_at: str
    # 场景分组 id（同 library 内连续整数）；null 表示尚未跑过场景分组
    scene_id: int | None = None
    # Analysis fields (nullable if analysis not yet run)
    pipeline_version: str | None = None
    grade: str | None = None
    quality_score: float | None = None
    bird_count: int | None = None
    species: str | None = None
    species_latin: str | None = None
    manual_species: bool = False
    # Effective species display source. Raw model output is preserved below so
    # group consensus can stabilize the UI without destroying auditability.
    # photo-level species_source = best detection 的 species_source（见 BestDetection）。
    # model_unconfirmed: 物种 reject head 不确定，或鸟头/关键特征不完整但模型给了识别。
    # 用户在深度复核确认后升级为 manual；group consensus 可覆盖为 group_consensus。
    species_source: SpeciesSource = "none"
    model_species: str | None = None
    model_species_latin: str | None = None
    group_species: str | None = None
    group_species_latin: str | None = None
    group_species_confidence: float | None = None
    group_species_support: int | None = None
    group_species_evidence: int | None = None
    group_species_total: int | None = None
    species_conflict: bool = False
    # Manual layer：人工评级覆盖；null 表示使用系统自动 grade。
    decision: str | None = None
    # 分析任务状态(从 task_queue join)。done = 有 active analysis_results,
    # failed = task DEAD/FAILED(图损坏 / 模型错误,attempts 用尽),pending = 排队中或
    # 处理中或还没 enqueue。UI 用此区分"失败"与"等待"——前者明确告诉用户文件有问题。
    analysis_status: str = "pending"
    # 失败原因的语义 code(供前端 i18n 映射): broken_image / invalid_image /
    # file_missing / timeout / unknown。仅在 analysis_status=failed 时有意义。
    analysis_error_code: str | None = None
    # 原始 error message(英文,来自底层库如 PIL),前端 fallback 显示用。
    analysis_error: str | None = None
    exif: dict[str, Any] | None = None


class PhotoSummary(PhotoProjection):
    """Photo row with compact EXIF, pose and candidate data."""

    best_detection: DetectionSummary | None = None
    detections: list[BirdDetectionSummary] | None = None


class PhotoRow(PhotoProjection):
    """Full photo row including deep review data."""

    # 最佳鸟的检测细节（深度复核要画 bbox / 关键点）
    best_detection: BestDetection | None = None
    detections: list[BirdDetectionDetail] | None = None
    # 结构化管线阶段诊断（仅深度复核 / full 视图透传，避免膨胀大图库摘要）
    stage_outcomes: dict[str, StageOutcome] | None = None


class LibraryDetail(BaseModel):
    """Library detail with summary + embedded photo rows."""

    library: LibrarySummary
    photos: list[PhotoRow] | list[PhotoSummary]
    # Full-folder projections can be compared with selection facets. A single
    # paginated response cannot represent the whole folder and leaves this null.
    projection_revision: str | None = None
    photo_total: int | None = None
    photo_offset: int = 0
    photo_limit: int | None = None
    next_offset: int | None = None
    summary_format: Literal["full", "compact-v1"] | None = None


class PhotoBatchRequest(BaseModel):
    """Request body for POST /library/{id}/photos/batch."""

    photo_ids: list[str] = Field(..., min_length=1, max_length=1_000)
    view: Literal["summary", "full"] = "summary"


class PhotoBatchResponse(BaseModel):
    """Scene-consistent batch photo hydration preserving requested ID order."""

    library_id: str
    projection_revision: str | None = None
    photos: list[PhotoRow] | list[PhotoSummary]


class PhotoReview(BaseModel):
    """Hydrated review data for one photo and its owning library."""

    library_id: str
    photo: PhotoRow
