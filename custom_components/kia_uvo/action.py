"""Public vehicle action lifecycle model."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any


class VehicleActionOperation(StrEnum):
    """Stable user-visible vehicle operations."""

    CHECK_CLOUD_CACHE = "check_cloud_cache"
    FORCE_REFRESH = "force_refresh"
    LOCK = "lock"
    UNLOCK = "unlock"
    OPEN_CHARGE_PORT = "open_charge_port"
    CLOSE_CHARGE_PORT = "close_charge_port"
    START_CLIMATE = "start_climate"
    STOP_CLIMATE = "stop_climate"
    SET_CLIMATE_TEMPERATURE = "set_climate_temperature"
    START_CHARGE = "start_charge"
    STOP_CHARGE = "stop_charge"
    SET_CHARGE_LIMITS = "set_charge_limits"
    SET_CHARGING_CURRENT = "set_charging_current"
    SCHEDULE_CHARGING_AND_CLIMATE = "schedule_charging_and_climate"
    START_HAZARD_LIGHTS = "start_hazard_lights"
    START_HAZARD_LIGHTS_AND_HORN = "start_hazard_lights_and_horn"
    START_VALET_MODE = "start_valet_mode"
    STOP_VALET_MODE = "stop_valet_mode"
    SET_V2L_LIMIT = "set_v2l_limit"
    SET_WINDOWS = "set_windows"
    SET_NAVIGATION = "set_navigation"
    OPEN_ALL_WINDOWS = "open_all_windows"
    CLOSE_ALL_WINDOWS = "close_all_windows"
    VENT_ALL_WINDOWS = "vent_all_windows"


class VehicleActionStage(StrEnum):
    """Stable states exposed by the action-status entity."""

    IDLE = "idle"
    SENDING = "sending"
    COMPLETED = "completed"
    ACCEPTED = "accepted"
    WAITING_FOR_VEHICLE = "waiting_for_vehicle"
    VEHICLE_CONFIRMED = "vehicle_confirmed"
    SYNCING = "syncing"
    SYNCED = "synced"
    UNSYNCHRONIZED = "unsynchronized"
    REJECTED = "rejected"
    TIMEOUT = "timeout"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


_STAGE_MESSAGES = {
    VehicleActionStage.IDLE: "No vehicle operation has been recorded.",
    VehicleActionStage.SENDING: "Sending vehicle operation.",
    VehicleActionStage.COMPLETED: "Operation completed.",
    VehicleActionStage.ACCEPTED: "Cloud accepted the vehicle operation.",
    VehicleActionStage.WAITING_FOR_VEHICLE: (
        "Waiting for the vehicle to confirm the operation."
    ),
    VehicleActionStage.VEHICLE_CONFIRMED: "Vehicle confirmed the operation.",
    VehicleActionStage.SYNCING: "Synchronizing the observed vehicle state.",
    VehicleActionStage.SYNCED: "Vehicle state is synchronized.",
    VehicleActionStage.UNSYNCHRONIZED: (
        "Vehicle confirmed the operation, but the observed state has not synchronized."
    ),
    VehicleActionStage.REJECTED: "Vehicle rejected the operation.",
    VehicleActionStage.TIMEOUT: "Vehicle confirmation timed out.",
    VehicleActionStage.FAILED: "Vehicle operation could not be sent.",
    VehicleActionStage.INTERRUPTED: (
        "Vehicle feedback was interrupted; check the vehicle's actual state."
    ),
}

IN_PROGRESS_STAGES = frozenset(
    {
        VehicleActionStage.SENDING,
        VehicleActionStage.ACCEPTED,
        VehicleActionStage.WAITING_FOR_VEHICLE,
        VehicleActionStage.SYNCING,
    }
)


@dataclass(frozen=True, slots=True)
class VehicleActionStatus:
    """User-visible state for the most recent vehicle operation."""

    stage: VehicleActionStage
    operation: VehicleActionOperation | None
    started_at: str | None
    completed_at: str | None
    target: str | None
    message: str

    @classmethod
    def idle(cls) -> VehicleActionStatus:
        """Return the initial state before any vehicle operation."""
        return cls(
            stage=VehicleActionStage.IDLE,
            operation=None,
            started_at=None,
            completed_at=None,
            target=None,
            message="No vehicle operation has been recorded.",
        )

    @classmethod
    def sending(
        cls, operation: VehicleActionOperation, target: str | None
    ) -> VehicleActionStatus:
        """Start a new vehicle operation."""
        return cls(
            stage=VehicleActionStage.SENDING,
            operation=operation,
            started_at=datetime.now(timezone.utc).isoformat(),
            completed_at=None,
            target=target,
            message=_STAGE_MESSAGES[VehicleActionStage.SENDING],
        )

    def transition(
        self,
        stage: VehicleActionStage,
        *,
        completed: bool = False,
        message: str | None = None,
    ) -> VehicleActionStatus:
        """Advance the same operation to another public stage."""
        return VehicleActionStatus(
            stage=stage,
            operation=self.operation,
            started_at=self.started_at,
            completed_at=(
                datetime.now(timezone.utc).isoformat() if completed else None
            ),
            target=self.target,
            message=message or _STAGE_MESSAGES[stage],
        )

    @property
    def is_in_progress(self) -> bool:
        """Return whether a restart or cancellation must interrupt this status."""
        return self.stage in IN_PROGRESS_STAGES or (
            self.stage is VehicleActionStage.VEHICLE_CONFIRMED
            and self.completed_at is None
        )

    def as_attributes(self) -> dict[str, Any]:
        """Return the stable Home Assistant state attributes."""
        return {
            "operation": self.operation.value if self.operation is not None else None,
            "stage": self.stage.value,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "target": self.target,
            "message": self.message,
        }

    @classmethod
    def from_storage(cls, data: object) -> VehicleActionStatus | None:
        """Restore one sanitized lifecycle record from Home Assistant storage."""
        if not isinstance(data, dict):
            return None
        try:
            stage = VehicleActionStage(data["stage"])
        except (KeyError, TypeError, ValueError):
            return None
        operation_value = data.get("operation")
        try:
            operation = (
                VehicleActionOperation(operation_value)
                if operation_value is not None
                else None
            )
        except (TypeError, ValueError):
            return None
        started_at = data.get("started_at")
        completed_at = data.get("completed_at")
        target = data.get("target")
        message = data.get("message")
        if not isinstance(message, str):
            return None
        if any(
            value is not None and not isinstance(value, str)
            for value in (started_at, completed_at, target)
        ):
            return None
        return cls(
            stage=stage,
            operation=operation,
            started_at=started_at,
            completed_at=completed_at,
            target=target,
            message=message,
        )
