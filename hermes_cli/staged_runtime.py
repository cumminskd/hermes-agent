"""Recognition and health checks for a locally staged Hermes compatibility runtime.

This deliberately recognises only the layout produced by the local compatibility
staging process.  It is not a fallback for arbitrary unstamped source folders:
those must continue to report unknown provenance.
"""

from __future__ import annotations

import re
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path


_STAGED_PARENT = re.compile(r"^hermes-compat-v(?P<version>\d+\.\d+\.\d+)$")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_ACTIVATION_RECEIPT = "activation-receipt.json"


def staged_runtime_version(project_root: Path) -> str | None:
    """Return the declared compatibility version for a validated staged tree."""
    root = Path(project_root)
    match = _STAGED_PARENT.fullmatch(root.parent.name)
    if (
        root.name != "source"
        or match is None
        or not (root / "pyproject.toml").is_file()
        or not (root / "hermes_cli").is_dir()
        or not (root / "hermes_agent").is_dir()
    ):
        return None
    return match.group("version")


@dataclass(frozen=True)
class StagedRuntimeHealth:
    version: str
    problems: tuple[str, ...]
    source_revision: str | None = None

    @property
    def healthy(self) -> bool:
        return not self.problems


def _receipt_path(root: Path) -> Path:
    return root.parent / _ACTIVATION_RECEIPT


def read_staged_activation_receipt(project_root: Path) -> dict | None:
    """Return a validated activation receipt for this exact staged candidate."""
    root = Path(project_root)
    version = staged_runtime_version(root)
    if version is None:
        return None
    try:
        receipt = json.loads(_receipt_path(root).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(receipt, dict):
        return None
    if receipt.get("schemaVersion") != 1 or receipt.get("version") != version:
        return None
    if receipt.get("candidatePath") != str(root.resolve()):
        return None
    revision = receipt.get("sourceRevision")
    if not isinstance(revision, str) or not _SHA.fullmatch(revision):
        return None
    if not all(isinstance(receipt.get(field), str) and receipt[field] for field in ("priorRuntime", "rollbackLocation")):
        return None
    dependencies = receipt.get("dependencyEnvironment")
    if not isinstance(dependencies, dict) or not all(isinstance(dependencies.get(field), str) and dependencies[field]
                                                     for field in ("python", "nodeModules")):
        return None
    return receipt


def write_staged_activation_receipt(
    project_root: Path, *, source_revision: str, prior_runtime: str | Path, rollback_location: str | Path,
) -> dict:
    """Atomically record the evidence required before a staged candidate is activated.

    This is deliberately an explicit activation operation.  Normal startup only
    reads the record and never invents provenance from a directory name.
    """
    root = Path(project_root).resolve()
    version = staged_runtime_version(root)
    if version is None:
        raise ValueError("not a validated local staged runtime")
    revision = str(source_revision).lower()
    if not _SHA.fullmatch(revision):
        raise ValueError("source_revision must be a full lowercase Git SHA")
    health = staged_runtime_health(root)
    assert health is not None
    dependency_problems = tuple(problem for problem in health.problems if problem != "activation receipt missing")
    if dependency_problems:
        raise RuntimeError("cannot record staged activation: " + "; ".join(dependency_problems))
    receipt = {
        "schemaVersion": 1,
        "candidatePath": str(root),
        "version": version,
        "sourceRevision": revision,
        "dependencyEnvironment": {"python": ".venv", "nodeModules": "node_modules"},
        "priorRuntime": str(Path(prior_runtime).expanduser().resolve()),
        "rollbackLocation": str(Path(rollback_location).expanduser().resolve()),
    }
    target = _receipt_path(root)
    fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=".activation-receipt.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(receipt, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    return receipt


def staged_runtime_health(project_root: Path) -> StagedRuntimeHealth | None:
    """Inspect only the runtime assets owned by a validated local staging tree."""
    root = Path(project_root)
    version = staged_runtime_version(root)
    if version is None:
        return None

    python = root / ".venv" / "bin" / "python"
    windows_python = root / ".venv" / "Scripts" / "python.exe"
    problems: list[str] = []
    if not python.is_file() and not windows_python.is_file():
        problems.append("local Python environment missing")
    if not (root / "node_modules").is_dir():
        problems.append("local Node dependency tree missing")
    receipt = read_staged_activation_receipt(root)
    if receipt is None:
        problems.append("activation receipt missing")
    return StagedRuntimeHealth(version, tuple(problems), receipt.get("sourceRevision") if receipt else None)
