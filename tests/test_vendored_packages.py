"""Локальные пакеты из vendor/ целы и действительно используются."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "vendor"


def _checksums() -> dict[str, str]:
    lines = (VENDOR / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    return {name: digest for digest, name in (line.split("  ", 1) for line in lines)}


def test_every_vendored_package_matches_its_recorded_checksum() -> None:
    actual = {
        wheel.name: hashlib.sha256(wheel.read_bytes()).hexdigest()
        for wheel in VENDOR.iterdir() if wheel.name.endswith((".whl", ".tar.gz"))
    }

    assert actual
    assert actual == _checksums()


def test_requirements_install_exactly_the_vendored_packages() -> None:
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")

    assert set(re.findall(r"^\./vendor/(\S+)$", requirements, flags=re.M)) == set(_checksums())
    panel = (ROOT / "panel/requirements.txt").read_text(encoding="utf-8")
    assert set(re.findall(r"^\./vendor/(\S+)$", panel, flags=re.M)) == {
        name for name in _checksums() if name.startswith("pillow-")
    }
    # Пакет с адреса, который могут удалить, ломает CI и сборку образа.
    assert not re.search(r"@\s*(?:git\+)?https?://", requirements + "\n" + panel)


def test_docker_build_verifies_vendored_wheels_before_installing() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    copied = dockerfile.index("COPY vendor /app/vendor")
    verified = dockerfile.index("sha256sum --check --strict SHA256SUMS")
    installed = dockerfile.index("pip install -r /app/requirements.txt")
    assert copied < verified < installed
