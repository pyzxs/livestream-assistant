# -*- coding: UTF-8 -*-
"""products 域 HTTP 接口（薄接口层：校验 → 调 service → 统一返回）。"""
from __future__ import annotations

from typing import Any
from fastapi import APIRouter, Body, Depends, Query

from src.app.products.services import product_service as service

from src.core.errors import fail

router = APIRouter(tags=["app"])


def _snapshot() -> dict[str, Any]:
    products = service.list_products()
    return {
        "ok": True,
        "products": products,
        "current": next((p["id"] for p in products if p.get("is_current")), 0),
    }


@router.get("/products")
async def products_list(active: int = Query(0)) -> dict[str, Any]:
    products = service.list_products(active_only=bool(active))
    return {"ok": True, "products": products,
            "current": next((p["id"] for p in products if p.get("is_current")), 0)}


@router.post("/products")
async def products_create(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        row = service.create_product(payload)
    except (ValueError, RuntimeError) as exc:
        raise fail(str(exc))
    return {"ok": True, "product": row, **_snapshot()}


@router.post("/products/current")
async def products_set_current(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    pid = payload.get("id", payload.get("productId", 0))
    try:
        service.set_current(int(pid or 0))
    except (TypeError, ValueError):
        raise fail("商品 id 不合法")
    return {**_snapshot()}


@router.post("/products/reorder")
async def products_reorder(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    ids = payload.get("ids") if isinstance(payload.get("ids"), list) else []
    service.reorder([int(i) for i in ids if str(i).strip().isdigit()])
    return {**_snapshot()}


@router.get("/products/context")
async def products_context(text: str = Query("")) -> dict[str, Any]:
    """模型实际会收到的「本场商品」段：界面预览用它，别再在前端抄一份拼装逻辑。"""
    result = service.context_block(text)
    return {"ok": True, **result}


@router.put("/products/{pid}")
async def products_update(pid: int, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        row = service.update_product(pid, payload)
    except (ValueError, RuntimeError) as exc:
        raise fail(str(exc))
    return {"ok": True, "product": row, **_snapshot()}


@router.delete("/products/{pid}")
async def products_delete(pid: int) -> dict[str, Any]:
    ok = service.delete_product(pid)
    return {"ok": ok, **_snapshot()}


routers = [router]