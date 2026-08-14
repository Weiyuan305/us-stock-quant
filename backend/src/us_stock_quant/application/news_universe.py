"""Offline resolution of the complete screened news universe."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any

import pandas as pd

from us_stock_quant.domain.errors import DomainError
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import NewsUniverseIdentity
from us_stock_quant.infrastructure.news_repositories import (
    NewsRepository,
    NewsUniverseSnapshotRecord,
    UniverseSymbolRecord,
)

_MAX_UNIVERSE_SYMBOLS = 5000
_SOURCE_STATES = frozenset({"latest_screening", "previous_success"})
_UNAVAILABLE_MESSAGE = "No successful news universe is available."


class NewsUniverseUnavailableError(DomainError):
    code = "news_universe_unavailable"

    def __init__(self) -> None:
        super().__init__(_UNAVAILABLE_MESSAGE)


@dataclass(frozen=True, slots=True)
class EffectiveNewsUniverse:
    snapshot_id: str
    screening_id: str | None
    market_snapshot_id: str | None
    mode: DataMode
    source_state: str
    identities: tuple[NewsUniverseIdentity, ...]
    created_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.snapshot_id, str) or not self.snapshot_id.strip():
            raise ValueError("snapshot_id must be nonblank")
        object.__setattr__(self, "mode", DataMode(self.mode))
        if self.source_state not in _SOURCE_STATES:
            raise ValueError("invalid news universe source state")
        identities = tuple(self.identities)
        if not identities or len(identities) > _MAX_UNIVERSE_SYMBOLS:
            raise ValueError("news universe size is invalid")
        if len({identity.ticker for identity in identities}) != len(identities):
            raise ValueError("news universe tickers must be unique")
        object.__setattr__(self, "identities", identities)
        if self.created_at.tzinfo is None or self.created_at.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware")
        object.__setattr__(self, "created_at", self.created_at.astimezone(UTC))


def _text(value: object) -> str | None:
    if not isinstance(value, str) or not (normalized := value.strip()):
        return None
    return normalized


def _ticker(value: object) -> str:
    normalized = _text(value)
    if normalized is None or len(normalized) > 16:
        raise ValueError("invalid ticker")
    return normalized.upper().replace(".", "-")


def _cik(value: object) -> str | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, bool):
        raise ValueError("invalid CIK")
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)) or int(value) != value:
            raise ValueError("invalid CIK")
        normalized = str(int(value))
    elif isinstance(value, str):
        normalized = value.strip()
    else:
        raise ValueError("invalid CIK")
    if not normalized.isdigit() or len(normalized) > 10:
        raise ValueError("invalid CIK")
    return normalized.zfill(10)


def _aliases(value: object, legal_name: str) -> tuple[str, ...]:
    candidates: list[str] = []
    if isinstance(value, (list, tuple)):
        candidates.extend(item for item in value if isinstance(item, str))
    elif isinstance(value, str):
        candidates.append(value)
    candidates.append(legal_name)
    result: list[str] = []
    for candidate in candidates:
        normalized = candidate.strip()
        if (
            1 <= len(normalized) <= 200
            and not any(ord(character) < 32 or ord(character) == 127 for character in normalized)
            and normalized not in result
        ):
            result.append(normalized)
    return tuple(result)


class _LatestUniverseSourceUnavailable(Exception):
    pass


@dataclass(frozen=True, slots=True)
class _ValidatedUniverseRow:
    ticker: str
    name: str
    aliases: tuple[str, ...]
    frame_cik: str | None
    sector: str | None
    exchange: str | None
    rank: int | None
    is_top30: bool


@dataclass(frozen=True, slots=True)
class _ValidatedLatestUniverse:
    screening_id: str
    market_snapshot_id: str
    rows: tuple[_ValidatedUniverseRow, ...]


class NewsUniverseService:
    def __init__(
        self,
        screenings: Any,
        data: Any,
        repository: NewsRepository,
        portfolio: Any | None = None,
        holding_repository: Any | None = None,
        cik_by_ticker: Mapping[str, str | int] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.screenings = screenings
        self.data = data
        self.repository = repository
        self.portfolio = portfolio
        self.holding_repository = holding_repository
        self.cik_by_ticker = {
            _ticker(ticker): value for ticker, value in (cik_by_ticker or {}).items()
        }
        self.clock = clock or (lambda: datetime.now(UTC))

    def holding_tickers(self, mode: DataMode) -> tuple[str, ...]:
        normalized_mode = DataMode(mode)
        if self.portfolio is None:
            return ()
        portfolio = self.portfolio.default(normalized_mode)
        if not isinstance(portfolio, dict) or portfolio.get("mode") != normalized_mode.value:
            return ()
        positions = portfolio.get("positions")
        if not isinstance(positions, list):
            return ()
        holdings: set[str] = set()
        for position in positions:
            if not isinstance(position, dict):
                continue
            try:
                holdings.add(_ticker(position.get("ticker")))
            except ValueError:
                continue
        return tuple(sorted(holdings))

    def resolve(self, mode: DataMode) -> EffectiveNewsUniverse:
        normalized_mode = DataMode(mode)
        try:
            source = self._read_and_validate_latest(normalized_mode)
        except _LatestUniverseSourceUnavailable:
            return self._previous_success(normalized_mode)
        return self._materialize_latest(normalized_mode, source)

    def _previous_success(self, mode: DataMode) -> EffectiveNewsUniverse:
        previous = self.repository.latest_universe(mode)
        if previous is None:
            raise NewsUniverseUnavailableError() from None
        return EffectiveNewsUniverse(
            snapshot_id=previous.id,
            screening_id=previous.screening_id,
            market_snapshot_id=previous.market_snapshot_id,
            mode=previous.mode,
            source_state="previous_success",
            identities=tuple(
                NewsUniverseIdentity(
                    ticker=item.ticker,
                    name=item.name,
                    aliases=(item.name,),
                    cik=item.cik,
                    sector=item.sector,
                    rank=item.rank,
                    is_top30=item.is_top30,
                    is_holding=item.is_holding,
                )
                for item in previous.identities
            ),
            created_at=previous.created_at,
        )

    def _read_and_validate_latest(self, mode: DataMode) -> _ValidatedLatestUniverse:
        try:
            snapshot = self.data.active_snapshot(mode)
            screening = self.screenings.latest_existing(mode)
            frame = self.data.read_frame("universe", mode)
        except Exception as error:
            raise _LatestUniverseSourceUnavailable from error

        try:
            snapshot_mode = getattr(snapshot, "mode", None)
            snapshot_id = _text(getattr(snapshot, "id", None))
            if snapshot_mode is not mode or snapshot_id is None:
                raise ValueError("active snapshot mode mismatch")
            if not isinstance(screening, dict):
                raise ValueError("screening is unavailable")
            screening_id = _text(screening.get("id"))
            market_snapshot_id = _text(screening.get("snapshot_id"))
            if (
                screening_id is None
                or market_snapshot_id != snapshot_id
                or screening.get("mode") != mode.value
            ):
                raise ValueError("screening snapshot mismatch")
            raw_rows = screening.get("rows")
            if not isinstance(raw_rows, list) or not 1 <= len(raw_rows) <= _MAX_UNIVERSE_SYMBOLS:
                raise ValueError("screening rows are invalid")
            screening_rows: list[tuple[str, bool, int | None]] = []
            seen: set[str] = set()
            eligible_ranks: set[int] = set()
            for raw in raw_rows:
                if not isinstance(raw, dict):
                    raise ValueError("screening row is invalid")
                ticker = _ticker(raw.get("ticker"))
                if ticker in seen:
                    raise ValueError("screening tickers must be unique")
                seen.add(ticker)
                eligible = raw.get("eligible")
                if not isinstance(eligible, bool):
                    raise ValueError("screening eligibility is invalid")
                rank = raw.get("rank")
                if rank is not None and (
                    isinstance(rank, bool) or not isinstance(rank, int) or rank < 1
                ):
                    raise ValueError("screening rank is invalid")
                if eligible and rank is not None:
                    if rank in eligible_ranks:
                        raise ValueError("eligible screening ranks must be unique")
                    eligible_ranks.add(rank)
                screening_rows.append((ticker, eligible, rank))

            if not isinstance(frame, pd.DataFrame) or "ticker" not in frame.columns:
                raise ValueError("universe frame is invalid")
            by_ticker: dict[str, pd.Series] = {}
            for _, frame_row in frame.iterrows():
                ticker = _ticker(frame_row.get("ticker"))
                if ticker in by_ticker:
                    raise ValueError("universe frame tickers must be unique")
                by_ticker[ticker] = frame_row
            if not seen.issubset(by_ticker):
                raise ValueError("screening ticker is absent from universe frame")

            validated_rows: list[_ValidatedUniverseRow] = []
            for ticker, eligible, rank in screening_rows:
                frame_row = by_ticker[ticker]
                name = _text(frame_row.get("name"))
                if name is None or len(name) > 200:
                    raise ValueError("universe legal name is invalid")
                validated_rows.append(
                    _ValidatedUniverseRow(
                        ticker=ticker,
                        name=name,
                        aliases=_aliases(frame_row.get("aliases"), name),
                        frame_cik=(_cik(frame_row.get("cik")) if "cik" in frame.columns else None),
                        sector=_text(frame_row.get("sector")),
                        exchange=_text(frame_row.get("exchange")),
                        rank=rank,
                        is_top30=eligible and rank is not None and 1 <= rank <= 30,
                    )
                )
            return _ValidatedLatestUniverse(
                screening_id=screening_id,
                market_snapshot_id=market_snapshot_id,
                rows=tuple(validated_rows),
            )
        except ValueError as error:
            raise _LatestUniverseSourceUnavailable from error

    def _materialize_latest(
        self,
        mode: DataMode,
        source: _ValidatedLatestUniverse,
    ) -> EffectiveNewsUniverse:

        holdings = set(self.holding_tickers(mode))

        identities: list[NewsUniverseIdentity] = []
        for row in source.rows:
            cik = row.frame_cik
            if cik is None and row.ticker in self.cik_by_ticker:
                cik = _cik(self.cik_by_ticker[row.ticker])
            identities.append(
                NewsUniverseIdentity(
                    ticker=row.ticker,
                    name=row.name,
                    aliases=row.aliases,
                    cik=cik,
                    sector=row.sector,
                    exchange=row.exchange,
                    rank=row.rank,
                    is_top30=row.is_top30,
                    is_holding=row.ticker in holdings,
                )
            )
        if mode is DataMode.LIVE and self.holding_repository is not None:
            base_tickers = {identity.ticker for identity in identities}
            for ticker in sorted(holdings - base_tickers):
                identity = self.holding_repository.identity(ticker)
                if identity is None or identity.listing_state != "active":
                    continue
                identities.append(
                    NewsUniverseIdentity(
                        ticker=identity.ticker,
                        name=identity.name,
                        aliases=(identity.name,),
                        cik=identity.cik,
                        sector=identity.sector,
                        exchange=identity.exchange,
                        rank=None,
                        is_top30=False,
                        is_holding=True,
                    )
                )
        ordered = tuple(sorted(identities, key=lambda identity: identity.ticker))
        canonical = [
            {
                "ticker": item.ticker,
                "name": item.name,
                "aliases": list(item.aliases),
                "cik": item.cik,
                "sector": item.sector,
                "exchange": item.exchange,
                "rank": item.rank,
                "is_top30": item.is_top30,
                "is_holding": item.is_holding,
            }
            for item in ordered
        ]
        digest_input = (
            source.screening_id
            + source.market_snapshot_id
            + json.dumps(
                canonical,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        universe_id = f"news-universe-{mode.value}-{sha256(digest_input.encode()).hexdigest()[:20]}"
        existing = self.repository.latest_universe(mode)
        created_at = (
            existing.created_at
            if existing is not None and existing.id == universe_id
            else self.clock()
        )
        if created_at.tzinfo is None or created_at.utcoffset() is None:
            raise ValueError("clock must return an aware datetime")
        effective = EffectiveNewsUniverse(
            snapshot_id=universe_id,
            screening_id=source.screening_id,
            market_snapshot_id=source.market_snapshot_id,
            mode=mode,
            source_state="latest_screening",
            identities=ordered,
            created_at=created_at.astimezone(UTC),
        )
        self.repository.add_universe_snapshot(
            NewsUniverseSnapshotRecord(
                id=effective.snapshot_id,
                screening_id=effective.screening_id,
                market_snapshot_id=effective.market_snapshot_id,
                mode=effective.mode,
                source_state="latest_screening",
                identities=tuple(
                    UniverseSymbolRecord(
                        ticker=item.ticker,
                        name=item.name,
                        sector=item.sector,
                        cik=item.cik,
                        rank=item.rank,
                        is_top30=item.is_top30,
                        is_holding=item.is_holding,
                    )
                    for item in effective.identities
                ),
                created_at=effective.created_at,
            )
        )
        return effective
