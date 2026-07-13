"""Integration-seam coverage for the China Hyundai device-ID workaround."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from unittest.mock import patch
from uuid import UUID, uuid4

from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER
from homeassistant.const import CONF_PASSWORD, CONF_PIN, CONF_REGION, CONF_USERNAME
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er

from hyundai_kia_connect_api import Token, Vehicle
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.kia_uvo.const import CONF_BRAND, CONF_TOKEN, DOMAIN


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
    vehicles_to_load: dict[str, Vehicle] = {}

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
        self.vehicles = dict(type(self).vehicles_to_load)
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

    def check_and_refresh_token(self) -> bool:
        if self.token is None:
            return self.login()
        return False

    def update_all_vehicles_with_cached_state(self) -> None:
        return None


def _assert_audited_registration(manager: _FakeVehicleManager) -> None:
    assert len(manager.api.session.registrations) == 1
    payload = manager.api.session.registrations[0]["payload"]
    assert "providerDeviceId" not in payload
    assert re.fullmatch(r"[0-9a-f]{64}", payload["pushRegId"])
    assert UUID(payload["uuid"]).version == 4


def _reset_fake_vehicle_manager() -> None:
    _FakeVehicleManager.instances.clear()
    _FakeVehicleManager.vehicles_to_load = {}


def _entry_data(*, token: Token | None = None) -> dict:
    data = {
        CONF_REGION: 4,
        CONF_BRAND: 2,
        CONF_USERNAME: "driver@example.test",
        CONF_PASSWORD: "not-a-real-password",
        CONF_PIN: "1234",
    }
    if token is not None:
        data[CONF_TOKEN] = token.to_dict()
    return data


async def test_first_config_uses_random_cn_hyundai_registration(
    hass, enable_custom_integrations
) -> None:
    """A first-time China Hyundai login uses the audited registration payload."""
    _reset_fake_vehicle_manager()

    with patch(
        "custom_components.kia_uvo.vehicle_manager.VehicleManager",
        _FakeVehicleManager,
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
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_REGION] == 4
    assert result["data"][CONF_BRAND] == 2

    assert len(_FakeVehicleManager.instances) == 2
    for manager in _FakeVehicleManager.instances:
        _assert_audited_registration(manager)


async def test_existing_entry_full_login_uses_random_cn_hyundai_registration(
    hass, enable_custom_integrations
) -> None:
    """A loaded entry that needs a full login uses the audited payload."""
    _reset_fake_vehicle_manager()
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Hyundai China driver@example.test",
        unique_id="stable-existing-entry",
        version=2,
        data=_entry_data(),
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.kia_uvo.vehicle_manager.VehicleManager",
        _FakeVehicleManager,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    _assert_audited_registration(_FakeVehicleManager.instances[-1])


async def test_existing_entry_load_preserves_identity_and_configuration(
    hass, enable_custom_integrations
) -> None:
    """Loading a healthy existing entry keeps its public identity unchanged."""
    _reset_fake_vehicle_manager()
    token = Token(
        username="driver@example.test",
        password="not-a-real-password",
        access_token="access-token",
        refresh_token="refresh-token",
        device_id="existing-device-id",
        valid_until=datetime.now(timezone.utc) + timedelta(hours=1),
        pin="1234",
    )
    original_data = _entry_data(token=token)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Hyundai China driver@example.test",
        unique_id="stable-existing-entry",
        version=2,
        data=original_data,
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.kia_uvo.vehicle_manager.VehicleManager",
        _FakeVehicleManager,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.domain == DOMAIN
    assert entry.unique_id == "stable-existing-entry"
    assert entry.title == "Hyundai China driver@example.test"
    assert entry.data == original_data
    assert _FakeVehicleManager.instances[-1].api.session.registrations == []


async def test_existing_entry_preserves_device_and_entity_registry_identity(
    hass, enable_custom_integrations
) -> None:
    """A loaded vehicle keeps the stable device and entity registry keys."""
    _reset_fake_vehicle_manager()
    vehicle = Vehicle(
        id="vehicle-123",
        name="ELANTRA N",
        model="CN7",
        VIN="test-vin",
    )
    _FakeVehicleManager.vehicles_to_load = {vehicle.id: vehicle}
    token = Token(
        username="driver@example.test",
        password="not-a-real-password",
        access_token="access-token",
        refresh_token="refresh-token",
        device_id="existing-device-id",
        valid_until=datetime.now(timezone.utc) + timedelta(hours=1),
        pin="1234",
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Hyundai China driver@example.test",
        unique_id="stable-existing-entry",
        version=2,
        data=_entry_data(token=token),
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.kia_uvo.vehicle_manager.VehicleManager",
        _FakeVehicleManager,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    device_registry = dr.async_get(hass)
    device = device_registry.async_get_device(identifiers={(DOMAIN, vehicle.id)})
    assert device is not None
    assert entry.entry_id in device.config_entries

    entity_registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    unique_ids = {registry_entry.unique_id for registry_entry in entries}
    assert f"{DOMAIN}_{vehicle.id}_door_lock" in unique_ids
    assert f"{DOMAIN}_{vehicle.id}_location" in unique_ids


async def test_reauthentication_uses_random_cn_hyundai_registration(
    hass, enable_custom_integrations
) -> None:
    """A Home Assistant reauthentication flow uses the audited payload."""
    _reset_fake_vehicle_manager()
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Hyundai China driver@example.test",
        unique_id="stable-existing-entry",
        version=2,
        data=_entry_data(),
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.kia_uvo.vehicle_manager.VehicleManager",
        _FakeVehicleManager,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_REAUTH, "entry_id": entry.entry_id},
            data=entry.data,
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"

        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_REGION: "4", CONF_BRAND: "2"},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: "driver@example.test",
                CONF_PASSWORD: "not-a-real-password",
                CONF_PIN: "1234",
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.domain == DOMAIN
    assert entry.unique_id == "stable-existing-entry"
    assert len(_FakeVehicleManager.instances) == 2
    for manager in _FakeVehicleManager.instances:
        _assert_audited_registration(manager)


async def test_non_cn_hyundai_config_keeps_upstream_registration(
    hass, enable_custom_integrations
) -> None:
    """The local registration override is limited to China Hyundai accounts."""
    _reset_fake_vehicle_manager()

    with patch(
        "custom_components.kia_uvo.vehicle_manager.VehicleManager",
        _FakeVehicleManager,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_REGION: "1", CONF_BRAND: "2"},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: "other-driver@example.test",
                CONF_PASSWORD: "not-a-real-password",
                CONF_PIN: "1234",
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(_FakeVehicleManager.instances) == 2
    for manager in _FakeVehicleManager.instances:
        payload = manager.api.session.registrations[0]["payload"]
        assert payload["providerDeviceId"] == "59af09e554a9442ab8589c9500d04d2e"
        assert payload["pushRegId"] == "1"
