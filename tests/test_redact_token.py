"""Tests that API tokens don't end up in the log."""
import traceback
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import quote, quote_plus

import aiohttp
import pytest
from multidict import CIMultiDict, CIMultiDictProxy
from pytest_homeassistant_custom_component.common import MockConfigEntry
from yarl import URL

from custom_components.epex_spot import EpexSpotDataUpdateCoordinator
from custom_components.epex_spot.config_flow import _async_validate_token
from custom_components.epex_spot.const import (
    CONF_DURATION,
    CONF_MARKET_AREA,
    CONF_SOURCE,
    CONF_TOKEN,
    DOMAIN,
)
from custom_components.epex_spot.EPEXSpot import API_REGISTRY
from custom_components.epex_spot.SourceShell import SourceShell

TOKEN_SOURCES = [
    name for name, api_class in API_REGISTRY.items() if api_class.REQUIRES_TOKEN
]
TOKENS = ["1234abcd-secret-token", "secret/with+special &chars=ü"]


def _http_error(url):
    headers = CIMultiDictProxy(CIMultiDict())
    request_info = aiohttp.RequestInfo(url, "GET", headers, url)
    return aiohttp.ClientResponseError(
        request_info, (), status=503, message="Service Unavailable"
    )


def _timeout(url):
    return aiohttp.ConnectionTimeoutError(f"Connection timeout to host {url}")


@pytest.fixture(params=[_http_error, _timeout])
def session(request):
    """Return a session whose requests fail with an error containing the URL."""

    def _request(url, params=None, **_kwargs):
        response = MagicMock()
        response.__aenter__ = AsyncMock(
            side_effect=request.param(URL(url).update_query(params))
        )
        response.__aexit__ = AsyncMock(return_value=False)
        return response

    return MagicMock(get=_request, post=_request)


def _assert_redacted(text, token):
    for secret in (token, quote(token), quote_plus(token), str(URL.build(query={"a": token}))[3:]):
        assert secret not in text
    assert "secret" not in text


def _market_area(source_name):
    return min(API_REGISTRY[source_name].MARKET_AREAS)


@pytest.mark.asyncio
@pytest.mark.parametrize("token", TOKENS)
@pytest.mark.parametrize("source_name", TOKEN_SOURCES)
async def test_token_validation(mocker, caplog, session, source_name, token):
    """The token isn't logged if the validation in the config flow fails."""
    mocker.patch(
        "custom_components.epex_spot.config_flow.async_get_clientsession",
        return_value=session,
    )
    area = _market_area(source_name)
    assert not await _async_validate_token(MagicMock(), source_name, area, token)
    _assert_redacted(caplog.text, token)


@pytest.mark.asyncio
@pytest.mark.parametrize("token", TOKENS)
@pytest.mark.parametrize("source_name", TOKEN_SOURCES)
async def test_hourly_fetch(mocker, caplog, session, source_name, token):
    """The token isn't logged if the hourly fetch fails repeatedly."""
    mocker.patch("homeassistant.helpers.frame.report_usage")
    mocker.patch("custom_components.epex_spot.asyncio.sleep", AsyncMock())
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_SOURCE: source_name,
            CONF_MARKET_AREA: _market_area(source_name),
            CONF_TOKEN: token,
        },
        options={CONF_DURATION: 60},
    )
    source = SourceShell(MagicMock(), entry, session)
    mocker.patch.object(source, "async_save_cache", AsyncMock())
    mocker.patch.object(source, "async_load_backup_cache", AsyncMock())
    coordinator = EpexSpotDataUpdateCoordinator(MagicMock(), source=source)

    for _ in range(3):  # Failed attempts are logged as warning after 3 attempts
        await coordinator.fetch_source()

    _assert_redacted(caplog.text, token)


@pytest.mark.asyncio
@pytest.mark.parametrize("source_name", ["ENTSO-E-Transparency", "Energyforecast.de"])
async def test_raised_error(session, source_name):
    """The raised error is still useful, but neither it nor its traceback leaks."""
    source = API_REGISTRY[source_name](
        market_area=_market_area(source_name),
        duration=60,
        token=TOKENS[0],
        session=session,
    )
    with pytest.raises(aiohttp.ClientError) as exc_info:
        await source.fetch()

    _assert_redacted("".join(traceback.format_exception(exc_info.value)), TOKENS[0])
    assert "=REDACTED" in str(exc_info.value)
    assert "Service Unavailable" in str(exc_info.value) or "timeout" in str(exc_info.value)
    assert exc_info.value.status == (503 if "503" in str(exc_info.value) else None)
