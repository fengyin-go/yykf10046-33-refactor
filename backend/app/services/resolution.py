"""统一版本解析：模型版本登记与对比视图共用的工件身份核验与解析回执。

同一版本文字可能指向多份同名工件（不同来源、先后登记）。这里把"待用工件"
的身份核验收拢到一处，分两步出具统一版本解析回执：

1. 查版本：按版本文字找出全部同名候选工件；没有候选即失败。
2. 取模型：核对已选工件仍可取用；工件已撤回或不存在即失败。

选定规则：重办/恢复时按已领身份（钉住的 model_id）选定；首次解析时负责人
已选第一份（登记最早的一份）。回执归档在 resolution 台账，迟到回执与恢复
复查都按回执编号核对，不按版本文字拼接。
"""
from __future__ import annotations

from typing import Any

from app.store import store

RESOLUTION_BUCKET = "resolution"
RUN_BUCKET = "comparison_run"

MODEL_MODULE = "model"
VERSION_FIELD = "版本号"
WITHDRAWN_STATUS = "已撤回"

STEP_LOOKUP = "查版本"
STEP_FETCH = "取模型"

KIND_RESOLVE = "版本解析"
KIND_REGISTER = "登记核验"

STATUS_RESOLVED = "已解析"
PROOF_VERIFIED = "已核对"
PROOF_PENDING = "待补证"


def artifact_identity(row: dict[str, Any]) -> dict[str, Any]:
    """一份模型工件的身份：登记 id + 登记编号 + 版本文字 + 负责人。"""
    return {
        "model_id": row.get("id"),
        "登记编号": row.get("登记编号"),
        "版本号": row.get(VERSION_FIELD),
        "负责人": row.get("负责人"),
        "状态": row.get("status"),
    }


def artifact_label(identity: dict[str, Any] | None) -> str:
    if not identity:
        return "未选定"
    return identity.get("登记编号") or f"#{identity.get('model_id')}"


def inspect_candidates(version_text: str) -> list[dict[str, Any]]:
    """共用身份核验：列出同一版本文字指向的全部工件，按登记先后排序。"""
    text = str(version_text or "").strip()
    rows = [
        row for row in store.rows(MODEL_MODULE)
        if str(row.get(VERSION_FIELD, "")).strip() == text
    ]
    rows.sort(key=lambda row: int(row.get("id", 0)))
    return [artifact_identity(row) for row in rows]


def artifact_usable(model_id: Any) -> bool:
    """已选工件是否仍可取用：存在且未撤回。"""
    if model_id is None:
        return False
    row = store.find(MODEL_MODULE, model_id)
    return row is not None and row.get("status") != WITHDRAWN_STATUS


def get_receipt(receipt_id: str | None) -> dict[str, Any] | None:
    """按回执编号取回执原文；迟到回执落账后这里能查到。"""
    if not receipt_id:
        return None
    return next(
        (r for r in store.rows(RESOLUTION_BUCKET) if r.get("receipt_id") == receipt_id),
        None,
    )


def _next_id(bucket: str, prefix: str) -> str:
    return f"{prefix}-{len(store.rows(bucket)) + 1:04d}"


def _archive(receipt: dict[str, Any]) -> None:
    """回执归档：事务内直接追加；事务外自开事务，保证回执一定落账。"""
    if store.active.get() is not None:
        store.rows(RESOLUTION_BUCKET).append(receipt)
        return
    with store.edit(RESOLUTION_BUCKET):
        store.rows(RESOLUTION_BUCKET).append(receipt)


def _choose(
    candidates: list[dict[str, Any]], pinned_id: Any
) -> tuple[dict[str, Any] | None, bool]:
    """选定待用工件：已领身份（钉住的 model_id）优先；否则负责人已选第一份。"""
    if pinned_id is not None:
        for candidate in candidates:
            if candidate["model_id"] == pinned_id:
                return candidate, True
        return None, True
    return (candidates[0] if candidates else None), False


def resolve_version(
    version_text: Any, *, pinned_id: Any = None, kind: str = KIND_RESOLVE
) -> dict[str, Any]:
    """按版本文字解析待用工件，出具统一版本解析回执。

    回执的 failed_step 标明失败发生在查版本还是取模型；即使取模型失败，
    artifact 也保留已选工件身份，供恢复时按原身份核对，不被同名新工件顶替。
    """
    text = str(version_text or "").strip()
    receipt: dict[str, Any] = {
        "receipt_id": _next_id(RESOLUTION_BUCKET, "RES"),
        "kind": kind,
        "version_text": text,
        "status": "",
        "failed_step": None,
        "steps": [],
        "artifact": None,
        "candidates": [],
    }
    candidates = inspect_candidates(text)
    receipt["candidates"] = candidates

    # 第一步：查版本
    chosen, was_pinned = _choose(candidates, pinned_id)
    if not candidates:
        receipt["steps"].append({
            "step": STEP_LOOKUP,
            "status": "失败",
            "detail": f"未找到版本文字「{text}」对应的模型版本",
            "candidates": [],
        })
        receipt["status"] = f"{STEP_LOOKUP}失败"
        receipt["failed_step"] = STEP_LOOKUP
        _archive(receipt)
        return receipt
    if chosen is None:
        receipt["steps"].append({
            "step": STEP_LOOKUP,
            "status": "失败",
            "detail": f"已领工件 #{pinned_id} 不在版本文字「{text}」的同名候选中",
            "candidates": candidates,
        })
        receipt["status"] = f"{STEP_LOOKUP}失败"
        receipt["failed_step"] = STEP_LOOKUP
        _archive(receipt)
        return receipt
    if len(candidates) > 1:
        detail = f"版本文字「{text}」对应 {len(candidates)} 份同名工件，"
        detail += "按已领身份选定 " if was_pinned else "负责人已选第一份 "
        detail += artifact_label(chosen)
    else:
        detail = f"版本文字「{text}」对应 1 份工件 {artifact_label(chosen)}"
    receipt["steps"].append({
        "step": STEP_LOOKUP,
        "status": "通过",
        "detail": detail,
        "candidates": candidates,
    })
    receipt["artifact"] = chosen

    # 第二步：取模型
    row = store.find(MODEL_MODULE, chosen["model_id"])
    if row is None:
        receipt["steps"].append({
            "step": STEP_FETCH,
            "status": "失败",
            "detail": f"已选工件 #{chosen['model_id']} 不存在或已归档",
            "artifact": chosen,
        })
        receipt["status"] = f"{STEP_FETCH}失败"
        receipt["failed_step"] = STEP_FETCH
        _archive(receipt)
        return receipt
    if row.get("status") == WITHDRAWN_STATUS:
        receipt["steps"].append({
            "step": STEP_FETCH,
            "status": "失败",
            "detail": f"已选工件 {artifact_label(chosen)} 已撤回，无法再使用",
            "artifact": chosen,
        })
        receipt["status"] = f"{STEP_FETCH}失败"
        receipt["failed_step"] = STEP_FETCH
        _archive(receipt)
        return receipt
    fresh = artifact_identity(row)
    receipt["artifact"] = fresh
    receipt["steps"].append({
        "step": STEP_FETCH,
        "status": "通过",
        "detail": f"已领取工件 {artifact_label(fresh)}",
        "artifact": fresh,
    })
    receipt["status"] = STATUS_RESOLVED
    _archive(receipt)
    return receipt


def registration_check(model_row: dict[str, Any]) -> dict[str, Any]:
    """模型登记时的共用身份核验：同名工件共存如实记录，登记本身照常成功。"""
    text = str(model_row.get(VERSION_FIELD) or "").strip()
    candidates = inspect_candidates(text)
    me = artifact_identity(model_row)
    same_named = [c for c in candidates if c["model_id"] != me["model_id"]]
    receipt = {
        "receipt_id": _next_id(RESOLUTION_BUCKET, "RES"),
        "kind": KIND_REGISTER,
        "version_text": text,
        "status": "同名共存" if same_named else "已核验",
        "failed_step": None,
        "steps": [{
            "step": "身份核验",
            "status": "通过",
            "detail": (
                f"版本文字「{text}」已有 {len(same_named)} 份同名工件，"
                "正式对照默认选定登记最早的一份"
                if same_named else f"版本文字「{text}」当前唯一"
            ),
            "candidates": candidates,
        }],
        "artifact": me,
        "candidates": candidates,
    }
    _archive(receipt)
    return receipt
