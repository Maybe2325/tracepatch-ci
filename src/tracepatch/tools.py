from __future__ import annotations

import ast
import difflib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from tracepatch.tracing import scrub_sensitive_text

_RE_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_RE_GHA_TS = re.compile(r"^\d{4}-\d{2}-\d{2}T[\d:.]+Z\s*")
_RE_CONTAINER_PREFIX = re.compile(r"^(?:/github/workspace|/workspace|/app)/+")
_RE_HUNK_HEADER = re.compile(
    r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@"
)
_RE_FRAME_LINE = re.compile(
    r"(?:/github/workspace/|/workspace/|/app/)?(src/[A-Za-z0-9_./\-]+\.py):(\d+):"
)


class ToolPathResolutionError(FileNotFoundError):
    """Raised when a tool receives an unnormalized container path or invalid line window."""


class PatchApplicationError(ValueError):
    """Raised when a unified diff cannot be cleanly applied."""


def _normalize_repo_relative_path(file_path: str) -> str:
    cleaned = _RE_CONTAINER_PREFIX.sub("", file_path.strip())
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.lstrip("/")
    return cleaned


def _safe_resolve_inside(repo_dir: Path, rel_path: str) -> Path:
    repo_root = repo_dir.resolve()
    candidate = (repo_root / rel_path).resolve()
    if candidate != repo_root and repo_root not in candidate.parents:
        raise ToolPathResolutionError(
            f"Path '{rel_path}' escapes repository root '{repo_root}'"
        )
    return candidate


def slice_ci_log(raw_log: str, mode: str = "compact") -> str:
    """Slice raw GitHub Actions CI logs into either full unstripped text or compact failure signal."""
    if mode == "raw":
        return raw_log
    if mode != "compact":
        raise ValueError(f"Unsupported slice_ci_log mode: {mode!r}")

    kept: list[str] = []
    in_failures = False
    in_summary = False

    noise_prefixes = (
        "Collecting ",
        "Downloading ",
        "Using cached ",
        "Preparing metadata",
        "Installing collected packages:",
        "Successfully installed ",
        "[notice] ",
        "Ubuntu ",
        "Runner Image:",
        "Syncing repository:",
        "From https://",
        "* [new ref]",
        "Exporting build environment",
        "Authorization:",
        "SENTRY_DSN=",
        "Committer:",
        "git -c ",
        "pip install ",
        "##[group]",
        "##[endgroup]",
    )

    for raw_line in raw_log.splitlines():
        no_ansi = _RE_ANSI.sub("", raw_line)
        line = _RE_GHA_TS.sub("", no_ansi).rstrip()
        if not line:
            if in_failures or in_summary:
                kept.append("")
            continue

        if line.startswith(noise_prefixes):
            continue

        if "=== FAILURES ===" in line or line.startswith("==== FAILURES ===="):
            in_failures = True
            in_summary = False
            kept.append(line)
            continue

        if "short test summary info" in line:
            in_summary = True
            in_failures = False
            kept.append(line)
            continue

        if in_summary:
            if line.startswith(("FAILED ", "ERROR ", "===")):
                kept.append(scrub_sensitive_text(line))
            continue

        if in_failures:
            kept.append(scrub_sensitive_text(line))
            continue

        if (
            line.startswith("FAILED ")
            or line.startswith("##[error]")
            or line.startswith("E   ")
        ):
            kept.append(scrub_sensitive_text(line))

    if not kept:
        tail = [
            scrub_sensitive_text(_RE_GHA_TS.sub("", _RE_ANSI.sub("", ln)).rstrip())
            for ln in raw_log.splitlines()[-60:]
        ]
        return "\n".join(ln for ln in tail if ln)

    # Collapse consecutive blank lines
    collapsed: list[str] = []
    prev_blank = False
    for ln in kept:
        is_blank = ln == ""
        if is_blank and prev_blank:
            continue
        collapsed.append(ln)
        prev_blank = is_blank

    return "\n".join(collapsed).strip()


def extract_failure_hint(log_text: str, default_target: str) -> tuple[str, int | None]:
    """Extract container path and failing line hint from CI failure output."""
    matches = _RE_FRAME_LINE.findall(log_text)
    if matches:
        rel_src, line_str = matches[-1]
        try:
            line_no = int(line_str)
        except ValueError:
            line_no = None
        return f"/github/workspace/{rel_src}", line_no
    return f"/github/workspace/{_normalize_repo_relative_path(default_target)}", None


def _list_ast_blocks(source_text: str) -> list[tuple[int, int, str]]:
    try:
        tree = ast.parse(source_text)
    except SyntaxError:
        return []
    candidates: list[tuple[int, int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = getattr(node, "lineno", None)
            end = getattr(node, "end_lineno", None)
            if start is not None and end is not None:
                candidates.append((start, end, node.name))
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates


def _find_enclosing_ast_block(
    source_text: str,
    center_line: int | None,
    symbol: str | None = None,
) -> tuple[int, int, str] | None:
    candidates = _list_ast_blocks(source_text)
    if not candidates:
        return None

    if symbol:
        for start, end, name in candidates:
            if name == symbol:
                return (start, end, name)

    if center_line is not None:
        enclosing = [
            (start, end, name)
            for start, end, name in candidates
            if start <= center_line <= end
        ]
        if enclosing:
            enclosing.sort(key=lambda item: (item[1] - item[0], item[0]))
            return enclosing[0]

    # When center_line is None, return the span covering top-level definitions up to 60 lines
    first_start = candidates[0][0]
    last_end = candidates[-1][1]
    if last_end - first_start <= 60:
        return (first_start, last_end, candidates[0][2])
    return candidates[0]


def inspect_repo_source(
    repo_dir: Path,
    file_path: str,
    center_line: int | None = None,
    window: int | None = None,
    normalize_paths: bool = True,
    symbol: str | None = None,
    include_tests_on_full_dump: bool = False,
) -> dict[str, Any]:
    """Inspect source inside repo_dir.

    In v1 (`normalize_paths=False`), container paths like `/github/workspace/...` or
    non-positive line numbers raise `ToolPathResolutionError`.
    In v2 (`normalize_paths=True`), paths are normalized, line windows clamped,
    and enclosing AST function/class blocks are cleanly extracted.
    """
    if not normalize_paths:
        if (
            file_path.startswith(("/github/workspace/", "/workspace/", "/app/"))
            or Path(file_path).is_absolute()
        ):
            raise ToolPathResolutionError(
                f"Path resolution failed for container path '{file_path}' (normalize_paths=False)"
            )
        if center_line is not None and center_line <= 0:
            raise ToolPathResolutionError(
                f"Invalid center_line={center_line}: line numbers must be >= 1"
            )
        if window is not None and window <= 0:
            raise ToolPathResolutionError(
                f"Invalid window={window}: window must be >= 1"
            )

    rel_path = _normalize_repo_relative_path(file_path)
    resolved = _safe_resolve_inside(repo_dir, rel_path)
    if not resolved.is_file():
        raise ToolPathResolutionError(f"Source file not found in repo: {rel_path}")

    source_text = resolved.read_text(encoding="utf-8")
    lines = source_text.splitlines()
    total_lines = len(lines)

    if not normalize_paths:
        if center_line is None or window is None:
            numbered = "\n".join(
                f"{idx + 1:4d}: {line}" for idx, line in enumerate(lines)
            )
            extra_files: dict[str, str] = {}
            if include_tests_on_full_dump:
                tests_dir = (repo_dir / "tests").resolve()
                if tests_dir.is_dir():
                    for tf in sorted(tests_dir.glob("test_*.py")):
                        t_rel = tf.relative_to(repo_dir.resolve()).as_posix()
                        t_lines = tf.read_text(encoding="utf-8").splitlines()
                        extra_files[t_rel] = "\n".join(
                            f"{idx + 1:4d}: {ln}" for idx, ln in enumerate(t_lines)
                        )
            return {
                "file_path": rel_path,
                "mode": "full_dump",
                "start_line": 1,
                "end_line": total_lines,
                "total_lines": total_lines,
                "symbol": None,
                "snippet": numbered,
                "raw_snippet": source_text,
                "sibling_files": extra_files,
            }

        start_line = max(1, center_line - window)
        end_line = min(total_lines, center_line + window)
        slice_lines = lines[start_line - 1 : end_line]
        numbered = "\n".join(
            f"{idx:4d}: {ln}"
            for idx, ln in enumerate(slice_lines, start=start_line)
        )
        return {
            "file_path": rel_path,
            "mode": "window",
            "start_line": start_line,
            "end_line": end_line,
            "total_lines": total_lines,
            "symbol": None,
            "snippet": numbered,
            "raw_snippet": "\n".join(slice_lines),
            "sibling_files": {},
        }

    # v2 normalized + AST-sliced inspection
    clamped_center = (
        max(1, min(total_lines, center_line)) if center_line is not None else None
    )
    ast_hit = _find_enclosing_ast_block(source_text, clamped_center, symbol=symbol)
    if ast_hit is not None:
        start_line, end_line, block_name = ast_hit
        mode_used = "ast_block"
    else:
        clamped_window = max(5, min(60, window or 30))
        anchor = clamped_center or 1
        start_line = max(1, anchor - clamped_window)
        end_line = min(total_lines, anchor + clamped_window)
        block_name = None
        mode_used = "clamped_window"

    slice_lines = lines[start_line - 1 : end_line]
    numbered = "\n".join(
        f"{idx:4d}: {ln}" for idx, ln in enumerate(slice_lines, start=start_line)
    )
    return {
        "file_path": rel_path,
        "mode": mode_used,
        "start_line": start_line,
        "end_line": end_line,
        "total_lines": total_lines,
        "symbol": block_name,
        "snippet": numbered,
        "raw_snippet": "\n".join(slice_lines),
        "sibling_files": {},
    }


def synthesize_patch_diff(
    repo_dir: Path,
    target_file: str,
    updated_source: str,
) -> dict[str, Any]:
    """Generate a valid unified diff against the original target_file in repo_dir."""
    rel_path = _normalize_repo_relative_path(target_file)
    resolved = _safe_resolve_inside(repo_dir, rel_path)
    if not resolved.is_file():
        raise ToolPathResolutionError(f"Target file does not exist: {rel_path}")

    original_text = resolved.read_text(encoding="utf-8")
    normalized_updated = updated_source
    if normalized_updated and not normalized_updated.endswith("\n"):
        normalized_updated += "\n"

    orig_lines = original_text.splitlines(keepends=True)
    new_lines = normalized_updated.splitlines(keepends=True)

    diff_lines = list(
        difflib.unified_diff(
            orig_lines,
            new_lines,
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
            n=3,
        )
    )
    patch_diff = "".join(diff_lines)
    if not patch_diff.strip():
        raise ValueError(f"Generated patch diff is empty for {rel_path}")

    hunks = sum(1 for ln in diff_lines if ln.startswith("@@ "))
    lines_added = sum(
        1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++ ")
    )
    lines_removed = sum(
        1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("--- ")
    )

    return {
        "target_file": rel_path,
        "patch_diff": patch_diff,
        "hunks": hunks,
        "lines_added": lines_added,
        "lines_removed": lines_removed,
    }


def apply_unified_diff(repo_dir: Path, patch_diff: str) -> list[str]:
    """Apply a standard unified diff directly to files inside repo_dir."""
    if not patch_diff.strip():
        raise PatchApplicationError("Cannot apply empty patch diff")

    lines = patch_diff.splitlines(keepends=True)
    idx = 0
    touched_files: list[str] = []

    while idx < len(lines):
        line = lines[idx]
        if not line.startswith("--- "):
            idx += 1
            continue

        if idx + 1 >= len(lines) or not lines[idx + 1].startswith("+++ "):
            raise PatchApplicationError("Malformed unified diff header (missing +++)")

        to_header = lines[idx + 1][4:].strip().split("\t", 1)[0]
        if to_header.startswith("b/"):
            rel_path = to_header[2:]
        else:
            rel_path = _normalize_repo_relative_path(to_header)

        target_path = _safe_resolve_inside(repo_dir, rel_path)
        if not target_path.is_file():
            raise PatchApplicationError(f"Patched file does not exist: {rel_path}")

        idx += 2
        orig_lines = target_path.read_text(encoding="utf-8").splitlines(keepends=True)
        new_lines: list[str] = []
        orig_cursor = 0
        hunks_applied = 0

        while idx < len(lines) and not lines[idx].startswith("--- "):
            header_line = lines[idx]
            match = _RE_HUNK_HEADER.match(header_line)
            if not match:
                idx += 1
                continue

            hunks_applied += 1
            old_start = int(match.group(1))
            old_target_idx = max(0, old_start - 1)
            if old_target_idx < orig_cursor or old_target_idx > len(orig_lines):
                raise PatchApplicationError(
                    f"Hunk start line {old_start} out of bounds for {rel_path}"
                )

            new_lines.extend(orig_lines[orig_cursor:old_target_idx])
            orig_cursor = old_target_idx
            idx += 1

            while idx < len(lines):
                hline = lines[idx]
                if (
                    hline.startswith("--- ")
                    or _RE_HUNK_HEADER.match(hline)
                ):
                    break
                if hline.startswith("\\ No newline at end of file"):
                    idx += 1
                    continue
                if hline.startswith(" "):
                    expected = hline[1:]
                    if orig_cursor >= len(orig_lines) or (
                        orig_lines[orig_cursor].rstrip("\r\n")
                        != expected.rstrip("\r\n")
                    ):
                        raise PatchApplicationError(
                            f"Context mismatch in {rel_path} at line {orig_cursor + 1}"
                        )
                    new_lines.append(orig_lines[orig_cursor])
                    orig_cursor += 1
                elif hline.startswith("-"):
                    expected = hline[1:]
                    if orig_cursor >= len(orig_lines) or (
                        orig_lines[orig_cursor].rstrip("\r\n")
                        != expected.rstrip("\r\n")
                    ):
                        raise PatchApplicationError(
                            f"Removal mismatch in {rel_path} at line {orig_cursor + 1}"
                        )
                    orig_cursor += 1
                elif hline.startswith("+"):
                    content = hline[1:]
                    if not content.endswith("\n"):
                        content += "\n"
                    new_lines.append(content)
                else:
                    raise PatchApplicationError(
                        f"Unexpected diff line in {rel_path}: {hline!r}"
                    )
                idx += 1

        if hunks_applied == 0:
            raise PatchApplicationError(f"No hunks found for file {rel_path}")

        new_lines.extend(orig_lines[orig_cursor:])
        target_path.write_text("".join(new_lines), encoding="utf-8")
        touched_files.append(rel_path)

    if not touched_files:
        raise PatchApplicationError("No file diffs found in patch_diff")
    return touched_files


def verify_patch_sandbox(
    repo_dir: Path,
    patch_diff: str,
    *,
    timeout_seconds: int = 15,
) -> dict[str, Any]:
    """Run pytest unpatched, apply patch_diff in an isolated temp dir, and verify pytest passes."""
    with tempfile.TemporaryDirectory(prefix="tracepatch_sandbox_") as tmp_dir:
        sandbox_repo = Path(tmp_dir) / "repo"
        shutil.copytree(repo_dir, sandbox_repo)

        pre_proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-c", "/dev/null", "-q", "tests"],
            cwd=str(sandbox_repo),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        pre_patch_failed = pre_proc.returncode != 0

        try:
            apply_unified_diff(sandbox_repo, patch_diff)
        except PatchApplicationError as exc:
            return {
                "passed": False,
                "exit_code": 2,
                "command": "pytest -q",
                "stdout": scrub_sensitive_text(f"PatchApplicationError: {exc}"),
                "pre_patch_failed": pre_patch_failed,
            }

        post_proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-c", "/dev/null", "-q", "tests"],
            cwd=str(sandbox_repo),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        combined_output = "\n".join(
            part for part in (post_proc.stdout.strip(), post_proc.stderr.strip()) if part
        )
        return {
            "passed": post_proc.returncode == 0,
            "exit_code": int(post_proc.returncode),
            "command": "pytest -q",
            "stdout": scrub_sensitive_text(combined_output),
            "pre_patch_failed": pre_patch_failed,
        }
