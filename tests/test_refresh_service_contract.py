"""Static public contract tests for the two refresh services."""

from __future__ import annotations

import json
from pathlib import Path

import yaml


REFRESH_SERVICES = ("update", "force_update")


def test_refresh_services_require_an_explicit_kia_device() -> None:
    """Service metadata must not invite an account-wide implicit target."""
    services = yaml.safe_load(
        Path("custom_components/kia_uvo/services.yaml").read_text(encoding="utf-8")
    )

    for service in REFRESH_SERVICES:
        assert services[service]["fields"]["device_id"]["required"] is True


def test_refresh_service_descriptions_are_selected_vehicle_only() -> None:
    """English and Chinese metadata distinguish cache checks from wake-ups."""
    paths = (
        Path("custom_components/kia_uvo/strings.json"),
        Path("custom_components/kia_uvo/translations/en.json"),
        Path("custom_components/kia_uvo/translations/zh-Hans.json"),
    )

    for path in paths:
        services = json.loads(path.read_text(encoding="utf-8"))["services"]
        assert "All vehicles on the same account" not in json.dumps(services)
        assert "device_id" in services["update"]["fields"]
        assert "device_id" in services["force_update"]["fields"]

    english = json.loads(paths[1].read_text(encoding="utf-8"))["services"]
    assert "without waking" in english["update"]["description"]
    assert "12V battery" in english["force_update"]["description"]
    assert "selected vehicle" in english["force_update"]["description"]
