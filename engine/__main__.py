"""Entry point for `python -m engine` and PyInstaller-frozen binary.

本模块拉起 uvicorn 服务 PlumeLens Engine（FastAPI app），由 Electron 主进程
作为子进程启动。通过 stdout 打印 `PLUMELENS_PORT <port>` 让主进程读到实际
绑定的端口号（port=0 → 内核分配空闲端口）。

⚠ 关键修复（2026-04-27）：
1. multiprocessing.freeze_support() 必须最先调用 — PyInstaller frozen 二进制 +
   macOS 'spawn' 模式下，torch/transformers/pyarrow 等库内部 spawn 子进程时会
   重新执行整个二进制；没有 freeze_support()，子进程会跑完整 main() →
   加载完整模型 + 启动 uvicorn 听新端口 → **每次实际启动 N 个 engine** →
   每个吃 2GB+ MPS 内存 → 系统秒爆。
2. TOKENIZERS_PARALLELISM=false 关掉 HF tokenizers 内部的并行 worker，
   减少 fork 概率（即便 freeze_support 兜底了，也能少一层）。
3. uvicorn 显式 workers=1 防止意外被 env 覆盖到 multi-worker。
"""

from __future__ import annotations

import multiprocessing
import os
import sys
import threading
from socket import socket


def main() -> None:
    # 关掉 transformers tokenizers 的并行（不需要，会 fork worker）
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

    if "--prepare-windows-gpu" in sys.argv:
        from engine.core.gpu_setup import main as prepare_gpu

        prepare_gpu([value for value in sys.argv[1:] if value != "--prepare-windows-gpu"])
        return

    from engine.core.startup import report_startup

    report_startup("server_import")
    # 延迟 import uvicorn — freeze_support 必须先于任何会 spawn 子进程的代码
    import uvicorn

    class EngineServer(uvicorn.Server):
        async def startup(self, sockets: list[socket] | None = None) -> None:
            if self.should_exit:
                return
            await super().startup(sockets)
            if self.started and not self.should_exit:
                # Let the OS bind port 0 in Uvicorn itself. Report the bound port
                # only after lifespan and socket setup have both succeeded.
                listeners = self.servers[0].sockets
                assert listeners
                print(f"PLUMELENS_PORT {listeners[0].getsockname()[1]}", flush=True)
                print("PLUMELENS_READY", flush=True)

    server = EngineServer(
        uvicorn.Config(
            "engine.main:app",
            host=os.environ.get("PLUMELENS_HOST", "127.0.0.1"),
            port=int(os.environ.get("PLUMELENS_PORT", "0")),
            log_level=os.environ.get("PLUMELENS_LOG_LEVEL", "info").lower(),
            access_log=False,
            workers=1,  # 显式单进程；Electron 子进程模型不需要多 worker
            timeout_graceful_shutdown=3,
        )
    )

    # Electron owns this pipe. A shutdown message or EOF requests graceful
    # shutdown, including queue/SQLite cleanup. Keep the blocking read out of
    # the worker pool so executor shutdown cannot wait for stdin indefinitely.
    def watch_stdin() -> None:
        if sys.stdin is None:
            return
        try:
            pending = b""
            while True:
                chunk = os.read(sys.stdin.fileno(), 1024)
                if not chunk:
                    break
                pending = (pending + chunk)[-128:]
                if b"PLUMELENS_SHUTDOWN" in pending:
                    break
        except OSError:
            pass  # The pipe can close while Windows is reading it.
        server.should_exit = True

    if os.environ.get("PLUMELENS_PARENT_PID") and sys.stdin is not None:
        # Import the app and configure logging before blocking on the stdin pipe.
        # Windows stream inspection during import can wait on the CRT's stdin lock.
        server.config.load()
        threading.Thread(target=watch_stdin, name="electron-lifeline", daemon=True).start()
    server.run()


if __name__ == "__main__":
    # ⚠ 必须最先调用：让 PyInstaller frozen 二进制的子进程（multiprocessing 自动
    # 创建的 helper / resource_tracker）能识别自己是 child，立即 return 而不是
    # 跑完整 main() 重新加载所有模型。
    multiprocessing.freeze_support()
    sys.exit(main() or 0)
