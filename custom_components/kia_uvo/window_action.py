"""Truthful public targets and observations for vehicle window actions."""

from __future__ import annotations

from dataclasses import dataclass

from hyundai_kia_connect_api import Vehicle, WindowRequestOptions
from hyundai_kia_connect_api.const import WINDOW_STATE


@dataclass(frozen=True, slots=True)
class WindowPosition:
    """Map one vendor request field to one stable public window name."""

    request_attribute: str
    observation_attribute: str
    public_name: str


WINDOW_POSITIONS = (
    WindowPosition(
        request_attribute="front_left",
        observation_attribute="front_left_window_is_open",
        public_name="front-left",
    ),
    WindowPosition(
        request_attribute="front_right",
        observation_attribute="front_right_window_is_open",
        public_name="front-right",
    ),
    WindowPosition(
        request_attribute="back_left",
        observation_attribute="back_left_window_is_open",
        public_name="rear-left",
    ),
    WindowPosition(
        request_attribute="back_right",
        observation_attribute="back_right_window_is_open",
        public_name="rear-right",
    ),
)

_PUBLIC_STATES = {
    WINDOW_STATE.CLOSED: "closed",
    WINDOW_STATE.OPEN: "open",
    WINDOW_STATE.VENTILATION: "vent",
}
_OPENING_CAVEAT = (
    "verification uses reported-open/non-closed telemetry; exact opening amount "
    "is unavailable"
)


@dataclass(frozen=True, slots=True)
class RequestedWindow:
    """One requested vendor state with its observable boolean telemetry."""

    position: WindowPosition
    state: WINDOW_STATE

    @property
    def expected_is_open(self) -> bool:
        return self.state is not WINDOW_STATE.CLOSED


@dataclass(frozen=True, slots=True)
class WindowActionTarget:
    """Describe and verify only the windows included in one request."""

    requested_windows: tuple[RequestedWindow, ...]

    @classmethod
    def from_options(cls, options: WindowRequestOptions) -> WindowActionTarget:
        """Build a public target from non-null vendor request fields."""
        requested = []
        for position in WINDOW_POSITIONS:
            raw_state = getattr(options, position.request_attribute)
            if raw_state is None:
                continue
            state = (
                raw_state
                if isinstance(raw_state, WINDOW_STATE)
                else WINDOW_STATE(int(raw_state))
            )
            requested.append(RequestedWindow(position, state))
        return cls(tuple(requested))

    @property
    def target(self) -> str:
        """Return a stable readable target without vendor payload details."""
        target = "; ".join(
            f"{requested.position.public_name} {_PUBLIC_STATES[requested.state]}"
            for requested in self.requested_windows
        )
        if self.has_non_closed_target:
            return f"{target} ({_OPENING_CAVEAT})"
        return target

    @property
    def has_non_closed_target(self) -> bool:
        return any(
            requested.state is not WINDOW_STATE.CLOSED
            for requested in self.requested_windows
        )

    @property
    def exact_target_is_observable(self) -> bool:
        """Only closed has an exact representation in boolean telemetry."""
        return bool(self.requested_windows) and not self.has_non_closed_target

    def reported_state_matches(self, vehicle: Vehicle) -> bool:
        """Return whether requested windows exactly match their boolean states."""
        return bool(self.requested_windows) and all(
            getattr(
                vehicle,
                requested.position.observation_attribute,
                None,
            )
            is requested.expected_is_open
            for requested in self.requested_windows
        )

    def lifecycle_message(self, reported_match: bool | None) -> str:
        """Explain the strongest fact that cached boolean telemetry supports."""
        if not self.has_non_closed_target:
            if reported_match is True:
                return "Requested windows are reported closed."
            return (
                "Vehicle confirmed the operation, but not all requested windows are "
                "reported closed."
            )
        if reported_match is True:
            return (
                "Vehicle reports the requested windows open/non-closed, but the exact "
                "opening amount cannot be observed."
            )
        return (
            "Vehicle does not report all requested windows open/non-closed; the exact "
            "opening amount cannot be observed."
        )
