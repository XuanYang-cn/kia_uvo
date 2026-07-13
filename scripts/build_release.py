"""Build the deterministic HACS release asset for this integration."""

from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
INTEGRATION_ROOT = REPOSITORY_ROOT / "custom_components" / "kia_uvo"
FIXED_TIMESTAMP = (1980, 1, 1, 0, 0, 0)


def _release_files() -> list[Path]:
    return sorted(
        path
        for path in INTEGRATION_ROOT.rglob("*")
        if path.is_file()
        and "__pycache__" not in path.parts
        and path.suffix not in {".pyc", ".pyo"}
    )


def build_release(output: Path) -> str:
    """Build the release zip and return its SHA-256 digest."""
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary_output = output.with_suffix(output.suffix + ".tmp")

    with ZipFile(temporary_output, "w") as archive:
        for path in _release_files():
            info = ZipInfo(path.relative_to(INTEGRATION_ROOT).as_posix())
            info.date_time = FIXED_TIMESTAMP
            info.compress_type = ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, path.read_bytes(), compresslevel=9)

    temporary_output.replace(output)
    digest = sha256(output.read_bytes()).hexdigest()
    output.with_suffix(output.suffix + ".sha256").write_text(
        f"{digest}  {output.name}\n",
        encoding="utf-8",
    )
    return digest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output",
        type=Path,
        default=REPOSITORY_ROOT / "dist" / "kia_uvo.zip",
    )
    args = parser.parse_args()

    digest = build_release(args.output)
    print(f"{digest}  {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
