"""The engine must reach lifespan cleanup even while SSE clients remain connected."""

import asyncio
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from engine.__main__ import main
from pytest import MonkeyPatch


def test_entrypoint_bounds_connection_shutdown(monkeypatch: MonkeyPatch) -> None:
    config = Mock()
    lifecycle = Mock()
    config.return_value.load = lifecycle.load
    thread = Mock()
    thread.return_value.start = lifecycle.start_lifeline

    class FakeServer:
        def __init__(self, config_value):
            self.config = config_value

        def run(self):
            lifecycle.run(self.config)

    monkeypatch.setenv("PLUMELENS_HOST", "127.0.0.1")
    monkeypatch.setenv("PLUMELENS_PORT", "54321")
    monkeypatch.setenv("PLUMELENS_LOG_LEVEL", "info")
    monkeypatch.setenv("PLUMELENS_PARENT_PID", "1234")
    monkeypatch.setattr("engine.__main__.threading.Thread", thread)
    monkeypatch.setattr("uvicorn.Config", config)
    monkeypatch.setattr("uvicorn.Server", FakeServer)

    main()

    config.assert_called_once_with(
        "engine.main:app",
        host="127.0.0.1",
        port=54321,
        log_level="info",
        access_log=False,
        workers=1,
        timeout_graceful_shutdown=3,
    )
    assert lifecycle.method_calls == [
        ("load", (), {}),
        ("start_lifeline", (), {}),
        ("run", (config.return_value,), {}),
    ]


@pytest.mark.parametrize("bound", [True, False])
def test_ready_reports_actual_listening_port_only_after_bind(monkeypatch, capsys, bound):
    class FakeServer:
        should_exit = False
        started = False

        def __init__(self, config):
            assert config.port == 0

        async def startup(self, sockets):
            assert sockets is None
            assert capsys.readouterr().out == "PLUMELENS_STARTUP server_import\n"
            if not bound:
                raise OSError("bind failed")
            listener = SimpleNamespace(getsockname=lambda: ("127.0.0.1", 54321))
            self.servers = [SimpleNamespace(sockets=[listener])]
            self.started = True

        def run(self):
            asyncio.run(self.startup())

    monkeypatch.delenv("PLUMELENS_PARENT_PID", raising=False)
    monkeypatch.setenv("PLUMELENS_PORT", "0")
    monkeypatch.setattr("uvicorn.Server", FakeServer)
    if bound:
        main()
        assert capsys.readouterr().out == "PLUMELENS_PORT 54321\nPLUMELENS_READY\n"
    else:
        with pytest.raises(OSError, match="bind failed"):
            main()
        assert capsys.readouterr().out == ""


def test_http_module_import_does_not_load_optional_torch_runtime():
    subprocess.run(
        [sys.executable, "-c", "import engine.main, sys; assert 'torch' not in sys.modules"],
        check=True,
        timeout=60,
    )
