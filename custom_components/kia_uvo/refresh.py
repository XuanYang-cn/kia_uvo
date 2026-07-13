"""Truthful cloud-cache and manual force-refresh policy."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TypeGuard

from hyundai_kia_connect_api import Vehicle
from hyundai_kia_connect_api.KiaUvoApiCN import KiaUvoApiCN


class ForceRefreshEligibilityReason(StrEnum):
    """Stable reasons exposed by the manual force-refresh control."""

    ELIGIBLE = "eligible"
    VEHICLE_DATA_TIME_UNKNOWN = "vehicle_data_time_unknown"
    VEHICLE_DATA_TIME_IN_FUTURE = "vehicle_data_time_in_future"
    VEHICLE_DATA_FRESH = "vehicle_data_fresh"
    QUIET_HOURS = "quiet_hours"
    CN_CCS2_FORCE_REFRESH_UNVERIFIED = "cn_ccs2_force_refresh_unverified"


@dataclass(frozen=True, slots=True)
class ForceRefreshEligibility:
    """Typed public result of evaluating manual force-refresh policy."""

    supported: bool
    eligible: bool
    reason: ForceRefreshEligibilityReason
    minimum_vehicle_data_age_minutes: int
    eligible_at: datetime | None
    quiet_hours_start: int
    quiet_hours_finish: int

    def as_attributes(self) -> dict[str, object]:
        """Serialize the exact stable Home Assistant button attributes."""
        return {
            "supported": self.supported,
            "eligible": self.eligible,
            "eligibility_reason": self.reason.value,
            "minimum_vehicle_data_age_minutes": (self.minimum_vehicle_data_age_minutes),
            "eligible_at": (
                self.eligible_at.isoformat() if self.eligible_at is not None else None
            ),
            "quiet_hours_start": self.quiet_hours_start,
            "quiet_hours_finish": self.quiet_hours_finish,
        }


@dataclass(frozen=True, slots=True)
class ForceRefreshPolicy:
    """Evaluate support and manual eligibility behind one small interface."""

    minimum_vehicle_data_age: timedelta
    quiet_hours_start: int
    quiet_hours_finish: int

    def evaluate(
        self,
        *,
        api: object,
        vehicle: Vehicle,
        observed_at: object,
    ) -> ForceRefreshEligibility:
        """Return one fail-closed policy result for a vehicle observation."""
        minimum_age_minutes = int(self.minimum_vehicle_data_age.total_seconds() // 60)
        if isinstance(api, KiaUvoApiCN) and vehicle.ccu_ccs2_protocol_support != 0:
            return self._result(
                supported=False,
                eligible=False,
                reason=(ForceRefreshEligibilityReason.CN_CCS2_FORCE_REFRESH_UNVERIFIED),
                eligible_at=None,
                minimum_age_minutes=minimum_age_minutes,
            )

        vehicle_data_at = vehicle.last_updated_at
        if not (
            _is_aware_datetime(vehicle_data_at) and _is_aware_datetime(observed_at)
        ):
            return self._result(
                supported=True,
                eligible=False,
                reason=ForceRefreshEligibilityReason.VEHICLE_DATA_TIME_UNKNOWN,
                eligible_at=None,
                minimum_age_minutes=minimum_age_minutes,
            )

        eligible_at = vehicle_data_at + self.minimum_vehicle_data_age
        if vehicle_data_at > observed_at:
            reason = ForceRefreshEligibilityReason.VEHICLE_DATA_TIME_IN_FUTURE
        elif observed_at <= eligible_at:
            reason = ForceRefreshEligibilityReason.VEHICLE_DATA_FRESH
        elif self._is_quiet_hour(observed_at.hour):
            reason = ForceRefreshEligibilityReason.QUIET_HOURS
        else:
            reason = ForceRefreshEligibilityReason.ELIGIBLE

        return self._result(
            supported=True,
            eligible=reason is ForceRefreshEligibilityReason.ELIGIBLE,
            reason=reason,
            eligible_at=eligible_at,
            minimum_age_minutes=minimum_age_minutes,
        )

    def _result(
        self,
        *,
        supported: bool,
        eligible: bool,
        reason: ForceRefreshEligibilityReason,
        eligible_at: datetime | None,
        minimum_age_minutes: int,
    ) -> ForceRefreshEligibility:
        """Build one result with the policy's stable public configuration."""
        return ForceRefreshEligibility(
            supported=supported,
            eligible=eligible,
            reason=reason,
            minimum_vehicle_data_age_minutes=minimum_age_minutes,
            eligible_at=eligible_at,
            quiet_hours_start=self.quiet_hours_start,
            quiet_hours_finish=self.quiet_hours_finish,
        )

    def _is_quiet_hour(self, hour: int) -> bool:
        """Return whether the local hour is inside the configured quiet period."""
        if self.quiet_hours_start == self.quiet_hours_finish:
            return False
        if self.quiet_hours_start < self.quiet_hours_finish:
            return self.quiet_hours_start <= hour < self.quiet_hours_finish
        return hour >= self.quiet_hours_start or hour < self.quiet_hours_finish


def timestamp_advanced_during_operation(
    *, before: object, after: object, observed_at: object
) -> bool:
    """Return whether an operation observed a trustworthy timestamp advance."""
    return (
        _is_aware_datetime(before)
        and _is_aware_datetime(after)
        and _is_aware_datetime(observed_at)
        and before < after <= observed_at
    )


def _is_aware_datetime(value: object) -> TypeGuard[datetime]:
    """Return whether a value is an offset-aware datetime."""
    return isinstance(value, datetime) and value.utcoffset() is not None
