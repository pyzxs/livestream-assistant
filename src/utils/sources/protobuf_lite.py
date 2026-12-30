# -*- coding: UTF-8 -*-
"""极简 protobuf 线格式解析：足够读取抖音直播推流帧，无需 .proto 编译。"""
from __future__ import annotations

import gzip


class ProtoError(ValueError):
    pass


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if pos >= len(buf):
            raise ProtoError("varint 越界")
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7
        if shift > 70:
            raise ProtoError("varint 过长")


def parse_fields(buf: bytes) -> list[tuple[int, int, object]]:
    """返回 [(field_number, wire_type, value)]，value 为 int 或 bytes。"""
    out: list[tuple[int, int, object]] = []
    pos = 0
    size = len(buf)
    while pos < size:
        key, pos = _read_varint(buf, pos)
        field_no, wire = key >> 3, key & 0x7
        if field_no == 0:
            raise ProtoError("非法字段号 0")
        if wire == 0:
            value, pos = _read_varint(buf, pos)
        elif wire == 1:
            value = int.from_bytes(buf[pos : pos + 8], "little")
            pos += 8
        elif wire == 2:
            length, pos = _read_varint(buf, pos)
            if pos + length > size:
                raise ProtoError("长度越界")
            value = buf[pos : pos + length]
            pos += length
        elif wire == 5:
            value = int.from_bytes(buf[pos : pos + 4], "little")
            pos += 4
        else:
            raise ProtoError(f"不支持的 wire type {wire}")
        out.append((field_no, wire, value))
    return out


def field_map(buf: bytes) -> dict[int, list[object]]:
    acc: dict[int, list[object]] = {}
    for no, _wire, value in parse_fields(buf):
        acc.setdefault(no, []).append(value)
    return acc


def get_bytes(buf: bytes, no: int) -> bytes | None:
    for fno, wire, value in parse_fields(buf):
        if fno == no and wire == 2:
            return value  # type: ignore[return-value]
    return None


def get_str(buf: bytes, no: int) -> str | None:
    raw = get_bytes(buf, no)
    if raw is None:
        return None
    return raw.decode("utf-8", "ignore")


def get_int(buf: bytes, no: int, default: int = 0) -> int:
    for fno, wire, value in parse_fields(buf):
        if fno == no and wire == 0:
            return int(value)  # type: ignore[arg-type]
    return default


def get_all_bytes(buf: bytes, no: int) -> list[bytes]:
    out: list[bytes] = []
    for fno, wire, value in parse_fields(buf):
        if fno == no and wire == 2:
            out.append(value)  # type: ignore[arg-type]
    return out


# ── 已解析字段的取值（同一条消息只 parse_fields 一次，反复取值不再重复解码）──
def first_value(fields: list[tuple[int, int, object]], no: int, wire: int,
                default: object = None) -> object:
    """从 parse_fields() 的结果里取指定字段号 + wire type 的第一个值。"""
    for fno, fwire, value in fields:
        if fno == no and fwire == wire:
            return value
    return default


def first_bytes(fields: list[tuple[int, int, object]], no: int) -> bytes | None:
    value = first_value(fields, no, 2)
    return value if isinstance(value, bytes) else None


def first_str(fields: list[tuple[int, int, object]], no: int) -> str | None:
    value = first_value(fields, no, 2)
    if isinstance(value, bytes):
        return value.decode("utf-8", "ignore")
    return None


def first_int(fields: list[tuple[int, int, object]], no: int, default: int = 0) -> int:
    value = first_value(fields, no, 0)
    return default if value is None else int(value)  # type: ignore[arg-type]


def all_bytes(fields: list[tuple[int, int, object]], no: int) -> list[bytes]:
    return [value for fno, wire, value in fields
            if fno == no and wire == 2 and isinstance(value, bytes)]


def maybe_gunzip(data: bytes) -> bytes:
    if data[:2] == b"\x1f\x8b":
        try:
            return gzip.decompress(data)
        except OSError:
            return data
    return data


def walk_strings(buf: bytes, depth: int = 3) -> list[str]:
    """兜底：递归挖出全部可打印短字符串，用于未知消息结构的调试。"""
    found: list[str] = []
    if depth < 0:
        return found
    try:
        fields = parse_fields(buf)
    except ProtoError:
        return found
    for _no, wire, value in fields:
        if wire == 2:
            raw: bytes = value  # type: ignore[assignment]
            try:
                text = raw.decode("utf-8")
                if text and text.isprintable() and 1 <= len(text) <= 60:
                    found.append(text)
                    continue
            except UnicodeDecodeError:
                pass
            found.extend(walk_strings(raw, depth - 1))
    return found
