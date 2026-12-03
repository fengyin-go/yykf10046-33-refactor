"""统一版本解析回执的验收脚本：直接驱动领域服务走完四个验收场景。

运行：cd backend && .venv/bin/python tests/verify_version_resolution.py
使用独立临时数据库，不影响 runtime/ 下的运行数据。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["WORKBENCH_DB"] = os.path.join(tempfile.mkdtemp(), "verify.sqlite3")

from app.services import service_for  # noqa: E402
from app.services.resolution import RESOLUTION_BUCKET, RUN_BUCKET  # noqa: E402
from app.store import store  # noqa: E402

model = service_for("model")
comparison = service_for("comparison")

FAILURES = []


def check(name, condition, detail=""):
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {name}" + (f" —— {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def make_model(version, code, **extra):
    values = {
        "版本号": version,
        "训练日期": "2026-12-01",
        "训练样本数": "100",
        "准确率": "0.91",
        "登记编号": code,
        "负责人": "负责人甲",
        "附注": "",
    }
    values.update(extra)
    entry, missing = model.create_entry(values)
    assert not missing, f"登记模型缺字段：{missing}"
    assert entry is not None
    return entry


def make_comparison(name, version_a, version_b, code):
    entry, missing = comparison.create_entry({
        "对比名称": name,
        "版本A": version_a,
        "版本B": version_b,
        "指标差异": "",
        "登记编号": code,
        "负责人": "负责人甲",
        "附注": "",
    })
    assert not missing, f"登记对比缺字段：{missing}"
    assert entry is not None
    return entry


def runs_of(comparison_id):
    return [r for r in store.rows(RUN_BUCKET) if r["comparison_id"] == comparison_id]


print("== 场景一：登记两份同名工件，重开原视图仍查到原文字与原动作字段 ==")
dup1 = make_model("v-同名", "MODE-D1")
dup2 = make_model("v-同名", "MODE-D2", 负责人="负责人乙")
check("同名两份工件都登记成功", dup1["版本号"] == dup2["版本号"] == "v-同名")
seed = comparison.get_entry(1)
check(
    "旧对比记录版本文字与状态不变",
    seed["版本A"] == "对比视图样例1" and seed["版本B"] == "对比视图样例1" and seed["status"] == "草稿",
    str(seed),
)
check("旧对比记录不带对照回执", "对照回执" not in seed)
moved, msg = comparison.run_action(1, "提交确认")
check("旧记录原动作字段仍可执行", moved is not None and moved["status"] == "待确认", msg)
listed, total = comparison.list_entries()
check("列表字段保持原样", listed and listed[0]["版本A"] == "对比视图样例1" and "对照回执" not in listed[0])
register_receipts = [
    r for r in store.rows(RESOLUTION_BUCKET)
    if r["kind"] == "登记核验" and r["version_text"] == "v-同名"
]
check(
    "两次同名登记都出具身份核验回执，第二次记下同名共存",
    len(register_receipts) == 2 and register_receipts[-1]["status"] == "同名共存",
    str(register_receipts),
)

print("== 场景二：左侧收件、右侧取用失败、重发同名工件、恢复核对 ==")
left = make_model("v-左", "MODE-L")
right = make_model("v-右", "MODE-R")
cmp_b = make_comparison("对照乙", "v-左", "v-右", "COMP-B")
model.run_action(right["id"], "撤回记录")  # 已选工件无法再使用
entry, msg = comparison.run_action(cmp_b["id"], "确认对比")
check("右侧取用失败时动作不通过", entry is None, msg)
check("回执指出失败在取模型这一步", "取模型" in msg and "待补证" in msg, msg)
run_b1 = runs_of(cmp_b["id"])[-1]
left_receipt_b = run_b1["sides"]["left"]["receipt_id"]
check(
    "左侧已收件并核对到原工件",
    run_b1["sides"]["left"]["proof"] == "已核对"
    and run_b1["sides"]["left"]["artifact"]["model_id"] == left["id"],
    str(run_b1),
)
right2 = make_model("v-右", "MODE-R2")  # 第二份工件用相同名称重新登记
entry, msg = comparison.run_action(cmp_b["id"], "确认对比")  # 再交左侧原结果 → 恢复
view_b = comparison.get_entry(cmp_b["id"])["对照回执"]
check("恢复仍在原批次，没有另起一轮", view_b["批次"] == 1 and len(runs_of(cmp_b["id"])) == 1)
check(
    "恢复后左侧仍核对到真正参与推理的工件，回执不变",
    view_b["左侧"]["核验"] == "已核对"
    and view_b["左侧"]["工件"]["model_id"] == left["id"]
    and view_b["左侧"]["回执编号"] == left_receipt_b,
    str(view_b["左侧"]),
)
check(
    "右侧无法证明，显示待补证，且仍钉住旧工件而非同名新工件",
    view_b["右侧"]["核验"] == "待补证"
    and view_b["右侧"]["失败步骤"] == "取模型"
    and view_b["右侧"]["工件"]["model_id"] == right["id"],
    str(view_b["右侧"]),
)
check("同名新工件已登记但未被顶替取用", right2["id"] != view_b["右侧"]["工件"]["model_id"])

print("== 场景三：选定旧工件后登记新同名版本，试算不得自动对到新工件 ==")
pin1 = make_model("v-钉", "MODE-P1")
mate = make_model("v-陪", "MODE-M")
cmp_c = make_comparison("对照丙", "v-钉", "v-陪", "COMP-C")
entry, msg = comparison.run_action(cmp_c["id"], "确认对比")
check("首次正式对照通过", entry is not None and entry["status"] == "已确认", msg)
check("左侧钉住第一份工件", entry["对照回执"]["左侧"]["工件"]["model_id"] == pin1["id"])
pin2 = make_model("v-钉", "MODE-P2")  # 选定旧工件后登记新同名版本
entry2, msg2 = comparison.run_action(cmp_c["id"], "确认对比")  # 复跑
check(
    "复跑试算仍对到旧工件，不自动绑到新同名工件",
    entry2 is not None and entry2["对照回执"]["左侧"]["工件"]["model_id"] == pin1["id"],
    str(entry2 and entry2["对照回执"]["左侧"]),
)
check("复跑另起批次", entry2 is not None and entry2["对照回执"]["批次"] == 2)

print("== 场景四：复跑原组合，报告能说明左侧结果是否接回原批次 ==")
receipt_view = entry2["对照回执"]
run_c1_left_receipt = runs_of(cmp_c["id"])[0]["sides"]["left"]["receipt_id"]
check(
    "左侧结果从原批次接回",
    receipt_view["左侧"]["接回原批次"] is True and receipt_view["左侧"]["结果批次"] == 1,
    str(receipt_view["左侧"]),
)
check(
    "接回的是原批次的回执",
    receipt_view["左侧"]["回执编号"] == run_c1_left_receipt,
    f'{receipt_view["左侧"]["回执编号"]} != {run_c1_left_receipt}',
)
runs_c = runs_of(cmp_c["id"])
check(
    "两轮运行各自成账，不因同名拼在一起",
    [r["batch"] for r in runs_c] == [1, 2] and len({r["run_id"] for r in runs_c}) == 2,
)
check(
    "轮次清单能区分两轮",
    [item["批次"] for item in receipt_view["轮次"]] == [1, 2],
    str(receipt_view["轮次"]),
)

print("== 补充：查版本失败也能在回执里核对出来 ==")
cmp_d = make_comparison("对照丁", "v-左", "v-无", "COMP-D")
entry, msg = comparison.run_action(cmp_d["id"], "确认对比")
view_d = comparison.get_entry(cmp_d["id"])["对照回执"]
check(
    "版本文字无候选时回执标明查版本失败",
    entry is None and "查版本" in msg and view_d["右侧"]["失败步骤"] == "查版本",
    msg,
)

print()
if FAILURES:
    print(f"共 {len(FAILURES)} 项未通过：")
    for name in FAILURES:
        print(f" - {name}")
    sys.exit(1)
print("全部验收场景通过。")
