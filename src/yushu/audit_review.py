"""把人工复核结论绑定到一次确切的书籍/交付快照。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


def apply_review(report: dict[str, Any], path: Path) -> None:
    """证据或快照过期时拒绝复用；程序失败不接受人工豁免。"""
    try:
        review = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(review, dict) or review.get("schema_version") != 1:
            raise ValueError("复核记录 schema_version 必须为 1")
        expected = {
            "book_id": report["book_id"],
            "snapshot_sha256": report["snapshot_sha256"],
            "source_sha256": report.get("source", {}).get("sha256"),
            "delivery_sha256": report.get("delivery", {}).get("sha256"),
        }
        if any(review.get(key) != value for key, value in expected.items()):
            raise ValueError("复核记录与当前原文、译文快照或交付文件不符；重新复核受影响项目")
        decisions = review.get("decisions", [])
        findings = review.get("findings", [])
        if not isinstance(decisions, list) or not isinstance(findings, list):
            raise ValueError("decisions 和 findings 必须为数组")
        known = {item["id"]: item for item in report["issues"]}
        seen: set[str] = set()
        for decision in decisions:
            _validate_evidence(decision, path.parent)
            ids = decision.get("issue_ids")
            if not isinstance(ids, list) or not ids:
                raise ValueError("每项复核必须列出非空 issue_ids")
            allowed = {"verified", "false_positive", "limitation", "defect"}
            if decision.get("outcome") not in allowed:
                raise ValueError("outcome 应为 verified、false_positive、limitation 或 defect")
            for issue_id in ids:
                if not isinstance(issue_id, str) or issue_id not in known or issue_id in seen:
                    raise ValueError("issue_ids 包含未知或重复 ID")
                seen.add(issue_id)
                if known[issue_id]["level"] == "failure":
                    raise ValueError("程序失败必须修复后重跑，不能通过复核记录豁免")
        manual_ids: set[str] = set()
        for finding in findings:
            _validate_evidence(finding, path.parent)
            if not isinstance(finding.get("id"), str) or not finding["id"].strip():
                raise ValueError("人工发现必须具有非空 id")
            if finding["id"] in manual_ids:
                raise ValueError("人工发现 id 重复")
            manual_ids.add(finding["id"])
            if finding.get("outcome") not in {"defect", "limitation", "out_of_scope"}:
                raise ValueError("人工发现 outcome 应为 defect、limitation 或 out_of_scope")
        # 全部验证后再应用，避免损坏记录造成部分放行。
        for decision in decisions:
            for issue_id in decision["issue_ids"]:
                known[issue_id]["review"] = decision
        report["review"] = {"path": str(path.resolve()), "findings": findings,
                            "limits": "结论来自所列证据的人工复核，不是程序自动语义认证"}
        pending = [item["id"] for item in report["issues"]
                   if item["level"] == "review" and item["id"] not in seen]
        outcomes = [entry["outcome"] for entry in [*decisions, *findings]]
        report["counts"]["pending_review"] = len(pending)
        report["counts"]["confirmed_defects"] = sum(
            len(entry["issue_ids"]) for entry in decisions if entry["outcome"] == "defect"
        ) + sum(entry["outcome"] == "defect" for entry in findings)
        report["review"]["pending_issue_ids"] = pending
        if report["counts"]["failures"] or "defect" in outcomes:
            report["status"] = "failed"
        elif "out_of_scope" in outcomes:
            report["status"] = "outside_support"
        elif pending or not report.get("delivery"):
            report["status"] = "needs_review"
        else:
            report["status"] = "passed_with_limitations" if "limitation" in outcomes else "passed"
    except (OSError, ValueError, TypeError, KeyError) as exc:
        report["review"] = {"path": str(path.resolve()), "error": str(exc)}
        report["status"] = "failed"
        report["counts"]["failures"] += 1


def _validate_evidence(entry: Any, directory: Path) -> None:
    if not isinstance(entry, dict) or not str(entry.get("note") or "").strip():
        raise ValueError("复核和人工发现必须说明 note")
    evidence = entry.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        raise ValueError("每项结论必须列出证据文件及其 sha256")
    for item in evidence:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str) or not item["path"]:
            raise ValueError("证据 path 必须为非空字符串")
        target = (directory / item["path"]).resolve()
        if hashlib.sha256(target.read_bytes()).hexdigest() != item.get("sha256"):
            raise ValueError(f"证据文件已变化：{target.name}")
