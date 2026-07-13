"""Integration-seam tests for the public vehicle action lifecycle."""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import (
    ATTR_DEVICE_ID,
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    CONF_PASSWORD,
    CONF_PIN,
    CONF_REGION,
    CONF_SCAN_INTERVAL,
    CONF_USERNAME,
    EVENT_STATE_CHANGED,
)
from homeassistant.components.climate.const import HVACMode
from homeassistant.components.cover import ATTR_POSITION
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from hyundai_kia_connect_api import Token, Vehicle
from hyundai_kia_connect_api.KiaUvoApiCN import KiaUvoApiCN
from hyundai_kia_connect_api.const import ORDER_STATUS, WINDOW_STATE
from hyundai_kia_connect_api.exceptions import RequestTimeoutError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.kia_uvo.action import VehicleActionOperation, VehicleActionStage
from custom_components.kia_uvo.const import (
    CONF_BRAND,
    CONF_FORCE_REFRESH_INTERVAL,
    CONF_NO_FORCE_REFRESH_HOUR_FINISH,
    CONF_NO_FORCE_REFRESH_HOUR_START,
    CONF_TOKEN,
    DOMAIN,
)


class _ProgrammableVehicleManager:
    """Fake only the true external vehicle API boundary."""

    instances: list[_ProgrammableVehicleManager] = []
    vehicle_ids_to_load = ("vehicle-123",)
    include_climate = False
    include_windows = False
    climate_temperature_unit: str | None = "°C"
    initial_last_scanned_at: datetime | None = None
    initial_last_updated_at: datetime | None = None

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
        self.api = SimpleNamespace(
            _get_device_id=lambda: "unused",
            temperature_range=[value * 0.5 for value in range(28, 60)],
        )
        self.vehicles = {}
        for index, vehicle_id in enumerate(type(self).vehicle_ids_to_load, start=1):
            vehicle = Vehicle(
                id=vehicle_id,
                name="ELANTRA N" if index == 1 else f"Test vehicle {index}",
                model="CN7",
                VIN=f"test-vin-{index}",
            )
            vehicle.last_scanned_at = type(self).initial_last_scanned_at
            vehicle.last_updated_at = type(self).initial_last_updated_at
            vehicle.is_locked = False
            if type(self).include_climate:
                vehicle.air_control_is_on = False
                vehicle.air_temperature = (22, type(self).climate_temperature_unit)
                vehicle.steering_wheel_heater_is_on = False
                vehicle.back_window_heater_is_on = False
                vehicle.defrost_is_on = False
            if type(self).include_windows:
                vehicle.supports_window_control = True
                vehicle.front_left_window_is_open = False
                vehicle.front_right_window_is_open = False
                vehicle.back_left_window_is_open = False
                vehicle.back_right_window_is_open = False
            self.vehicles[vehicle.id] = vehicle
        self.action_result: object = ORDER_STATUS.SUCCESS
        self.action_results: list[object] = []
        self.action_id: object = "private-action-id"
        self.poll_error: Exception | None = None
        self.send_calls = 0
        self.poll_calls = 0
        self.send_block_started: Event | None = None
        self.send_block_release: Event | None = None
        self.refresh_block_started: Event | None = None
        self.refresh_block_release: Event | None = None
        self.cached_all_calls = 0
        self.cached_vehicle_calls: list[str] = []
        self.cached_vehicle_error: Exception | None = None
        self.cached_vehicle_next_scanned_at: datetime | None = None
        self.cached_vehicle_updates_scan = True
        self.conditional_force_checks = 0
        self.force_vehicle_calls: list[str] = []
        self.force_block_started: Event | None = None
        self.force_block_release: Event | None = None
        self.force_vehicle_error: Exception | None = None
        self.force_vehicle_updates_timestamp = False
        self.force_vehicle_next_updated_at: datetime | None = None
        self.send_error: Exception | None = None
        self.synchronize_cached_state = True
        self.requested_lock_targets: dict[str, bool] = {}
        self.requested_climate_states: dict[str, bool] = {}
        self.requested_climate_temperatures: dict[str, float] = {}
        self.climate_calls: list[tuple[str, float | None]] = []
        self.window_calls: list[dict[str, WINDOW_STATE]] = []
        self.requested_window_states: dict[str, dict[str, WINDOW_STATE]] = {}
        self.observed_climate_temperature_unit = type(self).climate_temperature_unit
        type(self).instances.append(self)

    def check_and_refresh_token(self) -> bool:
        return False

    def check_and_force_update_vehicles(self, _force_refresh_interval: int) -> None:
        self.conditional_force_checks += 1

    def update_all_vehicles_with_cached_state(self) -> None:
        self.cached_all_calls += 1
        if self.refresh_block_started is not None:
            self.refresh_block_started.set()
            assert self.refresh_block_release is not None
            self.refresh_block_release.wait(timeout=5)
        if self.synchronize_cached_state:
            for vehicle_id, target in self.requested_lock_targets.items():
                self.vehicles[vehicle_id].is_locked = target
            for vehicle_id, target in self.requested_climate_states.items():
                self.vehicles[vehicle_id].air_control_is_on = target
            for vehicle_id, target in self.requested_climate_temperatures.items():
                unit = self.observed_climate_temperature_unit
                observed = (
                    target * (9 / 5) + 32
                    if self.region != 4 and unit == "°F"
                    else target
                )
                self.vehicles[vehicle_id].air_temperature = (observed, unit)
                self.vehicles[vehicle_id]._air_temperature_unit = unit
            for vehicle_id, requested in self.requested_window_states.items():
                vehicle = self.vehicles[vehicle_id]
                for position, target in requested.items():
                    observation = {
                        "front_left": "front_left_window_is_open",
                        "front_right": "front_right_window_is_open",
                        "back_left": "back_left_window_is_open",
                        "back_right": "back_right_window_is_open",
                    }[position]
                    setattr(vehicle, observation, target is not WINDOW_STATE.CLOSED)

    def update_vehicle_with_cached_state(self, vehicle_id: str) -> None:
        self.cached_vehicle_calls.append(vehicle_id)
        if self.refresh_block_started is not None:
            self.refresh_block_started.set()
            assert self.refresh_block_release is not None
            self.refresh_block_release.wait(timeout=5)
        if self.cached_vehicle_updates_scan:
            self.vehicles[vehicle_id].last_scanned_at = (
                self.cached_vehicle_next_scanned_at or datetime.now(timezone.utc)
            )
        if self.cached_vehicle_error is not None:
            raise self.cached_vehicle_error

    def force_refresh_vehicle_state(self, vehicle_id: str) -> None:
        self.force_vehicle_calls.append(vehicle_id)
        if self.force_block_started is not None:
            self.force_block_started.set()
            assert self.force_block_release is not None
            self.force_block_release.wait(timeout=5)
        if self.force_vehicle_error is not None:
            raise self.force_vehicle_error
        if self.force_vehicle_updates_timestamp:
            # The external adapter may return malformed or backward values.
            # Bypass the library's corrective setter so tests can preserve them.
            self.vehicles[
                vehicle_id
            ]._last_updated_at = self.force_vehicle_next_updated_at

    def lock(self, vehicle_id: str) -> object:
        self.send_calls += 1
        if self.send_block_started is not None:
            self.send_block_started.set()
            assert self.send_block_release is not None
            self.send_block_release.wait(timeout=5)
        if self.send_error is not None:
            raise self.send_error
        self.requested_lock_targets[vehicle_id] = True
        return self.action_id

    def unlock(self, vehicle_id: str) -> object:
        self.send_calls += 1
        self.requested_lock_targets[vehicle_id] = False
        return self.action_id

    def start_climate(self, vehicle_id: str, options) -> object:
        self.send_calls += 1
        if self.send_block_started is not None:
            self.send_block_started.set()
            assert self.send_block_release is not None
            self.send_block_release.wait(timeout=5)
        self.requested_climate_states[vehicle_id] = True
        if options.set_temp is not None:
            self.requested_climate_temperatures[vehicle_id] = options.set_temp
        self.climate_calls.append(("start", options.set_temp))
        return self.action_id

    def stop_climate(self, vehicle_id: str) -> object:
        self.send_calls += 1
        self.requested_climate_states[vehicle_id] = False
        self.climate_calls.append(("stop", None))
        return self.action_id

    def set_windows_state(self, vehicle_id: str, options) -> object:
        self.send_calls += 1
        if self.send_block_started is not None:
            self.send_block_started.set()
            assert self.send_block_release is not None
            self.send_block_release.wait(timeout=5)
        if self.send_error is not None:
            raise self.send_error
        requested = {
            position: target
            for position in ("front_left", "front_right", "back_left", "back_right")
            if (target := getattr(options, position)) is not None
        }
        self.requested_window_states.setdefault(vehicle_id, {}).update(requested)
        self.window_calls.append(requested)
        return self.action_id

    def check_action_status(
        self,
        _vehicle_id: str,
        _action_id: str,
        _synchronous: bool,
        _timeout: int,
    ) -> object:
        self.poll_calls += 1
        if self.poll_error is not None:
            raise self.poll_error
        result = (
            self.action_results.pop(0) if self.action_results else self.action_result
        )
        if isinstance(result, Exception):
            raise result
        return result


def _entry_data(*, region: int = 4) -> dict:
    token = Token(
        username="driver@example.test",
        password="not-a-real-password",
        access_token="access-token",
        refresh_token="refresh-token",
        device_id="existing-device-id",
        valid_until=datetime.now(timezone.utc) + timedelta(hours=1),
        pin="1234",
    )
    return {
        CONF_REGION: region,
        CONF_BRAND: 2,
        CONF_USERNAME: "driver@example.test",
        CONF_PASSWORD: "not-a-real-password",
        CONF_PIN: "1234",
        CONF_TOKEN: token.to_dict(),
    }


async def _setup_entry(
    hass,
    *,
    vehicle_ids: tuple[str, ...] = ("vehicle-123",),
    include_climate: bool = False,
    include_windows: bool = False,
    region: int = 4,
    climate_temperature_unit: str | None = "°C",
    initial_last_scanned_at: datetime | None = None,
    initial_last_updated_at: datetime | None = None,
    options: dict | None = None,
) -> MockConfigEntry:
    _ProgrammableVehicleManager.instances.clear()
    _ProgrammableVehicleManager.vehicle_ids_to_load = vehicle_ids
    _ProgrammableVehicleManager.include_climate = include_climate
    _ProgrammableVehicleManager.include_windows = include_windows
    _ProgrammableVehicleManager.climate_temperature_unit = climate_temperature_unit
    _ProgrammableVehicleManager.initial_last_scanned_at = initial_last_scanned_at
    _ProgrammableVehicleManager.initial_last_updated_at = initial_last_updated_at
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Hyundai China driver@example.test",
        unique_id="stable-existing-entry",
        version=2,
        data=_entry_data(region=region),
        options=options or {},
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.kia_uvo.vehicle_manager.VehicleManager",
        _ProgrammableVehicleManager,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


@pytest.mark.parametrize(
    "options",
    [
        {},
        {
            CONF_NO_FORCE_REFRESH_HOUR_START: 0,
            CONF_NO_FORCE_REFRESH_HOUR_FINISH: 23,
        },
    ],
    ids=["allowed", "quiet-hours"],
)
async def test_periodic_refresh_is_always_cached_only(
    hass, enable_custom_integrations, options: dict
) -> None:
    """A scheduled coordinator refresh never escalates stale data to force."""
    entry = await _setup_entry(hass, options=options)
    manager = _ProgrammableVehicleManager.instances[-1]
    coordinator = hass.data[DOMAIN][entry.unique_id]
    manager.cached_all_calls = 0
    manager.conditional_force_checks = 0
    manager.vehicles["vehicle-123"].last_updated_at = datetime(
        2026, 7, 12, tzinfo=timezone.utc
    )

    await coordinator.async_refresh()

    assert coordinator.last_update_success is True
    assert manager.cached_all_calls == 1
    assert manager.conditional_force_checks == 0


async def test_force_refresh_threshold_never_shortens_polling_interval(
    hass, enable_custom_integrations
) -> None:
    """The force threshold is eligibility policy, not a second schedule."""
    entry = await _setup_entry(
        hass,
        options={
            CONF_SCAN_INTERVAL: 999,
            CONF_FORCE_REFRESH_INTERVAL: 90,
        },
    )
    coordinator = hass.data[DOMAIN][entry.unique_id]

    assert coordinator.update_interval == timedelta(minutes=999)


def test_public_operation_values_are_explicit_and_stable() -> None:
    """User-visible operation values cannot depend on mutable error wording."""
    assert {operation.value for operation in VehicleActionOperation} == {
        "check_cloud_cache",
        "close_all_windows",
        "close_charge_port",
        "force_refresh",
        "lock",
        "open_all_windows",
        "open_charge_port",
        "schedule_charging_and_climate",
        "set_charge_limits",
        "set_charging_current",
        "set_climate_temperature",
        "set_navigation",
        "set_v2l_limit",
        "set_windows",
        "start_charge",
        "start_climate",
        "start_hazard_lights",
        "start_hazard_lights_and_horn",
        "start_valet_mode",
        "stop_charge",
        "stop_climate",
        "stop_valet_mode",
        "unlock",
        "vent_all_windows",
    }

    assert {stage.value for stage in VehicleActionStage} == {
        "accepted",
        "completed",
        "failed",
        "idle",
        "interrupted",
        "rejected",
        "sending",
        "synced",
        "syncing",
        "timeout",
        "unsynchronized",
        "vehicle_confirmed",
        "waiting_for_vehicle",
    }


async def test_cache_check_button_completes_without_claiming_vehicle_sync(
    hass, enable_custom_integrations
) -> None:
    """The public cache button reports a check, not a new vehicle report."""
    initial_scan = datetime(2026, 7, 14, 1, tzinfo=timezone.utc)
    next_scan = datetime(2026, 7, 14, 2, tzinfo=timezone.utc)
    observed_at = datetime(2026, 7, 14, 3, tzinfo=timezone.utc)
    vehicle_data_at = datetime(2026, 7, 13, 23, tzinfo=timezone.utc)
    await _setup_entry(
        hass,
        initial_last_scanned_at=initial_scan,
        initial_last_updated_at=vehicle_data_at,
    )
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.cached_vehicle_next_scanned_at = next_scan
    registry = er.async_get(hass)
    cache_button_id = registry.async_get_entity_id(
        "button", DOMAIN, f"{DOMAIN}_vehicle-123_check_cloud_cache"
    )
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    scanned_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_last_scanned_at"
    )
    updated_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_last_updated_at"
    )
    assert cache_button_id is not None
    assert lifecycle_entity_id is not None
    assert scanned_entity_id is not None
    assert updated_entity_id is not None
    observed_stages: list[str] = []

    @callback
    def capture_lifecycle(event) -> None:
        if event.data["entity_id"] == lifecycle_entity_id:
            observed_stages.append(event.data["new_state"].state)

    unsubscribe = hass.bus.async_listen(EVENT_STATE_CHANGED, capture_lifecycle)
    try:
        with patch("homeassistant.util.dt.now", return_value=observed_at):
            await hass.services.async_call(
                "button",
                "press",
                {ATTR_ENTITY_ID: cache_button_id},
                blocking=True,
            )
    finally:
        unsubscribe()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert observed_stages == ["sending", "completed"]
    assert state.state == "completed"
    assert state.attributes["operation"] == "check_cloud_cache"
    assert state.attributes["target"] is None
    assert state.attributes["message"] == (
        "Cloud cache check completed. This does not mean the vehicle reported new data."
    )
    assert hass.states.get(scanned_entity_id).state == next_scan.isoformat()
    assert hass.states.get(updated_entity_id).state == vehicle_data_at.isoformat()
    assert manager.cached_vehicle_calls == ["vehicle-123"]
    assert manager.force_vehicle_calls == []
    assert manager.conditional_force_checks == 0


async def test_cache_check_failure_is_not_completed_when_attempt_time_advances(
    hass, enable_custom_integrations
) -> None:
    """A failed HTTP attempt stays failed even when last_scanned_at advances."""
    initial_scan = datetime(2026, 7, 14, 1, tzinfo=timezone.utc)
    attempted_scan = datetime(2026, 7, 14, 2, tzinfo=timezone.utc)
    vehicle_data_at = datetime(2026, 7, 13, 23, tzinfo=timezone.utc)
    await _setup_entry(
        hass,
        initial_last_scanned_at=initial_scan,
        initial_last_updated_at=vehicle_data_at,
    )
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.cached_vehicle_next_scanned_at = attempted_scan
    manager.cached_vehicle_error = RuntimeError("synthetic cache failure")
    registry = er.async_get(hass)
    cache_button_id = registry.async_get_entity_id(
        "button", DOMAIN, f"{DOMAIN}_vehicle-123_check_cloud_cache"
    )
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    scanned_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_last_scanned_at"
    )
    updated_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_last_updated_at"
    )
    assert cache_button_id is not None
    assert lifecycle_entity_id is not None
    assert scanned_entity_id is not None
    assert updated_entity_id is not None

    with pytest.raises(HomeAssistantError, match="Failed to check cloud cache"):
        await hass.services.async_call(
            "button",
            "press",
            {ATTR_ENTITY_ID: cache_button_id},
            blocking=True,
        )

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "failed"
    assert state.attributes["operation"] == "check_cloud_cache"
    assert state.attributes["message"] == "Cloud cache check failed."
    assert hass.states.get(scanned_entity_id).state == attempted_scan.isoformat()
    assert hass.states.get(updated_entity_id).state == vehicle_data_at.isoformat()
    assert manager.force_vehicle_calls == []


async def test_cache_check_requires_cloud_check_time_to_advance(
    hass, enable_custom_integrations
) -> None:
    """A normal return without a newer scan timestamp fails closed."""
    initial_scan = datetime(2026, 7, 14, 1, tzinfo=timezone.utc)
    await _setup_entry(hass, initial_last_scanned_at=initial_scan)
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.cached_vehicle_updates_scan = False
    registry = er.async_get(hass)
    cache_button_id = registry.async_get_entity_id(
        "button", DOMAIN, f"{DOMAIN}_vehicle-123_check_cloud_cache"
    )
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    assert cache_button_id is not None
    assert lifecycle_entity_id is not None

    with pytest.raises(HomeAssistantError, match="trustworthy cloud-check time"):
        await hass.services.async_call(
            "button",
            "press",
            {ATTR_ENTITY_ID: cache_button_id},
            blocking=True,
        )

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "failed"
    assert state.attributes["message"] == (
        "Cloud cache check returned without a trustworthy newer cloud-check time."
    )
    assert manager.force_vehicle_calls == []


async def test_cache_check_rejects_a_cloud_check_time_from_the_future(
    hass, enable_custom_integrations
) -> None:
    """A future cloud timestamp cannot prove that this check completed."""
    initial_scan = datetime(2026, 7, 14, 1, tzinfo=timezone.utc)
    future_scan = datetime(2026, 7, 15, 1, tzinfo=timezone.utc)
    observed_at = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
    with patch("homeassistant.util.dt.now", return_value=observed_at):
        await _setup_entry(hass, initial_last_scanned_at=initial_scan)
        manager = _ProgrammableVehicleManager.instances[-1]
        manager.cached_vehicle_next_scanned_at = future_scan
        registry = er.async_get(hass)
        cache_button_id = registry.async_get_entity_id(
            "button", DOMAIN, f"{DOMAIN}_vehicle-123_check_cloud_cache"
        )
        lifecycle_entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
        )
        assert cache_button_id is not None
        assert lifecycle_entity_id is not None

        with pytest.raises(HomeAssistantError, match="trustworthy cloud-check time"):
            await hass.services.async_call(
                "button",
                "press",
                {ATTR_ENTITY_ID: cache_button_id},
                blocking=True,
            )

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "failed"
    assert state.attributes["operation"] == "check_cloud_cache"
    assert state.attributes["message"] == (
        "Cloud cache check returned without a trustworthy newer cloud-check time."
    )
    assert manager.force_vehicle_calls == []


async def test_update_service_checks_only_the_selected_vehicle(
    hass, enable_custom_integrations
) -> None:
    """The public update service shares the per-vehicle cache lifecycle."""
    initial_scan = datetime(2026, 7, 14, 1, tzinfo=timezone.utc)
    next_scan = datetime(2026, 7, 14, 2, tzinfo=timezone.utc)
    observed_at = datetime(2026, 7, 14, 3, tzinfo=timezone.utc)
    await _setup_entry(
        hass,
        vehicle_ids=("vehicle-123", "vehicle-456"),
        initial_last_scanned_at=initial_scan,
    )
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.cached_vehicle_next_scanned_at = next_scan
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, "vehicle-456")})
    registry = er.async_get(hass)
    selected_lifecycle_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-456_action_status"
    )
    other_lifecycle_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    assert device is not None
    assert selected_lifecycle_id is not None
    assert other_lifecycle_id is not None

    with patch("homeassistant.util.dt.now", return_value=observed_at):
        await hass.services.async_call(
            DOMAIN,
            "update",
            {ATTR_DEVICE_ID: device.id},
            blocking=True,
        )

    assert manager.cached_vehicle_calls == ["vehicle-456"]
    assert manager.force_vehicle_calls == []
    selected_state = hass.states.get(selected_lifecycle_id)
    other_state = hass.states.get(other_lifecycle_id)
    assert selected_state is not None
    assert other_state is not None
    assert selected_state.state == "completed"
    assert selected_state.attributes["operation"] == "check_cloud_cache"
    assert other_state.state == "idle"


@pytest.mark.parametrize(
    ("service", "expected_stage"),
    [("update", "completed"), ("force_update", "synced")],
)
async def test_refresh_services_route_one_selected_vehicle_on_single_vehicle_account(
    hass,
    enable_custom_integrations,
    service: str,
    expected_stage: str,
) -> None:
    """A required device target remains exact even for a one-vehicle account."""
    initial_scan = datetime(2026, 7, 14, 1, tzinfo=timezone.utc)
    next_scan = datetime(2026, 7, 14, 2, tzinfo=timezone.utc)
    vehicle_data_at = datetime(2026, 7, 12, 12, tzinfo=timezone.utc)
    refreshed_data_at = datetime(2026, 7, 14, 11, tzinfo=timezone.utc)
    observed_at = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
    with patch("homeassistant.util.dt.now", return_value=observed_at):
        await _setup_entry(
            hass,
            region=1,
            initial_last_scanned_at=initial_scan,
            initial_last_updated_at=vehicle_data_at,
        )
        manager = _ProgrammableVehicleManager.instances[-1]
        manager.cached_vehicle_next_scanned_at = next_scan
        manager.force_vehicle_updates_timestamp = True
        manager.force_vehicle_next_updated_at = refreshed_data_at
        device = dr.async_get(hass).async_get_device(
            identifiers={(DOMAIN, "vehicle-123")}
        )
        registry = er.async_get(hass)
        lifecycle_entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
        )
        assert device is not None
        assert lifecycle_entity_id is not None

        await hass.services.async_call(
            DOMAIN,
            service,
            {ATTR_DEVICE_ID: device.id},
            blocking=True,
        )

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == expected_stage
    if service == "update":
        assert manager.cached_vehicle_calls == ["vehicle-123"]
        assert manager.force_vehicle_calls == []
    else:
        assert manager.cached_vehicle_calls == []
        assert manager.force_vehicle_calls == ["vehicle-123"]


@pytest.mark.parametrize("service", ["update", "force_update"])
@pytest.mark.parametrize(
    ("target_kind", "error"),
    [
        ("missing", "Kia Uvo vehicle device target is required"),
        ("unknown", "Target device was not found"),
        ("non-kia", "Target device is not a Kia Uvo vehicle"),
    ],
)
async def test_refresh_services_fail_closed_for_invalid_device_targets(
    hass,
    enable_custom_integrations,
    service: str,
    target_kind: str,
    error: str,
) -> None:
    """Refresh services never infer or accept a non-Kia vehicle target."""
    observed_at = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
    with patch("homeassistant.util.dt.now", return_value=observed_at):
        entry = await _setup_entry(
            hass,
            region=1,
            initial_last_scanned_at=datetime(2026, 7, 14, 1, tzinfo=timezone.utc),
            initial_last_updated_at=datetime(2026, 7, 12, 12, tzinfo=timezone.utc),
        )
        manager = _ProgrammableVehicleManager.instances[-1]
        if target_kind == "missing":
            data = {}
        elif target_kind == "unknown":
            data = {ATTR_DEVICE_ID: "missing-device-id"}
        else:
            other_device = dr.async_get(hass).async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers={("not_kia_uvo", "other-device")},
            )
            data = {ATTR_DEVICE_ID: other_device.id}

        with pytest.raises(HomeAssistantError, match=error):
            await hass.services.async_call(
                DOMAIN,
                service,
                data,
                blocking=True,
            )

    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    assert lifecycle_entity_id is not None
    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "idle"
    assert manager.cached_vehicle_calls == []
    assert manager.force_vehicle_calls == []


async def test_cancelled_cache_check_is_interrupted_without_force(
    hass, enable_custom_integrations
) -> None:
    """Cancellation records interruption and never falls through to force."""
    initial_scan = datetime(2026, 7, 14, 1, tzinfo=timezone.utc)
    await _setup_entry(hass, initial_last_scanned_at=initial_scan)
    manager = _ProgrammableVehicleManager.instances[-1]
    blocked = Event()
    release = Event()
    manager.refresh_block_started = blocked
    manager.refresh_block_release = release
    registry = er.async_get(hass)
    cache_button_id = registry.async_get_entity_id(
        "button", DOMAIN, f"{DOMAIN}_vehicle-123_check_cloud_cache"
    )
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    assert cache_button_id is not None
    assert lifecycle_entity_id is not None

    task = hass.async_create_task(
        hass.services.async_call(
            "button",
            "press",
            {ATTR_ENTITY_ID: cache_button_id},
            blocking=True,
        )
    )
    assert await hass.async_add_executor_job(blocked.wait, 5)
    sending_state = hass.states.get(lifecycle_entity_id)
    assert sending_state is not None
    assert sending_state.state == "sending"
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "interrupted"
    assert state.attributes["operation"] == "check_cloud_cache"
    assert manager.force_vehicle_calls == []


async def test_china_ccs2_force_refresh_is_fail_closed_before_network(
    hass, enable_custom_integrations
) -> None:
    """The pinned China CCS2 path cannot masquerade as a vehicle wake-up."""
    vehicle_data_at = datetime(2026, 7, 12, 12, tzinfo=timezone.utc)
    now = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
    entry = await _setup_entry(
        hass,
        region=4,
        initial_last_updated_at=vehicle_data_at,
    )
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.api = KiaUvoApiCN(region=4, brand=2, language="en")
    manager.vehicles["vehicle-123"].ccu_ccs2_protocol_support = None
    coordinator = hass.data[DOMAIN][entry.unique_id]
    registry = er.async_get(hass)
    force_button_id = registry.async_get_entity_id(
        "button", DOMAIN, f"{DOMAIN}_vehicle-123_force_refresh"
    )
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    assert force_button_id is not None
    assert lifecycle_entity_id is not None

    with patch("homeassistant.util.dt.now", return_value=now):
        coordinator.async_update_listeners()
        await hass.async_block_till_done()
        force_state = hass.states.get(force_button_id)
        assert force_state is not None
        assert {
            key: force_state.attributes.get(key)
            for key in (
                "supported",
                "eligible",
                "eligibility_reason",
                "minimum_vehicle_data_age_minutes",
                "eligible_at",
                "quiet_hours_start",
                "quiet_hours_finish",
            )
        } == {
            "supported": False,
            "eligible": False,
            "eligibility_reason": "cn_ccs2_force_refresh_unverified",
            "minimum_vehicle_data_age_minutes": 1440,
            "eligible_at": None,
            "quiet_hours_start": 22,
            "quiet_hours_finish": 7,
        }

        with pytest.raises(
            HomeAssistantError, match="China CCS2 force refresh is not verified"
        ):
            await hass.services.async_call(
                "button",
                "press",
                {ATTR_ENTITY_ID: force_button_id},
                blocking=True,
            )

    lifecycle = hass.states.get(lifecycle_entity_id)
    assert lifecycle is not None
    assert lifecycle.state == "idle"
    assert manager.force_vehicle_calls == []


@pytest.mark.parametrize(
    ("vehicle_data_at", "now", "eligible", "reason", "eligible_at"),
    [
        (
            None,
            datetime(2026, 7, 14, 12, tzinfo=timezone.utc),
            False,
            "vehicle_data_time_unknown",
            None,
        ),
        (
            datetime(2026, 7, 15, 12, tzinfo=timezone.utc),
            datetime(2026, 7, 14, 12, tzinfo=timezone.utc),
            False,
            "vehicle_data_time_in_future",
            datetime(2026, 7, 16, 12, tzinfo=timezone.utc),
        ),
        (
            datetime(2026, 7, 13, 12, tzinfo=timezone.utc),
            datetime(2026, 7, 14, 12, tzinfo=timezone.utc),
            False,
            "vehicle_data_fresh",
            datetime(2026, 7, 14, 12, tzinfo=timezone.utc),
        ),
        (
            datetime(2026, 7, 13, 11, 59, 59, tzinfo=timezone.utc),
            datetime(2026, 7, 14, 12, tzinfo=timezone.utc),
            True,
            "eligible",
            datetime(2026, 7, 14, 11, 59, 59, tzinfo=timezone.utc),
        ),
        (
            datetime(2026, 7, 12, 12, tzinfo=timezone.utc),
            datetime(2026, 7, 14, 23, tzinfo=timezone.utc),
            False,
            "quiet_hours",
            datetime(2026, 7, 13, 12, tzinfo=timezone.utc),
        ),
    ],
    ids=["unknown", "future", "threshold", "stale", "quiet-hours"],
)
async def test_force_refresh_button_exposes_manual_eligibility(
    hass,
    enable_custom_integrations,
    vehicle_data_at: datetime | None,
    now: datetime,
    eligible: bool,
    reason: str,
    eligible_at: datetime | None,
) -> None:
    """Force eligibility is explicit policy rather than an implicit schedule."""
    with patch("homeassistant.util.dt.now", return_value=now):
        await _setup_entry(
            hass,
            region=1,
            initial_last_updated_at=vehicle_data_at,
        )
    registry = er.async_get(hass)
    force_button_id = registry.async_get_entity_id(
        "button", DOMAIN, f"{DOMAIN}_vehicle-123_force_refresh"
    )
    assert force_button_id is not None
    state = hass.states.get(force_button_id)
    assert state is not None
    assert state.attributes["supported"] is True
    assert state.attributes["eligible"] is eligible
    assert state.attributes["eligibility_reason"] == reason
    assert state.attributes["minimum_vehicle_data_age_minutes"] == 1440
    actual_eligible_at = state.attributes["eligible_at"]
    if eligible_at is None:
        assert actual_eligible_at is None
    else:
        assert datetime.fromisoformat(actual_eligible_at) == eligible_at
    assert state.attributes["quiet_hours_start"] == 22
    assert state.attributes["quiet_hours_finish"] == 7


async def test_force_refresh_revalidates_eligibility_before_network(
    hass, enable_custom_integrations
) -> None:
    """A newer cache observation invalidates an already-rendered force control."""
    stale_data_at = datetime(2026, 7, 12, 12, tzinfo=timezone.utc)
    now = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
    with patch("homeassistant.util.dt.now", return_value=now):
        entry = await _setup_entry(
            hass,
            region=1,
            initial_last_updated_at=stale_data_at,
        )
        manager = _ProgrammableVehicleManager.instances[-1]
        registry = er.async_get(hass)
        force_button_id = registry.async_get_entity_id(
            "button", DOMAIN, f"{DOMAIN}_vehicle-123_force_refresh"
        )
        lifecycle_entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
        )
        assert force_button_id is not None
        assert lifecycle_entity_id is not None
        rendered = hass.states.get(force_button_id)
        assert rendered is not None
        assert rendered.attributes["eligible"] is True

        manager.vehicles["vehicle-123"].last_updated_at = now
        hass.data[DOMAIN][entry.unique_id].async_update_listeners()
        await hass.async_block_till_done()

        with pytest.raises(HomeAssistantError, match="vehicle_data_fresh"):
            await hass.services.async_call(
                "button",
                "press",
                {ATTR_ENTITY_ID: force_button_id},
                blocking=True,
            )

    lifecycle = hass.states.get(lifecycle_entity_id)
    assert lifecycle is not None
    assert lifecycle.state == "idle"
    assert manager.force_vehicle_calls == []


async def test_force_refresh_syncs_only_when_vehicle_data_time_advances(
    hass, enable_custom_integrations
) -> None:
    """A force request claims fresh data only after a trustworthy time advance."""
    vehicle_data_at = datetime(2026, 7, 12, 12, tzinfo=timezone.utc)
    refreshed_data_at = datetime(2026, 7, 14, 11, tzinfo=timezone.utc)
    now = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
    with patch("homeassistant.util.dt.now", return_value=now):
        await _setup_entry(
            hass,
            region=1,
            initial_last_updated_at=vehicle_data_at,
        )
        manager = _ProgrammableVehicleManager.instances[-1]
        manager.force_vehicle_updates_timestamp = True
        manager.force_vehicle_next_updated_at = refreshed_data_at
        registry = er.async_get(hass)
        force_button_id = registry.async_get_entity_id(
            "button", DOMAIN, f"{DOMAIN}_vehicle-123_force_refresh"
        )
        lifecycle_entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
        )
        assert force_button_id is not None
        assert lifecycle_entity_id is not None
        observed_stages: list[str] = []

        @callback
        def capture_lifecycle(event) -> None:
            if event.data["entity_id"] == lifecycle_entity_id:
                observed_stages.append(event.data["new_state"].state)

        unsubscribe = hass.bus.async_listen(EVENT_STATE_CHANGED, capture_lifecycle)
        try:
            await hass.services.async_call(
                "button",
                "press",
                {ATTR_ENTITY_ID: force_button_id},
                blocking=True,
            )
        finally:
            unsubscribe()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert observed_stages == ["sending", "syncing", "synced"]
    assert state.state == "synced"
    assert state.attributes["operation"] == "force_refresh"
    assert state.attributes["target"] is None
    assert state.attributes["message"] == ("Force refresh returned newer vehicle data.")
    assert manager.force_vehicle_calls == ["vehicle-123"]


@pytest.mark.parametrize(
    "observed_vehicle_data_at",
    [
        datetime(2026, 7, 12, 12, tzinfo=timezone.utc),
        datetime(2026, 7, 12, 11, 59, 59, tzinfo=timezone.utc),
        datetime(2026, 7, 14, 11),
        None,
    ],
    ids=["unchanged", "moved-backward", "naive", "missing"],
)
async def test_force_refresh_never_claims_sync_without_newer_trustworthy_data_time(
    hass,
    enable_custom_integrations,
    observed_vehicle_data_at: datetime | None,
) -> None:
    """A normal force return without timestamp proof remains unsynchronized."""
    vehicle_data_at = datetime(2026, 7, 12, 12, tzinfo=timezone.utc)
    now = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
    with patch("homeassistant.util.dt.now", return_value=now):
        await _setup_entry(
            hass,
            region=1,
            initial_last_updated_at=vehicle_data_at,
        )
        manager = _ProgrammableVehicleManager.instances[-1]
        manager.force_vehicle_updates_timestamp = True
        manager.force_vehicle_next_updated_at = observed_vehicle_data_at
        registry = er.async_get(hass)
        force_button_id = registry.async_get_entity_id(
            "button", DOMAIN, f"{DOMAIN}_vehicle-123_force_refresh"
        )
        lifecycle_entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
        )
        assert force_button_id is not None
        assert lifecycle_entity_id is not None

        await hass.services.async_call(
            "button",
            "press",
            {ATTR_ENTITY_ID: force_button_id},
            blocking=True,
        )

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "unsynchronized"
    assert state.attributes["operation"] == "force_refresh"
    assert state.attributes["target"] is None
    assert state.attributes["message"] == (
        "Force refresh completed, but no trustworthy newer vehicle data was observed."
    )
    assert manager.force_vehicle_calls == ["vehicle-123"]


async def test_force_refresh_rejects_a_vehicle_data_time_from_the_future(
    hass, enable_custom_integrations
) -> None:
    """A future vehicle timestamp cannot turn a force request into synced."""
    vehicle_data_at = datetime(2026, 7, 12, 12, tzinfo=timezone.utc)
    future_vehicle_data_at = datetime(2026, 7, 15, 12, tzinfo=timezone.utc)
    observed_at = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
    with patch("homeassistant.util.dt.now", return_value=observed_at):
        await _setup_entry(
            hass,
            region=1,
            initial_last_updated_at=vehicle_data_at,
        )
        manager = _ProgrammableVehicleManager.instances[-1]
        manager.force_vehicle_updates_timestamp = True
        manager.force_vehicle_next_updated_at = future_vehicle_data_at
        registry = er.async_get(hass)
        force_button_id = registry.async_get_entity_id(
            "button", DOMAIN, f"{DOMAIN}_vehicle-123_force_refresh"
        )
        lifecycle_entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
        )
        assert force_button_id is not None
        assert lifecycle_entity_id is not None

        await hass.services.async_call(
            "button",
            "press",
            {ATTR_ENTITY_ID: force_button_id},
            blocking=True,
        )

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "unsynchronized"
    assert state.attributes["operation"] == "force_refresh"
    assert state.attributes["message"] == (
        "Force refresh completed, but no trustworthy newer vehicle data was observed."
    )
    assert manager.force_vehicle_calls == ["vehicle-123"]


async def test_force_refresh_failure_is_terminal_without_claiming_new_data(
    hass, enable_custom_integrations
) -> None:
    """A failed force request remains failed and does not enter synchronization."""
    vehicle_data_at = datetime(2026, 7, 12, 12, tzinfo=timezone.utc)
    now = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
    with patch("homeassistant.util.dt.now", return_value=now):
        await _setup_entry(
            hass,
            region=1,
            initial_last_updated_at=vehicle_data_at,
        )
        manager = _ProgrammableVehicleManager.instances[-1]
        manager.force_vehicle_error = RuntimeError("synthetic force failure")
        registry = er.async_get(hass)
        force_button_id = registry.async_get_entity_id(
            "button", DOMAIN, f"{DOMAIN}_vehicle-123_force_refresh"
        )
        lifecycle_entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
        )
        assert force_button_id is not None
        assert lifecycle_entity_id is not None
        observed_stages: list[str] = []

        @callback
        def capture_lifecycle(event) -> None:
            if event.data["entity_id"] == lifecycle_entity_id:
                observed_stages.append(event.data["new_state"].state)

        unsubscribe = hass.bus.async_listen(EVENT_STATE_CHANGED, capture_lifecycle)
        try:
            with pytest.raises(HomeAssistantError, match="Failed to force refresh"):
                await hass.services.async_call(
                    "button",
                    "press",
                    {ATTR_ENTITY_ID: force_button_id},
                    blocking=True,
                )
        finally:
            unsubscribe()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert observed_stages == ["sending", "failed"]
    assert state.state == "failed"
    assert state.attributes["operation"] == "force_refresh"
    assert state.attributes["message"] == (
        "Force refresh failed before newer vehicle data could be confirmed."
    )
    assert manager.force_vehicle_calls == ["vehicle-123"]


async def test_force_refresh_timeout_does_not_claim_the_request_was_not_executed(
    hass, enable_custom_integrations
) -> None:
    """A transport timeout means confirmation is unknown, not definite failure."""
    vehicle_data_at = datetime(2026, 7, 12, 12, tzinfo=timezone.utc)
    now = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
    with patch("homeassistant.util.dt.now", return_value=now):
        await _setup_entry(
            hass,
            region=1,
            initial_last_updated_at=vehicle_data_at,
        )
        manager = _ProgrammableVehicleManager.instances[-1]
        manager.force_vehicle_error = RequestTimeoutError("synthetic timeout")
        registry = er.async_get(hass)
        force_button_id = registry.async_get_entity_id(
            "button", DOMAIN, f"{DOMAIN}_vehicle-123_force_refresh"
        )
        lifecycle_entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
        )
        assert force_button_id is not None
        assert lifecycle_entity_id is not None

        with pytest.raises(HomeAssistantError, match="confirmation timed out"):
            await hass.services.async_call(
                "button",
                "press",
                {ATTR_ENTITY_ID: force_button_id},
                blocking=True,
            )

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "timeout"
    assert state.attributes["operation"] == "force_refresh"
    assert state.attributes["target"] is None
    assert state.attributes["message"] == (
        "Force refresh was not confirmed before timeout. It may still have been "
        "executed; check the vehicle data time later."
    )
    assert manager.force_vehicle_calls == ["vehicle-123"]


async def test_force_update_service_routes_through_selected_vehicle_lifecycle(
    hass, enable_custom_integrations
) -> None:
    """The legacy service cannot bypass the selected vehicle's truthful gate."""
    vehicle_data_at = datetime(2026, 7, 12, 12, tzinfo=timezone.utc)
    refreshed_data_at = datetime(2026, 7, 14, 11, tzinfo=timezone.utc)
    now = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
    with patch("homeassistant.util.dt.now", return_value=now):
        await _setup_entry(
            hass,
            vehicle_ids=("vehicle-123", "vehicle-456"),
            region=1,
            initial_last_updated_at=vehicle_data_at,
        )
        manager = _ProgrammableVehicleManager.instances[-1]
        manager.force_vehicle_updates_timestamp = True
        manager.force_vehicle_next_updated_at = refreshed_data_at
        device = dr.async_get(hass).async_get_device(
            identifiers={(DOMAIN, "vehicle-456")}
        )
        registry = er.async_get(hass)
        selected_lifecycle_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{DOMAIN}_vehicle-456_action_status"
        )
        other_lifecycle_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
        )
        assert device is not None
        assert selected_lifecycle_id is not None
        assert other_lifecycle_id is not None

        await hass.services.async_call(
            DOMAIN,
            "force_update",
            {ATTR_DEVICE_ID: device.id},
            blocking=True,
        )

    selected_state = hass.states.get(selected_lifecycle_id)
    other_state = hass.states.get(other_lifecycle_id)
    assert selected_state is not None
    assert other_state is not None
    assert manager.force_vehicle_calls == ["vehicle-456"]
    assert selected_state.state == "synced"
    assert selected_state.attributes["operation"] == "force_refresh"
    assert other_state.state == "idle"


async def test_cancelled_force_refresh_is_interrupted_without_claiming_freshness(
    hass, enable_custom_integrations
) -> None:
    """Cancellation leaves an honest terminal record while the worker unwinds."""
    vehicle_data_at = datetime(2026, 7, 12, 12, tzinfo=timezone.utc)
    now = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
    with patch("homeassistant.util.dt.now", return_value=now):
        await _setup_entry(
            hass,
            region=1,
            initial_last_updated_at=vehicle_data_at,
        )
        manager = _ProgrammableVehicleManager.instances[-1]
        blocked = Event()
        release = Event()
        manager.force_block_started = blocked
        manager.force_block_release = release
        registry = er.async_get(hass)
        force_button_id = registry.async_get_entity_id(
            "button", DOMAIN, f"{DOMAIN}_vehicle-123_force_refresh"
        )
        lifecycle_entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
        )
        assert force_button_id is not None
        assert lifecycle_entity_id is not None

        task = hass.async_create_task(
            hass.services.async_call(
                "button",
                "press",
                {ATTR_ENTITY_ID: force_button_id},
                blocking=True,
            )
        )
        assert await hass.async_add_executor_job(blocked.wait, 5)
        sending_state = hass.states.get(lifecycle_entity_id)
        assert sending_state is not None
        assert sending_state.state == "sending"
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "interrupted"
    assert state.attributes["operation"] == "force_refresh"
    assert state.attributes["target"] is None
    assert manager.force_vehicle_calls == ["vehicle-123"]


async def test_force_refresh_shares_vehicle_gate_without_blocking_other_vehicles(
    hass, enable_custom_integrations
) -> None:
    """Cache, lock, and window actions serialize per vehicle, not per account."""
    vehicle_data_at = datetime(2026, 7, 12, 12, tzinfo=timezone.utc)
    initial_scan = datetime(2026, 7, 14, 1, tzinfo=timezone.utc)
    next_scan = datetime(2026, 7, 14, 2, tzinfo=timezone.utc)
    now = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
    with patch("homeassistant.util.dt.now", return_value=now):
        await _setup_entry(
            hass,
            vehicle_ids=("vehicle-123", "vehicle-456"),
            include_windows=True,
            region=1,
            initial_last_scanned_at=initial_scan,
            initial_last_updated_at=vehicle_data_at,
        )
        manager = _ProgrammableVehicleManager.instances[-1]
        manager.cached_vehicle_next_scanned_at = next_scan
        blocked = Event()
        release = Event()
        manager.force_block_started = blocked
        manager.force_block_release = release
        registry = er.async_get(hass)
        devices = dr.async_get(hass)
        first_device = devices.async_get_device(identifiers={(DOMAIN, "vehicle-123")})
        second_device = devices.async_get_device(identifiers={(DOMAIN, "vehicle-456")})
        first_force_id = registry.async_get_entity_id(
            "button", DOMAIN, f"{DOMAIN}_vehicle-123_force_refresh"
        )
        second_lifecycle_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{DOMAIN}_vehicle-456_action_status"
        )
        assert first_device is not None
        assert second_device is not None
        assert first_force_id is not None
        assert second_lifecycle_id is not None

        force_task = hass.async_create_task(
            hass.services.async_call(
                "button",
                "press",
                {ATTR_ENTITY_ID: first_force_id},
                blocking=True,
            )
        )
        assert await hass.async_add_executor_job(blocked.wait, 5)

        for service, data in (
            ("update", {ATTR_DEVICE_ID: first_device.id}),
            ("lock", {ATTR_DEVICE_ID: first_device.id}),
            (
                "set_windows",
                {
                    ATTR_DEVICE_ID: first_device.id,
                    "flwindow": WINDOW_STATE.CLOSED,
                    "frwindow": WINDOW_STATE.CLOSED,
                    "rlwindow": WINDOW_STATE.CLOSED,
                    "rrwindow": WINDOW_STATE.CLOSED,
                },
            ),
        ):
            with pytest.raises(HomeAssistantError, match="Another vehicle action"):
                await hass.services.async_call(
                    DOMAIN,
                    service,
                    data,
                    blocking=True,
                )

        await hass.services.async_call(
            DOMAIN,
            "update",
            {ATTR_DEVICE_ID: second_device.id},
            blocking=True,
        )
        release.set()
        await force_task

    second_state = hass.states.get(second_lifecycle_id)
    assert second_state is not None
    assert second_state.state == "completed"
    assert manager.force_vehicle_calls == ["vehicle-123"]
    assert manager.cached_vehicle_calls == ["vehicle-456"]
    assert manager.send_calls == 0
    assert manager.window_calls == []


async def test_force_refresh_is_rejected_while_cache_check_holds_vehicle_gate(
    hass, enable_custom_integrations
) -> None:
    """The legacy force service cannot overtake an in-flight safe cache check."""
    vehicle_data_at = datetime(2026, 7, 12, 12, tzinfo=timezone.utc)
    initial_scan = datetime(2026, 7, 14, 1, tzinfo=timezone.utc)
    next_scan = datetime(2026, 7, 14, 2, tzinfo=timezone.utc)
    now = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
    with patch("homeassistant.util.dt.now", return_value=now):
        await _setup_entry(
            hass,
            region=1,
            initial_last_scanned_at=initial_scan,
            initial_last_updated_at=vehicle_data_at,
        )
        manager = _ProgrammableVehicleManager.instances[-1]
        manager.cached_vehicle_next_scanned_at = next_scan
        blocked = Event()
        release = Event()
        manager.refresh_block_started = blocked
        manager.refresh_block_release = release
        device = dr.async_get(hass).async_get_device(
            identifiers={(DOMAIN, "vehicle-123")}
        )
        registry = er.async_get(hass)
        lifecycle_entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
        )
        assert device is not None
        assert lifecycle_entity_id is not None

        cache_task = hass.async_create_task(
            hass.services.async_call(
                DOMAIN,
                "update",
                {ATTR_DEVICE_ID: device.id},
                blocking=True,
            )
        )
        assert await hass.async_add_executor_job(blocked.wait, 5)

        with pytest.raises(HomeAssistantError, match="Another vehicle action"):
            await hass.services.async_call(
                DOMAIN,
                "force_update",
                {ATTR_DEVICE_ID: device.id},
                blocking=True,
            )

        release.set()
        await cache_task

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "completed"
    assert state.attributes["operation"] == "check_cloud_cache"
    assert manager.cached_vehicle_calls == ["vehicle-123"]
    assert manager.force_vehicle_calls == []


async def test_force_refresh_button_keeps_its_existing_registry_identity(
    hass, enable_custom_integrations
) -> None:
    """Adding the safe cache button never replaces the established force button."""
    entry = await _setup_entry(hass)
    registry = er.async_get(hass)
    force_entries = [
        item
        for item in er.async_entries_for_config_entry(registry, entry.entry_id)
        if item.unique_id == f"{DOMAIN}_vehicle-123_force_refresh"
    ]

    assert len(force_entries) == 1
    assert force_entries[0].entity_id == "button.elantra_n_force_refresh"


async def test_restart_interrupts_persisted_force_refresh_without_replay(
    hass, enable_custom_integrations
) -> None:
    """Reload records an abandoned force request but never wakes the vehicle again."""
    entry = await _setup_entry(hass)
    coordinator = hass.data[DOMAIN][entry.unique_id]
    await coordinator._vehicle_action_store.async_save(
        {
            "vehicles": {
                "vehicle-123": {
                    "operation": "force_refresh",
                    "stage": "sending",
                    "started_at": "2026-07-14T04:00:00+00:00",
                    "completed_at": None,
                    "target": None,
                    "message": "Sending vehicle operation.",
                }
            }
        }
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    with patch(
        "custom_components.kia_uvo.vehicle_manager.VehicleManager",
        _ProgrammableVehicleManager,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    reloaded_manager = _ProgrammableVehicleManager.instances[-1]
    assert lifecycle_entity_id is not None
    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "interrupted"
    assert state.attributes["operation"] == "force_refresh"
    assert state.attributes["target"] is None
    assert reloaded_manager.force_vehicle_calls == []


async def test_each_vehicle_exposes_one_idle_action_status_sensor(
    hass, enable_custom_integrations
) -> None:
    """A loaded vehicle has one stable, read-only lifecycle entity."""
    entry = await _setup_entry(hass)
    registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(registry, entry.entry_id)
    lifecycle_entries = [
        item
        for item in entries
        if item.unique_id == f"{DOMAIN}_vehicle-123_action_status"
    ]

    assert len(lifecycle_entries) == 1
    state = hass.states.get(lifecycle_entries[0].entity_id)
    assert state is not None
    assert state.state == "idle"
    assert state.attributes == {
        "friendly_name": "ELANTRA N Vehicle action status",
        "operation": None,
        "stage": "idle",
        "started_at": None,
        "completed_at": None,
        "target": None,
        "message": "No vehicle operation has been recorded.",
    }


async def test_lock_service_reports_real_confirmation_then_observed_sync(
    hass, enable_custom_integrations
) -> None:
    """The public lock service exposes each truthful lifecycle boundary."""
    await _setup_entry(hass)
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    lock_entity_id = registry.async_get_entity_id(
        "lock", DOMAIN, f"{DOMAIN}_vehicle-123_door_lock"
    )
    assert lifecycle_entity_id is not None
    assert lock_entity_id is not None

    observed_statuses: list[tuple[str, str | None]] = []

    @callback
    def capture_lifecycle(event) -> None:
        if event.data["entity_id"] != lifecycle_entity_id:
            return
        new_state = event.data["new_state"]
        if new_state is not None:
            observed_statuses.append(
                (new_state.state, new_state.attributes["completed_at"])
            )

    remove_listener = hass.bus.async_listen(EVENT_STATE_CHANGED, capture_lifecycle)
    try:
        with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
            await hass.services.async_call(
                "lock",
                "lock",
                {ATTR_ENTITY_ID: lock_entity_id},
                blocking=True,
            )
            await hass.async_block_till_done()
    finally:
        remove_listener()

    assert [stage for stage, _completed_at in observed_statuses] == [
        "sending",
        "accepted",
        "waiting_for_vehicle",
        "vehicle_confirmed",
        "syncing",
        "synced",
    ]
    assert [completed_at for _stage, completed_at in observed_statuses[:-1]] == [
        None,
        None,
        None,
        None,
        None,
    ]
    assert observed_statuses[-1][1] is not None
    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "synced"
    assert state.attributes["operation"] == "lock"
    assert state.attributes["stage"] == "synced"
    assert state.attributes["target"] == "locked"
    assert state.attributes["message"] == "Vehicle state is synchronized."
    assert datetime.fromisoformat(state.attributes["started_at"]).tzinfo is not None
    assert datetime.fromisoformat(state.attributes["completed_at"]).tzinfo is not None
    assert "action_id" not in state.attributes
    assert "raw_response" not in state.attributes


@pytest.mark.parametrize(
    (
        "button_key",
        "requested_state",
        "expected_operation",
        "expected_stage",
        "expected_target",
        "expected_message",
    ),
    [
        (
            "close_all_windows",
            WINDOW_STATE.CLOSED,
            "close_all_windows",
            "synced",
            (
                "front-left closed; front-right closed; rear-left closed; "
                "rear-right closed"
            ),
            "Requested windows are reported closed.",
        ),
        (
            "open_all_windows",
            WINDOW_STATE.OPEN,
            "open_all_windows",
            "unsynchronized",
            (
                "front-left open; front-right open; rear-left open; rear-right open "
                "(verification uses reported-open/non-closed telemetry; exact "
                "opening amount is unavailable)"
            ),
            (
                "Vehicle reports the requested windows open/non-closed, but the "
                "exact opening amount cannot be observed."
            ),
        ),
        (
            "vent_all_windows",
            WINDOW_STATE.VENTILATION,
            "vent_all_windows",
            "unsynchronized",
            (
                "front-left vent; front-right vent; rear-left vent; rear-right vent "
                "(verification uses reported-open/non-closed telemetry; exact "
                "opening amount is unavailable)"
            ),
            (
                "Vehicle reports the requested windows open/non-closed, but the "
                "exact opening amount cannot be observed."
            ),
        ),
    ],
    ids=["close", "open", "vent"],
)
async def test_all_window_buttons_publish_truthful_observed_lifecycle(
    hass,
    enable_custom_integrations,
    button_key: str,
    requested_state: WINDOW_STATE,
    expected_operation: str,
    expected_stage: str,
    expected_target: str,
    expected_message: str,
) -> None:
    """Each whole-window HA button reports only what boolean telemetry proves."""
    await _setup_entry(hass, include_windows=True)
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    button_entity_id = registry.async_get_entity_id(
        "button", DOMAIN, f"{DOMAIN}_vehicle-123_{button_key}"
    )
    assert lifecycle_entity_id is not None
    assert button_entity_id is not None

    observed_stages: list[str] = []

    @callback
    def capture_lifecycle(event) -> None:
        if event.data["entity_id"] != lifecycle_entity_id:
            return
        if (new_state := event.data["new_state"]) is not None:
            observed_stages.append(new_state.state)

    remove_listener = hass.bus.async_listen(EVENT_STATE_CHANGED, capture_lifecycle)
    try:
        with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
            await hass.services.async_call(
                "button",
                "press",
                {ATTR_ENTITY_ID: button_entity_id},
                blocking=True,
            )
            await hass.async_block_till_done()
    finally:
        remove_listener()

    requested = {
        "front_left": requested_state,
        "front_right": requested_state,
        "back_left": requested_state,
        "back_right": requested_state,
    }
    manager = _ProgrammableVehicleManager.instances[-1]
    assert manager.window_calls == [requested]
    assert observed_stages == [
        "sending",
        "accepted",
        "waiting_for_vehicle",
        "vehicle_confirmed",
        "syncing",
        expected_stage,
    ]
    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == expected_stage
    assert state.attributes["operation"] == expected_operation
    assert state.attributes["target"] == expected_target
    assert state.attributes["message"] == expected_message
    assert "action_id" not in state.attributes
    assert "raw_response" not in state.attributes


@pytest.mark.parametrize(
    (
        "cover_key",
        "service",
        "service_data",
        "request_position",
        "requested_state",
        "expected_stage",
        "expected_target",
    ),
    [
        (
            "front_left_window_is_open",
            "close_cover",
            {},
            "front_left",
            WINDOW_STATE.CLOSED,
            "synced",
            "front-left closed",
        ),
        (
            "front_right_window_is_open",
            "open_cover",
            {},
            "front_right",
            WINDOW_STATE.OPEN,
            "unsynchronized",
            (
                "front-right open (verification uses reported-open/non-closed "
                "telemetry; exact opening amount is unavailable)"
            ),
        ),
        (
            "back_left_window_is_open",
            "set_cover_position",
            {ATTR_POSITION: 25},
            "back_left",
            WINDOW_STATE.VENTILATION,
            "unsynchronized",
            (
                "rear-left vent (verification uses reported-open/non-closed "
                "telemetry; exact opening amount is unavailable)"
            ),
        ),
        (
            "back_right_window_is_open",
            "set_cover_position",
            {ATTR_POSITION: 100},
            "back_right",
            WINDOW_STATE.OPEN,
            "unsynchronized",
            (
                "rear-right open (verification uses reported-open/non-closed "
                "telemetry; exact opening amount is unavailable)"
            ),
        ),
    ],
    ids=["front-left-close", "front-right-open", "rear-left-vent", "rear-right-set"],
)
async def test_each_individual_window_cover_uses_the_shared_truthful_lifecycle(
    hass,
    enable_custom_integrations,
    cover_key: str,
    service: str,
    service_data: dict[str, int],
    request_position: str,
    requested_state: WINDOW_STATE,
    expected_stage: str,
    expected_target: str,
) -> None:
    """All four public cover entrypoints serialize through the vehicle lifecycle."""
    await _setup_entry(hass, include_windows=True)
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    cover_entity_id = registry.async_get_entity_id(
        "cover", DOMAIN, f"{DOMAIN}_vehicle-123_{cover_key}"
    )
    assert lifecycle_entity_id is not None
    assert cover_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "cover",
            service,
            {ATTR_ENTITY_ID: cover_entity_id, **service_data},
            blocking=True,
        )
        await hass.async_block_till_done()

    manager = _ProgrammableVehicleManager.instances[-1]
    assert manager.window_calls == [{request_position: requested_state}]
    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == expected_stage
    assert state.attributes["operation"] == "set_windows"
    assert state.attributes["target"] == expected_target
    if requested_state is WINDOW_STATE.CLOSED:
        assert state.attributes["message"] == "Requested windows are reported closed."
    else:
        assert state.attributes["message"] == (
            "Vehicle reports the requested windows open/non-closed, but the exact "
            "opening amount cannot be observed."
        )


async def test_single_window_close_ignores_unrequested_unknown_windows(
    hass, enable_custom_integrations
) -> None:
    """Only windows in the vendor request participate in synchronization."""
    await _setup_entry(hass, include_windows=True)
    manager = _ProgrammableVehicleManager.instances[-1]
    vehicle = manager.vehicles["vehicle-123"]
    vehicle.front_left_window_is_open = True
    vehicle.front_right_window_is_open = None
    vehicle.back_left_window_is_open = None
    vehicle.back_right_window_is_open = None
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    cover_entity_id = registry.async_get_entity_id(
        "cover", DOMAIN, f"{DOMAIN}_vehicle-123_front_left_window_is_open"
    )
    assert lifecycle_entity_id is not None
    assert cover_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "cover",
            "close_cover",
            {ATTR_ENTITY_ID: cover_entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "synced"
    assert state.attributes["target"] == "front-left closed"
    assert vehicle.front_left_window_is_open is False
    assert vehicle.front_right_window_is_open is None
    assert vehicle.back_left_window_is_open is None
    assert vehicle.back_right_window_is_open is None


@pytest.mark.parametrize(
    ("service", "requested_state", "expected_target", "expected_message"),
    [
        (
            "close_cover",
            WINDOW_STATE.CLOSED,
            "front-left closed",
            (
                "Vehicle confirmed the operation, but not all requested windows are "
                "reported closed."
            ),
        ),
        (
            "open_cover",
            WINDOW_STATE.OPEN,
            (
                "front-left open (verification uses reported-open/non-closed "
                "telemetry; exact opening amount is unavailable)"
            ),
            (
                "Vehicle does not report all requested windows open/non-closed; the "
                "exact opening amount cannot be observed."
            ),
        ),
    ],
    ids=["close", "open"],
)
async def test_unknown_window_observation_never_counts_as_synchronized(
    hass,
    enable_custom_integrations,
    service: str,
    requested_state: WINDOW_STATE,
    expected_target: str,
    expected_message: str,
) -> None:
    """A missing requested boolean remains unsynchronized after vendor SUCCESS."""
    await _setup_entry(hass, include_windows=True)
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.synchronize_cached_state = False
    manager.vehicles["vehicle-123"].front_left_window_is_open = None
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    cover_entity_id = registry.async_get_entity_id(
        "cover", DOMAIN, f"{DOMAIN}_vehicle-123_front_left_window_is_open"
    )
    assert lifecycle_entity_id is not None
    assert cover_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "cover",
            service,
            {ATTR_ENTITY_ID: cover_entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert manager.window_calls == [{"front_left": requested_state}]
    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "unsynchronized"
    assert state.attributes["target"] == expected_target
    assert state.attributes["message"] == expected_message


async def test_window_actions_reject_public_overlap_on_the_same_vehicle(
    hass, enable_custom_integrations
) -> None:
    """A public cover action cannot bypass a whole-window operation in flight."""
    await _setup_entry(hass, include_windows=True)
    manager = _ProgrammableVehicleManager.instances[-1]
    send_started = Event()
    release_send = Event()
    manager.send_block_started = send_started
    manager.send_block_release = release_send
    registry = er.async_get(hass)
    close_all_entity_id = registry.async_get_entity_id(
        "button", DOMAIN, f"{DOMAIN}_vehicle-123_close_all_windows"
    )
    cover_entity_id = registry.async_get_entity_id(
        "cover", DOMAIN, f"{DOMAIN}_vehicle-123_front_right_window_is_open"
    )
    assert close_all_entity_id is not None
    assert cover_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        first_action = hass.async_create_task(
            hass.services.async_call(
                "button",
                "press",
                {ATTR_ENTITY_ID: close_all_entity_id},
                blocking=True,
            )
        )
        assert await hass.async_add_executor_job(send_started.wait, 5)

        with pytest.raises(HomeAssistantError, match="Another vehicle action"):
            await hass.services.async_call(
                "cover",
                "open_cover",
                {ATTR_ENTITY_ID: cover_entity_id},
                blocking=True,
            )

        release_send.set()
        await first_action
        await hass.async_block_till_done()

    assert manager.send_calls == 1
    assert manager.window_calls == [
        {
            "front_left": WINDOW_STATE.CLOSED,
            "front_right": WINDOW_STATE.CLOSED,
            "back_left": WINDOW_STATE.CLOSED,
            "back_right": WINDOW_STATE.CLOSED,
        }
    ]


@pytest.mark.parametrize(
    ("outcome", "expected_stage"),
    [
        ("send_error", "failed"),
        (ORDER_STATUS.FAILED, "rejected"),
        (ORDER_STATUS.TIMEOUT, "timeout"),
        ("poll_error", "interrupted"),
    ],
    ids=["failed", "rejected", "timeout", "interrupted"],
)
async def test_window_button_preserves_non_success_lifecycle_results(
    hass,
    enable_custom_integrations,
    outcome: object,
    expected_stage: str,
) -> None:
    """Window-specific observation never overwrites a non-success terminal result."""
    await _setup_entry(hass, include_windows=True)
    manager = _ProgrammableVehicleManager.instances[-1]
    if outcome == "send_error":
        manager.send_error = ConnectionError("vendor network unavailable")
    elif outcome == "poll_error":
        manager.poll_error = ConnectionError("confirmation connection lost")
    else:
        manager.action_result = outcome
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    button_entity_id = registry.async_get_entity_id(
        "button", DOMAIN, f"{DOMAIN}_vehicle-123_close_all_windows"
    )
    assert lifecycle_entity_id is not None
    assert button_entity_id is not None

    error_context = (
        pytest.raises(HomeAssistantError, match="Failed to close all windows")
        if outcome == "send_error"
        else nullcontext()
    )
    with error_context:
        with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
            await hass.services.async_call(
                "button",
                "press",
                {ATTR_ENTITY_ID: button_entity_id},
                blocking=True,
            )
            await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == expected_stage
    assert state.attributes["operation"] == "close_all_windows"
    assert state.attributes["target"] == (
        "front-left closed; front-right closed; rear-left closed; rear-right closed"
    )
    assert datetime.fromisoformat(state.attributes["completed_at"]).tzinfo is not None


async def test_manufacturer_failed_result_is_reported_as_vehicle_rejected(
    hass, enable_custom_integrations
) -> None:
    """A vendor FAILED result never looks accepted, confirmed, or synced."""
    await _setup_entry(hass)
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.action_result = ORDER_STATUS.FAILED
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    lock_entity_id = registry.async_get_entity_id(
        "lock", DOMAIN, f"{DOMAIN}_vehicle-123_door_lock"
    )
    assert lifecycle_entity_id is not None
    assert lock_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "lock",
            "lock",
            {ATTR_ENTITY_ID: lock_entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "rejected"
    assert state.attributes["operation"] == "lock"
    assert state.attributes["target"] == "locked"
    assert state.attributes["message"] == "Vehicle rejected the operation."
    assert datetime.fromisoformat(state.attributes["completed_at"]).tzinfo is not None


@pytest.mark.parametrize("final_result", [ORDER_STATUS.TIMEOUT, ORDER_STATUS.PENDING])
async def test_unconfirmed_final_result_is_reported_as_timeout(
    hass, enable_custom_integrations, final_result: ORDER_STATUS
) -> None:
    """Vendor TIMEOUT and final PENDING remain honest no-confirmation results."""
    await _setup_entry(hass)
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.action_result = final_result
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    lock_entity_id = registry.async_get_entity_id(
        "lock", DOMAIN, f"{DOMAIN}_vehicle-123_door_lock"
    )
    assert lifecycle_entity_id is not None
    assert lock_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "lock",
            "lock",
            {ATTR_ENTITY_ID: lock_entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "timeout"
    assert state.attributes["message"] == "Vehicle confirmation timed out."
    assert datetime.fromisoformat(state.attributes["completed_at"]).tzinfo is not None


async def test_send_network_error_is_a_completed_failed_operation(
    hass, enable_custom_integrations
) -> None:
    """A send failure is visible and never advances to cloud accepted."""
    await _setup_entry(hass)
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.send_error = ConnectionError("vendor network unavailable")
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    lock_entity_id = registry.async_get_entity_id(
        "lock", DOMAIN, f"{DOMAIN}_vehicle-123_door_lock"
    )
    assert lifecycle_entity_id is not None
    assert lock_entity_id is not None

    with pytest.raises(HomeAssistantError, match="Failed to lock vehicle"):
        await hass.services.async_call(
            "lock",
            "lock",
            {ATTR_ENTITY_ID: lock_entity_id},
            blocking=True,
        )
    await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "failed"
    assert state.attributes["message"] == "Vehicle operation could not be sent."
    assert datetime.fromisoformat(state.attributes["completed_at"]).tzinfo is not None


async def test_missing_action_id_never_advances_to_cloud_accepted(
    hass, enable_custom_integrations
) -> None:
    """A malformed send response remains failed rather than accepted."""
    await _setup_entry(hass)
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.action_id = None
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    lock_entity_id = registry.async_get_entity_id(
        "lock", DOMAIN, f"{DOMAIN}_vehicle-123_door_lock"
    )
    assert lifecycle_entity_id is not None
    assert lock_entity_id is not None

    with pytest.raises(HomeAssistantError, match="invalid command acknowledgement"):
        await hass.services.async_call(
            "lock",
            "lock",
            {ATTR_ENTITY_ID: lock_entity_id},
            blocking=True,
        )
    await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "failed"
    assert state.attributes["message"] == (
        "Manufacturer returned an invalid command acknowledgement."
    )


async def test_confirmation_network_error_is_reported_as_feedback_interrupted(
    hass, enable_custom_integrations
) -> None:
    """Losing feedback after acceptance never leaves an endless waiting state."""
    await _setup_entry(hass)
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.poll_error = ConnectionError("confirmation connection lost")
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    lock_entity_id = registry.async_get_entity_id(
        "lock", DOMAIN, f"{DOMAIN}_vehicle-123_door_lock"
    )
    assert lifecycle_entity_id is not None
    assert lock_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "lock",
            "lock",
            {ATTR_ENTITY_ID: lock_entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "interrupted"
    assert state.attributes["message"] == (
        "Vehicle feedback was interrupted; check the vehicle's actual state."
    )
    assert datetime.fromisoformat(state.attributes["completed_at"]).tzinfo is not None


async def test_unknown_confirmation_result_is_reported_as_feedback_interrupted(
    hass, enable_custom_integrations
) -> None:
    """An unexpected vendor response shape never remains indefinitely pending."""
    await _setup_entry(hass)
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.action_result = {"unexpected": "response"}
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    lock_entity_id = registry.async_get_entity_id(
        "lock", DOMAIN, f"{DOMAIN}_vehicle-123_door_lock"
    )
    assert lifecycle_entity_id is not None
    assert lock_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "lock",
            "lock",
            {ATTR_ENTITY_ID: lock_entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "interrupted"
    assert state.attributes["message"] == (
        "Manufacturer returned an unknown confirmation result; "
        "check the vehicle's actual state."
    )
    assert datetime.fromisoformat(state.attributes["completed_at"]).tzinfo is not None


async def test_confirmed_lock_remains_honestly_unsynchronized_when_state_lags(
    hass, enable_custom_integrations
) -> None:
    """SUCCESS alone does not claim that Home Assistant observed the target."""
    await _setup_entry(hass)
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.synchronize_cached_state = False
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    lock_entity_id = registry.async_get_entity_id(
        "lock", DOMAIN, f"{DOMAIN}_vehicle-123_door_lock"
    )
    assert lifecycle_entity_id is not None
    assert lock_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "lock",
            "lock",
            {ATTR_ENTITY_ID: lock_entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "unsynchronized"
    assert state.attributes["message"] == (
        "Vehicle confirmed the operation, but the observed state has not synchronized."
    )
    assert datetime.fromisoformat(state.attributes["completed_at"]).tzinfo is not None
    assert manager.vehicles["vehicle-123"].is_locked is False


async def test_unknown_lock_state_never_counts_as_successfully_unlocked(
    hass, enable_custom_integrations
) -> None:
    """Unknown observable state cannot satisfy an unlock target."""
    await _setup_entry(hass)
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.vehicles["vehicle-123"].is_locked = None
    manager.synchronize_cached_state = False
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    lock_entity_id = registry.async_get_entity_id(
        "lock", DOMAIN, f"{DOMAIN}_vehicle-123_door_lock"
    )
    assert lifecycle_entity_id is not None
    assert lock_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "lock",
            "unlock",
            {ATTR_ENTITY_ID: lock_entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "unsynchronized"
    assert state.attributes["operation"] == "unlock"
    assert state.attributes["target"] == "unlocked"
    assert state.attributes["message"] == (
        "Vehicle confirmed the operation, but the observed state has not synchronized."
    )


async def test_vehicle_action_serialization_does_not_block_another_vehicle(
    hass, enable_custom_integrations
) -> None:
    """One vehicle rejects overlap without imposing an account-wide lock."""
    await _setup_entry(hass, vehicle_ids=("vehicle-123", "vehicle-456"))
    device_registry = dr.async_get(hass)
    first_device = device_registry.async_get_device(
        identifiers={(DOMAIN, "vehicle-123")}
    )
    second_device = device_registry.async_get_device(
        identifiers={(DOMAIN, "vehicle-456")}
    )
    assert first_device is not None
    assert second_device is not None

    first_wait_started = asyncio.Event()
    release_first_wait = asyncio.Event()
    wait_count = 0

    async def controlled_wait(_seconds: float) -> None:
        nonlocal wait_count
        wait_count += 1
        if wait_count == 1:
            first_wait_started.set()
            await release_first_wait.wait()

    with patch(
        "custom_components.kia_uvo.coordinator.asyncio.sleep",
        side_effect=controlled_wait,
    ):
        first_action = hass.async_create_task(
            hass.services.async_call(
                DOMAIN,
                "lock",
                {"device_id": first_device.id},
                blocking=True,
            )
        )
        await first_wait_started.wait()

        with pytest.raises(HomeAssistantError, match="Another vehicle action"):
            await hass.services.async_call(
                DOMAIN,
                "unlock",
                {"device_id": first_device.id},
                blocking=True,
            )

        await hass.services.async_call(
            DOMAIN,
            "lock",
            {"device_id": second_device.id},
            blocking=True,
        )
        release_first_wait.set()
        await first_action
        await hass.async_block_till_done()

    registry = er.async_get(hass)
    first_status_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    second_status_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-456_action_status"
    )
    assert first_status_id is not None
    assert second_status_id is not None
    assert hass.states.get(first_status_id).state == "synced"
    assert hass.states.get(second_status_id).state == "synced"


async def test_restart_turns_persisted_inflight_feedback_into_interrupted(
    hass, enable_custom_integrations
) -> None:
    """Reload never resumes polling, replays a command, or infers success."""
    entry = await _setup_entry(hass)
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    lock_entity_id = registry.async_get_entity_id(
        "lock", DOMAIN, f"{DOMAIN}_vehicle-123_door_lock"
    )
    assert lifecycle_entity_id is not None
    assert lock_entity_id is not None

    wait_started = asyncio.Event()
    never_release = asyncio.Event()

    async def stop_at_confirmation_wait(_seconds: float) -> None:
        wait_started.set()
        await never_release.wait()

    with patch(
        "custom_components.kia_uvo.coordinator.asyncio.sleep",
        side_effect=stop_at_confirmation_wait,
    ):
        action_task = hass.async_create_task(
            hass.services.async_call(
                "lock",
                "lock",
                {ATTR_ENTITY_ID: lock_entity_id},
                blocking=True,
            )
        )
        await wait_started.wait()
        waiting_state = hass.states.get(lifecycle_entity_id)
        assert waiting_state is not None
        assert waiting_state.state == "waiting_for_vehicle"
        action_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await action_task

    cancelled_state = hass.states.get(lifecycle_entity_id)
    assert cancelled_state is not None
    assert cancelled_state.state == "interrupted"
    assert cancelled_state.attributes["operation"] == "lock"
    assert (
        datetime.fromisoformat(cancelled_state.attributes["completed_at"]).tzinfo
        is not None
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    with patch(
        "custom_components.kia_uvo.vehicle_manager.VehicleManager",
        _ProgrammableVehicleManager,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    reloaded_manager = _ProgrammableVehicleManager.instances[-1]
    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "interrupted"
    assert state.attributes["operation"] == "lock"
    assert state.attributes["target"] == "locked"
    assert state.attributes["message"] == (
        "Vehicle feedback was interrupted; check the vehicle's actual state."
    )
    assert datetime.fromisoformat(state.attributes["completed_at"]).tzinfo is not None
    assert reloaded_manager.send_calls == 0
    assert reloaded_manager.poll_calls == 0


@pytest.mark.parametrize("restart_stage", ["sending", "syncing"])
async def test_restart_interrupts_other_inflight_stages_without_replay(
    hass, enable_custom_integrations, restart_stage: str
) -> None:
    """Sending and state-sync feedback are also abandoned honestly on reload."""
    entry = await _setup_entry(hass)
    manager = _ProgrammableVehicleManager.instances[-1]
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    lock_entity_id = registry.async_get_entity_id(
        "lock", DOMAIN, f"{DOMAIN}_vehicle-123_door_lock"
    )
    assert lifecycle_entity_id is not None
    assert lock_entity_id is not None

    blocked = Event()
    release = Event()
    if restart_stage == "sending":
        manager.send_block_started = blocked
        manager.send_block_release = release
    else:
        manager.refresh_block_started = blocked
        manager.refresh_block_release = release

    sleep_patch = (
        patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock())
        if restart_stage == "syncing"
        else nullcontext()
    )
    with sleep_patch:
        action_task = hass.async_create_task(
            hass.services.async_call(
                "lock",
                "lock",
                {ATTR_ENTITY_ID: lock_entity_id},
                blocking=True,
            )
        )
        assert await hass.async_add_executor_job(blocked.wait, 5)
        inflight_state = hass.states.get(lifecycle_entity_id)
        assert inflight_state is not None
        assert inflight_state.state == restart_stage
        action_task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await action_task

    cancelled_state = hass.states.get(lifecycle_entity_id)
    assert cancelled_state is not None
    assert cancelled_state.state == "interrupted"
    assert cancelled_state.attributes["operation"] == "lock"
    assert (
        datetime.fromisoformat(cancelled_state.attributes["completed_at"]).tzinfo
        is not None
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    with patch(
        "custom_components.kia_uvo.vehicle_manager.VehicleManager",
        _ProgrammableVehicleManager,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "interrupted"
    assert state.attributes["operation"] == "lock"
    assert state.attributes["target"] == "locked"
    reloaded_manager = _ProgrammableVehicleManager.instances[-1]
    assert reloaded_manager.send_calls == 0
    assert reloaded_manager.poll_calls == 0


async def test_restart_interrupts_unfinished_vehicle_confirmation_window(
    hass, enable_custom_integrations
) -> None:
    """A crash between confirmation and sync never restores a false terminal result."""
    entry = await _setup_entry(hass)
    coordinator = hass.data[DOMAIN][entry.unique_id]
    await coordinator._vehicle_action_store.async_save(
        {
            "vehicles": {
                "vehicle-123": {
                    "operation": "lock",
                    "stage": "vehicle_confirmed",
                    "started_at": "2026-07-13T16:00:00+00:00",
                    "completed_at": None,
                    "target": "locked",
                    "message": "Vehicle confirmed the operation.",
                }
            }
        }
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    with patch(
        "custom_components.kia_uvo.vehicle_manager.VehicleManager",
        _ProgrammableVehicleManager,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    assert lifecycle_entity_id is not None
    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "interrupted"
    assert state.attributes["operation"] == "lock"
    assert datetime.fromisoformat(state.attributes["completed_at"]).tzinfo is not None
    reloaded_manager = _ProgrammableVehicleManager.instances[-1]
    assert reloaded_manager.send_calls == 0
    assert reloaded_manager.poll_calls == 0


async def test_public_climate_entity_uses_the_same_action_lifecycle(
    hass, enable_custom_integrations
) -> None:
    """The climate entity cannot bypass serialization and confirmation feedback."""
    await _setup_entry(hass, include_climate=True)
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    climate_entity_id = registry.async_get_entity_id(
        "climate", DOMAIN, f"{DOMAIN}_vehicle-123_climate_control"
    )
    assert lifecycle_entity_id is not None
    assert climate_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "climate",
            "set_hvac_mode",
            {ATTR_ENTITY_ID: climate_entity_id, "hvac_mode": HVACMode.HEAT_COOL},
            blocking=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "synced"
    assert state.attributes["operation"] == "start_climate"
    assert state.attributes["target"] == "on at 22 °C"
    assert state.attributes["message"] == "Vehicle state is synchronized."
    assert datetime.fromisoformat(state.attributes["completed_at"]).tzinfo is not None


async def test_public_climate_entity_exposes_its_native_celsius_contract(
    hass, enable_custom_integrations
) -> None:
    """The public climate seam exposes real API bounds without a false display unit."""
    await _setup_entry(hass, include_climate=True)
    registry = er.async_get(hass)
    climate_entity_id = registry.async_get_entity_id(
        "climate", DOMAIN, f"{DOMAIN}_vehicle-123_climate_control"
    )
    assert climate_entity_id is not None

    state = hass.states.get(climate_entity_id)
    assert state is not None
    assert state.state == HVACMode.OFF
    assert state.attributes["hvac_modes"] == [HVACMode.OFF, HVACMode.HEAT_COOL]
    assert state.attributes["min_temp"] == 14
    assert state.attributes["max_temp"] == 29.5
    assert state.attributes["target_temp_step"] == 0.5
    assert state.attributes["current_temperature"] == 22
    assert state.attributes["temperature"] == 22
    assert "unit_of_measurement" not in state.attributes


async def test_public_climate_entity_rejects_fake_modes_and_out_of_range_fahrenheit(
    hass, enable_custom_integrations
) -> None:
    """HA display conversion cannot expose unsupported modes or a 30 C target."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    await _setup_entry(hass, include_climate=True)
    manager = _ProgrammableVehicleManager.instances[-1]
    registry = er.async_get(hass)
    climate_entity_id = registry.async_get_entity_id(
        "climate", DOMAIN, f"{DOMAIN}_vehicle-123_climate_control"
    )
    assert climate_entity_id is not None
    state = hass.states.get(climate_entity_id)
    assert state is not None
    assert state.attributes["min_temp"] == 57
    assert state.attributes["max_temp"] == 85
    assert state.attributes["current_temperature"] == 72
    assert "unit_of_measurement" not in state.attributes

    with pytest.raises(HomeAssistantError, match="not valid"):
        await hass.services.async_call(
            "climate",
            "set_hvac_mode",
            {ATTR_ENTITY_ID: climate_entity_id, "hvac_mode": HVACMode.HEAT},
            blocking=True,
        )
    with pytest.raises(HomeAssistantError, match="range"):
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {
                ATTR_ENTITY_ID: climate_entity_id,
                ATTR_TEMPERATURE: 86,
                "hvac_mode": HVACMode.HEAT_COOL,
            },
            blocking=True,
        )
    assert manager.climate_calls == []


@pytest.mark.parametrize("raw_temperature_unit", ["°C", "°F", None])
async def test_china_public_climate_start_uses_native_celsius_and_syncs(
    hass,
    enable_custom_integrations,
    raw_temperature_unit: str | None,
) -> None:
    """China starts with exact native Celsius despite unreliable unit metadata."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    await _setup_entry(
        hass,
        include_climate=True,
        climate_temperature_unit=raw_temperature_unit,
    )
    manager = _ProgrammableVehicleManager.instances[-1]
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    climate_entity_id = registry.async_get_entity_id(
        "climate", DOMAIN, f"{DOMAIN}_vehicle-123_climate_control"
    )
    assert lifecycle_entity_id is not None
    assert climate_entity_id is not None
    climate_state = hass.states.get(climate_entity_id)
    assert climate_state is not None
    assert climate_state.attributes["min_temp"] == 57
    assert climate_state.attributes["max_temp"] == 85
    assert climate_state.attributes["current_temperature"] == 72
    assert climate_state.attributes["temperature"] == 72

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {
                ATTR_ENTITY_ID: climate_entity_id,
                ATTR_TEMPERATURE: 73.4,
                "hvac_mode": HVACMode.HEAT_COOL,
            },
            blocking=True,
        )
        await hass.async_block_till_done()

    assert manager.climate_calls == [("start", 23.0)]
    vehicle = manager.vehicles["vehicle-123"]
    assert vehicle.air_control_is_on is True
    assert vehicle.air_temperature == 23.0
    assert vehicle._air_temperature_unit is raw_temperature_unit
    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "synced"
    assert state.attributes["operation"] == "start_climate"
    assert state.attributes["target"] == "on at 23 °C"


@pytest.mark.parametrize("raw_temperature_unit", ["°F", None])
async def test_china_climate_restart_uses_the_same_native_celsius_contract(
    hass,
    enable_custom_integrations,
    raw_temperature_unit: str | None,
) -> None:
    """An active China climate restart sends and observes native Celsius values."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    await _setup_entry(
        hass,
        include_climate=True,
        climate_temperature_unit=raw_temperature_unit,
    )
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.vehicles["vehicle-123"].air_control_is_on = True
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    climate_entity_id = registry.async_get_entity_id(
        "climate", DOMAIN, f"{DOMAIN}_vehicle-123_climate_control"
    )
    assert lifecycle_entity_id is not None
    assert climate_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {
                ATTR_ENTITY_ID: climate_entity_id,
                ATTR_TEMPERATURE: 73.4,
            },
            blocking=True,
        )
        await hass.async_block_till_done()

    assert manager.climate_calls == [("stop", None), ("start", 23.0)]
    vehicle = manager.vehicles["vehicle-123"]
    assert vehicle.air_control_is_on is True
    assert vehicle.air_temperature == 23.0
    assert vehicle._air_temperature_unit is raw_temperature_unit
    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "synced"
    assert state.attributes["operation"] == "set_climate_temperature"
    assert state.attributes["target"] == "on at 23 °C"


async def test_public_climate_start_keeps_confirmed_but_lagging_state_unsynchronized(
    hass, enable_custom_integrations
) -> None:
    """Manufacturer success is not synchronization while observed climate lags."""
    await _setup_entry(hass, include_climate=True)
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.synchronize_cached_state = False
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    climate_entity_id = registry.async_get_entity_id(
        "climate", DOMAIN, f"{DOMAIN}_vehicle-123_climate_control"
    )
    assert lifecycle_entity_id is not None
    assert climate_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {
                ATTR_ENTITY_ID: climate_entity_id,
                ATTR_TEMPERATURE: 23,
                "hvac_mode": HVACMode.HEAT_COOL,
            },
            blocking=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "unsynchronized"
    assert state.attributes["operation"] == "start_climate"
    assert manager.climate_calls == [("start", 23.0)]


async def test_public_climate_entity_serializes_target_edits_behind_sending_command(
    hass, enable_custom_integrations
) -> None:
    """A later public edit cannot mutate a target already entering the API."""
    await _setup_entry(hass, include_climate=True)
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.send_block_started = Event()
    manager.send_block_release = Event()
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    climate_entity_id = registry.async_get_entity_id(
        "climate", DOMAIN, f"{DOMAIN}_vehicle-123_climate_control"
    )
    assert lifecycle_entity_id is not None
    assert climate_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        start_task = hass.async_create_task(
            hass.services.async_call(
                "climate",
                "set_temperature",
                {
                    ATTR_ENTITY_ID: climate_entity_id,
                    ATTR_TEMPERATURE: 23,
                    "hvac_mode": HVACMode.HEAT_COOL,
                },
                blocking=True,
            )
        )
        await asyncio.wait_for(
            asyncio.to_thread(manager.send_block_started.wait), timeout=5
        )
        edit_task = hass.async_create_task(
            hass.services.async_call(
                "climate",
                "set_temperature",
                {ATTR_ENTITY_ID: climate_entity_id, ATTR_TEMPERATURE: 24},
                blocking=True,
            )
        )
        await asyncio.sleep(0)
        assert not edit_task.done()
        try:
            manager.send_block_release.set()
            await start_task
            await edit_task
            await hass.async_block_till_done()
        finally:
            manager.send_block_release.set()

    assert manager.climate_calls == [
        ("start", 23.0),
        ("stop", None),
        ("start", 24.0),
    ]
    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "synced"
    assert state.attributes["operation"] == "set_climate_temperature"
    assert state.attributes["target"] == "on at 24 °C"


@pytest.mark.parametrize(
    ("synchronize_cached_state", "expected_stage"),
    [(True, "synced"), (False, "unsynchronized")],
)
async def test_public_climate_stop_requires_observed_off_state(
    hass,
    enable_custom_integrations,
    synchronize_cached_state: bool,
    expected_stage: str,
) -> None:
    """Stopping syncs only when the public climate fact becomes off."""
    await _setup_entry(hass, include_climate=True)
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.vehicles["vehicle-123"].air_control_is_on = True
    manager.synchronize_cached_state = synchronize_cached_state
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    climate_entity_id = registry.async_get_entity_id(
        "climate", DOMAIN, f"{DOMAIN}_vehicle-123_climate_control"
    )
    assert lifecycle_entity_id is not None
    assert climate_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "climate",
            "set_hvac_mode",
            {ATTR_ENTITY_ID: climate_entity_id, "hvac_mode": HVACMode.OFF},
            blocking=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == expected_stage
    assert state.attributes["operation"] == "stop_climate"
    assert state.attributes["target"] == "off"
    assert manager.climate_calls == [("stop", None)]


async def test_climate_temperature_restart_is_one_atomic_lifecycle(
    hass, enable_custom_integrations
) -> None:
    """Stop, wait, and start remain one operation that rejects same-car overlap."""
    await _setup_entry(hass, include_climate=True)
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.vehicles["vehicle-123"].air_control_is_on = True
    registry = er.async_get(hass)
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, "vehicle-123")})
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    climate_entity_id = registry.async_get_entity_id(
        "climate", DOMAIN, f"{DOMAIN}_vehicle-123_climate_control"
    )
    lock_entity_id = registry.async_get_entity_id(
        "lock", DOMAIN, f"{DOMAIN}_vehicle-123_door_lock"
    )
    assert lifecycle_entity_id is not None
    assert climate_entity_id is not None
    assert lock_entity_id is not None
    assert device is not None

    observed: list[tuple[str, str | None, str | None, str | None]] = []

    @callback
    def capture_lifecycle(event) -> None:
        if event.data["entity_id"] != lifecycle_entity_id:
            return
        new_state = event.data["new_state"]
        if new_state is not None:
            observed.append(
                (
                    new_state.state,
                    new_state.attributes["operation"],
                    new_state.attributes["started_at"],
                    new_state.attributes["completed_at"],
                )
            )

    gap_started = asyncio.Event()
    release_gap = asyncio.Event()
    sleep_calls = 0

    async def controlled_wait(_seconds: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls == 2:
            gap_started.set()
            await release_gap.wait()

    remove_listener = hass.bus.async_listen(EVENT_STATE_CHANGED, capture_lifecycle)
    try:
        with patch(
            "custom_components.kia_uvo.coordinator.asyncio.sleep",
            side_effect=controlled_wait,
        ):
            temperature_task = hass.async_create_task(
                hass.services.async_call(
                    "climate",
                    "set_temperature",
                    {
                        ATTR_ENTITY_ID: climate_entity_id,
                        ATTR_TEMPERATURE: 23,
                    },
                    blocking=True,
                )
            )
            await asyncio.wait_for(gap_started.wait(), timeout=5)
            try:
                with pytest.raises(HomeAssistantError, match="Another vehicle action"):
                    await hass.services.async_call(
                        DOMAIN,
                        "lock",
                        {"device_id": device.id},
                        blocking=True,
                    )
            finally:
                release_gap.set()
                await temperature_task
                await hass.async_block_till_done()
    finally:
        remove_listener()

    assert manager.send_calls == 2
    assert manager.climate_calls == [("stop", None), ("start", 23.0)]
    assert [stage for stage, _operation, _started_at, _completed_at in observed] == [
        "sending",
        "accepted",
        "waiting_for_vehicle",
        "vehicle_confirmed",
        "sending",
        "accepted",
        "waiting_for_vehicle",
        "vehicle_confirmed",
        "syncing",
        "synced",
    ]
    assert {
        operation for _stage, operation, _started_at, _completed_at in observed
    } == {"set_climate_temperature"}
    assert (
        len({started_at for _stage, _operation, started_at, _completed_at in observed})
        == 1
    )
    assert all(
        completed_at is None
        for _stage, _operation, _started_at, completed_at in observed[:-1]
    )
    assert observed[-1][3] is not None


async def test_climate_temperature_restart_does_not_sync_a_lagging_target(
    hass, enable_custom_integrations
) -> None:
    """A confirmed stop/start remains unsynchronized until both facts match."""
    await _setup_entry(hass, include_climate=True)
    manager = _ProgrammableVehicleManager.instances[-1]
    vehicle = manager.vehicles["vehicle-123"]
    vehicle.air_control_is_on = True
    manager.synchronize_cached_state = False
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    climate_entity_id = registry.async_get_entity_id(
        "climate", DOMAIN, f"{DOMAIN}_vehicle-123_climate_control"
    )
    assert lifecycle_entity_id is not None
    assert climate_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {ATTR_ENTITY_ID: climate_entity_id, ATTR_TEMPERATURE: 23},
            blocking=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == "unsynchronized"
    assert state.attributes["operation"] == "set_climate_temperature"
    assert state.attributes["target"] == "on at 23 °C"
    assert manager.climate_calls == [("stop", None), ("start", 23.0)]
    assert vehicle.air_control_is_on is True
    assert vehicle.air_temperature == 22.0


@pytest.mark.parametrize(
    ("action_result", "expected_stage"),
    [(ORDER_STATUS.FAILED, "rejected"), (ORDER_STATUS.TIMEOUT, "timeout")],
)
async def test_climate_temperature_restart_stops_after_failed_first_leg(
    hass,
    enable_custom_integrations,
    action_result: ORDER_STATUS,
    expected_stage: str,
) -> None:
    """A rejected or timed-out stop leg never sends the replacement start."""
    await _setup_entry(hass, include_climate=True)
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.vehicles["vehicle-123"].air_control_is_on = True
    manager.action_result = action_result
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    climate_entity_id = registry.async_get_entity_id(
        "climate", DOMAIN, f"{DOMAIN}_vehicle-123_climate_control"
    )
    assert lifecycle_entity_id is not None
    assert climate_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {ATTR_ENTITY_ID: climate_entity_id, ATTR_TEMPERATURE: 23},
            blocking=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == expected_stage
    assert state.attributes["operation"] == "set_climate_temperature"
    assert manager.climate_calls == [("stop", None)]


@pytest.mark.parametrize(
    ("second_result", "expected_stage"),
    [
        (ORDER_STATUS.FAILED, "rejected"),
        (ORDER_STATUS.TIMEOUT, "timeout"),
        (RuntimeError("poll interrupted"), "interrupted"),
    ],
)
async def test_climate_temperature_restart_never_syncs_a_failed_second_leg(
    hass,
    enable_custom_integrations,
    second_result: object,
    expected_stage: str,
) -> None:
    """A failed replacement start remains terminally honest after a good stop."""
    await _setup_entry(hass, include_climate=True)
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.vehicles["vehicle-123"].air_control_is_on = True
    manager.action_results = [ORDER_STATUS.SUCCESS, second_result]
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    climate_entity_id = registry.async_get_entity_id(
        "climate", DOMAIN, f"{DOMAIN}_vehicle-123_climate_control"
    )
    assert lifecycle_entity_id is not None
    assert climate_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {ATTR_ENTITY_ID: climate_entity_id, ATTR_TEMPERATURE: 23},
            blocking=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == expected_stage
    assert state.attributes["operation"] == "set_climate_temperature"
    assert manager.climate_calls == [("stop", None), ("start", 23.0)]


@pytest.mark.parametrize(
    ("observed_unit", "expected_stage"),
    [("°F", "synced"), ("mystery", "unsynchronized"), (None, "unsynchronized")],
)
async def test_climate_sync_converts_observed_units_and_fails_closed_when_unknown(
    hass,
    enable_custom_integrations,
    observed_unit: str | None,
    expected_stage: str,
) -> None:
    """Only a convertible observed target may complete a climate operation."""
    await _setup_entry(hass, include_climate=True, region=3)
    manager = _ProgrammableVehicleManager.instances[-1]
    manager.observed_climate_temperature_unit = observed_unit
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    climate_entity_id = registry.async_get_entity_id(
        "climate", DOMAIN, f"{DOMAIN}_vehicle-123_climate_control"
    )
    assert lifecycle_entity_id is not None
    assert climate_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {
                ATTR_ENTITY_ID: climate_entity_id,
                ATTR_TEMPERATURE: 23,
                "hvac_mode": HVACMode.HEAT_COOL,
            },
            blocking=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get(lifecycle_entity_id)
    assert state is not None
    assert state.state == expected_stage
    assert state.attributes["operation"] == "start_climate"
    assert manager.climate_calls == [("start", 23.0)]
    climate_state = hass.states.get(climate_entity_id)
    assert climate_state is not None
    assert climate_state.state == (
        HVACMode.HEAT_COOL if observed_unit == "°F" else "unavailable"
    )


@pytest.mark.parametrize(
    ("raw_temperature_unit", "expected_state"),
    [
        ("°C", HVACMode.OFF),
        ("°F", HVACMode.OFF),
        ("mystery", "unavailable"),
        (None, "unavailable"),
    ],
)
async def test_non_china_climate_requires_a_recognized_native_temperature_unit(
    hass,
    enable_custom_integrations,
    raw_temperature_unit: str | None,
    expected_state: str,
) -> None:
    """Outside China, unknown manufacturer units make climate fail closed."""
    await _setup_entry(
        hass,
        include_climate=True,
        region=3,
        climate_temperature_unit=raw_temperature_unit,
    )
    manager = _ProgrammableVehicleManager.instances[-1]
    registry = er.async_get(hass)
    climate_entity_id = registry.async_get_entity_id(
        "climate", DOMAIN, f"{DOMAIN}_vehicle-123_climate_control"
    )
    assert climate_entity_id is not None
    state = hass.states.get(climate_entity_id)
    assert state is not None
    assert state.state == expected_state
    if expected_state == "unavailable":
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {
                ATTR_ENTITY_ID: climate_entity_id,
                ATTR_TEMPERATURE: 23,
                "hvac_mode": HVACMode.HEAT_COOL,
            },
            blocking=True,
        )
        await hass.async_block_till_done()
        assert manager.climate_calls == []


async def test_climate_becomes_unavailable_when_control_state_is_unknown(
    hass, enable_custom_integrations
) -> None:
    """An unknown control fact cannot be presented to the user as climate off."""
    entry = await _setup_entry(hass, include_climate=True)
    manager = _ProgrammableVehicleManager.instances[-1]
    registry = er.async_get(hass)
    climate_entity_id = registry.async_get_entity_id(
        "climate", DOMAIN, f"{DOMAIN}_vehicle-123_climate_control"
    )
    assert climate_entity_id is not None
    state = hass.states.get(climate_entity_id)
    assert state is not None
    assert state.state == HVACMode.OFF

    manager.vehicles["vehicle-123"].air_control_is_on = None
    coordinator = hass.data[DOMAIN][entry.unique_id]
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()

    state = hass.states.get(climate_entity_id)
    assert state is not None
    assert state.state == "unavailable"


async def test_completed_operation_remains_visible_after_reload(
    hass, enable_custom_integrations
) -> None:
    """The latest terminal result survives until a newer operation replaces it."""
    entry = await _setup_entry(hass)
    registry = er.async_get(hass)
    lifecycle_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DOMAIN}_vehicle-123_action_status"
    )
    lock_entity_id = registry.async_get_entity_id(
        "lock", DOMAIN, f"{DOMAIN}_vehicle-123_door_lock"
    )
    assert lifecycle_entity_id is not None
    assert lock_entity_id is not None

    with patch("custom_components.kia_uvo.coordinator.asyncio.sleep", AsyncMock()):
        await hass.services.async_call(
            "lock",
            "lock",
            {ATTR_ENTITY_ID: lock_entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()
    before_reload = hass.states.get(lifecycle_entity_id)
    assert before_reload is not None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    with patch(
        "custom_components.kia_uvo.vehicle_manager.VehicleManager",
        _ProgrammableVehicleManager,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    after_reload = hass.states.get(lifecycle_entity_id)
    assert after_reload is not None
    assert after_reload.state == "synced"
    for attribute in (
        "operation",
        "stage",
        "started_at",
        "completed_at",
        "target",
        "message",
    ):
        assert after_reload.attributes[attribute] == before_reload.attributes[attribute]
    reloaded_manager = _ProgrammableVehicleManager.instances[-1]
    assert reloaded_manager.send_calls == 0
    assert reloaded_manager.poll_calls == 0
