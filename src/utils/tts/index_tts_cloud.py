# -*- coding: UTF-8 -*-
"""Index TTS 云端：用系统 ssh.exe 建本地端口映射到云端 Gradio 服务，再按 IndexTTS 协议合成。"""
from __future__ import annotations

import asyncio
import contextlib
import socket
import subprocess
from typing import Any

from loguru import logger

from src.core.proc import hidden_kwargs
from src.utils.tts.base import TTSError
from src.utils.tts.index_tts import IndexTTS
from src.utils.tts.ssh_tunnel import PasswordTunnel, TunnelError

DEFAULT_LOCAL_PORT = 7880
DEFAULT_REMOTE_PORT = 7880
SSH_OPTIONS = ("-o", "StrictHostKeyChecking=no", "-o", "ExitOnForwardFailure=yes")  # 固定安全选项


def _spawn_ssh(args: list[str] | str, shell: bool) -> subprocess.Popen:
    """在线程里起 ssh：Windows 上 CreateProcess 是同步阻塞，不能留在事件循环里。"""
    return subprocess.Popen(
        args,
        shell=shell,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **hidden_kwargs(),
    )


def _as_port(value: Any, default: int) -> int:
    try:
        return int(value or default)
    except (TypeError, ValueError):
        return default


class IndexTTSCloud(IndexTTS):
    """SSH 端口映射 + 远端 IndexTTS。

    ssh -N -L {local_port}:127.0.0.1:{remote_port} -p {port} {ssh_user}@{ssh_host}
        -o StrictHostKeyChecking=no -o ExitOnForwardFailure=yes
    ssh_command 非空时优先执行该自定义命令（交给 shell）；填了 ssh_password 时改走
    paramiko 的口令隧道（ssh.exe 不支持 -p 之外的密码参数），三条路都不需要主播机装额外软件。
    """

    name = "index_tts_cloud"
    label = "Index TTS 云端"

    def __init__(self, cfg) -> None:
        super().__init__(cfg)
        self._proc: subprocess.Popen | None = None
        self._tunnel: PasswordTunnel | None = None
        self._lock = asyncio.Lock()
        self._last_params: dict[str, Any] = {}

    def _base_url(self, params: dict[str, Any]) -> str:
        return f"http://127.0.0.1:{self._local_port(params)}"

    @staticmethod
    def _local_port(params: dict[str, Any]) -> int:
        return _as_port(params.get("local_port"), DEFAULT_LOCAL_PORT)

    async def is_listening(self, port: int) -> bool:
        """探测本机端口是否已监听（socket 是阻塞调用，放线程里跑）。"""
        return await asyncio.to_thread(_probe_port, port)

    def _ssh_args(self, params: dict[str, Any]) -> list[str]:
        host = str(params.get("ssh_host") or "").strip()
        if not host:
            raise TTSError(f"{self.label} 未配置 SSH 主机（ssh_host）")
        user = str(params.get("ssh_user") or "root").strip() or "root"
        port = _as_port((params.get("extra") or {}).get("ssh_port"), 22)
        remote_port = _as_port(params.get("remote_port"), DEFAULT_REMOTE_PORT)
        forward = f"{self._local_port(params)}:127.0.0.1:{remote_port}"
        return ["ssh", "-N", "-L", forward, "-p", str(port), f"{user}@{host}", *SSH_OPTIONS]

    async def start(self, params: dict[str, Any] | None = None) -> bool:
        """启动端口映射（幂等）：进程在跑或端口已监听时直接返回 True。"""
        params = (params if params is not None else self._last_params) or {}
        self._last_params = params
        local_port = self._local_port(params)
        async with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return True
            if await self.is_listening(local_port):
                logger.info(f"{self.label} 本地端口 {local_port} 已在监听，跳过 SSH 映射")
                return True
            custom = str(params.get("ssh_command") or "").strip()
            if not custom and str(params.get("ssh_password") or ""):
                return await self._start_password_tunnel(params)
            try:
                if custom:
                    logger.info(f"{self.label} 执行自定义 SSH 命令：{custom}")
                    # 2026-12：sshd 子进程在线程里起（CreateProcess 不堵事件循环）
                    self._proc = await asyncio.to_thread(_spawn_ssh, custom, True)
                else:
                    args = self._ssh_args(params)
                    logger.info(f"{self.label} 启动 SSH 映射：{' '.join(args)}")
                    self._proc = await asyncio.to_thread(_spawn_ssh, args, False)
            except OSError as exc:  # FileNotFoundError 也属于 OSError
                self._proc = None
                raise TTSError(f"{self.label} 启动 SSH 端口映射失败（请确认 ssh 可用）：{exc}") from exc
            for _ in range(20):
                await asyncio.sleep(0.25)
                if await self.is_listening(local_port):
                    logger.info(f"{self.label} 端口映射就绪：127.0.0.1:{local_port}")
                    return True
                if self._proc is None or self._proc.poll() is not None:
                    break
            logger.error(f"{self.label} SSH 端口映射未在 5 秒内建立（127.0.0.1:{local_port}）")
            return False

    async def _start_password_tunnel(self, params: dict[str, Any]) -> bool:
        """密码认证：paramiko 建 direct-tcpip 转发（与 ssh -L 等价，不依赖 ssh.exe）。"""
        host = str(params.get("ssh_host") or "").strip()
        if not host:
            raise TTSError(f"{self.label} 未配置 SSH 主机（ssh_host）")
        tunnel = PasswordTunnel(
            host,
            str(params.get("ssh_user") or "root"),
            str(params.get("ssh_password") or ""),
            port=_as_port((params.get("extra") or {}).get("ssh_port"), 22),
            local_port=self._local_port(params),
            remote_host="127.0.0.1",
            remote_port=_as_port(params.get("remote_port"), DEFAULT_REMOTE_PORT),
        )
        try:
            await tunnel.open()
        except TunnelError as exc:
            raise TTSError(f"{self.label} {exc}") from exc
        self._tunnel = tunnel
        logger.info(f"{self.label} 密码隧道就绪：{tunnel.describe()}")
        return True

    async def stop(self) -> None:
        """终止端口映射：隧道直接关闭，ssh.exe 进程 terminate → 等 3 秒 → kill。"""
        async with self._lock:
            tunnel, self._tunnel = self._tunnel, None
            proc, self._proc = self._proc, None
        if tunnel is not None:
            with contextlib.suppress(Exception):
                await tunnel.close()
        if proc is None or proc.poll() is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(asyncio.to_thread(proc.wait), timeout=3)
        except asyncio.TimeoutError:
            logger.warning(f"{self.label} SSH 映射进程未在 3 秒内退出，强制结束")
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            with contextlib.suppress(Exception):
                await asyncio.to_thread(proc.wait)

    async def ensure_tunnel(self, params: dict[str, Any] | None = None) -> bool:
        """确保端口映射可用；tunnel_enabled 关闭时只做端口探测。"""
        params = (params if params is not None else self._last_params) or {}
        self._last_params = params
        if await self.is_listening(self._local_port(params)):
            return True
        if bool(params.get("tunnel_enabled")):
            return await self.start(params)
        logger.warning(f"{self.label} 未开启端口映射，仅探测 127.0.0.1:{self._local_port(params)}")
        return False

    def status(self) -> dict[str, Any]:
        """当前映射状态，供界面展示（mode 区分 ssh.exe / 口令隧道）。"""
        params = self._last_params or {}
        tunnel = self._tunnel
        proc_running = self._proc is not None and self._proc.poll() is None
        tunnel_running = bool(tunnel is not None and tunnel.running)
        if tunnel_running:
            mode = "password"
        elif proc_running:
            mode = "custom" if str(params.get("ssh_command") or "").strip() else "key"
        else:
            mode = ""
        return {
            "connected": tunnel_running or proc_running,
            "mode": mode,
            "host": str(params.get("ssh_host") or ""),
            "localPort": self._local_port(params),
            "remotePort": _as_port(params.get("remote_port"), DEFAULT_REMOTE_PORT),
            "pid": self._proc.pid if proc_running else None,
        }

    async def synthesize(self, text: str, voice: str, params: dict[str, Any]) -> bytes:
        self._last_params = params or {}
        if not await self.ensure_tunnel(params):
            raise TTSError(
                f"{self.label} 端口映射未就绪（127.0.0.1:{self._local_port(params or {})}），"
                "请检查 SSH 主机、端口与密码/密钥配置，并确认云主机上的 IndexTTS 已启动"
            )
        return await super().synthesize(text, voice, params)

    async def close(self) -> None:
        await self.stop()
        await super().close()


def _probe_port(port: int) -> bool:  # 同步探测 127.0.0.1:port 是否可连接，供 asyncio.to_thread 调用
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.8):
            return True
    except OSError:
        return False
