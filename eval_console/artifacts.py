from __future__ import annotations

import difflib
import hashlib
import os
from pathlib import Path
from typing import Any, Optional

from .util import ConsoleError, json_write, stamp, text_write


IGNORED = {".git", "node_modules", ".DS_Store"}
TEXT_LIMIT = 256 * 1024
DIFF_LIMIT = 400
LINE_LIMIT = 5000
FILE_LIMIT = 200000
BYTE_LIMIT = 8 * 1024 * 1024 * 1024


def special(path: Path) -> bool:
    if path.is_symlink():
        return True
    return os.name == "nt" and bool(path.stat(follow_symlinks=False).st_file_attributes & 0x400)


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as file:
        while True:
            chunk = file.read(1024 * 1024)
            if not chunk:
                break
            value.update(chunk)
    return value.hexdigest()


def scan(root: Path) -> dict[str, dict[str, Any]]:
    items: dict[str, dict[str, Any]] = {}
    total = 0

    def visit(dir: Path) -> None:
        nonlocal total
        for item in sorted(dir.iterdir(), key=lambda value: value.name):
            if item.name in IGNORED:
                continue
            if special(item):
                raise ConsoleError(f"Unsupported symbolic link or reparse point in evaluated workspace: {item.relative_to(root).as_posix()}", 400, "special_file")
            if item.is_dir():
                visit(item)
                continue
            if not item.is_file():
                raise ConsoleError(f"Unsupported special filesystem entry in evaluated workspace: {item.relative_to(root).as_posix()}", 400, "special_file")
            size = item.stat().st_size
            total += size
            if len(items) >= FILE_LIMIT:
                raise ConsoleError(f"Workspace exceeds the {FILE_LIMIT} file snapshot limit.", 413, "workspace_too_large")
            if total > BYTE_LIMIT:
                raise ConsoleError(f"Workspace exceeds the {BYTE_LIMIT} byte snapshot limit.", 413, "workspace_too_large")
            try:
                data = item.read_bytes() if size <= TEXT_LIMIT else None
                text = data.decode("utf-8") if data is not None and b"\0" not in data else None
            except UnicodeDecodeError:
                text = None
            key = item.relative_to(root).as_posix()
            items[key] = {"file": item, "size": size, "hash": digest(item), "text": text}

    visit(root)
    return items


def meta(item: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not item:
        return None
    return {"size": item["size"], "hash": item["hash"]}


def lines(before: str, after: str, name: str) -> tuple[int, int, str]:
    left = before.replace("\r\n", "\n").splitlines()
    right = after.replace("\r\n", "\n").splitlines()
    if len(left) > LINE_LIMIT or len(right) > LINE_LIMIT or len(left) * len(right) > 1_000_000:
        return 0, 0, "Content differs; diff omitted because the file is too large."
    rows = list(
        difflib.unified_diff(
            left,
            right,
            fromfile=f"a/{name}",
            tofile=f"b/{name}",
            lineterm="",
        )
    )
    added = sum(1 for item in rows if item.startswith("+") and not item.startswith("+++"))
    deleted = sum(1 for item in rows if item.startswith("-") and not item.startswith("---"))
    if len(rows) > DIFF_LIMIT:
        rows = [*rows[:DIFF_LIMIT], "... diff truncated ..."]
    return added, deleted, "\n".join(rows)


def difference(name: str, before: Optional[dict[str, Any]], after: Optional[dict[str, Any]]) -> dict[str, Any]:
    left = before["text"] if before and before["text"] is not None else ""
    right = after["text"] if after and after["text"] is not None else ""
    readable = (before is None or before["text"] is not None) and (after is None or after["text"] is not None)
    added, deleted, diff = lines(left, right, name) if readable else (0, 0, None)
    return {
        "path": name,
        "status": "modified" if before and after else "deleted" if before else "added",
        "before": meta(before),
        "after": meta(after),
        "additions": added,
        "deletions": deleted,
        "diff": diff,
    }


def changes(root: Path, before: dict[str, dict[str, Any]]) -> dict[str, Any]:
    after = scan(root)
    items = [
        difference(name, before.get(name), after.get(name))
        for name in sorted(set(before) | set(after))
        if before.get(name, {}).get("hash") != after.get(name, {}).get("hash")
    ]
    groups = {kind: [item for item in items if item["status"] == kind] for kind in ("added", "deleted", "modified")}
    return {
        "generated_at": stamp(),
        "root": str(root),
        "summary": {
            "files": len(items),
            "added": len(groups["added"]),
            "deleted": len(groups["deleted"]),
            "modified": len(groups["modified"]),
            "additions": sum(item["additions"] for item in items),
            "deletions": sum(item["deletions"] for item in items),
        },
        **groups,
    }


def changes_markdown(report: dict[str, Any]) -> str:
    rows = []
    for kind in ("added", "deleted", "modified"):
        rows.extend([f"## {kind.title()}"])
        values = report[kind]
        if not values:
            rows.append("None.")
            continue
        for item in values:
            rows.extend([f"### `{item['path']}`", f"Status: **{item['status']}** (+{item['additions']}/-{item['deletions']})"])
            rows.append(f"```diff\n{item['diff']}\n```" if item["diff"] is not None else "Binary or large file; content diff omitted.")
    data = report["summary"]
    return "\n\n".join(
        [
            "# Workspace Changes",
            f"Files: {data['files']} (added {data['added']}, deleted {data['deleted']}, modified {data['modified']})",
            f"Lines: +{data['additions']} / -{data['deletions']}",
            *rows,
        ]
    )


def save_changes(output: Path, report: dict[str, Any]) -> None:
    json_write(output / "changes.json", report)
    text_write(output / "changes.md", changes_markdown(report) + "\n")


def read_text(path: Optional[Path]) -> Optional[dict[str, str]]:
    if not path or not path.is_file():
        return None
    return {"file": str(path), "content": path.read_text(encoding="utf-8", errors="replace")}


def compare(
    root: Path,
    actual: Path,
    expected: Path,
    output: Path,
    prompt: Path,
    baseline: Optional[Path] = None,
    readme: Optional[Path] = None,
    skill: Optional[Path] = None,
    strict: bool = False,
    mode: str = "actual-vs-expected",
) -> dict[str, Any]:
    reference = scan(expected)
    produced = scan(actual)
    original = scan(baseline) if baseline else {}
    missing = sorted(set(reference) - set(produced))
    extra = sorted(set(produced) - set(reference))
    changed = []
    for name in sorted(set(reference) & set(produced)):
        if reference[name]["hash"] == produced[name]["hash"]:
            continue
        item = difference(name, reference[name], produced[name])
        changed.append({"path": name, "expected": meta(reference[name]), "actual": meta(produced[name]), "diff": item["diff"]})
    added = sorted(set(produced) - set(original)) if baseline else []
    deleted = sorted(set(original) - set(produced)) if baseline else []
    modified = []
    if baseline:
        for name in sorted(set(original) & set(produced)):
            if original[name]["hash"] == produced[name]["hash"]:
                continue
            item = difference(name, original[name], produced[name])
            modified.append({"path": name, "before": meta(original[name]), "after": meta(produced[name]), "diff": item["diff"]})
    verdict = "pass" if not missing and not changed and (not strict or not extra) else "fail"
    task = {"prompt": read_text(prompt), "readme": read_text(readme), "skill": read_text(skill)}
    report = {
        "generated_at": stamp(),
        "mode": mode,
        "strict": strict,
        "verdict": verdict,
        "root": str(root),
        "actual": str(actual),
        "expected": str(expected),
        "baseline": str(baseline) if baseline else None,
        "summary": {"expected_files": len(reference), "actual_files": len(produced), "missing": len(missing), "extra": len(extra), "changed": len(changed)},
        "missing": missing,
        "extra": extra,
        "changed": changed,
        "workspace": {"added": added, "deleted": deleted, "modified": modified},
        "task": task,
    }
    markdown = comparison_markdown(report)
    context = "\n\n".join(
        [
            "# Evaluation Judge Context",
            "Judge final artifacts against task requirements. Do not score agent messages, tokens, tool calls, or execution logs.",
            "## Prompt",
            task["prompt"]["content"] if task["prompt"] else "Not available.",
            "## README",
            task["readme"]["content"] if task["readme"] else "Not available.",
            "## Resolved Skill",
            task["skill"]["content"] if task["skill"] else "Not provided.",
            "## Artifact Report",
            markdown,
        ]
    )
    json_write(output / "comparison.json", report)
    text_write(output / "comparison.md", markdown + "\n")
    text_write(output / "judge-context.md", context + "\n")
    return report


def comparison_markdown(report: dict[str, Any]) -> str:
    data = report["summary"]
    rows = [
        "# Artifact Comparison",
        f"Verdict: **{report['verdict'].upper()}**",
        "## Summary",
        f"- Expected files: {data['expected_files']}",
        f"- Actual files: {data['actual_files']}",
        f"- Missing: {data['missing']}",
        f"- Changed: {data['changed']}",
        f"- Extra: {data['extra']}{' (strict failure)' if report['strict'] else ' (informational)'}",
    ]
    for name, values in (("Missing", report["missing"]), ("Changed", report["changed"]), ("Extra", report["extra"])):
        rows.append(f"## {name}")
        if not values:
            rows.append("None.")
            continue
        if name == "Changed":
            for item in values:
                rows.append(f"### `{item['path']}`")
                rows.append(f"```diff\n{item['diff']}\n```" if item["diff"] is not None else "Binary or large file; content diff omitted.")
            continue
        rows.extend(f"- `{item}`" for item in values)
    return "\n\n".join(rows)
