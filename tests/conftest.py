from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from helpers import EchoServer, HttpTargetServer, wait_for_port


@pytest.fixture
def echo_server() -> Iterator[EchoServer]:
    server = EchoServer()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture
def http_target() -> Iterator[HttpTargetServer]:
    server = HttpTargetServer()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture
def cli() -> Callable[..., subprocess.CompletedProcess[str]]:
    def run(
        *args: str,
        timeout: float = 30.0,
        env: dict[str, str] | None = None,
        input_text: str | None = None,
    ):
        full_env = dict(os.environ)
        if env:
            full_env.update(env)
        # Keep child output UTF-8 regardless of the runner's locale (e.g. Windows CI).
        full_env["PYTHONUTF8"] = "1"
        full_env["PYTHONIOENCODING"] = "utf-8"
        return subprocess.run(
            [sys.executable, "-m", "twistunnel", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=full_env,
            input=input_text,
        )

    return run


class ManagedService:
    def __init__(self, proc: subprocess.Popen[bytes], log_path: Path) -> None:
        self.proc = proc
        self.log_path = log_path
        self._final_logs: str | None = None

    def logs(self) -> str:
        if self._final_logs is not None:
            return self._final_logs
        if self.log_path.exists():
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        return ""

    def capture_final_logs(self) -> None:
        """Keep the last logs available after the temporary log file is removed."""
        if self._final_logs is None:
            try:
                self._final_logs = self.logs()
            except OSError:
                self._final_logs = ""


@contextlib.contextmanager
def _service(
    *args: str,
    ready_ports: list[tuple[str, int]] | None = None,
    timeout: float = 15.0,
    env: dict[str, str] | None = None,
) -> Iterator[ManagedService]:
    fd, name = tempfile.mkstemp(suffix=".log")
    os.close(fd)
    log_path = Path(name)
    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    # Keep child output UTF-8 regardless of the runner's locale (e.g. Windows CI).
    full_env["PYTHONUTF8"] = "1"
    full_env["PYTHONIOENCODING"] = "utf-8"
    with log_path.open("wb") as stderr_file:
        proc = subprocess.Popen(
            [sys.executable, "-m", "twistunnel", *args],
            stdout=subprocess.DEVNULL,
            stderr=stderr_file,
            env=full_env,
        )
    service = ManagedService(proc, log_path)
    try:
        for host, port in ready_ports or []:
            try:
                wait_for_port(host, port, proc=proc, timeout=timeout)
            except AssertionError as exc:
                raise AssertionError(
                    f"{exc}\nargs={args}\n--- service log ---\n{service.logs()}"
                ) from exc
        yield service
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        service.capture_final_logs()
        try:
            log_path.unlink(missing_ok=True)
        except OSError:
            pass


@pytest.fixture
def spawn_service() -> Callable[..., contextlib.AbstractContextManager[ManagedService]]:
    return _service
