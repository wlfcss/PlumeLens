# PlumeLens 的 Workbench 规格

[config.toml](config.toml) 复用根目录的 [pyproject.toml](../pyproject.toml)。pytest 从 `tests/engine/` 收集用例，共用夹具在 [conftest.py](../tests/engine/conftest.py)，异步测试需要 `pytest_asyncio.plugin`。修改前端、IPC 或打包时，另按 [开发与构建](../README.md#开发与构建) 和 [CI](../.github/workflows/ci.yml) 验证。

## 按改动查找

| 行为                       | 规格                                            | 实现入口                                                                                                                                |
| -------------------------- | ----------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- |
| 主鸟按最终档位和综合分选择 | [MBBS](specs/multi-bird-best-selection/spec.md) | [manager.py](../engine/pipeline/manager.py)                                                                                             |
| 头眼清晰度、旧结果兼容     | [HELS](specs/head-eye-local-sharpness/spec.md)  | [quality.py](../engine/pipeline/quality.py)、[library.py](../engine/api/schemas/library.py)                                             |
| 各分析阶段状态与原因       | [PSO](specs/pipeline-stage-outcomes/spec.md)    | [models.py](../engine/pipeline/models.py)、[manager.py](../engine/pipeline/manager.py)                                                  |
| 阶段失败且可重试时整张重跑 | [RSR](specs/retryable-stage-reanalysis/spec.md) | [queue.py](../engine/services/queue.py)、[analyzer.py](../engine/services/analyzer.py)、[analysis.py](../engine/api/routes/analysis.py) |

每份 `spec.md` 的 `clause_anchors` 将行为条款映射到 pytest 用例。改测试名称、参数 ID 或文件位置时一起检查映射。保留条款 ID 和变更来源。历史条款里的算法版本记录当次变更的边界，后续变更需结合当前实现及相关条款核对。

## 在根目录复核

安装开发依赖后，可用 Project Workbench 的 `wb config-update .` 校验配置，用 `wb specs` 查看规格与用例绑定。以下命令可直接运行工作区规格绑定的测试，包含参数化用例，无需安装 Workbench。

```bash
uv run python - <<'PY'
import tomllib
from pathlib import Path

import pytest

nodes = set()
for path in sorted(Path(".wb/specs").glob("*/spec.md")):
    _, header, _ = path.read_text(encoding="utf-8").split("+++", 2)
    anchors = tomllib.loads(header)["clause_anchors"]
    for tests in anchors.values():
        nodes.update(tests)
if not nodes:
    raise SystemExit("未找到绑定的测试，请检查工作目录和规格")
raise SystemExit(pytest.main(["-q", "--", *sorted(nodes)]))
PY
```

这组用例覆盖规格列出的行为。完整后端回归用 `uv run pytest -m "not integration"`，模型资产齐备后再跑 `uv run pytest -m integration`。
