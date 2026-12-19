# pyright: basic
"""Image loading, resizing, normalization, and bbox cropping utilities."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from engine.core.orientation import orient_array, raw_orientation

# RAW 格式扩展名（rawpy 支持）
RAW_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".cr2",
        ".cr3",
        ".nef",
        ".arw",
        ".orf",
        ".rw2",
        ".raf",
        ".dng",
        ".pef",
        ".srw",
    }
)

# 常规图片扩展名
IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".png",
        ".tiff",
        ".tif",
        ".bmp",
        ".webp",
    }
)

# 所有支持的扩展名
SUPPORTED_EXTENSIONS: frozenset[str] = IMAGE_EXTENSIONS | RAW_EXTENSIONS


# ImageNet 标准化（与 DINOv3 训练一致）
IMAGENET_MEAN: tuple[float, float, float] = (0.485, 0.456, 0.406)
IMAGENET_STD: tuple[float, float, float] = (0.229, 0.224, 0.225)

# 单尺度 384×384 — v4 LoRA/reject 训练口径
DEFAULT_IMAGE_SIZE = 384

# Bbox margin 与 v4 训练/导出口径一致
BBOX_MARGIN = 0.15


def expand_bbox_to_square(
    xc_norm: float,
    yc_norm: float,
    w_norm: float,
    h_norm: float,
    image_w: int,
    image_h: int,
    margin: float = BBOX_MARGIN,
    min_side_frac: float = 0.0,
) -> tuple[int, int, int, int]:
    """YOLO bbox（归一化）→ v4 训练同口径的原图像素空间方形 crop。

    dino v4 使用 pixel bbox + 15% margin，再 Resize(384)+CenterCrop(384)。
    `min_side_frac` 仅保留为 legacy fallback；v4 默认配置为 0，不强制把小鸟裁切放大。
    """
    x1 = (xc_norm - w_norm / 2.0) * image_w
    x2 = (xc_norm + w_norm / 2.0) * image_w
    y1 = (yc_norm - h_norm / 2.0) * image_h
    y2 = (yc_norm + h_norm / 2.0) * image_h
    x1, x2 = sorted((max(0.0, x1), min(float(image_w), x2)))
    y1, y2 = sorted((max(0.0, y1), min(float(image_h), y2)))
    bw = max(2.0, x2 - x1)
    bh = max(2.0, y2 - y1)
    cx = (x1 + x2) / 2.0
    cy = (y1 + y2) / 2.0
    side = max(bw, bh) * (1.0 + margin)
    if min_side_frac > 0:
        side = max(side, min_side_frac * min(image_w, image_h))
    side = min(side, float(max(image_w, image_h)))
    left = int(round(cx - side / 2.0))
    top = int(round(cy - side / 2.0))
    right = int(round(cx + side / 2.0))
    bottom = int(round(cy + side / 2.0))
    if left < 0:
        right -= left
        left = 0
    if top < 0:
        bottom -= top
        top = 0
    if right > image_w:
        left -= right - image_w
        right = image_w
    if bottom > image_h:
        top -= bottom - image_h
        bottom = image_h
    left = max(0, left)
    top = max(0, top)
    right = min(image_w, right)
    bottom = min(image_h, bottom)
    if right - left < 16 or bottom - top < 16:
        return 0, 0, image_w, image_h
    return left, top, right, bottom


def load_image_u8(path: Path) -> NDArray[np.uint8]:
    """Load an image file in display orientation as uint8 RGB [H, W, 3] in [0, 255].

    Keeps full-resolution 24-45 MP photos in compact uint8 (134 MB vs 536 MB float32),
    converting to float32 lazily only on resized 1280px tensors and small bird crops.
    """
    suffix = path.suffix.lower()

    if suffix in RAW_EXTENSIONS:
        return _load_raw_u8(path)
    if suffix in IMAGE_EXTENSIONS:
        return _load_pillow_u8(path)

    msg = f"Unsupported image format: {suffix}"
    raise ValueError(msg)


def load_image(path: Path) -> NDArray[np.float32]:
    """Load an image file and return as float32 RGB array [H, W, 3] in range [0, 1].

    Supports JPEG/PNG/TIFF/BMP/WebP via Pillow, and RAW formats via rawpy.
    """
    pixels = load_image_u8(path).astype(np.float32)
    # Normalize in place instead of allocating a second 45 MP float32 buffer.
    pixels /= 255.0
    return pixels


def _load_pillow_u8(path: Path) -> NDArray[np.uint8]:
    """Load standard image via Pillow，应用 EXIF Orientation，返回 uint8 RGB。"""
    from PIL import ImageOps

    with Image.open(path) as img:
        img = ImageOps.exif_transpose(img) or img
        if img.mode != "RGB":
            img = img.convert("RGB")
        return np.array(img, dtype=np.uint8, copy=True)


def _load_pillow(path: Path) -> NDArray[np.float32]:
    """Load standard image via Pillow，应用 EXIF Orientation。

    必须 exif_transpose：缩略图（thumbnail._load_source_image）和扫描时存的 width/height
    都是按"拍出来人眼看到的方向"处理。如果这里不转，inference 在原始像素方向跑，
    YOLO/pose 输出的坐标就和前端展示的旋转后的图对不上 → bbox/姿态点偏移。
    """
    arr = _load_pillow_u8(path).astype(np.float32)
    arr /= 255.0
    return arr


def _load_raw_u8(path: Path) -> NDArray[np.uint8]:
    """Load RAW image via rawpy，应用 EXIF Orientation，返回 uint8 RGB。

    禁用 rawpy 自动旋转，再由公共方向函数转换一次。
    Pillow 无法读取 RAW EXIF 时，使用 LibRaw sizes.flip 保留相机方向。
    """
    import rawpy

    with rawpy.imread(str(path)) as raw:
        orientation = raw_orientation(path, int(raw.sizes.flip))
        # Disable LibRaw auto-rotation: the common EXIF transform owns it once.
        rgb = raw.postprocess(
            use_camera_wb=True,
            output_bps=8,
            no_auto_bright=True,
            user_flip=0,
        )
    return orient_array(rgb, orientation)


def _load_raw(path: Path) -> NDArray[np.float32]:
    """Load RAW image via rawpy，应用 EXIF Orientation。"""
    pixels = _load_raw_u8(path).astype(np.float32)
    pixels /= 255.0
    return pixels


# YOLO 标准 letterbox 填充值：114/255 ≈ 0.447（训练时一致）
YOLO_LETTERBOX_FILL: float = 114.0 / 255.0


def resize_letterbox(
    image: NDArray[np.float32] | NDArray[np.uint8],
    target_size: int,
) -> tuple[NDArray[np.float32], float, tuple[int, int]]:
    """Resize image with letterboxing — 严格对齐 yolo26l-bird MODEL_CARD §5.5 参考实现。

    与 deploy 包 inference_example.py::letterbox 完全一致：
    - 长边等比缩放，**用 int(round(...))** 计算新尺寸（不是 int 截断 — 截断会
      引入 ±1px 偏差，CoreML EP 对预处理偏差很敏感，会放大成 bbox 错位）
    - **cv2.resize + INTER_LINEAR** 重采样（不是 PIL LANCZOS — 训练 pipeline
      用的就是 cv2 INTER_LINEAR，inference 用相同算法保持 train-test 分布一致）
    - 114/255 灰度填充（YOLO 系列约定）
    - 居中放置缩放后的图

    支持 uint8 [0, 255] 与 float32 [0, 1] 两种输入：uint8 路径先用 SIMD
    cv2.resize 缩到目标尺寸再转 float32/255，避免对整张 45 MP 原图分配 536 MB float32。

    Args:
        image: Input image [H, W, 3] float32 0-1 or uint8 0-255.
        target_size: Target square dimension (e.g. 1280).

    Returns:
        (resized_image, scale, (pad_top, pad_left))
    """
    import cv2

    h, w = image.shape[:2]
    if h <= 0 or w <= 0:
        msg = f"Invalid image dimensions for letterbox resize: {h}x{w}"
        raise ValueError(msg)
    scale = target_size / max(h, w)

    # ⚠ 必须用 round() — int() 截断会造成 ±1px 误差被 CoreML EP 放大成
    # bbox 几何错位（验证：MODEL_CARD §5.5.9 + 用户实测 a56b80a 撞过此坑）
    # 极端长宽比（如 1×2000 裁切）时 clamp 下限为 1，防止 cv2.resize 收到 0 维崩溃。
    new_h = max(1, int(round(h * scale)))
    new_w = max(1, int(round(w * scale)))

    resized_raw = cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    if image.dtype == np.uint8:
        resized: NDArray[np.float32] = np.asarray(resized_raw, dtype=np.float32) * (1.0 / 255.0)
    else:
        resized = np.asarray(resized_raw, dtype=np.float32)

    # 114/255 灰度填充
    canvas = np.full((target_size, target_size, 3), YOLO_LETTERBOX_FILL, dtype=np.float32)
    pad_top = (target_size - new_h) // 2
    pad_left = (target_size - new_w) // 2
    canvas[pad_top : pad_top + new_h, pad_left : pad_left + new_w] = resized

    return canvas, scale, (pad_top, pad_left)


def expand_for_iqa(
    image: NDArray[np.float32] | NDArray[np.uint8],
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    expand: float = 2.5,
    max_aspect_ratio: float = 2.0,
) -> NDArray[np.float32] | NDArray[np.uint8]:
    """For IQA: 同比例放大 bbox，限制纵横比，保不出原图。

    与 crop_bbox 的紧裁切不同，此函数让 IQA 模型看到"鸟 + 周边构图（背景虚化、
    前景关系）"——这正是鸟摄美学评判的核心。

    步骤：
      1. 中心对齐 expand 倍放大
      2. 纵横比超 max_aspect_ratio（长/短）→ 补足短边降比例
      3. cap 到原图尺寸（防扩展后比原图大）
      4. shift 让结果框完全留在原图内（中心尽量贴 bbox 原中心）

    Args:
        image: [H, W, 3] float32 0-1
        x1,y1,x2,y2: bbox 坐标（原图空间）
        expand: 放大倍数（默认 2.5，鸟占画面 ~1/2.5²=16% 面积时刚好满框）
        max_aspect_ratio: 长边/短边上限（默认 2.0，超过则补短边）

    Returns:
        Cropped image region [crop_H, crop_W, 3]
    """
    h, w = image.shape[:2]
    bw = x2 - x1
    bh = y2 - y1
    if bw <= 0 or bh <= 0:
        return image[0:1, 0:1, :]

    cx = (x1 + x2) / 2
    cy = (y1 + y2) / 2

    # 1) 同比例放大
    tw = bw * expand
    th = bh * expand

    # 2) 纵横比限制：长边 / 短边 <= max_aspect_ratio
    if tw > th * max_aspect_ratio:
        th = tw / max_aspect_ratio
    elif th > tw * max_aspect_ratio:
        tw = th / max_aspect_ratio

    # 3) cap 到原图尺寸（防扩展后比原图大）
    tw = min(tw, float(w))
    th = min(th, float(h))

    # 4) 中心对齐目标框，超界 shift（中心尽量靠 bbox）
    fx1 = cx - tw / 2
    fy1 = cy - th / 2
    fx2 = fx1 + tw
    fy2 = fy1 + th
    if fx1 < 0:
        fx2 -= fx1
        fx1 = 0.0
    if fy1 < 0:
        fy2 -= fy1
        fy1 = 0.0
    if fx2 > w:
        fx1 -= fx2 - w
        fx2 = float(w)
    if fy2 > h:
        fy1 -= fy2 - h
        fy2 = float(h)
    fx1 = max(0.0, fx1)
    fy1 = max(0.0, fy1)

    # 与 resize_letterbox 一致用 round 而非 int 截断 — int() 系统性向 0 截断导致
    # 边角 1-2 px 偏移,后续 pose `_in_box` 判定边界鸟头/眼时可能误判 not visible,
    # 直接降两档(usable→reject)。round 把舍入分散到 ±0.5 px,无系统性偏置。
    ix1 = int(round(fx1))
    iy1 = int(round(fy1))
    ix2 = int(round(fx2))
    iy2 = int(round(fy2))
    if ix2 <= ix1 or iy2 <= iy1:
        return image[0:1, 0:1, :]
    return image[iy1:iy2, ix1:ix2, :].copy()


def crop_bbox(
    image: NDArray[np.float32] | NDArray[np.uint8],
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    expand_ratio: float = 1.0,
) -> NDArray[np.float32] | NDArray[np.uint8]:
    """Crop a bounding box region from image.

    Args:
        image: Source image [H, W, 3] float32 0-1.
        x1, y1, x2, y2: Bbox coordinates in original image space.
        expand_ratio: Box expansion ratio (1.0 = no expansion).

    Returns:
        Cropped image region [crop_H, crop_W, 3].
    """
    crop, _ = crop_bbox_with_origin(image, x1, y1, x2, y2, expand_ratio)
    return crop


def crop_bbox_with_origin(
    image: NDArray[np.float32] | NDArray[np.uint8],
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    expand_ratio: float = 1.0,
) -> tuple[NDArray[np.float32] | NDArray[np.uint8], tuple[int, int]]:
    """Return the exact pixel origin used by the expanded, clipped crop."""
    h, w = image.shape[:2]

    if expand_ratio != 1.0:
        cx = (x1 + x2) / 2
        cy = (y1 + y2) / 2
        bw = (x2 - x1) * expand_ratio
        bh = (y2 - y1) * expand_ratio
        x1 = cx - bw / 2
        y1 = cy - bh / 2
        x2 = cx + bw / 2
        y2 = cy + bh / 2

    # Clamp to image bounds. 与 resize_letterbox 一致用 round 而非 int 截断 —
    # 截断系统性向 0 偏移 1 px,与训练 pipeline / letterbox 不一致;边角鸟在 pose
    # `_in_box` 边界时会被误判 not visible 从而降档。
    ix1 = max(0, int(round(x1)))
    iy1 = max(0, int(round(y1)))
    ix2 = min(w, int(round(x2)))
    iy2 = min(h, int(round(y2)))

    if ix2 <= ix1 or iy2 <= iy1:
        # Degenerate box, return 1x1 pixel
        return image[0:1, 0:1, :].copy(), (0, 0)

    return image[iy1:iy2, ix1:ix2, :].copy(), (ix1, iy1)


def to_chw(image: NDArray[np.float32]) -> NDArray[np.float32]:
    """Transpose image from [H, W, C] to [C, H, W]."""
    return np.ascontiguousarray(image.transpose(2, 0, 1))


def to_batch(image: NDArray[np.float32]) -> NDArray[np.float32]:
    """Add batch dimension: [C, H, W] → [1, C, H, W]."""
    return np.expand_dims(image, axis=0)
