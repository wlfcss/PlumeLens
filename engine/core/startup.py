"""Progress messages for the Electron startup watchdog."""

from typing import Literal

StartupStage = Literal[
    "server_import",
    "database",
    "model_verification",
    "onnx_models",
    "species",
    "queue_recovery",
    "http_bind",
]


def report_startup(stage: StartupStage) -> None:
    print(f"PLUMELENS_STARTUP {stage}", flush=True)
