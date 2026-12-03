"""对比视图领域服务：正式对照经统一版本解析取得回执，按批次核对两侧工件。

确认对比即一次正式对照：从共用解析取得统一版本解析回执，依次调用左右两
模型并关联收到的结果。两侧工件身份以回执钉住，须与批准的输入对应；同名
新工件不会顶替已选工件。恢复继续原批次，复跑另起批次，两轮运行各自成账，
报告能说明每侧结果是不是从原批次接回的。
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from app.services.base import BaseModuleService
from app.services.resolution import (
    MODEL_MODULE,
    PROOF_PENDING,
    PROOF_VERIFIED,
    RESOLUTION_BUCKET,
    RUN_BUCKET,
    STATUS_RESOLVED,
    artifact_label,
    artifact_usable,
    get_receipt,
    resolve_version,
)
from app.store import store

CONFIRM_ACTION = "确认对比"
SIDES = (("left", "左侧", "版本A"), ("right", "右侧", "版本B"))


class ComparisonService(BaseModuleService):
    MODULE = "comparison"
    ENTITY = "对比视图"
    OPERATION_TERM = "确认对比"
    ACTION_HOLD = None
    LIST_FIELDS = ["对比名称", "版本A", "版本B", "指标差异", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["对比名称", "版本A", "版本B"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认对比": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def list_entries(self, *, filters=None, keyword=None, status=None, page=1, size=20):
        rows, total = super().list_entries(
            filters=filters, keyword=keyword, status=status, page=page, size=size)
        return [self._with_receipt(row) for row in rows], total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = super().get_entry(entry_id)
        if entry is None:
            return None
        return self._with_receipt(entry)

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        # 正式对照要同时写对比记录、回执台账和运行台账，放在一个事务里。
        with store.transact(self.MODULE, RESOLUTION_BUCKET, RUN_BUCKET):
            return self._run_action(entry_id, action)

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action != CONFIRM_ACTION:
            return super()._run_action(entry_id, action)
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        return self._confirm(entry)

    # ---- 正式对照 ----

    def _confirm(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        bucket = store.rows(RUN_BUCKET)
        runs = [run for run in bucket if run.get("comparison_id") == entry["id"]]
        latest = runs[-1] if runs else None
        if latest and latest["status"] != PROOF_VERIFIED:
            # 恢复：继续原批次，核对迟到回执，不另起一轮。
            run = latest
            source_run = run
        else:
            # 首跑或复跑：另起批次；已领的工件身份从上一轮接回，不因同名改绑。
            run = self._new_run(entry, (latest["batch"] + 1) if latest else 1)
            bucket.append(run)
            source_run = latest
        for key, label, field in SIDES:
            self._prepare_side(entry, run, source_run, key, field)
        run["status"] = self._run_status(run)
        if run["status"] == PROOF_VERIFIED:
            entry["status"] = "已确认"
            entry["pending"] = False
            entry["abnormal"] = False
            return self._with_receipt(entry), f"{self.ENTITY}已{CONFIRM_ACTION}"
        summary = "；".join(self._side_summary(run, key, label) for key, label, _ in SIDES)
        return None, f"{CONFIRM_ACTION}未完成（批次{run['batch']}）：{summary}"

    def _prepare_side(
        self,
        entry: dict[str, Any],
        run: dict[str, Any],
        source_run: dict[str, Any] | None,
        key: str,
        field: str,
    ) -> None:
        text = str(entry.get(field) or "").strip()
        prev = (source_run or {}).get("sides", {}).get(key)
        pinned_id = (prev.get("artifact") or {}).get("model_id") if prev else None
        if prev and prev.get("proof") == PROOF_VERIFIED and self._side_still_proven(prev):
            # 已核对的侧：回执、结果、工件身份对得上且工件仍可用，直接接回，
            # 不重复试算；结果批次保持原批次，两轮运行不拼接。
            side = deepcopy(prev)
            side["version_text"] = text
            side["carried"] = side.get("origin_batch") != run["batch"]
            run["sides"][key] = side
            return
        # 未证明的侧：按已领身份重新解析；没有已领身份时负责人已选第一份。
        receipt = resolve_version(text, pinned_id=pinned_id)
        if receipt["status"] == STATUS_RESOLVED:
            result = self._call_model(receipt, run)
            run["sides"][key] = {
                "version_text": text,
                "receipt_id": receipt["receipt_id"],
                "artifact": receipt["artifact"],
                "result": result,
                "proof": PROOF_VERIFIED,
                "failed_step": None,
                "origin_batch": run["batch"],
                "carried": False,
            }
        else:
            run["sides"][key] = {
                "version_text": text,
                "receipt_id": receipt["receipt_id"],
                "artifact": receipt["artifact"],
                "result": None,
                "proof": PROOF_PENDING,
                "failed_step": receipt["failed_step"],
                "origin_batch": None,
                "carried": False,
            }

    @staticmethod
    def _side_still_proven(side: dict[str, Any]) -> bool:
        """恢复时核对一侧是否真能证明：回执在账、结果与回执关联、工件仍可用。"""
        receipt = get_receipt(side.get("receipt_id"))
        result = side.get("result") or {}
        artifact = side.get("artifact") or {}
        if receipt is None or not result:
            return False
        if result.get("receipt_id") != receipt["receipt_id"]:
            return False
        if (result.get("artifact") or {}).get("model_id") != artifact.get("model_id"):
            return False
        return artifact_usable(artifact.get("model_id"))

    def _call_model(self, receipt: dict[str, Any], run: dict[str, Any]) -> dict[str, Any]:
        """调用已领取的工件试算（模拟执行方收件），结果按回执编号关联。"""
        artifact = receipt["artifact"]
        row = store.find(MODEL_MODULE, artifact["model_id"]) or {}
        return {
            "receipt_id": receipt["receipt_id"],
            "artifact": artifact,
            "状态": "已收件",
            "指标": row.get("准确率"),
            "batch": run["batch"],
        }

    # ---- 台账与回执视图 ----

    @staticmethod
    def _runs(comparison_id: int) -> list[dict[str, Any]]:
        return [
            run for run in store.rows(RUN_BUCKET)
            if run.get("comparison_id") == comparison_id
        ]

    @staticmethod
    def _new_run(entry: dict[str, Any], batch: int) -> dict[str, Any]:
        return {
            "run_id": f"RUN-{len(store.rows(RUN_BUCKET)) + 1:04d}",
            "comparison_id": entry["id"],
            "batch": batch,
            "claimed_action": CONFIRM_ACTION,
            "status": PROOF_PENDING,
            "sides": {},
        }

    @staticmethod
    def _run_status(run: dict[str, Any]) -> str:
        sides = run.get("sides", {})
        if all(sides.get(key, {}).get("proof") == PROOF_VERIFIED for key, _, _ in SIDES):
            return PROOF_VERIFIED
        return PROOF_PENDING

    def _side_summary(self, run: dict[str, Any], key: str, label: str) -> str:
        side = run["sides"].get(key) or {}
        if side.get("proof") == PROOF_VERIFIED:
            summary = f"{label}已核对（{artifact_label(side.get('artifact'))} · 回执 {side.get('receipt_id')}）"
            if side.get("carried"):
                summary += f"，结果接回原批次{side.get('origin_batch')}"
            return summary
        receipt = get_receipt(side.get("receipt_id"))
        detail = ""
        if receipt and receipt.get("steps"):
            detail = receipt["steps"][-1].get("detail", "")
        step = side.get("failed_step")
        if step and detail:
            return f"{label}{PROOF_PENDING}（{step}失败：{detail}）"
        return f"{label}{PROOF_PENDING}"

    def _with_receipt(self, entry: dict[str, Any]) -> dict[str, Any]:
        """给对比记录挂上最新一轮的对照回执；没有运行过的记录原样返回。"""
        runs = self._runs(entry["id"])
        if not runs:
            return entry
        run = runs[-1]
        view = dict(entry)
        view["对照回执"] = {
            "运行编号": run["run_id"],
            "批次": run["batch"],
            "状态": run["status"],
            "轮次": [
                {"运行编号": item["run_id"], "批次": item["batch"], "状态": item["status"]}
                for item in runs
            ],
            "左侧": self._side_view(run, "left"),
            "右侧": self._side_view(run, "right"),
            "回执": [
                receipt
                for receipt in (
                    get_receipt((run["sides"].get(key) or {}).get("receipt_id"))
                    for key, _, _ in SIDES
                )
                if receipt is not None
            ],
        }
        return view

    @staticmethod
    def _side_view(run: dict[str, Any], key: str) -> dict[str, Any]:
        side = run["sides"].get(key) or {}
        return {
            "版本文字": side.get("version_text"),
            "回执编号": side.get("receipt_id"),
            "工件": side.get("artifact"),
            "核验": side.get("proof", PROOF_PENDING),
            "失败步骤": side.get("failed_step"),
            "结果批次": side.get("origin_batch"),
            "接回原批次": bool(side.get("carried")),
        }
