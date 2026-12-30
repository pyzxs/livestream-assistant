# -*- coding: UTF-8 -*-
"""给「手机摄像头」那个独立小服务签一张自签名证书。

为什么非要有证书：手机浏览器要调 getUserMedia，而它只在**安全上下文**里存在；
http://192.168.x.x 不算安全上下文（navigator.mediaDevices 直接是 undefined）。
本地软件没有域名、也没有公网 CA，唯一能自己搞定的就是自签名 https——
手机第一次打开会提示「不安全」，点「高级 → 继续前往」之后浏览器记住这个例外，
下次扫码就不用再点了。

证书按手机端会挑的三点来签：
1. SAN 里放本机所有局域网 IP + localhost + 主机名（没有 SAN 的证书 Chrome / iOS 都不认）；
2. 有效期 800 天（iOS 对证书寿命卡在 825 天以内）；
3. ca=False + EKU serverAuth（只当服务器证书，不冒充 CA）。

证书存在 <数据根>/certs/ 下：IP 变了（换网 / DHCP 重新分配）才重新签。
"""
from __future__ import annotations

import ipaddress
import json
import os
import socket
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from loguru import logger

# iOS 对证书寿命的上限是 825 天，留一点余量
CERT_DAYS = 800
# 快到期（剩不到 7 天）就重签，别让主播在直播前夜发现证书过期
RENEW_BEFORE = 7 * 86400

_cached: tuple[str, str] | None = None


def _san_names(ips: Iterable[str]) -> list[str]:
    """证书里要写进去的地址：局域网 IP + 回环 + localhost + 主机名。"""
    out = ["localhost", "127.0.0.1"]
    try:
        host = socket.gethostname()
        if host:
            out.append(host)
    except OSError:
        pass
    for ip in ips or []:
        text = str(ip or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _write_meta(path: Path, ips: list[str], until: float) -> None:
    try:
        path.write_text(json.dumps({"ips": ips, "until": until, "created": time.time()},
                                   ensure_ascii=False), encoding="utf-8")
    except OSError as exc:  # pragma: no cover - 写不进去只是下次重签
        logger.debug("写手机证书元信息失败（忽略）：{}", exc)


def _meta_ok(meta: Path, ips: list[str]) -> bool:
    try:
        info = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(info, dict):
        return False
    try:
        until = float(info.get("until") or 0)
    except (TypeError, ValueError):
        return False
    if until - time.time() < RENEW_BEFORE:
        return False
    have = {str(x) for x in (info.get("ips") or [])}
    # 现在这块网卡不在旧证书的 SAN 里 → 手机访问会报证书错误，必须重签
    return all(str(ip) in have for ip in ips)


def ensure_cert(cert_dir: Path, ips: list[str]) -> tuple[str, str]:
    """拿到（必要时现签）证书与私钥的路径。失败抛异常，由调用方转成界面上的错误提示。"""
    global _cached
    cert_dir = Path(cert_dir)
    cert_dir.mkdir(parents=True, exist_ok=True)
    cert = cert_dir / "phone.crt"
    key = cert_dir / "phone.key"
    meta = cert_dir / "phone.meta.json"
    ips = [str(ip) for ip in ips if str(ip or "").strip()]
    if _cached and cert.exists() and key.exists() and _meta_ok(meta, ips):
        return _cached
    if cert.exists() and key.exists() and _meta_ok(meta, ips):
        _cached = (str(cert), str(key))
        return _cached

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    started = time.time()
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = time.time()
    san: list[x509.GeneralName] = []
    for name in _san_names(ips):
        try:
            san.append(x509.IPAddress(ipaddress.ip_address(name)))
        except ValueError:
            san.append(x509.DNSName(name))
    subject = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "livestream-phone"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Livestream Live Assistant"),
    ])
    stamp = datetime.now(timezone.utc)
    cert_obj = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(private.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(stamp - timedelta(days=1))
        .not_valid_after(stamp + timedelta(days=CERT_DAYS))
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(private, hashes.SHA256())
    )
    key_bytes = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    cert_bytes = cert_obj.public_bytes(serialization.Encoding.PEM)
    # 先写临时文件再替换：写到一半被打断时别留下半个证书
    tmp_key = key.with_suffix(".key.tmp")
    tmp_cert = cert.with_suffix(".crt.tmp")
    tmp_key.write_bytes(key_bytes)
    tmp_cert.write_bytes(cert_bytes)
    os.replace(tmp_key, key)
    os.replace(tmp_cert, cert)
    try:
        os.chmod(key, 0o600)
    except OSError:  # pragma: no cover - Windows 上基本是空操作
        pass
    until = now + CERT_DAYS * 86400
    _write_meta(meta, ips, until)
    _cached = (str(cert), str(key))
    logger.info("手机摄像头：已签发自签名证书（{}，{} 天，耗时 {:.0f} ms）",
                ", ".join(_san_names(ips)), CERT_DAYS, (time.time() - started) * 1000)
    return _cached
