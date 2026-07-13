"""Compatibility for the pinned China window-control transport."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from hyundai_kia_connect_api import Token, Vehicle
from hyundai_kia_connect_api.KiaUvoApiCN import KiaUvoApiCN

from .const import (
    BRAND_HYUNDAI,
    BRAND_KIA,
    BRANDS,
    REGION_CHINA,
    REGIONS,
)


class _VehicleManager(Protocol):
    api: object


class ChinaWindowControlHeaders:
    """Adapt API 4.23.1's shared two-argument call to China's native contract."""

    def __init__(self, get_headers: Callable[[Token], dict[str, str]]) -> None:
        self._get_headers = get_headers

    def __call__(self, token: Token, _vehicle: Vehicle | None = None) -> dict[str, str]:
        """Accept either upstream call shape while retaining China headers."""
        return self._get_headers(token)


def apply_cn_window_control_header_fix(
    vehicle_manager: _VehicleManager, region: int, brand: int
) -> None:
    """Apply the API 4.23.1 header adapter only to supported China APIs."""
    if REGIONS.get(region) != REGION_CHINA or BRANDS.get(brand) not in {
        BRAND_KIA,
        BRAND_HYUNDAI,
    }:
        return
    api = vehicle_manager.api
    if not isinstance(api, KiaUvoApiCN):
        return

    # ApiImplType1 passes ``vehicle`` here, while KiaUvoApiCN intentionally
    # accepts only ``token``. Keep the private adaptation at one typed seam.
    api._get_control_headers = ChinaWindowControlHeaders(api._get_control_headers)
