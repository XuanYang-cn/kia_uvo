"""China Hyundai device registration compatibility."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from typing import Any, Protocol, cast
from uuid import uuid4

from .const import BRAND_HYUNDAI, BRANDS, REGION_CHINA, REGIONS


class _JsonResponse(Protocol):
    def json(self) -> dict[str, Any]: ...


class _RegistrationSession(Protocol):
    def post(
        self,
        url: str,
        *,
        headers: dict[str, str],
        json: dict[str, str],
    ) -> _JsonResponse: ...


class _ChinaHyundaiApi(Protocol):
    APP_ID: str
    BASE_URL: str
    CLIENT_ID: str
    SPA_API_URL: str
    session: _RegistrationSession
    _get_device_id: Callable[[], str]


class _VehicleManager(Protocol):
    api: _ChinaHyundaiApi


class ChinaHyundaiDeviceRegistration:
    """Contain the private API 4.23.1 registration compatibility seam."""

    def __init__(self, api: _ChinaHyundaiApi) -> None:
        self._api = api

    def register(self) -> str:
        """Register unique push identifiers and return the issued device ID."""
        payload = {
            "pushRegId": secrets.token_hex(32),
            "pushType": "GCM",
            "uuid": str(uuid4()),
        }
        headers = {
            "ccsp-service-id": self._api.CLIENT_ID,
            "ccsp-application-id": self._api.APP_ID,
            "Content-Type": "application/json;charset=UTF-8",
            "Host": self._api.BASE_URL,
            "Connection": "Keep-Alive",
            "Accept-Encoding": "gzip",
            "User-Agent": "okhttp/3.12.0",
        }
        response = self._api.session.post(
            self._api.SPA_API_URL + "notifications/register",
            headers=headers,
            json=payload,
        ).json()
        return cast(str, response["resMsg"]["deviceId"])


def apply_cn_hyundai_device_id_fix(
    vehicle_manager: _VehicleManager, region: int, brand: int
) -> None:
    """Use unique registration identifiers for China Hyundai full logins."""
    if REGIONS.get(region) != REGION_CHINA or BRANDS.get(brand) != BRAND_HYUNDAI:
        return

    # The pinned API exposes no public hook for this behavior. Keep the private
    # replacement at this single, typed boundary so an API upgrade has one seam
    # to review.
    vehicle_manager.api._get_device_id = ChinaHyundaiDeviceRegistration(
        vehicle_manager.api
    ).register
