# -*- coding: UTF-8 -*-
"""SSH 口令端口映射：Windows 自带 ssh.exe 只认密钥/agent，云主机只开密码时连不上。

这里用 paramiko 建一条与 `ssh -N -L 本地:127.0.0.1:远端` 等价的隧道：
本地监听 127.0.0.1:local_port，每条进来的连接开一个 direct-tcpip 通道转发到远端。
paramiko 随客户端一起打包（见 pyproject 的 ssh extra 与 build.py 的 HIDDEN_IMPORTS），
所以主播机不需要单独安装任何 SSH 客户端。
"""
from __future__ import annotations

import asyncio
import contextlib
import socket
from typing import Any, Callable

from loguru import logger

BUF_SIZE = 65536
CONNECT_TIMEOUT = 10.0


class TunnelError(RuntimeError):
    """口令隧道失败；文案直接展示给用户，所以写清下一步怎么做。"""


def paramiko_module():
    """惰性导入 paramiko：老版本/精简包没有它时不要影响其他 TTS 服务。"""
    try:
        import paramiko
    except Exception:  # pragma: no cover - 依赖缺失
        return None
    return paramiko


def require_paramiko():
    mod = paramiko_module()
    if mod is None:
        raise TunnelError(
            "缺少 paramiko 组件，无法用 SSH 密码登录云主机；"
            "请改用密钥登录（把公钥写到云主机 ~/.ssh/authorized_keys），或重新安装完整版客户端"
        )
    return mod


class PasswordTunnel:
    """密码认证的本地端口映射（异步接口，阻塞的 paramiko 调用都丢进线程）。"""

    def __init__(
        self,
        host: str,
        user: str,
        password: str,
        *,
        port: int = 22,
        local_port: int = 7880,
        remote_host: str = "127.0.0.1",
        remote_port: int = 7880,
        timeout: float = CONNECT_TIMEOUT,
        client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.host = str(host or "").strip()
        self.user = str(user or "root").strip() or "root"
        self.password = str(password or "")
        self.port = int(port)
        self.local_port = int(local_port)
        self.remote_host = remote_host
        self.remote_port = int(remote_port)
        self.timeout = float(timeout)
        self._client_factory = client_factory
        self._client: Any = None
        self._transport: Any = None
        self._server: asyncio.AbstractServer | None = None
        self._tasks: set[asyncio.Task] = set()

    # ── 基本信息 ──
    def connect_kwargs(self) -> dict[str, Any]:
        """给 paramiko.SSHClient.connect 的参数；禁掉 agent 与默认密钥，确保只用密码。"""
        return {
            "hostname": self.host,
            "port": self.port,
            "username": self.user,
            "password": self.password,
            "timeout": self.timeout,
            "banner_timeout": self.timeout,
            "auth_timeout": self.timeout,
            "allow_agent": False,
            "look_for_keys": False,
        }

    @property
    def running(self) -> bool:
        return self._server is not None and self._transport is not None

    def describe(self) -> str:
        return f"{self.user}@{self.host}:{self.port} → 127.0.0.1:{self.local_port} → {self.remote_host}:{self.remote_port}"

    # ── 连接 / 关闭 ──
    def _new_client(self):
        if self._client_factory is not None:
            return self._client_factory()
        mod = require_paramiko()
        client = mod.SSHClient()
        client.set_missing_host_key_policy(mod.AutoAddPolicy())
        return client

    async def open(self) -> bool:
        """建立 SSH 连接并开始本地监听；失败抛 TunnelError（带可执行建议）。"""
        if not self.host:
            raise TunnelError("未配置 SSH 主机")
        if not self.password:
            raise TunnelError("未配置 SSH 密码")
        mod = paramiko_module()
        client = self._new_client()
        try:
            await asyncio.to_thread(client.connect, **self.connect_kwargs())
        except Exception as exc:  # paramiko 各种异常都收敛成一句人话
            with contextlib.suppress(Exception):
                client.close()
            raise TunnelError(self._explain(exc, mod)) from exc
        transport = client.get_transport()
        if transport is None or not transport.is_active():
            with contextlib.suppress(Exception):
                client.close()
            raise TunnelError(f"SSH 已连接但通道不可用：{self.host}:{self.port}")
        self._client = client
        self._transport = transport
        try:
            self._server = await asyncio.start_server(self._handle, "127.0.0.1", self.local_port)
        except OSError as exc:
            await self.close()
            raise TunnelError(f"本地端口 {self.local_port} 无法监听（可能被其他程序占用）：{exc}") from exc
        logger.info(f"SSH 密码隧道就绪：{self.describe()}")
        return True

    @staticmethod
    def _explain(exc: Exception, mod) -> str:
        """把 paramiko 异常翻译成用户能照做的中文提示。"""
        text = str(exc) or exc.__class__.__name__
        if mod is not None:
            if isinstance(exc, getattr(mod, "AuthenticationException", ())):
                return f"SSH 密码认证失败，请检查用户名/密码（{text}）"
            if isinstance(exc, getattr(mod, "BadHostKeyException", ())):
                return f"SSH 主机指纹与记录不一致，请在云主机侧确认后重试（{text}）"
            if isinstance(exc, getattr(mod, "SSHException", ())):
                return f"SSH 连接失败：{text}"
        if isinstance(exc, (socket.timeout, TimeoutError)):
            return f"SSH 连接超时（{text}），请检查云主机地址与安全组端口"
        if isinstance(exc, socket.gaierror):
            return f"SSH 主机名无法解析：{text}"
        if isinstance(exc, ConnectionRefusedError):
            return f"SSH 端口拒绝连接（{text}），请确认云主机已开启 SSH 服务"
        return f"SSH 连接失败：{text}"

    async def close(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
            with contextlib.suppress(Exception):
                await server.wait_closed()
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with contextlib.suppress(BaseException):
                await task
        self._tasks.clear()
        transport, self._transport = self._transport, None
        client, self._client = self._client, None
        if transport is not None:
            with contextlib.suppress(Exception):
                transport.close()
        if client is not None:
            with contextlib.suppress(Exception):
                client.close()

    # ── 转发 ──
    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        transport = self._transport
        if transport is None:
            writer.close()
            return
        peer = writer.get_extra_info("peername")
        try:
            channel = await asyncio.to_thread(
                transport.open_channel, "direct-tcpip", (self.remote_host, self.remote_port), peer
            )
        except Exception as exc:
            logger.warning(f"SSH 隧道打开远端通道失败（{self.remote_host}:{self.remote_port}）：{exc}")
            with contextlib.suppress(Exception):
                writer.close()
            return
        if channel is None:
            logger.warning(f"SSH 隧道被远端拒绝：{self.remote_host}:{self.remote_port}")
            with contextlib.suppress(Exception):
                writer.close()
            return
        await self._pump(reader, writer, channel)

    async def _pump(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, channel) -> None:
        async def upstream() -> None:  # 本地 → 远端
            while True:
                data = await reader.read(BUF_SIZE)
                if not data:
                    break
                await asyncio.to_thread(channel.sendall, data)

        async def downstream() -> None:  # 远端 → 本地
            while True:
                data = await asyncio.to_thread(channel.recv, BUF_SIZE)
                if not data:
                    break
                writer.write(data)
                await writer.drain()

        tasks = [asyncio.ensure_future(upstream()), asyncio.ensure_future(downstream())]
        self._tasks.update(tasks)
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            for task in done:
                with contextlib.suppress(BaseException):
                    task.result()
        finally:
            for task in tasks:
                self._tasks.discard(task)
            with contextlib.suppress(Exception):
                channel.close()
            with contextlib.suppress(Exception):
                writer.close()
