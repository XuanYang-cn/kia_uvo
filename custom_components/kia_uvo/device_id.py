"""China Hyundai device registration compatibility."""

from __future__ import annotations

import secrets
from typing import Any
from uuid import uuid4

from .const import BRAND_HYUNDAI, BRANDS, REGION_CHINA, REGIONS


def apply_cn_hyundai_device_id_fix(
    vehicle_manager: Any, region: int, brand: int
) -> None:
    """Use unique registration identifiers for China Hyundai full logins."""
    if REGIONS.get(region) != REGION_CHINA or BRANDS.get(brand) != BRAND_HYUNDAI:
        return

    api = vehicle_manager.api

    def _register_device() -> str:
        payload = {
            "pushRegId": secrets.token_hex(32),
            "pushType": "GCM",
            "uuid": str(uuid4()),
        }
        headers = {
            "ccsp-service-id": api.CLIENT_ID,
            "ccsp-application-id": api.APP_ID,
            "Content-Type": "application/json;charset=UTF-8",
            "Host": api.BASE_URL,
            "Connection": "Keep-Alive",
            "Accept-Encoding": "gzip",
            "User-Agent": "okhttp/3.12.0",
        }
        response = api.session.post(
            api.SPA_API_URL + "notifications/register",
            headers=headers,
            json=payload,
        ).json()
        return response["resMsg"]["deviceId"]

    api._get_device_id = _register_device
