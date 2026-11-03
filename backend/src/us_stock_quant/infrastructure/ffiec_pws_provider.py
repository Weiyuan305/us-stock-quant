"""FFIEC CDR Public Web Service REST client.

Submission ``DateTime`` is preserved verbatim: the public specification does
not state its timezone or establish first-public availability. It is not a
point-in-time backtest timestamp without independent verification.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from threading import Lock
from time import monotonic, sleep

import httpx
from pydantic import SecretStr

_BASE_URL = "https://ffieccdr.azure-api.us/public"
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class FfiecPublicResponse:
    """Public bytes and request parameters only; authentication is never retained."""

    endpoint: str
    parameters: tuple[tuple[str, str], ...]
    raw: bytes

    def payload(self) -> object:
        import json

        if type(self.raw) is not bytes or not self.raw or len(self.raw) > _MAX_RESPONSE_BYTES:
            raise ValueError("FFIEC response size is invalid")

        def unique_keys(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("FFIEC response has duplicate keys")
                result[key] = value
            return result

        try:
            return json.loads(self.raw, object_pairs_hook=unique_keys)
        except (ValueError, UnicodeError) as error:
            raise ValueError("FFIEC response schema changed") from error


@dataclass(frozen=True, slots=True)
class FfiecSubmission:
    id_rssd: int
    filed_at_raw: str


class FfiecPwsProvider:
    def __init__(
        self,
        username: str,
        token: SecretStr,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not username.strip() or "\n" in username or "\r" in username:
            raise ValueError("FFIEC username is invalid")
        if not isinstance(token, SecretStr) or not token.get_secret_value().strip():
            raise ValueError("FFIEC token is invalid")
        self._username = username.strip()
        self._token = token
        self._transport = transport
        self._request_lock = Lock()
        self._last_request = 0.0

    def _retrieve(self, endpoint: str, extra_headers: dict[str, str]) -> FfiecPublicResponse:
        parameters = {"dataSeries": "Call", **extra_headers}
        headers = {
            "UserID": self._username,
            "Authentication": f"Bearer {self._token.get_secret_value()}",
            **parameters,
        }
        with self._request_lock:
            # Official guidance recommends <= 2400 calls/hour. Mock transports
            # perform no external requests and need no wall-clock delay.
            if self._transport is None:
                sleep(max(0.0, 1.5 - (monotonic() - self._last_request)))
            self._last_request = monotonic()
            with (
                httpx.Client(
                    timeout=40, follow_redirects=False, transport=self._transport
                ) as client,
                client.stream("GET", f"{_BASE_URL}/{endpoint}", headers=headers) as response,
            ):
                response.raise_for_status()
                raw = bytearray()
                for chunk in response.iter_bytes():
                    if len(raw) + len(chunk) > _MAX_RESPONSE_BYTES:
                        raise ValueError("FFIEC response size is invalid")
                    raw.extend(chunk)
        return FfiecPublicResponse(endpoint, tuple(sorted(parameters.items())), bytes(raw))

    def _get(self, endpoint: str, extra_headers: dict[str, str]) -> object:
        return self._retrieve(endpoint, extra_headers).payload()

    def reporter_panel_response(self, period: date) -> FfiecPublicResponse:
        return self._retrieve(
            "RetrievePanelOfReporters", {"reportingPeriodEndDate": period.strftime("%m/%d/%Y")}
        )

    def submission_response(self, period: date, last_update: date) -> FfiecPublicResponse:
        return self._retrieve(
            "RetrieveFilersSubmissionDateTime",
            {
                "reportingPeriodEndDate": period.strftime("%m/%d/%Y"),
                "lastUpdateDateTime": last_update.strftime("%m/%d/%Y"),
            },
        )

    def facsimile_response(self, period: date, fdic_cert: int) -> FfiecPublicResponse:
        if type(fdic_cert) is not int or fdic_cert <= 0:
            raise ValueError("FFIEC bank certificate is invalid")
        return self._retrieve(
            "RetrieveFacsimile",
            {
                "reportingPeriodEndDate": period.strftime("%m/%d/%Y"),
                "fiIdType": "FDICCertNumber",
                "fiId": str(fdic_cert),
                "facsimileFormat": "XBRL",
            },
        )

    def reporting_periods(self) -> tuple[date, ...]:
        payload = self._get("RetrieveReportingPeriods", {})
        if not isinstance(payload, list):
            raise ValueError("FFIEC response schema changed")
        try:
            periods = tuple(datetime.strptime(value, "%m/%d/%Y").date() for value in payload)
        except (TypeError, ValueError) as error:
            raise ValueError("FFIEC response schema changed") from error
        if not periods:
            raise ValueError("FFIEC response schema changed")
        return periods

    def submission_times(
        self, reporting_period: date, last_update: date
    ) -> tuple[FfiecSubmission, ...]:
        payload = self.submission_response(reporting_period, last_update).payload()
        if not isinstance(payload, list):
            raise ValueError("FFIEC response schema changed")
        result: list[FfiecSubmission] = []
        for item in payload:
            if (
                not isinstance(item, dict)
                or type(item.get("ID_RSSD")) is not int
                or item["ID_RSSD"] <= 0
                or type(item.get("DateTime")) is not str
                or not item["DateTime"].strip()
            ):
                raise ValueError("FFIEC response schema changed")
            result.append(FfiecSubmission(item["ID_RSSD"], item["DateTime"]))
        return tuple(result)


__all__ = ["FfiecPublicResponse", "FfiecPwsProvider", "FfiecSubmission"]
