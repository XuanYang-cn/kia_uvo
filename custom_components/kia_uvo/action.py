"""Public vehicle action lifecycle model."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any


class VehicleActionStage(StrEnum):
    """Stable states exposed by the action-status entity."""

    IDLE = "idle"
    SENDING = "sending"
    ACCEPTED = "accepted"
    WAITING_FOR_VEHICLE = "waiting_for_vehicle"
    VEHICLE_CONFIRMED = "vehicle_confirmed"
    SYNCING = "syncing"
    SYNCED = "synced"
    REJECTED = "rejected"
    TIMEOUT = "timeout"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


_STAGE_MESSAGES = {
    VehicleActionStage.IDLE: "No vehicle operation has been recorded.",
    VehicleActionStage.SENDING: "Sending vehicle operation.",
    VehicleActionStage.ACCEPTED: "Cloud accepted the vehicle operation.",
    VehicleActionStage.WAITING_FOR_VEHICLE: (
        "Waiting for the vehicle to confirm the operation."
    ),
    VehicleActionStage.VEHICLE_CONFIRMED: "Vehicle confirmed the operation.",
    VehicleActionStage.SYNCING: "Synchronizing the observed vehicle state.",
    VehicleActionStage.SYNCED: "Vehicle state is synchronized.",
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
    operation: str | None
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
    def sending(cls, operation: str, target: str | None) -> VehicleActionStatus:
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
                datetime.now(timezone.utc).isoformat()
                if completed
                else self.completed_at
            ),
            target=self.target,
            message=message or _STAGE_MESSAGES[stage],
        )

    def as_attributes(self) -> dict[str, Any]:
        """Return the stable Home Assistant state attributes."""
        return {
            "operation": self.operation,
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
        operation = data.get("operation")
        started_at = data.get("started_at")
        completed_at = data.get("completed_at")
        target = data.get("target")
        message = data.get("message")
        if not isinstance(message, str):
            return None
        if any(
            value is not None and not isinstance(value, str)
            for value in (operation, started_at, completed_at, target)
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
