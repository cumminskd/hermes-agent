from pathlib import Path

from hermes_cli import venv_sync
from hermes_cli.config import detect_install_method
from hermes_cli.staged_runtime import (
    read_staged_activation_receipt,
    staged_runtime_health,
    staged_runtime_version,
    write_staged_activation_receipt,
)
from hermes_cli.version_info import _reset_version_info_cache, get_version_info


def _stage(tmp_path: Path) -> Path:
    root = tmp_path / "hermes-compat-v0.23.5" / "source"
    (root / "hermes_cli").mkdir(parents=True)
    (root / "hermes_agent").mkdir()
    (root / "pyproject.toml").write_text("[project]\nname = 'hermes-agent'\n", encoding="utf-8")
    return root


def test_valid_staged_runtime_reports_local_version_and_method(tmp_path, monkeypatch):
    root = _stage(tmp_path)
    (root / ".venv" / "bin").mkdir(parents=True)
    (root / ".venv" / "bin" / "python").touch()
    (root / "node_modules").mkdir()
    receipt = write_staged_activation_receipt(
        root, source_revision="a" * 40,
        prior_runtime=tmp_path / "previous", rollback_location=root.parent / "activation-backup",
    )
    monkeypatch.setattr("hermes_cli.version_info.project_root_str", lambda: str(root))
    monkeypatch.setattr("hermes_cli.version_info._resolve_stamp_file", lambda: None)
    monkeypatch.setattr("hermes_cli.version_info._resolve_repo_dir", lambda: None)
    _reset_version_info_cache()

    assert staged_runtime_version(root) == "0.23.5"
    assert staged_runtime_health(root).healthy
    assert read_staged_activation_receipt(root) == receipt
    assert detect_install_method(root) == "local-staged"
    assert get_version_info().display_version == "0.23.5"
    assert get_version_info().source == "local"
    assert get_version_info().commit == "a" * 40
    assert venv_sync.check_runtime(root) is None


def test_staged_runtime_names_missing_local_assets_without_pm_activation(tmp_path, monkeypatch):
    import pm

    root = _stage(tmp_path)
    monkeypatch.setattr(pm, "activate", lambda: (_ for _ in ()).throw(AssertionError("staged runtime used pm")))

    message = venv_sync.check_runtime(root)

    assert message == (
        "local staged runtime v0.23.5 incomplete "
        "(local Python environment missing; local Node dependency tree missing; activation receipt missing)"
    )


def test_staged_runtime_requires_receipt_before_it_is_healthy(tmp_path):
    root = _stage(tmp_path)
    (root / ".venv" / "bin").mkdir(parents=True)
    (root / ".venv" / "bin" / "python").touch()
    (root / "node_modules").mkdir()

    health = staged_runtime_health(root)

    assert health is not None
    assert health.problems == ("activation receipt missing",)
    assert health.source_revision is None


def test_arbitrary_unstamped_source_remains_unknown(tmp_path, monkeypatch):
    root = tmp_path / "source"
    (root / "hermes_cli").mkdir(parents=True)
    (root / "hermes_agent").mkdir()
    (root / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    monkeypatch.setattr("hermes_cli.version_info.project_root_str", lambda: str(root))
    monkeypatch.setattr("hermes_cli.version_info._resolve_stamp_file", lambda: None)
    monkeypatch.setattr("hermes_cli.version_info._resolve_repo_dir", lambda: None)
    _reset_version_info_cache()

    assert staged_runtime_version(root) is None
    assert detect_install_method(root) == "unknown"
    assert get_version_info().source == "unknown"
