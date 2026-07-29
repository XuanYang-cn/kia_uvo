"""Integration-seam coverage for China Hyundai token recovery."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from hyundai_kia_connect_api import Token

from custom_components.kia_uvo.vehicle_manager import create_vehicle_manager


class _Response:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def json(self) -> dict:
        return self._payload


class _Cookies:
    def get_dict(self) -> dict:
        return {"session": "test-cookie"}


class _CookieSession:
    def __init__(self) -> None:
        self.cookies = _Cookies()

    def get(self, _url: str) -> _Response:
        return _Response({})


class _ChinaAuthSession:
    def __init__(self, refresh_response: dict | None = None) -> None:
        self.registration_requests: list[dict] = []
        self.refresh_response = refresh_response
        self.token_grants: list[str] = []
        self.token_requests: list[str] = []

    def post(self, url: str, *, data=None, json=None, **_kwargs) -> _Response:
        if url.endswith("notifications/register"):
            self.registration_requests.append(json)
            return _Response(
                {
                    "retCode": "F",
                    "resCode": "4002",
                    "resMsg": "Invalid parameters",
                }
            )
        if url.endswith("signin"):
            return _Response(
                {
                    "redirectUrl": (
                        "https://china.example.test/oauth2/redirect?"
                        "code=fresh-authorization-code"
                    )
                }
            )
        if url.endswith("oauth2/token"):
            assert isinstance(data, str)
            self.token_requests.append(data)
            if "grant_type=authorization_code" in data:
                self.token_grants.append("authorization_code")
                return _Response(
                    {
                        "token_type": "Bearer",
                        "access_token": "fresh-access-token",
                        "refresh_token": "raw-refresh-token",
                        "expires_in": 86400,
                    }
                )
            self.token_grants.append("refresh_token")
            if (
                self.refresh_response is not None
                and "redirect_uri=https%3A%2F%2Fwww.getpostman.com"
                "%2Foauth2%2Fcallback" in data
            ):
                return _Response(self.refresh_response)
            return _Response(
                {
                    "errId": "test-error",
                    "errCode": "4002",
                    "errMsg": "Invalid parameters",
                }
            )
        return _Response({})


def test_expired_legacy_cn_token_recovers_without_registering_a_new_device() -> None:
    """A legacy Bearer-in-refresh-slot token self-heals through the public seam."""
    legacy_token = Token(
        username="driver@example.test",
        password="not-a-real-password",
        access_token="Bearer stale-access-token",
        refresh_token="Bearer stale-access-token",
        device_id="existing-device-id",
        valid_until=datetime.now(timezone.utc) - timedelta(minutes=1),
        pin="1234",
    )
    manager = create_vehicle_manager(
        region=4,
        brand=2,
        username=legacy_token.username,
        password=legacy_token.password,
        pin=legacy_token.pin,
        language="zh-Hans",
        token=legacy_token,
    )
    session = _ChinaAuthSession()
    manager.api.session = session
    manager.api.refresh_vehicles = lambda _token, _vehicles: None
    manager.vehicles = {"existing-vehicle": object()}

    with patch(
        "hyundai_kia_connect_api.KiaUvoApiCN.ApiImplSession",
        _CookieSession,
    ):
        assert manager.check_and_refresh_token() is True

    assert manager.token.access_token == "Bearer fresh-access-token"
    assert manager.token.refresh_token == "raw-refresh-token"
    assert manager.token.device_id == "existing-device-id"
    assert manager.token.pin == "1234"
    assert session.registration_requests == []
    assert session.token_grants == ["authorization_code"]


def test_expired_cn_token_refreshes_with_the_china_oauth_request() -> None:
    """A valid raw refresh token uses CN's proven refresh request shape."""
    raw_refresh_token = "raw-refresh-token"
    token = Token(
        username="driver@example.test",
        password="not-a-real-password",
        access_token="Bearer stale-access-token",
        refresh_token=raw_refresh_token,
        device_id="existing-device-id",
        valid_until=datetime.now(timezone.utc) - timedelta(minutes=1),
        pin="1234",
    )
    manager = create_vehicle_manager(
        region=4,
        brand=2,
        username=token.username,
        password=token.password,
        pin=token.pin,
        language="zh-Hans",
        token=token,
    )
    session = _ChinaAuthSession(
        {
            "token_type": "Bearer",
            "access_token": "refreshed-access-token",
            "expires_in": 7200,
        }
    )
    manager.api.session = session
    manager.api.refresh_vehicles = lambda _token, _vehicles: None
    manager.vehicles = {"existing-vehicle": object()}

    assert manager.check_and_refresh_token() is True

    assert manager.token.access_token == "Bearer refreshed-access-token"
    assert manager.token.refresh_token == raw_refresh_token
    assert manager.token.device_id == "existing-device-id"
    assert manager.token.pin == "1234"
    assert manager.token.valid_until > datetime.now(timezone.utc) + timedelta(hours=1)
    assert session.registration_requests == []
    assert session.token_grants == ["refresh_token"]
    assert session.token_requests == [
        (
            "grant_type=refresh_token&"
            "redirect_uri=https%3A%2F%2Fwww.getpostman.com"
            "%2Foauth2%2Fcallback&refresh_token=raw-refresh-token"
        )
    ]


def test_rejected_cn_refresh_reuses_the_existing_device_during_login() -> None:
    """A rejected raw refresh token falls back without device registration."""
    token = Token(
        username="driver@example.test",
        password="not-a-real-password",
        access_token="Bearer stale-access-token",
        refresh_token="rejected-refresh-token",
        device_id="existing-device-id",
        valid_until=datetime.now(timezone.utc) - timedelta(minutes=1),
        pin="1234",
    )
    manager = create_vehicle_manager(
        region=4,
        brand=2,
        username=token.username,
        password=token.password,
        pin=token.pin,
        language="zh-Hans",
        token=token,
    )
    session = _ChinaAuthSession()
    manager.api.session = session
    manager.api.refresh_vehicles = lambda _token, _vehicles: None
    manager.vehicles = {"existing-vehicle": object()}

    with patch(
        "hyundai_kia_connect_api.KiaUvoApiCN.ApiImplSession",
        _CookieSession,
    ):
        assert manager.check_and_refresh_token() is True

    assert manager.token.access_token == "Bearer fresh-access-token"
    assert manager.token.refresh_token == "raw-refresh-token"
    assert manager.token.device_id == "existing-device-id"
    assert manager.token.pin == "1234"
    assert session.registration_requests == []
    assert session.token_grants == ["refresh_token", "authorization_code"]
