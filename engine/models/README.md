# PlumeLens 模型资源

本目录包含 PlumeLens 鸟类照片分析管线所使用的 ONNX 模型、torch species v4 资产与配套元数据。

## 模型总览

| 模型 | 文件 | 大小 | 用途 |
|------|------|------|------|
| YOLOv26l-bird-det v1.1 | `yolo26l-bird-det.onnx` | 99.9 MB | 鸟类目标检测 |
| bird_visibility v2.0 | `bird_visibility11.onnx` | 102.9 MB | 11 关键点(头 5 + 身 6) + 5 visibility + view/facing |
| bird flight classifier v1 | `bird_flight_classifier.onnx` | 41.4 MB | 飞版 / 非飞版二分类，输出 P(fly) |
| CLIPIQA+ | `clipiqa_plus.onnx` | 307.0 MB | 语义画质评估，含 CLIP ViT backbone（**不入 git**） |
| HyperIQA | `hyperiqa.onnx` | 109.4 MB | 技术画质评估，含 ResNet50 backbone 和 HyperNet forward_patch（**不入 git**） |
| DINOv3 species v4 backbone | `species/backbone/model.safetensors` | 606.3 MB | torch/transformers 鸟种特征提取（**不入 git**） |
| DINOv3 species v4 adapter | `species/v4/seed42_adapter.pt` | 33.1 MB | LoRA + species head + reject head → 1591 类三态识别（**不入 git**） |

配套元数据：

| 文件 | 大小 | 内容 |
|------|------|------|
| `bird_visibility11_config.json` | 2 KB | v2 校准阈值(eye/head/body/tail/wings 五项 best_*) |
| `bird_flight_classifier_config.json` | 5 KB | 飞版分类器阈值曲线，产品默认 `P(fly) ≥ 0.35` |
| `manifest.json` | 约 4 KB | 模型语义版本、资产 SHA-256、12 位 revision 与生成时间，供启动校验和设置页展示 |
| `species/canonical_extended.parquet` | 81 KB | 1591 类鸟类分类表（class_id + 中/拉丁/英文名 + IUCN + 保护等级） |
| `species/v4_calibration_policy.json` | 约 10 KB | `balanced_v1` 三态阈值（recognized / uncertain / unrecognized） |
| `species_wiki.parquet` | 约 1 MB | 构建期百科缓存，按当前分类表生成[前端名录与正文](../../resources/species/README.md) |
| `*.MODEL_CARD.md` | — | 各模型交付文档 |

`species_wiki.parquet` schema：`canonical_sci` (主键与 taxonomy 对齐) + `zh_title/zh_extract/zh_url` + `en_title/en_extract/en_url` + `image_url` + `updated_at`。由 [`scripts/fetch_species_wiki.py`](../../scripts/fetch_species_wiki.py) 通过 MediaWiki action API 批量爬取。

**清单内资产合计：约 1.30 GB**，以 `manifest.json` 中的文件大小和 SHA-256 为准。

## 获取与校验

未入 Git 的大模型位于本仓库的 `models-v4` Release；其他模型与元数据随代码提供。下载后在项目根目录恢复，脚本会合并并校验两处资产，下载包中的清单不会覆盖仓库清单：

```bash
gh release download models-v4 --repo wlfcss/PlumeLens --pattern plumelens-models-v4.tar.gz
uv run python scripts/restore_models.py --archive plumelens-models-v4.tar.gz --trusted-manifest engine/models/manifest.json
```

也可把 `--archive` 指向已有的 Windows 便携包 ZIP，从中恢复相同资产。每项权重与元数据都必须匹配已审查清单；不要为绕过校验而重新生成清单。

## Windows 推理后端

Windows 使用经过验证的 ONNX Runtime Windows ML 1.30.1 与 PyTorch ROCm 7.14.1 组合。模型权重与评分规则保持一致，按模型选择后端：

| 模型 | 后端 | 说明 |
| --- | --- | --- |
| YOLO 检测 | Windows ML AMD GPU EP | 仅在本机模型、设备与编译缓存通过校验后启用，否则使用 CPU |
| 姿态、飞版、画质 | DirectML | 顺序执行，关闭 memory pattern；不可用时保留 CPU 路径 |
| DINOv3 鸟种识别 | ROCm PyTorch | 支持的 AMD 设备使用 FP32、eager attention；也可显式指定 CPU |

首次运行随包的 `prepare-windows-gpu.cmd` 准备检测器缓存；不要把一台机器的已验证标记直接用于另一台机器。更换模型、GPU 或后端组件后重新校验。缓存与推理不会改写模型权重。

Windows 与 macOS 构建均从已审查的 `manifest.json` 恢复模型，只复制清单内资产；下载包中的大模型与代码附带的其他资产都须逐项核对大小和 SHA-256。下载包内的清单不能替换仓库清单。Windows 发行包和压缩包还会再次校验。设备目标、依赖版本、测试范围及资源数据见 [Windows 指南](../../WINDOWS.md)。

## 管线调用顺序

```
原图
  ↓ YOLO det (1280, conf=0.5, letterbox 114) → 鸟类 bbox 列表
  ↓ 对每个 bbox 裁切（均基于原片）
  ├─ bbox +10% padding → bird_visibility11 (640) → 11 关键点 + 5 visibility(head/eye/body/tail/wings) + view_angle/facing
  ├─ 同一主体裁切 → bird_flight_classifier (224) → P(fly), posture=flying/perched
  ├─ bbox 2.5× 语义裁切 → CLIPIQA+
  ├─ bbox +10% 技术裁切 → HyperIQA → 综合画质分 → 4 档分级 → 姿态调整
  ├─ 眼部或头部可见关键点 → 局部清晰度（仅供复核）
  └─ 调整后档位达到 species_min_grade 时
     ↓ DINOv3 ViT-L/16 torch backbone (384px) + LoRA → 2048-d 特征
     ↓ species head + reject head → 1591 类 top-K + 三态识别
```

多鸟照片按姿态调整后的档位、综合分依次选主鸟，完全相同时保留先检测到的鸟。选片和羽迹复用已保存的 `best`。检测、姿态、画质、物种四个阶段的诊断写入 `stage_outcomes`。实现见 [PipelineManager](../pipeline/manager.py) 和 [PipelineResult](../pipeline/models.py)。

## 各模型详情

### YOLOv26l-bird-det v1.1

完整规格见 [`yolo26l-bird-det.MODEL_CARD.md`](./yolo26l-bird-det.MODEL_CARD.md)。

- **架构**：YOLO26l（26.2M 参数，NMS-free end-to-end）
- **输入**：float32 [1, 3, 1280, 1280] RGB 0-1，letterbox 114/255 填充
- **输出**：float32 [1, 300, 6] top-k 槽位 (x1,y1,x2,y2,conf,cls)
- **推荐 conf**：0.5（摄影场景）
- **重复框去重**：沿用 v1.0.1 后处理默认 IoU 0.5
- **实拍 holdout**：150 张未见用户实拍 bbox recall 从 v1.0 的 59.0% 提升到 v1.1 的 87.2%
- **原 test baseline**：v1.0 在 4,924 张 test set 上 mAP@0.5=0.927 / Recall=0.919；v1.1 未在该 test set 重新完整评测
- **训练**：v1.0 base 49,236 张 + v1.1 fine-tune 约 22K 数据（绶带鸟用户实拍、DINO 林鸟科属、防遗忘留样）

### bird_visibility v2.0

完整规格见 [`bird_visibility.MODEL_CARD.md`](./bird_visibility.MODEL_CARD.md)。

- **架构**：YOLO26l-pose（25.6M 参数 fused）
- **输入**：float32 [1, 3, 640, 640]
- **输出**：float32 [1, 300, 39],每槽位 = 6 检测字段 + 11 关键点×3 (x, y, conf)
- **关键点顺序**(11):头部 5 `bill, crown, nape, left_eye, right_eye` + 躯干 6 `belly, breast, back, tail, left_wing, right_wing`
- **flip_idx**：`[0, 1, 2, 4, 3, 5, 6, 7, 8, 10, 9]`
- **派生 visibility**(5 项):head / eye / body / tail / wings
- **派生 posture**(3 项):view_angle (frontal/side/back) / facing (left/right) / posture (perched/flying)。当前产品优先使用 `bird_flight_classifier.onnx` 的 `P(fly)`；分类器不可用时才回退到严格的关键点几何启发式。
- **校准阈值**([`bird_visibility11_config.json`](./bird_visibility11_config.json)):
  - `box_threshold` = 0.05(校准值);产品运行默认 `pose_box_threshold` = 0.02,避免遮挡长尾实拍中 box_conf 偏低但关键点可用的结果被整条丢弃
  - `eye_threshold` = 0.40(校准值);产品运行默认 `pose_eye_threshold` = 0.42,UI 标签为"眼可见 / 眼不可见"
  - `head_threshold` = 0.45 / `head_eye_threshold` = 0.40
  - `body_threshold` = 0.30 / `tail_threshold` = 0.40 / `wing_threshold` = 0.40
  - `expanded_box_margin` = 0.15
- **Val F1**:Eye 99.28%,Head 99.91%,Body 99.84%,Tail 96.90%,Wings 97.55%
- **训练**:NABirds 48,562 张,555 种北美鸟类(60 epoch,起点权重 v1 best.pt 5kpt→11kpt 迁移)
- **下游产品规则**:头眼齐全 + posture=flying → grader 上提一档(飞版自动升档,鸟摄精选惯例)

### bird flight classifier v1

- **架构**：YOLO26m-cls，二分类 `fly / nofly`
- **输入**：主体 crop resize + center crop 到 224,RGB 0-1
- **输出**：`[P(fly), P(nofly)]`
- **产品阈值**：`P(fly) ≥ 0.35` 判定飞版
- **验证集**：290 张，最佳阈值 F1 96.43%（precision 94.74%,recall 98.18%）
- **业务定位**：替代旧的飞版几何启发式，降低长尾鸟、侧飞鸟、局部展翼照片的错判；几何规则仅作为分类器缺失时的保守 fallback。

### DINOv3 鸟种分类

模型结构、分类与校准策略如下；Windows 后端选择与依赖验证见 [Windows 指南](../../WINDOWS.md)。

- **架构**：DINOv3-ViT-L/16 (frozen) + q/v LoRA adapter + species head + reject head
- **训练数据**：photos_v4_full + GBIF + eBird/Macaulay + 多学术数据集
- **Test top-1**：seed42 top-1 94.30%，top-5 98.50%，macro 93.90%，reject AUC 0.9106
- **覆盖**：1591 类输出，class_id 与 `canonical_extended.parquet` 一一对应

**推理流程**：

```
bbox crop → square expand(+15%, no forced min side) → Resize(short edge=384)+CenterCrop
  → ImageNet normalize → transformers AutoModel(DINOv3 ViT-L/16)
  → CLS token ⊕ mean(patch tokens) = 2048-d 特征
  → species head softmax + reject head sigmoid
  → balanced_v1 policy → recognized / uncertain / unrecognized
  → top-K → species/canonical_extended.parquet 查询元数据
```

**分类表字段**（`species/canonical_extended.parquet`）：
- `canonical_sci` / `canonical_zh` / `canonical_en` — 拉丁名/中文名/英文名
- `class_id` / `scope` — v4 模型输出下标 / v12 或 extra
- `order_sci` / `family_sci` / `family_zh` — 目/科（拉丁 + 中文）
- `iucn` — LC/NT/VU/EN/CR/NR/DD
- `protect_level` — 一级 / 二级 / null
- `note` — 备注

**重要**：v4 输出是业务三态，不只是 top-1 概率：

- `recognized`：可作为自动物种结论。
- `uncertain`：作为待审候选，不参与组内投票。经人工确认或可信单鸟场景共识修正后，才满足羽迹的来源要求。
- `unrecognized`：拒识，不返回物种候选。

**为什么 species v4 不走 ONNX**：

- RoPE fp16 路径会 NaN，纯 ONNX 导出后准确率明显退化
- CoreML EP 对 ViT 覆盖度差，且旧双尺度 ONNX 路线在 Mac 上慢
- 当前正式路线：torch + transformers；加载权重前先执行 `manifest.json` 完整性校验，初始化时将 48 层 LoRA 权重融合至主干矩阵并支持多鸟批量推理（`classify_batch`）；MPS 与 NVIDIA CUDA 使用 bf16，Windows ROCm 与 CPU 使用 fp32（Windows ROCm 使用 eager attention）。

**大文件分发**

模型包统一提供两份 IQA 权重、DINOv3 backbone 与 adapter。开发机将 IQA 权重放在 `engine/models/`，将物种权重放在其 `species/` 子目录。打包时 [electron-builder](../../electron-builder.yml) 的 `extraResources` 将它们按相同相对路径放入应用资源目录的 `models/`。

### CLIPIQA+ / HyperIQA

由 `scripts/export_iqa_onnx.py` 从 [pyiqa](https://github.com/chaofengc/IQA-PyTorch) 预训练权重导出。

- **输入**：float32 [1, 3, 224, 224]，RGB raw 0-1
- **输出**：[1, 1] score 0-1
- **裁切口径**：CLIPIQA+ 使用 bbox 2.5× 语义/构图裁切；HyperIQA 使用 bbox +10% padding 的主体技术裁切
- **融合权重**：0.40 × CLIPIQA+ + 0.60 × HyperIQA（在 `engine/core/config.py`）— HyperIQA 技术质量(锐度/噪声/曝光)主导,CLIPIQA+ 语义/构图作辅助
- **分级阈值**：`<0.45` 淘汰 / `0.45-0.60` 记录 / `0.60-0.75` 可用 / `≥0.75` 精选

**重要**：`engine/pipeline/quality.py` 的 `QualityAssessor` 只做 resize + CHW。
PyIQA 导出的 ONNX 图内部已经做各自所需的 normalization（CLIPIQA+ 使用 CLIP mean/std，
HyperIQA 使用 ImageNet mean/std）。传入任意 `[H, W, 3] float32 0-1` 的 crop 即可，
不要在 ONNX 外部再次标准化。

**历史教训**：2026-04-12 ~ 2026-04-25 期间项目携带的 IQA ONNX 是 external-data
格式 (`.onnx.data` 伴随文件缺失)，所有 pytest 都 mock 了 ONNX session 导致这个
bug 从未被发现。本次修复 (commit `3daec3f`+) 重新导出为 inline-weights 并新增
`test_integration.py` 加载真实 ONNX 做 smoke test，避免同类 regression。

## 版权说明

- **yolo26l-bird-det.onnx** / **bird_visibility11.onnx** / **DINOv3 鸟种分类 adapter**：由 [wlfcss](https://github.com/wlfcss) 个人训练产出，他人使用需注明来源
- **DINOv3 backbone**：Meta 的 DINOv3 LVD-1689M 预训练权重，遵循 [DINOv3 License](https://github.com/facebookresearch/dinov3/blob/main/LICENSE.md)；发行包附带许可原文，使用与再分发以原文条款为准。
- **CLIPIQA+** / **HyperIQA**：基于公开 IQA 研究模型的 ONNX 导出，遵循原始论文及代码仓库的许可协议
- **species/canonical_extended.parquet**：基于《中国鸟类名录 v12.0》整理
