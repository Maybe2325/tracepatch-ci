from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_DIR = PROJECT_ROOT / "benchmarks" / "fixtures"

CANONICAL_FIXTURE_ORDER = [
    "py_pagination_offbyone",
    "py_config_schema_drift",
    "py_retry_timeout_leak",
    "py_csv_unicode_export",
]


@dataclass(frozen=True)
class FixtureSpec:
    id: str
    title: str
    title_zh: str
    category: str
    summary: str
    summary_zh: str
    target_file: str
    failing_test: str
    suggested_followup: str
    suggested_followup_zh: str
    fixture_dir: Path
    repo_dir: Path
    ci_log_path: Path

    def to_public_dict(self) -> dict[str, Any]:
        import re
        from tracepatch.tracing import scrub_sensitive_text

        raw_bytes = self.ci_log_path.stat().st_size
        raw_text = self.read_ci_log()
        plain_text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", raw_text)
        lines = plain_text.splitlines()
        if len(lines) > 34:
            omitted = len(lines) - 32
            preview_lines = (
                lines[:10]
                + [f"... [{omitted} noisy CI setup/install lines omitted in preview] ..."]
                + lines[-22:]
            )
            preview = "\n".join(preview_lines)
        else:
            preview = plain_text
        return {
            "id": self.id,
            "title": self.title,
            "title_zh": self.title_zh,
            "category": self.category,
            "summary": self.summary,
            "summary_zh": self.summary_zh,
            "raw_log_bytes": raw_bytes,
            "raw_log_preview": scrub_sensitive_text(preview),
            "target_file": self.target_file,
            "failing_test": self.failing_test,
            "suggested_followup": self.suggested_followup,
            "suggested_followup_zh": self.suggested_followup_zh,
        }

    def read_ci_log(self) -> str:
        return self.ci_log_path.read_text(encoding="utf-8")


def _load_fixture_dir(path: Path) -> FixtureSpec:
    meta_path = path / "metadata.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"Missing metadata.json in fixture {path}")
    data = json.loads(meta_path.read_text(encoding="utf-8"))
    repo_dir = path / "repo"
    ci_log_path = path / "ci_failure.log"
    if not repo_dir.is_dir():
        raise FileNotFoundError(f"Missing repo directory in fixture {path}")
    if not ci_log_path.is_file():
        raise FileNotFoundError(f"Missing ci_failure.log in fixture {path}")

    return FixtureSpec(
        id=str(data["id"]),
        title=str(data["title"]),
        title_zh=str(data.get("title_zh") or data["title"]),
        category=str(data["category"]),
        summary=str(data["summary"]),
        summary_zh=str(data.get("summary_zh") or data["summary"]),
        target_file=str(data["target_file"]),
        failing_test=str(data["failing_test"]),
        suggested_followup=str(data["suggested_followup"]),
        suggested_followup_zh=str(
            data.get("suggested_followup_zh") or data["suggested_followup"]
        ),
        fixture_dir=path,
        repo_dir=repo_dir,
        ci_log_path=ci_log_path,
    )


def list_fixtures(fixtures_dir: Path = FIXTURES_DIR) -> list[FixtureSpec]:
    """Load all benchmark fixtures in deterministic canonical order."""
    if not fixtures_dir.is_dir():
        return []
    found: dict[str, FixtureSpec] = {}
    for entry in sorted(fixtures_dir.iterdir()):
        if entry.is_dir() and (entry / "metadata.json").is_file():
            spec = _load_fixture_dir(entry)
            found[spec.id] = spec

    ordered: list[FixtureSpec] = []
    for fid in CANONICAL_FIXTURE_ORDER:
        if fid in found:
            ordered.append(found.pop(fid))
    for fid in sorted(found):
        ordered.append(found[fid])
    return ordered


def get_fixture(fixture_id: str, fixtures_dir: Path = FIXTURES_DIR) -> FixtureSpec:
    """Return a single fixture by ID or raise KeyError if unknown."""
    for spec in list_fixtures(fixtures_dir):
        if spec.id == fixture_id:
            return spec
    raise KeyError(f"Unknown fixture_id: {fixture_id}")
