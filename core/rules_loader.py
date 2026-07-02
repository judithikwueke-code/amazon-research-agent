"""
Rules Loader

Loads, parses, and integrity-checks COMPLIANCE_RULES.md on every pipeline
start. All agents call verify_rules_integrity() at startup and abort on
any failure — per the mandate at the end of the rules file.
"""
import hashlib
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, ConfigDict

logger = logging.getLogger(__name__)

_VERSION_RE = re.compile(r"\*\*Version:\*\*\s*([\d.]+)")
_DEFAULT_PATH = Path(__file__).parent.parent / "COMPLIANCE_RULES.md"


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class ComplianceAbortError(Exception):
    """Base for all compliance-triggered aborts. Catch this to handle any failure."""


class RulesFileNotFoundError(ComplianceAbortError):
    """COMPLIANCE_RULES.md is missing or unreadable."""


class RulesFileCorruptError(ComplianceAbortError):
    """COMPLIANCE_RULES.md exists but cannot be parsed (e.g. version string absent)."""


class RulesIntegrityError(ComplianceAbortError):
    """COMPLIANCE_RULES.md changed between load and verification."""


# ---------------------------------------------------------------------------
# Context model
# ---------------------------------------------------------------------------

class RulesContext(BaseModel):
    """Immutable snapshot of the rules file at load time."""
    model_config = ConfigDict(frozen=True)

    version: str
    content_hash: str
    loaded_at: datetime
    file_path: Path


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def load_rules(path: Path | None = None) -> RulesContext:
    """
    Load COMPLIANCE_RULES.md, extract its version, and compute a SHA-256 hash.

    Parameters:
        path: Override path. Defaults to <project_root>/COMPLIANCE_RULES.md.

    Returns:
        RulesContext — pass this to verify_rules_integrity() at checkpoints.

    Raises:
        RulesFileNotFoundError: File absent or unreadable.
        RulesFileCorruptError: Version string not found in file.
    """
    resolved = (path or _DEFAULT_PATH).resolve()
    logger.info("Loading compliance rules from %s", resolved)

    if not resolved.exists():
        raise RulesFileNotFoundError(
            f"COMPLIANCE_RULES.md not found at {resolved}. "
            "Pipeline cannot start without the rules file."
        )

    try:
        content = resolved.read_text(encoding="utf-8")
    except OSError as exc:
        raise RulesFileNotFoundError(
            f"Cannot read {resolved}: {exc}"
        ) from exc

    match = _VERSION_RE.search(content)
    if not match:
        raise RulesFileCorruptError(
            f"Could not extract version from {resolved}. "
            "Expected a line matching '**Version:** X.Y'."
        )

    version = match.group(1)
    content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()

    ctx = RulesContext(
        version=version,
        content_hash=content_hash,
        loaded_at=datetime.now(tz=timezone.utc),
        file_path=resolved,
    )
    logger.info(
        "Compliance rules loaded: version=%s hash=%.12s…", ctx.version, ctx.content_hash
    )
    return ctx


def verify_rules_integrity(ctx: RulesContext) -> None:
    """
    Re-read the rules file and confirm it has not changed since load_rules().

    Call this at the start of every agent and at key pipeline checkpoints.

    Parameters:
        ctx: The RulesContext returned by a prior load_rules() call.

    Raises:
        RulesFileNotFoundError: File deleted since load.
        RulesIntegrityError: File content changed since load.
    """
    if not ctx.file_path.exists():
        raise RulesFileNotFoundError(
            f"COMPLIANCE_RULES.md was deleted after initial load: {ctx.file_path}"
        )

    content = ctx.file_path.read_text(encoding="utf-8")
    current_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()

    if current_hash != ctx.content_hash:
        raise RulesIntegrityError(
            f"COMPLIANCE_RULES.md modified since load "
            f"(expected {ctx.content_hash[:12]}…, got {current_hash[:12]}…). "
            "Pipeline aborted."
        )

    logger.debug("Rules integrity check passed: hash=%.12s…", ctx.content_hash)
