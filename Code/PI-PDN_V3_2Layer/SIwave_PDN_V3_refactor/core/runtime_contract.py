from __future__ import annotations

import json
import re
import time
from pathlib import Path


def extract_solver_root_cause(output: str) -> str:
    lines = [line.strip() for line in str(output or "").splitlines() if line.strip()]
    for line in lines:
        match = re.search(r"error\s*0?504\s*(.*)", line, re.IGNORECASE)
        if match:
            detail = match.group(1).strip().rstrip(":")
            return (f"{detail} (0504)" if detail else
                    "No valid terminals, ports, current or voltage sources were detected (0504)")
    for line in lines:
        match = re.search(r"error\s*(\d{3,4})\s*(.*)", line, re.IGNORECASE)
        if match:
            detail = match.group(2).strip().rstrip(":")
            return f"{detail} ({match.group(1)})" if detail else f"Simulation error ({match.group(1)})"
    return lines[-1] if lines else ""


def append_warning_json(output_dir: Path, total_cases: int, warnings, phase: str, *, run_id: str = None) -> Path:
    """Append within one execution; preserve previous executions separately."""
    path = Path(output_dir) / "warning.json"
    existing = []
    payload = {}
    previous_archive = None
    if path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            existing = payload.get("warnings", []) if isinstance(payload, dict) else []
        except (OSError, ValueError):
            existing = []
    if run_id is not None:
        if path.is_file() and (not isinstance(payload, dict) or payload.get('runId') != run_id):
            history = Path(output_dir) / 'warning_history'
            history.mkdir(parents=True, exist_ok=True)
            archive = history / f'warning_{time.time_ns()}.json'
            archive.write_bytes(path.read_bytes())
            previous_archive = str(archive.relative_to(output_dir))
            existing = []
        elif isinstance(payload, dict):
            previous_archive = payload.get('previousWarningArchive')
    tagged = []
    for warning in warnings:
        item = dict(warning)
        item.setdefault("phase", phase)
        if run_id is not None:
            item['runId'] = run_id
        tagged.append(item)
    merged = list(existing or []) + tagged
    affected, unscoped = set(), 0
    for item in merged:
        if not isinstance(item, dict):
            unscoped += 1
            continue
        value = item.get('caseIndex', item.get('Case_Index'))
        if value is None:
            match = re.search(r'\bcase#(\d+)\b', str(item.get('message', '')), re.I)
            value = match[1] if match else None
        # A global warning is retained, but cannot establish a case identity.
        if (isinstance(value, (int, str)) and not isinstance(value, bool)
                and str(value).isdigit() and 1 <= int(value) <= int(total_cases)):
            affected.add(int(value))
        else:
            unscoped += 1
    payload = {"summary": {"totalCases": int(total_cases), "warningCases": len(affected),
                           "warningCount": len(merged), "unscopedWarningCount": unscoped,
                           "warningCaseIndices": sorted(affected)},
               "warnings": merged}
    if run_id is not None:
        payload['runId'] = run_id
        if previous_archive:
            payload['previousWarningArchive'] = previous_archive
    path.write_text(json.dumps(payload, indent=4, ensure_ascii=False, default=str), encoding="utf-8")
    return path


def prepare_solver_exec(template_path: Path, output_dir: Path, cpu_count: int) -> Path:
    text = Path(template_path).read_text(encoding="utf-8")
    cpu_line = f"SetNumCpus {max(1, int(cpu_count))}"
    updated, count = re.subn(r"(?im)^\s*SetNumCpus\s+\d+\s*$", cpu_line, text, count=1)
    if not count:
        updated = f"{text.rstrip()}\n{cpu_line}\n"
    path = Path(output_dir) / ".PDN_runtime.exec"
    path.write_text(updated, encoding="utf-8")
    return path


def unrecorded_runtime_warnings(output_dir, warnings, *, run_id):
    """Avoid replaying compact HFR log summaries already stored structurally.

    Keep human WARNING lines and unrelated runtime warnings. Missing,
    malformed, or previous-run evidence never authorizes dropping a warning.
    """
    try:
        payload = json.loads((Path(output_dir) / 'warning.json').read_text(encoding='utf-8'))
        if not isinstance(payload, dict) or payload.get('runId') != run_id:
            return list(warnings)
        recorded = {(str(w.get('caseIndex')), w.get('type'), w.get('component', ''))
                    for w in payload.get('warnings', []) if isinstance(w, dict)}
    except (OSError, ValueError, TypeError):
        return list(warnings)
    kept = []
    for warning in warnings:
        match = re.match(r'^\[SIWAVE\]\[NATIVE_WARNING\] case#(\d+): type=([^,]+), component=([^,]*),',
                         str(warning.get('message', '')))
        if not match or match.groups() not in recorded:
            kept.append(warning)
    return kept
