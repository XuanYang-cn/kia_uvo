"""Coordinator for Hyundai / Kia Connect integration."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any
import datetime as dt
from datetime import timedelta
import logging
import asyncio

from hyundai_kia_connect_api import (
    Vehicle,
    ClimateRequestOptions,
    WindowRequestOptions,
    ScheduleChargingClimateRequestOptions,
    POIInfo,
    Token,
)
from hyundai_kia_connect_api.const import WINDOW_STATE
from hyundai_kia_connect_api.const import ORDER_STATUS
from hyundai_kia_connect_api.KiaUvoApiCN import KiaUvoApiCN
from hyundai_kia_connect_api.exceptions import (
    AuthenticationError,
    RequestTimeoutError,
    UnsupportedControlError,
)

from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_PIN,
    CONF_REGION,
    CONF_SCAN_INTERVAL,
    CONF_USERNAME,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import (
    CONF_BRAND,
    CONF_FORCE_REFRESH_INTERVAL,
    CONF_NO_FORCE_REFRESH_HOUR_FINISH,
    CONF_NO_FORCE_REFRESH_HOUR_START,
    DEFAULT_FORCE_REFRESH_INTERVAL,
    DEFAULT_NO_FORCE_REFRESH_HOUR_FINISH,
    DEFAULT_NO_FORCE_REFRESH_HOUR_START,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    DEFAULT_ENABLE_GEOLOCATION_ENTITY,
    DEFAULT_USE_EMAIL_WITH_GEOCODE_API,
    CONF_USE_EMAIL_WITH_GEOCODE_API,
    CONF_ENABLE_GEOLOCATION_ENTITY,
    CONF_TOKEN,
    REGIONS,
    REGION_CHINA,
)
from .vehicle_manager import create_vehicle_manager
from .action import (
    VehicleActionOperation,
    VehicleActionStage,
    VehicleActionStatus,
)
from .window_action import WindowActionTarget

_LOGGER = logging.getLogger(__name__)


class HyundaiKiaConnectDataUpdateCoordinator(DataUpdateCoordinator):
    """Class to manage fetching data from the API."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Initialize."""
        self.platforms: set[str] = set()
        self._action_locks: dict[str, asyncio.Lock] = {}
        self._vehicle_action_statuses: dict[str, VehicleActionStatus] = {}
        self._vehicle_action_store = Store(
            hass,
            1,
            f"{DOMAIN}.action_status.{config_entry.entry_id}",
        )

        self.vehicle_manager = create_vehicle_manager(
            region=config_entry.data.get(CONF_REGION),
            brand=config_entry.data.get(CONF_BRAND),
            username=config_entry.data.get(CONF_USERNAME),
            password=config_entry.data.get(CONF_PASSWORD),
            pin=config_entry.data.get(CONF_PIN),
            geocode_api_enable=config_entry.options.get(
                CONF_ENABLE_GEOLOCATION_ENTITY, DEFAULT_ENABLE_GEOLOCATION_ENTITY
            ),
            geocode_api_use_email=config_entry.options.get(
                CONF_USE_EMAIL_WITH_GEOCODE_API, DEFAULT_USE_EMAIL_WITH_GEOCODE_API
            ),
            language=hass.config.language,
            token=Token.from_dict(config_entry.data.get(CONF_TOKEN, None))
            if config_entry.data.get(CONF_TOKEN, None)
            else None,
        )
        self.scan_interval: int = (
            config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL) * 60
        )
        self.force_refresh_interval: int = (
            config_entry.options.get(
                CONF_FORCE_REFRESH_INTERVAL, DEFAULT_FORCE_REFRESH_INTERVAL
            )
            * 60
        )
        self.no_force_refresh_hour_start: int = config_entry.options.get(
            CONF_NO_FORCE_REFRESH_HOUR_START, DEFAULT_NO_FORCE_REFRESH_HOUR_START
        )
        self.no_force_refresh_hour_finish: int = config_entry.options.get(
            CONF_NO_FORCE_REFRESH_HOUR_FINISH, DEFAULT_NO_FORCE_REFRESH_HOUR_FINISH
        )
        self.enable_geolocation_entity = config_entry.options.get(
            CONF_ENABLE_GEOLOCATION_ENTITY, DEFAULT_ENABLE_GEOLOCATION_ENTITY
        )
        self.use_email_with_geocode_api = config_entry.options.get(
            CONF_USE_EMAIL_WITH_GEOCODE_API, DEFAULT_USE_EMAIL_WITH_GEOCODE_API
        )

        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=self.scan_interval),
        )
        _LOGGER.debug(
            "%s - Polling configured: scan_interval=%ds, "
            "force_refresh_threshold=%ds, update_interval=%ds, "
            "no_force_refresh_hours=%d-%d",
            DOMAIN,
            self.scan_interval,
            self.force_refresh_interval,
            self.scan_interval,
            self.no_force_refresh_hour_start,
            self.no_force_refresh_hour_finish,
        )

    def vehicle_action_status(self, vehicle_id: str) -> VehicleActionStatus:
        """Return the public action state for one vehicle."""
        return self._vehicle_action_statuses.setdefault(
            vehicle_id, VehicleActionStatus.idle()
        )

    async def _async_set_vehicle_action_status(
        self, vehicle_id: str, status: VehicleActionStatus
    ) -> None:
        """Publish a new lifecycle state to coordinator entities."""
        self._vehicle_action_statuses[vehicle_id] = status
        await self._async_save_vehicle_action_statuses()
        self.async_update_listeners()

    async def _async_save_vehicle_action_statuses(self) -> None:
        """Persist only sanitized public lifecycle facts."""
        await self._vehicle_action_store.async_save(
            {
                "vehicles": {
                    stored_vehicle_id: stored_status.as_attributes()
                    for stored_vehicle_id, stored_status in self._vehicle_action_statuses.items()
                }
            }
        )

    async def async_restore_vehicle_action_statuses(self) -> None:
        """Restore last operations and interrupt any abandoned in-flight state."""
        stored = await self._vehicle_action_store.async_load()
        if not isinstance(stored, dict) or not isinstance(stored.get("vehicles"), dict):
            return
        changed = False
        for vehicle_id in self.vehicle_manager.vehicles:
            status = VehicleActionStatus.from_storage(
                stored["vehicles"].get(vehicle_id)
            )
            if status is None:
                continue
            if status.is_in_progress:
                status = status.transition(
                    VehicleActionStage.INTERRUPTED, completed=True
                )
                changed = True
            self._vehicle_action_statuses[vehicle_id] = status
        if changed:
            await self._async_save_vehicle_action_statuses()

    def _vehicle_action_lock(self, vehicle_id: str) -> asyncio.Lock:
        """Return the independent command lock for one vehicle."""
        return self._action_locks.setdefault(vehicle_id, asyncio.Lock())

    @asynccontextmanager
    async def _async_vehicle_action_gate(
        self, vehicle_id: str, error_label: str
    ) -> AsyncIterator[None]:
        """Reject overlap and persist honest feedback if the caller is cancelled."""
        action_lock = self._vehicle_action_lock(vehicle_id)
        if action_lock.locked():
            _LOGGER.warning(
                "Vehicle action '%s' rejected: another action is already in progress",
                error_label,
            )
            raise HomeAssistantError(
                "Another vehicle action is in progress. "
                "Please wait for it to complete and try again."
            )
        async with action_lock:
            try:
                yield
            except asyncio.CancelledError:
                status = self.vehicle_action_status(vehicle_id)
                if status.is_in_progress:
                    status = status.transition(
                        VehicleActionStage.INTERRUPTED, completed=True
                    )
                await asyncio.shield(
                    self._async_set_vehicle_action_status(vehicle_id, status)
                )
                raise

    async def _async_update_data(self):
        """Update data via library. Called by update_coordinator periodically.

        Scheduled refreshes only re-check the manufacturer's cached state.
        The force-refresh threshold is manual eligibility policy, not a schedule.
        """
        _LOGGER.debug(
            "%s - _async_update_data called, scan_interval=%ds, force_refresh_interval=%ds",
            DOMAIN,
            self.scan_interval,
            self.force_refresh_interval,
        )
        try:
            await self.async_check_and_refresh_token()
        except AuthenticationError as AuthError:
            raise ConfigEntryAuthFailed(AuthError) from AuthError
        except Exception as err:
            # Transient API errors (e.g. DeviceIDError, ReadTimeoutError) from
            # Kia's EU backend must be surfaced as UpdateFailed rather than
            # propagating as unexpected exceptions.  HA's update coordinator
            # counts unexpected exceptions and cancels the config entry after
            # enough consecutive failures, which makes all entities permanently
            # unavailable until the integration is manually reloaded.
            # Raising UpdateFailed(retry_after=60) keeps entities temporarily
            # unavailable and schedules an automatic retry after 60 seconds
            # instead of waiting for the next full poll interval.
            # See: https://github.com/Hyundai-Kia-Connect/kia_uvo/issues/1538
            raise UpdateFailed(
                f"Token refresh failed, will retry in 60s: {err}",
                retry_after=60,
            ) from err
        try:
            await self.hass.async_add_executor_job(
                self.vehicle_manager.update_all_vehicles_with_cached_state
            )
        except Exception as err:
            _LOGGER.exception("Cached vehicle update failed")
            raise UpdateFailed(f"Error communicating with API: {err}") from err

        return self.data

    async def async_update_all(self) -> None:
        """Update vehicle data."""
        await self.async_check_and_refresh_token()
        await self.hass.async_add_executor_job(
            self.vehicle_manager.update_all_vehicles_with_cached_state
        )
        self.async_set_updated_data(self.data)

    @staticmethod
    def _timestamp_advanced(before: object, after: object) -> bool:
        """Return whether two trustworthy timestamps prove forward progress."""
        return (
            isinstance(before, dt.datetime)
            and isinstance(after, dt.datetime)
            and before.utcoffset() is not None
            and after.utcoffset() is not None
            and after > before
        )

    async def async_check_cloud_cache_vehicle(self, vehicle_id: str) -> None:
        """Re-check one vehicle's cloud cache through the public lifecycle."""
        async with self._async_vehicle_action_gate(vehicle_id, "check cloud cache"):
            status = VehicleActionStatus.sending(
                VehicleActionOperation.CHECK_CLOUD_CACHE, None
            )
            await self._async_set_vehicle_action_status(vehicle_id, status)
            vehicle = self.vehicle_manager.vehicles[vehicle_id]
            previous_scan = vehicle.last_scanned_at
            try:
                await self.async_check_and_refresh_token()
                await self.hass.async_add_executor_job(
                    self.vehicle_manager.update_vehicle_with_cached_state,
                    vehicle_id,
                )
            except Exception as err:
                await self._async_set_vehicle_action_status(
                    vehicle_id,
                    status.transition(
                        VehicleActionStage.FAILED,
                        completed=True,
                        message="Cloud cache check failed.",
                    ),
                )
                raise HomeAssistantError(f"Failed to check cloud cache: {err}") from err

            if not self._timestamp_advanced(previous_scan, vehicle.last_scanned_at):
                await self._async_set_vehicle_action_status(
                    vehicle_id,
                    status.transition(
                        VehicleActionStage.FAILED,
                        completed=True,
                        message=(
                            "Cloud cache check returned without a newer "
                            "cloud-check time."
                        ),
                    ),
                )
                raise HomeAssistantError(
                    "Cloud cache check failed because the cloud-check time did not advance"
                )

            self.async_set_updated_data(self.data)
            await self._async_set_vehicle_action_status(
                vehicle_id,
                status.transition(
                    VehicleActionStage.COMPLETED,
                    completed=True,
                    message=(
                        "Cloud cache check completed. This does not mean the vehicle "
                        "reported new data."
                    ),
                ),
            )

    def force_refresh_attributes(self, vehicle_id: str) -> dict[str, Any]:
        """Return the public manual force-refresh capability and eligibility."""
        vehicle = self.vehicle_manager.vehicles[vehicle_id]
        threshold_minutes = self.force_refresh_interval // 60
        attributes: dict[str, Any] = {
            "supported": True,
            "eligible": False,
            "eligibility_reason": None,
            "minimum_vehicle_data_age_minutes": threshold_minutes,
            "eligible_at": None,
            "quiet_hours_start": self.no_force_refresh_hour_start,
            "quiet_hours_finish": self.no_force_refresh_hour_finish,
        }
        if (
            isinstance(self.vehicle_manager.api, KiaUvoApiCN)
            and vehicle.ccu_ccs2_protocol_support != 0
        ):
            attributes.update(
                supported=False,
                eligibility_reason="cn_ccs2_force_refresh_unverified",
            )
            return attributes

        last_updated_at = vehicle.last_updated_at
        now = dt_util.now()
        if not (
            isinstance(last_updated_at, dt.datetime)
            and last_updated_at.utcoffset() is not None
            and isinstance(now, dt.datetime)
            and now.utcoffset() is not None
        ):
            attributes["eligibility_reason"] = "vehicle_data_time_unknown"
            return attributes

        eligible_at = last_updated_at + timedelta(seconds=self.force_refresh_interval)
        attributes["eligible_at"] = eligible_at.isoformat()
        if last_updated_at > now:
            attributes["eligibility_reason"] = "vehicle_data_time_in_future"
            return attributes
        if now <= eligible_at:
            attributes["eligibility_reason"] = "vehicle_data_fresh"
            return attributes
        if self._is_force_refresh_quiet_hour(now.hour):
            attributes["eligibility_reason"] = "quiet_hours"
            return attributes

        attributes.update(eligible=True, eligibility_reason="eligible")
        return attributes

    def _is_force_refresh_quiet_hour(self, hour: int) -> bool:
        """Return whether manual force refresh is blocked at the local hour."""
        start = self.no_force_refresh_hour_start
        finish = self.no_force_refresh_hour_finish
        if start == finish:
            return False
        if start < finish:
            return start <= hour < finish
        return hour >= start or hour < finish

    async def _async_mark_force_refresh_failed(
        self, vehicle_id: str, status: VehicleActionStatus
    ) -> None:
        """Publish the common force-refresh failure result."""
        await self._async_set_vehicle_action_status(
            vehicle_id,
            status.transition(
                VehicleActionStage.FAILED,
                completed=True,
                message=(
                    "Force refresh failed before newer vehicle data could be confirmed."
                ),
            ),
        )

    async def async_force_refresh_vehicle(self, vehicle_id: str) -> None:
        """Force refresh one vehicle without overstating freshness."""
        async with self._async_vehicle_action_gate(vehicle_id, "force refresh"):
            eligibility = self.force_refresh_attributes(vehicle_id)
            if not eligibility["supported"]:
                raise HomeAssistantError(
                    "China CCS2 force refresh is not verified with the pinned API"
                )
            if not eligibility["eligible"]:
                raise HomeAssistantError(
                    "Force refresh is not eligible: "
                    f"{eligibility['eligibility_reason']}"
                )

            vehicle = self.vehicle_manager.vehicles[vehicle_id]
            previous_vehicle_data_at = vehicle.last_updated_at
            status = VehicleActionStatus.sending(
                VehicleActionOperation.FORCE_REFRESH, None
            )
            await self._async_set_vehicle_action_status(vehicle_id, status)
            try:
                await self.async_check_and_refresh_token()
            except Exception as err:
                await self._async_mark_force_refresh_failed(vehicle_id, status)
                raise HomeAssistantError(
                    f"Failed to prepare force refresh: {err}"
                ) from err
            try:
                await self.hass.async_add_executor_job(
                    self.vehicle_manager.force_refresh_vehicle_state, vehicle_id
                )
            except RequestTimeoutError as err:
                await self._async_set_vehicle_action_status(
                    vehicle_id,
                    status.transition(
                        VehicleActionStage.TIMEOUT,
                        completed=True,
                        message=(
                            "Force refresh was not confirmed before timeout. It may "
                            "still have been executed; check the vehicle data time "
                            "later."
                        ),
                    ),
                )
                raise HomeAssistantError(
                    "Force refresh confirmation timed out; execution is unknown"
                ) from err
            except Exception as err:
                await self._async_mark_force_refresh_failed(vehicle_id, status)
                raise HomeAssistantError(f"Failed to force refresh: {err}") from err
            status = status.transition(VehicleActionStage.SYNCING)
            await self._async_set_vehicle_action_status(vehicle_id, status)
            self.async_set_updated_data(self.data)
            advanced = self._timestamp_advanced(
                previous_vehicle_data_at, vehicle.last_updated_at
            )
            await self._async_set_vehicle_action_status(
                vehicle_id,
                status.transition(
                    VehicleActionStage.SYNCED
                    if advanced
                    else VehicleActionStage.UNSYNCHRONIZED,
                    completed=True,
                    message=(
                        "Force refresh returned newer vehicle data."
                        if advanced
                        else (
                            "Force refresh completed, but no newer vehicle data "
                            "was observed."
                        )
                    ),
                ),
            )

    async def async_check_and_refresh_token(self):
        """Refresh token if needed via library."""
        await self.hass.async_add_executor_job(
            self.vehicle_manager.check_and_refresh_token
        )
        await self._async_save_token()

    async def _async_await_action_result(self, vehicle_id, action_id):
        """Wait for the manufacturer to return a final action result."""
        await asyncio.sleep(5)
        return await self.hass.async_add_executor_job(
            self.vehicle_manager.check_action_status,
            vehicle_id,
            action_id,
            True,
            60,
        )

    async def _async_refresh_cached_after_action(self) -> bool:
        """Best-effort cached refresh without waking the vehicle."""
        try:
            await self.async_update_all()
        except Exception:
            _LOGGER.exception("Cached vehicle refresh after action failed")
            return False
        return True

    async def _async_execute_action_leg(
        self,
        vehicle_id: str,
        status: VehicleActionStatus,
        action_fn: Callable[[], Any],
        error_label: str,
        *,
        confirmation_completes: bool,
    ) -> tuple[VehicleActionStatus, bool]:
        """Execute one manufacturer command within an existing public operation."""
        try:
            await self.async_check_and_refresh_token()
            action_id = await self.hass.async_add_executor_job(action_fn)
        except UnsupportedControlError as err:
            status = status.transition(VehicleActionStage.FAILED, completed=True)
            await self._async_set_vehicle_action_status(vehicle_id, status)
            raise HomeAssistantError(
                f"Vehicle does not support this action: {err}"
            ) from err
        except Exception as err:
            status = status.transition(VehicleActionStage.FAILED, completed=True)
            await self._async_set_vehicle_action_status(vehicle_id, status)
            raise HomeAssistantError(f"Failed to {error_label}: {err}") from err
        if not isinstance(action_id, str) or not action_id.strip():
            status = status.transition(
                VehicleActionStage.FAILED,
                completed=True,
                message="Manufacturer returned an invalid command acknowledgement.",
            )
            await self._async_set_vehicle_action_status(vehicle_id, status)
            raise HomeAssistantError(
                "Manufacturer returned an invalid command acknowledgement"
            )
        status = status.transition(VehicleActionStage.ACCEPTED)
        await self._async_set_vehicle_action_status(vehicle_id, status)
        status = status.transition(VehicleActionStage.WAITING_FOR_VEHICLE)
        await self._async_set_vehicle_action_status(vehicle_id, status)
        try:
            result = await self._async_await_action_result(vehicle_id, action_id)
        except Exception:
            _LOGGER.exception(
                "Action '%s' was sent but confirmation polling failed",
                error_label,
            )
            status = status.transition(VehicleActionStage.INTERRUPTED, completed=True)
            await self._async_set_vehicle_action_status(vehicle_id, status)
            await self._async_refresh_cached_after_action()
            return status, False
        if result == ORDER_STATUS.FAILED:
            status = status.transition(VehicleActionStage.REJECTED, completed=True)
            await self._async_set_vehicle_action_status(vehicle_id, status)
            await self._async_refresh_cached_after_action()
            return status, False
        if result in (ORDER_STATUS.TIMEOUT, ORDER_STATUS.PENDING):
            status = status.transition(VehicleActionStage.TIMEOUT, completed=True)
            await self._async_set_vehicle_action_status(vehicle_id, status)
            await self._async_refresh_cached_after_action()
            return status, False
        if result != ORDER_STATUS.SUCCESS:
            status = status.transition(
                VehicleActionStage.INTERRUPTED,
                completed=True,
                message=(
                    "Manufacturer returned an unknown confirmation result; "
                    "check the vehicle's actual state."
                ),
            )
            await self._async_set_vehicle_action_status(vehicle_id, status)
            await self._async_refresh_cached_after_action()
            return status, False
        status = status.transition(
            VehicleActionStage.VEHICLE_CONFIRMED,
            completed=confirmation_completes,
        )
        await self._async_set_vehicle_action_status(vehicle_id, status)
        return status, True

    async def _async_execute_action(
        self,
        vehicle_id: str,
        operation: VehicleActionOperation,
        action_fn: Callable[[], Any],
        error_label: str,
        *,
        target: str | None = None,
        target_observed: Callable[[], bool | None] | None = None,
        exact_target_is_observable: bool = True,
        observed_message: Callable[[bool | None], str] | None = None,
    ) -> None:
        """Execute one complete public operation while its vehicle gate is held."""
        status = VehicleActionStatus.sending(operation, target)
        await self._async_set_vehicle_action_status(vehicle_id, status)
        status, confirmed = await self._async_execute_action_leg(
            vehicle_id,
            status,
            action_fn,
            error_label,
            confirmation_completes=target_observed is None,
        )
        if not confirmed:
            return
        if target_observed is None:
            await self._async_refresh_cached_after_action()
            return
        await self._async_sync_observed_action(
            vehicle_id,
            status,
            target_observed,
            exact_target_is_observable=exact_target_is_observable,
            observed_message=observed_message,
        )

    async def _async_sync_observed_action(
        self,
        vehicle_id: str,
        status: VehicleActionStatus,
        target_observed: Callable[[], bool | None],
        *,
        exact_target_is_observable: bool = True,
        observed_message: Callable[[bool | None], str] | None = None,
    ) -> None:
        """Refresh cached facts and publish whether they match a confirmed action."""
        status = status.transition(VehicleActionStage.SYNCING)
        await self._async_set_vehicle_action_status(vehicle_id, status)
        refreshed = await self._async_refresh_cached_after_action()
        observed = target_observed() if refreshed else None
        stage = (
            VehicleActionStage.SYNCED
            if exact_target_is_observable and observed is True
            else VehicleActionStage.UNSYNCHRONIZED
        )
        message = observed_message(observed) if observed_message is not None else None
        await self._async_set_vehicle_action_status(
            vehicle_id,
            status.transition(stage, completed=True, message=message),
        )

    def climate_temperature_range(self, vehicle_id: str) -> tuple[float, ...]:
        """Return the manufacturer-supported native targets for one vehicle."""
        api = self.vehicle_manager.api
        api_temperature_range = getattr(api, "temperature_range", None)
        if api_temperature_range:
            return tuple(float(value) for value in api_temperature_range)
        newer_range = getattr(api, "temperature_range_c_new", None)
        older_range = getattr(api, "temperature_range_c_old", None)
        if newer_range and older_range:
            vehicle_year = getattr(
                self.vehicle_manager.vehicles[vehicle_id], "year", None
            )
            model_year = getattr(api, "temperature_range_model_year", None)
            selected = (
                older_range
                if isinstance(vehicle_year, int)
                and isinstance(model_year, int)
                and vehicle_year < model_year
                else newer_range
            )
            return tuple(float(value) for value in selected)
        return tuple(value * 0.5 for value in range(28, 60))

    def climate_temperature_unit(self, vehicle_id: str) -> UnitOfTemperature | None:
        """Return the trustworthy native unit for one vehicle's climate API."""
        if REGIONS.get(self.vehicle_manager.region) == REGION_CHINA:
            return UnitOfTemperature.CELSIUS
        try:
            return UnitOfTemperature(
                self.vehicle_manager.vehicles[vehicle_id]._air_temperature_unit
            )
        except (TypeError, ValueError):
            return None

    def normalize_climate_temperature(
        self, vehicle_id: str, temperature: float
    ) -> float:
        """Snap display-converted input to a value the vehicle API accepts."""
        supported = self.climate_temperature_range(vehicle_id)
        requested = float(temperature)
        normalized = min(supported, key=lambda value: abs(value - requested))
        if abs(normalized - requested) > 0.1:
            raise HomeAssistantError(
                "Climate temperature must match a supported vehicle setting"
            )
        return normalized

    def _normalized_climate_options(
        self, vehicle_id: str, climate_options: ClimateRequestOptions
    ) -> ClimateRequestOptions:
        """Copy climate options and normalize their native target temperature."""
        request_options = replace(climate_options)
        if request_options.set_temp is not None:
            request_options.set_temp = self.normalize_climate_temperature(
                vehicle_id, request_options.set_temp
            )
        return request_options

    def _climate_temperature_matches(
        self,
        vehicle_id: str,
        requested_temperature: float | None,
        requested_unit: str | None,
    ) -> bool:
        """Compare the observable target in the same native unit as the request."""
        if requested_temperature is None:
            return True
        vehicle = self.vehicle_manager.vehicles[vehicle_id]
        observed_temperature = vehicle.air_temperature
        observed_unit = self.climate_temperature_unit(vehicle_id)
        if (
            observed_temperature is None
            or observed_unit is None
            or requested_unit is None
        ):
            return False
        try:
            normalized_observed = TemperatureConverter.convert(
                observed_temperature,
                UnitOfTemperature(observed_unit),
                UnitOfTemperature(requested_unit),
            )
        except (TypeError, ValueError):
            return False
        return abs(normalized_observed - requested_temperature) <= 0.1

    @staticmethod
    def _climate_target(state: str, temperature: float | None, unit: str | None) -> str:
        """Format a stable human-readable climate target."""
        if temperature is None or unit is None:
            return state
        return f"{state} at {temperature:g} {unit}"

    async def _async_send_action(
        self,
        vehicle_id: str,
        operation: VehicleActionOperation,
        action_fn: Callable[[], Any],
        error_label: str,
        *,
        target: str | None = None,
        target_observed: Callable[[], bool | None] | None = None,
        exact_target_is_observable: bool = True,
        observed_message: Callable[[bool | None], str] | None = None,
    ) -> None:
        """Serialize and execute one public vehicle operation."""
        async with self._async_vehicle_action_gate(vehicle_id, error_label):
            await self._async_execute_action(
                vehicle_id,
                operation,
                action_fn,
                error_label,
                target=target,
                target_observed=target_observed,
                exact_target_is_observable=exact_target_is_observable,
                observed_message=observed_message,
            )

    async def _async_send_window_action(
        self,
        vehicle_id: str,
        operation: VehicleActionOperation,
        options: WindowRequestOptions,
        error_label: str,
    ) -> None:
        """Send one window request with honest boolean observation semantics."""
        target = WindowActionTarget.from_options(options)
        vehicle = self.vehicle_manager.vehicles[vehicle_id]
        await self._async_send_action(
            vehicle_id,
            operation,
            lambda: self.vehicle_manager.set_windows_state(vehicle_id, options),
            error_label,
            target=target.target,
            target_observed=lambda: target.reported_state_matches(vehicle),
            exact_target_is_observable=target.exact_target_is_observable,
            observed_message=target.lifecycle_message,
        )

    async def async_lock_vehicle(self, vehicle_id: str):
        await self._async_send_action(
            vehicle_id,
            VehicleActionOperation.LOCK,
            lambda: self.vehicle_manager.lock(vehicle_id),
            "lock vehicle",
            target="locked",
            target_observed=lambda: (
                self.vehicle_manager.vehicles[vehicle_id].is_locked is True
            ),
        )

    async def async_unlock_vehicle(self, vehicle_id: str):
        await self._async_send_action(
            vehicle_id,
            VehicleActionOperation.UNLOCK,
            lambda: self.vehicle_manager.unlock(vehicle_id),
            "unlock vehicle",
            target="unlocked",
            target_observed=lambda: (
                self.vehicle_manager.vehicles[vehicle_id].is_locked is False
            ),
        )

    async def async_open_charge_port(self, vehicle_id: str):
        await self._async_send_action(
            vehicle_id,
            VehicleActionOperation.OPEN_CHARGE_PORT,
            lambda: self.vehicle_manager.open_charge_port(vehicle_id),
            "open charge port",
        )

    async def async_close_charge_port(self, vehicle_id: str):
        await self._async_send_action(
            vehicle_id,
            VehicleActionOperation.CLOSE_CHARGE_PORT,
            lambda: self.vehicle_manager.close_charge_port(vehicle_id),
            "close charge port",
        )

    async def async_start_climate_default(self, vehicle_id: str):
        """Start climate with default options (API fills sensible defaults)."""
        await self.async_start_climate(vehicle_id, ClimateRequestOptions())

    async def async_start_climate(
        self, vehicle_id: str, climate_options: ClimateRequestOptions
    ):
        request_options = self._normalized_climate_options(vehicle_id, climate_options)
        requested_temperature = request_options.set_temp
        requested_unit = self.climate_temperature_unit(vehicle_id)
        await self._async_send_action(
            vehicle_id,
            VehicleActionOperation.START_CLIMATE,
            lambda: self.vehicle_manager.start_climate(vehicle_id, request_options),
            "start climate",
            target=self._climate_target("on", requested_temperature, requested_unit),
            target_observed=lambda: (
                self.vehicle_manager.vehicles[vehicle_id].air_control_is_on is True
                and self._climate_temperature_matches(
                    vehicle_id, requested_temperature, requested_unit
                )
            ),
        )

    async def async_stop_climate(self, vehicle_id: str):
        await self._async_send_action(
            vehicle_id,
            VehicleActionOperation.STOP_CLIMATE,
            lambda: self.vehicle_manager.stop_climate(vehicle_id),
            "stop climate",
            target="off",
            target_observed=lambda: (
                self.vehicle_manager.vehicles[vehicle_id].air_control_is_on is False
            ),
        )

    async def async_set_climate_temperature(
        self, vehicle_id: str, climate_options: ClimateRequestOptions
    ) -> None:
        """Restart active climate as one serialized, user-visible operation."""
        request_options = self._normalized_climate_options(vehicle_id, climate_options)
        temperature = request_options.set_temp
        requested_unit = self.climate_temperature_unit(vehicle_id)
        target = self._climate_target("on", temperature, requested_unit)
        error_label = "set climate temperature"
        async with self._async_vehicle_action_gate(vehicle_id, error_label):
            status = VehicleActionStatus.sending(
                VehicleActionOperation.SET_CLIMATE_TEMPERATURE, target
            )
            await self._async_set_vehicle_action_status(vehicle_id, status)
            status, confirmed = await self._async_execute_action_leg(
                vehicle_id,
                status,
                lambda: self.vehicle_manager.stop_climate(vehicle_id),
                "stop climate for temperature update",
                confirmation_completes=False,
            )
            if not confirmed:
                return
            await asyncio.sleep(5.0)
            status = status.transition(
                VehicleActionStage.SENDING,
                message="Sending the updated climate temperature.",
            )
            await self._async_set_vehicle_action_status(vehicle_id, status)
            status, confirmed = await self._async_execute_action_leg(
                vehicle_id,
                status,
                lambda: self.vehicle_manager.start_climate(vehicle_id, request_options),
                error_label,
                confirmation_completes=False,
            )
            if confirmed:
                await self._async_sync_observed_action(
                    vehicle_id,
                    status,
                    lambda: (
                        self.vehicle_manager.vehicles[vehicle_id].air_control_is_on
                        is True
                        and self._climate_temperature_matches(
                            vehicle_id, temperature, requested_unit
                        )
                    ),
                )

    async def async_start_charge(self, vehicle_id: str):
        await self._async_send_action(
            vehicle_id,
            VehicleActionOperation.START_CHARGE,
            lambda: self.vehicle_manager.start_charge(vehicle_id),
            "start charge",
        )

    async def async_stop_charge(self, vehicle_id: str):
        await self._async_send_action(
            vehicle_id,
            VehicleActionOperation.STOP_CHARGE,
            lambda: self.vehicle_manager.stop_charge(vehicle_id),
            "stop charge",
        )

    async def async_set_charge_limits(self, vehicle_id: str, ac: int, dc: int):
        await self._async_send_action(
            vehicle_id,
            VehicleActionOperation.SET_CHARGE_LIMITS,
            lambda: self.vehicle_manager.set_charge_limits(vehicle_id, ac, dc),
            "set charge limits",
        )

    async def async_set_charging_current(self, vehicle_id: str, level: int):
        await self._async_send_action(
            vehicle_id,
            VehicleActionOperation.SET_CHARGING_CURRENT,
            lambda: self.vehicle_manager.set_charging_current(vehicle_id, level),
            "set charging current",
        )

    async def async_schedule_charging_and_climate(
        self, vehicle_id: str, schedule_options: ScheduleChargingClimateRequestOptions
    ):
        await self._async_send_action(
            vehicle_id,
            VehicleActionOperation.SCHEDULE_CHARGING_AND_CLIMATE,
            lambda: self.vehicle_manager.schedule_charging_and_climate(
                vehicle_id, schedule_options
            ),
            "schedule charging and climate",
        )

    def _build_schedule_options_from_vehicle(
        self, vehicle: Vehicle
    ) -> ScheduleChargingClimateRequestOptions:
        """Build schedule options from current vehicle state for partial updates."""
        return ScheduleChargingClimateRequestOptions(
            first_departure=ScheduleChargingClimateRequestOptions.DepartureOptions(
                enabled=vehicle.ev_first_departure_enabled or False,
                days=vehicle.ev_first_departure_days or [0],
                time=vehicle.ev_first_departure_time or dt.time(),
            ),
            second_departure=ScheduleChargingClimateRequestOptions.DepartureOptions(
                enabled=vehicle.ev_second_departure_enabled or False,
                days=vehicle.ev_second_departure_days or [0],
                time=vehicle.ev_second_departure_time or dt.time(),
            ),
            charging_enabled=vehicle.ev_schedule_charge_enabled or False,
            off_peak_start_time=vehicle.ev_off_peak_start_time or dt.time(),
            off_peak_end_time=vehicle.ev_off_peak_end_time or dt.time(),
            off_peak_charge_only_enabled=vehicle.ev_off_peak_charge_only_enabled
            or False,
            climate_enabled=vehicle.ev_first_departure_climate_enabled or False,
            temperature=vehicle.ev_first_departure_climate_temperature or 21.0,
            temperature_unit=vehicle._ev_first_departure_climate_temperature_unit or 0,
            defrost=vehicle.ev_first_departure_climate_defrost or False,
        )

    async def async_set_schedule_charge_enabled(self, vehicle_id: str, enabled: bool):
        """Toggle scheduled charging on/off."""
        vehicle = self.vehicle_manager.vehicles[vehicle_id]
        options = self._build_schedule_options_from_vehicle(vehicle)
        options.charging_enabled = enabled
        await self.async_schedule_charging_and_climate(vehicle_id, options)

    async def async_set_off_peak_charge_only_enabled(
        self, vehicle_id: str, enabled: bool
    ):
        """Toggle off-peak charge only on/off."""
        vehicle = self.vehicle_manager.vehicles[vehicle_id]
        options = self._build_schedule_options_from_vehicle(vehicle)
        options.off_peak_charge_only_enabled = enabled
        await self.async_schedule_charging_and_climate(vehicle_id, options)

    async def async_set_departure_enabled(
        self, vehicle_id: str, departure_num: int, enabled: bool
    ):
        """Toggle a departure schedule on/off."""
        vehicle = self.vehicle_manager.vehicles[vehicle_id]
        options = self._build_schedule_options_from_vehicle(vehicle)
        if departure_num == 1:
            options.first_departure.enabled = enabled
        else:
            options.second_departure.enabled = enabled
        # reservFlag (charging_enabled) must be 1 for departure slots to take
        # effect. If the vehicle doesn't expose ev_schedule_charge_enabled
        # (None), the builder defaults it to False, causing the API to accept
        # the request but ignore per-slot reservChargeSet.
        if enabled and not options.charging_enabled:
            options.charging_enabled = True
        await self.async_schedule_charging_and_climate(vehicle_id, options)

    async def async_set_departure_climate_enabled(
        self, vehicle_id: str, departure_num: int, enabled: bool
    ):
        """Toggle departure climate on/off."""
        vehicle = self.vehicle_manager.vehicles[vehicle_id]
        options = self._build_schedule_options_from_vehicle(vehicle)
        options.climate_enabled = enabled
        await self.async_schedule_charging_and_climate(vehicle_id, options)

    async def async_set_departure_defrost(
        self, vehicle_id: str, departure_num: int, enabled: bool
    ):
        """Toggle departure defrost on/off."""
        vehicle = self.vehicle_manager.vehicles[vehicle_id]
        options = self._build_schedule_options_from_vehicle(vehicle)
        options.defrost = enabled
        await self.async_schedule_charging_and_climate(vehicle_id, options)

    async def async_start_hazard_lights(self, vehicle_id: str):
        await self._async_send_action(
            vehicle_id,
            VehicleActionOperation.START_HAZARD_LIGHTS,
            lambda: self.vehicle_manager.start_hazard_lights(vehicle_id),
            "start hazard lights",
        )

    async def async_start_hazard_lights_and_horn(self, vehicle_id: str):
        await self._async_send_action(
            vehicle_id,
            VehicleActionOperation.START_HAZARD_LIGHTS_AND_HORN,
            lambda: self.vehicle_manager.start_hazard_lights_and_horn(vehicle_id),
            "start hazard lights and horn",
        )

    async def async_start_valet_mode(self, vehicle_id: str):
        await self._async_send_action(
            vehicle_id,
            VehicleActionOperation.START_VALET_MODE,
            lambda: self.vehicle_manager.start_valet_mode(vehicle_id),
            "start valet mode",
        )

    async def async_stop_valet_mode(self, vehicle_id: str):
        await self._async_send_action(
            vehicle_id,
            VehicleActionOperation.STOP_VALET_MODE,
            lambda: self.vehicle_manager.stop_valet_mode(vehicle_id),
            "stop valet mode",
        )

    async def async_set_v2l_limit(self, vehicle_id: str, limit: int):
        await self._async_send_action(
            vehicle_id,
            VehicleActionOperation.SET_V2L_LIMIT,
            lambda: self.vehicle_manager.set_vehicle_to_load_discharge_limit(
                vehicle_id, limit
            ),
            "set V2L limit",
        )

    async def async_set_windows(
        self, vehicle_id: str, windowOptions: WindowRequestOptions
    ):
        await self._async_send_window_action(
            vehicle_id,
            VehicleActionOperation.SET_WINDOWS,
            windowOptions,
            "set windows",
        )

    async def async_set_navigation(self, vehicle_id: str, poi_list: list[POIInfo]):
        await self._async_send_action(
            vehicle_id,
            VehicleActionOperation.SET_NAVIGATION,
            lambda: self.vehicle_manager.set_navigation(vehicle_id, poi_list),
            "set navigation",
        )

    async def async_open_all_windows(self, vehicle_id: str):
        options = WindowRequestOptions(
            front_left=WINDOW_STATE.OPEN,
            front_right=WINDOW_STATE.OPEN,
            back_left=WINDOW_STATE.OPEN,
            back_right=WINDOW_STATE.OPEN,
        )
        await self._async_send_window_action(
            vehicle_id,
            VehicleActionOperation.OPEN_ALL_WINDOWS,
            options,
            "open all windows",
        )

    async def async_close_all_windows(self, vehicle_id: str):
        options = WindowRequestOptions(
            front_left=WINDOW_STATE.CLOSED,
            front_right=WINDOW_STATE.CLOSED,
            back_left=WINDOW_STATE.CLOSED,
            back_right=WINDOW_STATE.CLOSED,
        )
        await self._async_send_window_action(
            vehicle_id,
            VehicleActionOperation.CLOSE_ALL_WINDOWS,
            options,
            "close all windows",
        )

    async def async_vent_all_windows(self, vehicle_id: str):
        options = WindowRequestOptions(
            front_left=WINDOW_STATE.VENTILATION,
            front_right=WINDOW_STATE.VENTILATION,
            back_left=WINDOW_STATE.VENTILATION,
            back_right=WINDOW_STATE.VENTILATION,
        )
        await self._async_send_window_action(
            vehicle_id,
            VehicleActionOperation.VENT_ALL_WINDOWS,
            options,
            "vent all windows",
        )

    async def _async_save_token(self):
        """Persist the latest token into the config entry."""
        new_token = self.vehicle_manager.token.to_dict()
        # Only update if token actually changed
        if new_token and new_token != self.config_entry.data.get(CONF_TOKEN):
            updated_data = {**self.config_entry.data, CONF_TOKEN: new_token}
            self.hass.config_entries.async_update_entry(
                self.config_entry, data=updated_data
            )
