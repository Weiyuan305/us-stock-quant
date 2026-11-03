from datetime import date

import httpx
import pytest
from pydantic import SecretStr

from us_stock_quant.infrastructure.ffiec_pws_provider import FfiecPwsProvider


def test_ffiec_pws_uses_official_rest_headers_and_parses_periods_and_submissions() -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("RetrieveReportingPeriods"):
            return httpx.Response(200, json=["03/31/2025", "06/30/2025"])
        return httpx.Response(
            200,
            json=[{"ID_RSSD": 723158, "DateTime": "7/1/2025 6:17:33 PM"}],
        )

    provider = FfiecPwsProvider(
        "private-user", SecretStr("private-token-1234"), transport=httpx.MockTransport(respond)
    )

    assert provider.reporting_periods() == (date(2025, 3, 31), date(2025, 6, 30))
    submissions = provider.submission_times(date(2025, 6, 30), date(2025, 6, 30))
    assert len(submissions) == 1
    assert submissions[0].id_rssd == 723158
    assert submissions[0].filed_at_raw == "7/1/2025 6:17:33 PM"
    assert all(request.headers["UserID"] == "private-user" for request in requests)
    assert all(
        request.headers["Authentication"] == "Bearer private-token-1234" for request in requests
    )
    assert requests[1].headers["reportingPeriodEndDate"] == "06/30/2025"
    assert requests[1].headers["lastUpdateDateTime"] == "06/30/2025"
    assert "private-token-1234" not in repr(provider)


def test_ffiec_pws_rejects_malformed_submission_without_inventing_point_in_time() -> None:
    provider = FfiecPwsProvider(
        "private-user",
        SecretStr("private-token-1234"),
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=[{"ID_RSSD": "not-a-number", "DateTime": ""}])
        ),
    )
    with pytest.raises(ValueError, match="FFIEC response schema"):
        provider.submission_times(date(2025, 6, 30), date(2025, 6, 30))
