"""Release artifact acceptance tests for the maintained fork."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

from awesomeversion import AwesomeVersion


EXPECTED_VERSION = "3.6.1-cn.5"
PREVIOUS_VERSION = "3.6.1-cn.4"
EXPECTED_REQUIREMENT = "hyundai_kia_connect_api==4.23.1"


def _build(output: Path) -> bytes:
    subprocess.run(
        [
            sys.executable,
            "scripts/build_release.py",
            "--output",
            str(output),
        ],
        check=True,
    )
    digest, filename = (
        output.with_suffix(output.suffix + ".sha256")
        .read_text(encoding="utf-8")
        .split()
    )
    assert filename == output.name
    assert len(digest) == 64
    return output.read_bytes()


def test_release_artifact_is_deterministic_and_hacs_installable(
    tmp_path: Path,
) -> None:
    """The release zip is reproducible and extracts into the integration root."""
    first = tmp_path / "first" / "kia_uvo.zip"
    second = tmp_path / "second" / "kia_uvo.zip"

    assert _build(first) == _build(second)

    install_root = tmp_path / "installed" / "kia_uvo"
    with ZipFile(first) as archive:
        names = archive.namelist()
        assert "manifest.json" in names
        assert "__init__.py" in names
        assert "config_flow.py" in names
        assert "coordinator.py" in names
        assert "device_id.py" in names
        assert "refresh.py" in names
        assert "vehicle_manager.py" in names
        assert all(not name.startswith("kia_uvo/") for name in names)
        assert all("__pycache__" not in name for name in names)
        assert all(not name.endswith((".pyc", ".pyo")) for name in names)

        archive.extractall(install_root)

    subprocess.run(
        [sys.executable, "-m", "compileall", "-q", str(install_root)],
        check=True,
    )
    manifest = json.loads((install_root / "manifest.json").read_text(encoding="utf-8"))

    assert manifest["domain"] == "kia_uvo"
    assert manifest["version"] == EXPECTED_VERSION
    assert AwesomeVersion(manifest["version"]) > AwesomeVersion("3.6.0")
    assert AwesomeVersion(manifest["version"]) > AwesomeVersion(PREVIOUS_VERSION)
    assert manifest["requirements"] == [EXPECTED_REQUIREMENT]


def test_hacs_manifest_targets_the_release_asset() -> None:
    """HACS installs the audited asset rather than an implicit source archive."""
    hacs_manifest = json.loads(Path("hacs.json").read_text(encoding="utf-8"))

    assert hacs_manifest["zip_release"] is True
    assert hacs_manifest["filename"] == "kia_uvo.zip"
