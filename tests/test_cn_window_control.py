"""Regression coverage for China window-control transport compatibility."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from hyundai_kia_connect_api import Token, Vehicle, WindowRequestOptions
from hyundai_kia_connect_api.const import WINDOW_STATE

from custom_components.kia_uvo.vehicle_manager import create_vehicle_manager


class _WindowControlResponse:
    def json(self) -> dict[str, str]:
        return {"retCode": "S", "msgId": "window-command-123"}


class _RecordingSession:
    def __init__(self) -> None:
        self.posts: list[dict[str, object]] = []

    def post(self, url: str, *, json: dict[str, object], headers: dict[str, str]):
        self.posts.append({"url": url, "payload": json, "headers": headers})
        return _WindowControlResponse()


@pytest.mark.parametrize("brand", [1, 2], ids=["kia", "hyundai"])
def test_china_window_control_uses_the_native_token_only_header_contract(
    brand: int,
) -> None:
    """The pinned China API can send windows without a live network call."""
    token = Token(
        username="driver@example.test",
        password="not-a-real-password",
        access_token="access-token",
        refresh_token="refresh-token",
        device_id="existing-device-id",
        valid_until=datetime.now(timezone.utc) + timedelta(hours=1),
        pin="1234",
    )
    manager = create_vehicle_manager(
        region=4,
        brand=brand,
        username=token.username,
        password=token.password,
        pin=token.pin,
        language="en",
        token=token,
    )
    vehicle = Vehicle(
        id="vehicle-123",
        name="ELANTRA N",
        model="CN7",
        VIN="test-vin",
    )
    manager.vehicles[vehicle.id] = vehicle
    session = _RecordingSession()
    manager.api.session = session
    manager.api._get_control_token = lambda _token: ("control-token", 0)

    action_id = manager.set_windows_state(
        vehicle.id,
        WindowRequestOptions(front_left=WINDOW_STATE.CLOSED),
    )

    assert action_id == "window-command-123"
    assert session.posts == [
        {
            "url": (
                f"{manager.api.SPA_API_URL_V2}vehicles/vehicle-123/"
                "control/windowcurtain"
            ),
            "payload": {
                "backLeft": None,
                "backRight": None,
                "frontLeft": WINDOW_STATE.CLOSED,
                "frontRight": None,
            },
            "headers": {
                "Authorization": "control-token",
                "AuthorizationCCSP": "control-token",
                "ccsp-service-id": manager.api.CCSP_SERVICE_ID,
                "ccsp-application-id": manager.api.APP_ID,
                "ccsp-device-id": "existing-device-id",
                "Host": manager.api.BASE_URL,
                "Connection": "Keep-Alive",
                "Accept-Encoding": "gzip",
                "User-Agent": "okhttp/3.12.0",
            },
        }
    ]


def test_china_header_adapter_preserves_both_control_call_shapes() -> None:
    """Native one-argument and inherited two-argument controls coexist."""
    token = Token(
        username="driver@example.test",
        password="not-a-real-password",
        access_token="access-token",
        refresh_token="refresh-token",
        device_id="existing-device-id",
        valid_until=datetime.now(timezone.utc) + timedelta(hours=1),
        pin="1234",
    )
    manager = create_vehicle_manager(
        region=4,
        brand=2,
        username=token.username,
        password=token.password,
        pin=token.pin,
        language="en",
        token=token,
    )
    vehicle = Vehicle(
        id="vehicle-123",
        name="ELANTRA N",
        model="CN7",
        VIN="test-vin",
    )
    manager.vehicles[vehicle.id] = vehicle
    session = _RecordingSession()
    manager.api.session = session
    manager.api._get_control_token = lambda _token: ("control-token", 0)

    climate_action_id = manager.stop_climate(vehicle.id)
    window_action_id = manager.set_windows_state(
        vehicle.id,
        WindowRequestOptions(front_left=WINDOW_STATE.CLOSED),
    )

    assert climate_action_id == "window-command-123"
    assert window_action_id == "window-command-123"
    assert [post["url"] for post in session.posts] == [
        f"{manager.api.SPA_API_URL_V2}vehicles/vehicle-123/control/engine",
        (f"{manager.api.SPA_API_URL_V2}vehicles/vehicle-123/control/windowcurtain"),
    ]
    assert session.posts[0]["headers"] == session.posts[1]["headers"]
