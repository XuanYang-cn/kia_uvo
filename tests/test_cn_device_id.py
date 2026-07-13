"""Integration-seam coverage for the China Hyundai device-ID workaround."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_PASSWORD, CONF_PIN, CONF_REGION, CONF_USERNAME
from homeassistant.data_entry_flow import FlowResultType

from hyundai_kia_connect_api import Token

from custom_components.kia_uvo.const import CONF_BRAND, DOMAIN


class _RegistrationResponse:
    def json(self) -> dict:
        return {"resMsg": {"deviceId": "generated-device-id"}}


class _RecordingSession:
    def __init__(self) -> None:
        self.registrations: list[dict] = []

    def post(self, _url, *, headers, json):
        self.registrations.append({"headers": headers, "payload": json})
        return _RegistrationResponse()


class _FakeChinaApi:
    """External API boundary with the broken upstream registration behavior."""

    APP_ID = "test-app-id"
    BASE_URL = "china.example.test"
    CLIENT_ID = "test-client-id"
    SPA_API_URL = "https://china.example.test/"

    def __init__(self) -> None:
        self.session = _RecordingSession()

    def _get_device_id(self) -> str:
        response = self.session.post(
            self.SPA_API_URL + "notifications/register",
            headers={},
            json={
                "providerDeviceId": "59af09e554a9442ab8589c9500d04d2e",
                "pushRegId": "1",
                "pushType": "GCM",
                "uuid": str(uuid4()),
            },
        )
        return response.json()["resMsg"]["deviceId"]


class _FakeVehicleManager:
    """Programmable replacement for the true external vehicle API library."""

    instances: list[_FakeVehicleManager] = []

    def __init__(
        self,
        *,
        region,
        brand,
        username,
        password,
        pin,
        token=None,
        **_kwargs,
    ) -> None:
        self.region = region
        self.brand = brand
        self.username = username
        self.password = password
        self.pin = pin
        self.token = token
        self.api = _FakeChinaApi()
        self.vehicles = {}
        type(self).instances.append(self)

    def login(self) -> bool:
        device_id = self.api._get_device_id()
        self.token = Token(
            username=self.username,
            password=self.password,
            access_token="access-token",
            refresh_token="refresh-token",
            device_id=device_id,
            valid_until=datetime.now(timezone.utc) + timedelta(hours=1),
            pin=self.pin,
        )
        return True


async def test_first_config_uses_random_cn_hyundai_registration(
    hass, enable_custom_integrations
) -> None:
    """A first-time China Hyundai login uses the audited registration payload."""
    _FakeVehicleManager.instances.clear()

    with (
        patch(
            "custom_components.kia_uvo.config_flow.VehicleManager",
            _FakeVehicleManager,
        ),
        patch(
            "custom_components.kia_uvo.async_setup_entry",
            AsyncMock(return_value=True),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_REGION: "4", CONF_BRAND: "2"},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "credentials_password"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: "driver@example.test",
                CONF_PASSWORD: "not-a-real-password",
                CONF_PIN: "1234",
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_REGION] == 4
    assert result["data"][CONF_BRAND] == 2

    manager = _FakeVehicleManager.instances[-1]
    assert len(manager.api.session.registrations) == 1
    payload = manager.api.session.registrations[0]["payload"]
    assert "providerDeviceId" not in payload
    assert re.fullmatch(r"[0-9a-f]{64}", payload["pushRegId"])
    assert UUID(payload["uuid"]).version == 4
