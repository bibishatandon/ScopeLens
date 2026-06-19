"""
differ.py — Compare two ScopeLens scan outputs.

This lets you run ScopeLens on Monday, then again on Friday, and
see what changed: new endpoints added, old ones removed, or
confidence scores that shifted significantly.

How it works:
- Load two JSON scan reports
- Use the normalized endpoint string as the comparison key
- Categorize each finding as: NEW, REMOVED, CHANGED, or UNCHANGED
- Write a Markdown diff report

Usage (from cli.py):
    python main.py diff old_scan.json new_scan.json
"""

import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime

logger = logging.getLogger("scopelens.differ")


@dataclass
class DiffEntry:
    """One line in the diff: an endpoint and what happened to it."""
    endpoint: str
    status: str        # NEW | REMOVED | CHANGED | UNCHANGED
    old_confidence: float = 0.0
    new_confidence: float = 0.0
    old_kind: str = ""
    new_kind: str = ""


def _load_json(path: str) -> dict:
    """Load a JSON scan report. Raises FileNotFoundError if missing."""
    if not os.path.exists(path):
        raise FileNotFoundError(f"Report not found: {path}")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _index_findings(data: dict) -> dict[str, dict]:
    """
    Turn a list of findings from a JSON report into a dict
    keyed by endpoint string. Makes lookups O(1).
    """
    return {
        f["endpoint"]: f
        for f in data.get("findings", [])
    }


def diff_reports(old_path: str, new_path: str) -> list[DiffEntry]:
    """
    Compare two JSON reports and return a list of DiffEntry objects.

    An endpoint is considered CHANGED if its confidence score
    shifted by more than 0.05 or its type classification changed.
    """
    old_data = _load_json(old_path)
    new_data = _load_json(new_path)

    old_index = _index_findings(old_data)
    new_index = _index_findings(new_data)

    old_keys = set(old_index.keys())
    new_keys = set(new_index.keys())

    entries: list[DiffEntry] = []

    # Endpoints only in new scan → NEW
    for key in new_keys - old_keys:
        f = new_index[key]
        entries.append(DiffEntry(
            endpoint=key,
            status="NEW",
            new_confidence=f.get("confidence", 0.0),
            new_kind=f.get("kind", ""),
        ))

    # Endpoints only in old scan → REMOVED
    for key in old_keys - new_keys:
        f = old_index[key]
        entries.append(DiffEntry(
            endpoint=key,
            status="REMOVED",
            old_confidence=f.get("confidence", 0.0),
            old_kind=f.get("kind", ""),
        ))

    # Endpoints in both → CHANGED or UNCHANGED
    for key in old_keys & new_keys:
        old_f = old_index[key]
        new_f = new_index[key]
        old_conf = old_f.get("confidence", 0.0)
        new_conf = new_f.get("confidence", 0.0)
        old_kind = old_f.get("kind", "")
        new_kind = new_f.get("kind", "")

        if abs(old_conf - new_conf) > 0.05 or old_kind != new_kind:
            status = "CHANGED"
        else:
            status = "UNCHANGED"

        entries.append(DiffEntry(
            endpoint=key,
            status=status,
            old_confidence=old_conf,
            new_confidence=new_conf,
            old_kind=old_kind,
            new_kind=new_kind,
        ))

    # Sort: NEW first, then REMOVED, then CHANGED, then UNCHANGED
    order = {"NEW": 0, "REMOVED": 1, "CHANGED": 2, "UNCHANGED": 3}
    entries.sort(key=lambda e: (order[e.status], e.endpoint))
    return entries


def write_diff_report(entries: list[DiffEntry], output_path: str,
                      old_path: str, new_path: str) -> None:
    """
    Write the diff as a Markdown report.
    """
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines: list[str] = []

    new_count = sum(1 for e in entries if e.status == "NEW")
    removed_count = sum(1 for e in entries if e.status == "REMOVED")
    changed_count = sum(1 for e in entries if e.status == "CHANGED")
    unchanged_count = sum(1 for e in entries if e.status == "UNCHANGED")

    lines.append("# 🔭 ScopeLens Diff Report\n")
    lines.append(f"**Generated:** {now}  ")
    lines.append(f"**Old scan:** `{os.path.basename(old_path)}`  ")
    lines.append(f"**New scan:** `{os.path.basename(new_path)}`  ")
    lines.append("")

    lines.append("## Summary\n")
    lines.append("| Status | Count |")
    lines.append("|--------|-------|")
    lines.append(f"| ✅ NEW | {new_count} |")
    lines.append(f"| ❌ REMOVED | {removed_count} |")
    lines.append(f"| 🔄 CHANGED | {changed_count} |")
    lines.append(f"| — UNCHANGED | {unchanged_count} |")
    lines.append("")

    status_icons = {"NEW": "✅", "REMOVED": "❌", "CHANGED": "🔄", "UNCHANGED": "—"}

    for status in ["NEW", "REMOVED", "CHANGED"]:
        group = [e for e in entries if e.status == status]
        if not group:
            continue

        icon = status_icons[status]
        lines.append(f"## {icon} {status} ({len(group)})\n")

        for entry in group:
            lines.append(f"- `{entry.endpoint}`")
            if status == "NEW":
                lines.append(f"  - Confidence: {entry.new_confidence:.2f} | Type: {entry.new_kind}")
            elif status == "REMOVED":
                lines.append(f"  - Was confidence: {entry.old_confidence:.2f} | Type: {entry.old_kind}")
            elif status == "CHANGED":
                conf_delta = entry.new_confidence - entry.old_confidence
                delta_str = f"+{conf_delta:.2f}" if conf_delta >= 0 else f"{conf_delta:.2f}"
                lines.append(f"  - Confidence: {entry.old_confidence:.2f} → {entry.new_confidence:.2f} ({delta_str})")
                if entry.old_kind != entry.new_kind:
                    lines.append(f"  - Type: {entry.old_kind} → {entry.new_kind}")
        lines.append("")

    lines.append("---")
    lines.append("*Generated by ScopeLens — authorized use only*")

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    logger.info(f"Diff report written to {output_path}")