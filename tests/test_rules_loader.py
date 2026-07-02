"""Tests for core/rules_loader.py."""
import hashlib
from pathlib import Path

import pytest

from core.rules_loader import (
    ComplianceAbortError,
    RulesFileCorruptError,
    RulesFileNotFoundError,
    RulesIntegrityError,
    load_rules,
    verify_rules_integrity,
)

VALID_CONTENT = """\
# Amazon Product Research Agent — Compliance Rules

**Version:** 1.0
**Owner:** Test

## 1. Scope & Separation

1.1. This agent performs research only.
"""


@pytest.fixture
def rules_file(tmp_path: Path) -> Path:
    p = tmp_path / "COMPLIANCE_RULES.md"
    p.write_text(VALID_CONTENT, encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# load_rules
# ---------------------------------------------------------------------------

def test_happy_path(rules_file: Path) -> None:
    ctx = load_rules(rules_file)
    assert ctx.version == "1.0"
    expected = hashlib.sha256(VALID_CONTENT.encode("utf-8")).hexdigest()
    assert ctx.content_hash == expected
    assert ctx.file_path == rules_file.resolve()
    assert ctx.loaded_at is not None


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(RulesFileNotFoundError):
        load_rules(tmp_path / "nonexistent.md")


def test_malformed_file_no_version(tmp_path: Path) -> None:
    bad = tmp_path / "COMPLIANCE_RULES.md"
    bad.write_text("# No version header here\n", encoding="utf-8")
    with pytest.raises(RulesFileCorruptError):
        load_rules(bad)


def test_empty_file(tmp_path: Path) -> None:
    empty = tmp_path / "COMPLIANCE_RULES.md"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(RulesFileCorruptError):
        load_rules(empty)


# ---------------------------------------------------------------------------
# verify_rules_integrity
# ---------------------------------------------------------------------------

def test_verify_passes_unchanged(rules_file: Path) -> None:
    ctx = load_rules(rules_file)
    verify_rules_integrity(ctx)  # must not raise


def test_verify_detects_modification(rules_file: Path) -> None:
    ctx = load_rules(rules_file)
    rules_file.write_text(VALID_CONTENT + "\n# extra line\n", encoding="utf-8")
    with pytest.raises(RulesIntegrityError):
        verify_rules_integrity(ctx)


def test_verify_detects_deletion(rules_file: Path) -> None:
    ctx = load_rules(rules_file)
    rules_file.unlink()
    with pytest.raises(RulesFileNotFoundError):
        verify_rules_integrity(ctx)


def test_verify_raises_are_compliance_abort_subclass(rules_file: Path) -> None:
    ctx = load_rules(rules_file)
    rules_file.unlink()
    with pytest.raises(ComplianceAbortError):
        verify_rules_integrity(ctx)


def test_integrity_error_is_compliance_abort(rules_file: Path) -> None:
    ctx = load_rules(rules_file)
    rules_file.write_text(VALID_CONTENT + "\nmodified\n", encoding="utf-8")
    with pytest.raises(ComplianceAbortError):
        verify_rules_integrity(ctx)
