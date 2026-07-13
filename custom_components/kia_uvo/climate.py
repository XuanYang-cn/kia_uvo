"""Climate entities for Hyundai / Kia Connect integration."""

from __future__ import annotations

import logging

from hyundai_kia_connect_api import ClimateRequestOptions, Vehicle

from homeassistant.components.climate import ClimateEntity, ClimateEntityDescription
from homeassistant.components.climate.const import (
    ATTR_HVAC_MODE,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import HyundaiKiaConnectDataUpdateCoordinator
from .entity import HyundaiKiaConnectEntity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up climate platform."""
    coordinator = hass.data[DOMAIN][config_entry.unique_id]
    entities = []
    for vehicle in coordinator.vehicle_manager.vehicles.values():
        if vehicle.air_control_is_on is not None:
            entities.append(HyundaiKiaCarClimateControlSwitch(coordinator, vehicle))
    async_add_entities(entities, True)


PARALLEL_UPDATES = 1


class HyundaiKiaCarClimateControlSwitch(HyundaiKiaConnectEntity, ClimateEntity):
    """Hyundai / Kia Connect Car Climate Control."""

    vehicle: Vehicle

    # The python lib climate request is also treated as
    # internal target state that can be sent to the car
    climate_config: ClimateRequestOptions

    # TODO: if possible in Climate, add possibility to set those
    # as well. Are there maybe additional properties?
    heat_status_int_to_str: dict[int | None, str | None] = {
        None: None,
        0: "Off",
        1: "Steering Wheel and Rear Window",
        2: "Rear Window",
        3: "Steering Wheel",
    }
    heat_status_str_to_int = {v: k for [k, v] in heat_status_int_to_str.items()}

    def get_internal_heat_int_for_climate_request(self):
        if (
            self.vehicle.steering_wheel_heater_is_on
            and self.vehicle.back_window_heater_is_on
        ):
            return 1
        elif self.vehicle.back_window_heater_is_on:
            return 2
        elif self.vehicle.steering_wheel_heater_is_on:
            return 3
        else:
            return 0

    def __init__(
        self,
        coordinator: HyundaiKiaConnectDataUpdateCoordinator,
        vehicle: Vehicle,
    ) -> None:
        """Initialize the Climate Control."""
        super().__init__(coordinator, vehicle)
        self.entity_description = ClimateEntityDescription(
            key="climate_control",
            translation_key="climate_control",
            icon="mdi:air-conditioner",
        )
        self._attr_unique_id = f"{DOMAIN}_{vehicle.id}_climate_control"
        api_temperature_range = getattr(
            coordinator.vehicle_manager.api, "temperature_range", None
        )
        self._temperature_range = tuple(
            float(value)
            for value in api_temperature_range
            or (value * 0.5 for value in range(28, 60))
        )

        # set the Climate Request to the current actual state of the car
        self.climate_config = ClimateRequestOptions(
            set_temp=self.vehicle.air_temperature,
            climate=self.vehicle.air_control_is_on,
            heating=self.get_internal_heat_int_for_climate_request(),
            defrost=self.vehicle.defrost_is_on,
        )

    @property
    def temperature_unit(self) -> str:
        """Get the Cars Climate Control Temperature Unit."""
        return self._vehicle_temperature_unit() or UnitOfTemperature.CELSIUS

    def _vehicle_temperature_unit(self) -> UnitOfTemperature | None:
        """Return a recognized manufacturer temperature unit, if available."""
        try:
            return UnitOfTemperature(self.vehicle._air_temperature_unit)
        except (TypeError, ValueError):
            return None

    @property
    def available(self) -> bool:
        """Fail closed when the manufacturer temperature unit is not usable."""
        return super().available and self._vehicle_temperature_unit() is not None

    @property
    def current_temperature(self) -> float | None:
        """Get the current in-car temperature."""
        return self.vehicle.air_temperature

    @property
    def target_temperature(self) -> float | None:
        """Get the desired in-car target temperature."""
        # TODO: use Coordinator data, not internal state
        return self.climate_config.set_temp

    @property
    def target_temperature_step(self) -> float | None:
        """Get the step size for adjusting the in-car target temperature."""
        if len(self._temperature_range) < 2:
            return None
        return min(
            later - earlier
            for earlier, later in zip(
                self._temperature_range, self._temperature_range[1:]
            )
            if later > earlier
        )

    # TODO: unknown
    @property
    def min_temp(self) -> float:
        """Get the minimum settable temperature."""
        return min(self._temperature_range)

    # TODO: unknown
    @property
    def max_temp(self) -> float:
        """Get the maximum settable temperature."""
        return max(self._temperature_range)

    @property
    def hvac_mode(self) -> str:
        """Get the configured climate control operation mode."""

        if not self.vehicle.air_control_is_on:
            return HVACMode.OFF

        return HVACMode.HEAT_COOL

    @property
    def hvac_action(self) -> str | None:
        # TODO: use Coordinator data, not internal state
        """
        Get what the in-car climate control is currently doing.

        Computed value based on current and desired temp and configured operation mode.
        """
        if not self.vehicle.air_control_is_on:
            return HVACAction.OFF

        # if temp is lower than target, it HEATs
        if (
            self.current_temperature is not None
            and self.climate_config.set_temp is not None
        ):
            if self.current_temperature < self.climate_config.set_temp:
                return HVACAction.HEATING

            # if temp is higher than target, it COOLs
            if self.current_temperature > self.climate_config.set_temp:
                return HVACAction.COOLING

            # target temp reached
            if self.current_temperature == self.climate_config.set_temp:
                return HVACAction.IDLE

        # should not happen, fallback
        return HVACAction.OFF

    @property
    def hvac_modes(self) -> list[str]:
        """Supported in-car climate control modes."""
        return [
            HVACMode.OFF,
            HVACMode.HEAT_COOL,
        ]

    @property
    def supported_features(self) -> int:
        """Supported in-car climate control features."""
        return ClimateEntityFeature.TARGET_TEMPERATURE

    async def async_set_hvac_mode(self, hvac_mode):
        """Set the operation mode of the in-car climate control."""

        if hvac_mode == HVACMode.OFF:
            await self.coordinator.async_stop_climate(self.vehicle.id)
        else:
            self.climate_config.climate = True
            await self.coordinator.async_start_climate(
                self.vehicle.id, self.climate_config
            )
        self.async_write_ha_state()

    async def async_set_temperature(self, **kwargs):
        """Set the target, optionally starting climate in the same public call."""
        old_temp = self.climate_config.set_temp
        requested_temp = kwargs.get(ATTR_TEMPERATURE)
        if requested_temp is not None:
            self.climate_config.set_temp = (
                self.coordinator.normalize_climate_temperature(requested_temp)
            )
        requested_mode = kwargs.get(ATTR_HVAC_MODE)
        climate_was_on = self.vehicle.air_control_is_on is True

        if requested_mode == HVACMode.OFF:
            if climate_was_on:
                await self.coordinator.async_stop_climate(self.vehicle.id)
        elif requested_mode is not None and not climate_was_on:
            self.climate_config.climate = True
            await self.coordinator.async_start_climate(
                self.vehicle.id, self.climate_config
            )
        elif climate_was_on and old_temp != self.climate_config.set_temp:
            # The vehicle only accepts a changed temperature after a restart.
            # The coordinator keeps stop/wait/start under one gate and lifecycle.
            await self.coordinator.async_set_climate_temperature(
                self.vehicle.id, self.climate_config
            )
        self.async_write_ha_state()
