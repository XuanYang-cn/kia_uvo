"""Construct configured vehicle API managers for the integration."""

from __future__ import annotations

from hyundai_kia_connect_api import Token, VehicleManager

from .device_id import apply_cn_hyundai_device_id_fix
from .token_compat import apply_cn_hyundai_token_fix
from .window_compat import apply_cn_window_control_header_fix


def create_vehicle_manager(
    *,
    region: int,
    brand: int,
    username: str,
    password: str,
    pin: str,
    language: str,
    geocode_api_enable: bool = False,
    geocode_api_use_email: bool = False,
    token: Token | None = None,
) -> VehicleManager:
    """Create a manager with all integration-owned compatibility applied."""
    manager = VehicleManager(
        region=region,
        brand=brand,
        username=username,
        password=password,
        pin=pin,
        language=language,
        geocode_api_enable=geocode_api_enable,
        geocode_api_use_email=geocode_api_use_email,
        token=token,
    )
    apply_cn_hyundai_device_id_fix(manager, region, brand)
    apply_cn_hyundai_token_fix(manager, region, brand)
    apply_cn_window_control_header_fix(manager, region, brand)
    return manager
