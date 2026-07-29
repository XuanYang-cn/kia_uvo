"""China Hyundai token compatibility."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any, Protocol
from urllib.parse import urlencode

from hyundai_kia_connect_api import Token

from .const import BRAND_HYUNDAI, BRANDS, REGION_CHINA, REGIONS


class _JsonResponse(Protocol):
    def json(self) -> dict[str, Any]: ...


class _AuthSession(Protocol):
    def post(
        self,
        url: str,
        *,
        data: str,
        headers: dict[str, str],
    ) -> _JsonResponse: ...


class _ChinaHyundaiApi(Protocol):
    BASE_URL: str
    BASIC_AUTHORIZATION: str
    USER_API_URL: str
    session: _AuthSession
    _get_device_id: Callable[[], str]
    _get_refresh_token: Callable[[str], tuple[str, str]]
    refresh_access_token: Callable[[Token], Token]

    def login(
        self,
        username: str,
        password: str,
        *,
        pin: str | None = None,
    ) -> Token: ...


class _VehicleManager(Protocol):
    api: _ChinaHyundaiApi


class ChinaHyundaiTokenCompatibility:
    """Keep real refresh tokens and recover legacy stored credentials."""

    def __init__(self, api: _ChinaHyundaiApi) -> None:
        self._api = api
        self._get_device_id = api._get_device_id

    def install(self) -> None:
        """Install the compatibility methods on the integration-owned API."""
        self._api._get_refresh_token = self._preserve_refresh_token
        self._api.refresh_access_token = self.refresh_access_token

    @staticmethod
    def _preserve_refresh_token(refresh_token: str) -> tuple[str, str]:
        """Keep the refresh token returned by the authorization-code grant."""
        return "", refresh_token

    def refresh_access_token(self, token: Token) -> Token:
        """Refresh a healthy token or recover legacy stored credentials."""
        if (
            token.refresh_token
            and token.refresh_token == token.access_token
            and token.refresh_token.startswith("Bearer ")
        ):
            return self._login_with_existing_device(token)

        if not token.refresh_token:
            return self._login_with_existing_device(token)

        try:
            response = self._api.session.post(
                self._api.USER_API_URL + "oauth2/token",
                data=urlencode(
                    {
                        "grant_type": "refresh_token",
                        "redirect_uri": (
                            "https://www.getpostman.com/oauth2/callback"
                        ),
                        "refresh_token": token.refresh_token,
                    }
                ),
                headers={
                    "Authorization": self._api.BASIC_AUTHORIZATION,
                    "Content-type": "application/x-www-form-urlencoded",
                    "Host": self._api.BASE_URL,
                    "Connection": "close",
                    "Accept-Encoding": "gzip, deflate",
                    "User-Agent": "okhttp/3.12.0",
                },
            ).json()
            token_type = str(response["token_type"])
            access_token = f"{token_type} {response['access_token']}"
            refresh_token = str(
                response.get("refresh_token", token.refresh_token)
            )
            expires_in = int(response.get("expires_in", 86400))
        except (KeyError, TypeError, ValueError):
            return self._login_with_existing_device(token)

        return Token(
            username=token.username,
            password=token.password,
            access_token=access_token,
            refresh_token=refresh_token,
            device_id=token.device_id,
            valid_until=dt.datetime.now(dt.timezone.utc)
            + dt.timedelta(seconds=expires_in),
            pin=token.pin,
        )

    def _login_with_existing_device(self, token: Token) -> Token:
        """Repeat login without needlessly registering another device."""
        if not token.device_id:
            return self._api.login(
                username=token.username,
                password=token.password,
                pin=token.pin,
            )

        self._api._get_device_id = lambda: token.device_id
        try:
            return self._api.login(
                username=token.username,
                password=token.password,
                pin=token.pin,
            )
        finally:
            self._api._get_device_id = self._get_device_id


def apply_cn_hyundai_token_fix(
    vehicle_manager: _VehicleManager, region: int, brand: int
) -> None:
    """Apply China Hyundai token compatibility at one private API seam."""
    if REGIONS.get(region) != REGION_CHINA or BRANDS.get(brand) != BRAND_HYUNDAI:
        return

    ChinaHyundaiTokenCompatibility(vehicle_manager.api).install()
