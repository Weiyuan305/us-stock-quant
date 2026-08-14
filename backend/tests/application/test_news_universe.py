from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from us_stock_quant.application.news_universe import (
    NewsUniverseService,
    NewsUniverseUnavailableError,
)
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.infrastructure.news_repositories import (
    NewsUniverseSnapshotRecord,
    UniverseSymbolRecord,
)

NOW = datetime(2026, 8, 10, 12, tzinfo=UTC)


class _Screenings:
    def __init__(self, payload: dict[str, object] | None, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error
        self.calls: list[DataMode] = []

    def latest_existing(self, mode: DataMode) -> dict[str, object] | None:
        self.calls.append(mode)
        if self.error is not None:
            raise self.error
        return self.payload


class _Data:
    def __init__(self, frame: pd.DataFrame, *, snapshot_id: str = "market-live-1") -> None:
        self.frame = frame
        self.snapshot = SnapshotRef(
            snapshot_id,
            DataMode.LIVE,
            date(2026, 8, 7),
            DataState.FRESH,
        )
        self.read_calls: list[tuple[str, DataMode]] = []

    def active_snapshot(self, mode: DataMode) -> SnapshotRef:
        assert mode is self.snapshot.mode
        return self.snapshot

    def read_frame(self, name: str, mode: DataMode) -> pd.DataFrame:
        self.read_calls.append((name, mode))
        assert name == "universe"
        assert mode is self.snapshot.mode
        return self.frame.copy()


class _Repository:
    def __init__(
        self,
        previous: NewsUniverseSnapshotRecord | None = None,
        *,
        save_error: Exception | None = None,
    ) -> None:
        self.previous = previous
        self.save_error = save_error
        self.saved: dict[str, NewsUniverseSnapshotRecord] = {}

    def add_universe_snapshot(self, snapshot: NewsUniverseSnapshotRecord) -> str:
        if self.save_error is not None:
            raise self.save_error
        self.saved.setdefault(snapshot.id, snapshot)
        self.previous = self.saved[snapshot.id]
        return snapshot.id

    def latest_universe(self, mode: DataMode) -> NewsUniverseSnapshotRecord | None:
        assert isinstance(mode, DataMode)
        return self.previous


def _screening_payload(count: int = 60) -> dict[str, object]:
    rows = []
    for index in range(1, count + 1):
        rows.append(
            {
                "ticker": f"T{index:03}",
                "eligible": index <= 45,
                "rank": index if index <= 45 else None,
                "status": "candidate" if index <= 20 else "watch",
            }
        )
    return {
        "id": "screen-live-1",
        "snapshot_id": "market-live-1",
        "mode": "live",
        "rows": rows,
    }


def _universe_frame(count: int = 60) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ticker": f"T{index:03}",
                "name": f"Ticker {index:03} Incorporated",
                "sector": "Technology" if index % 2 else "Industrials",
                "cik": index,
                "aliases": [f"Company {index:03}"],
                "exchange": "NASDAQ",
            }
            for index in range(1, count + 1)
        ]
    )


def test_universe_uses_every_latest_screening_row_not_only_top30() -> None:
    repository = _Repository()
    portfolio_modes: list[DataMode] = []
    service = NewsUniverseService(
        _Screenings(_screening_payload()),
        _Data(_universe_frame()),
        repository,
        portfolio=SimpleNamespace(
            default=lambda mode: (
                portfolio_modes.append(mode)
                or {
                    "mode": "live",
                    "positions": [{"ticker": "T001"}, {"ticker": "T060"}],
                }
            )
        ),
        cik_by_ticker={"T060": "999"},
        clock=lambda: NOW,
    )

    universe = service.resolve(DataMode.LIVE)

    assert len(universe.identities) == 60
    assert portfolio_modes == [DataMode.LIVE]
    assert sum(item.is_top30 for item in universe.identities) == 30
    assert universe.source_state == "latest_screening"
    assert universe.screening_id == "screen-live-1"
    assert universe.market_snapshot_id == "market-live-1"
    assert {item.ticker for item in universe.identities if item.is_holding} == {"T001", "T060"}
    assert universe.identities[0].name == "Ticker 001 Incorporated"
    assert universe.identities[0].aliases == ("COMPANY 001", "TICKER 001 INCORPORATED")
    assert universe.identities[0].cik == "0000000001"
    assert len(repository.saved) == 1


def test_live_universe_merges_validated_external_holding_without_changing_base_rows() -> None:
    repository = _Repository()
    positions = [{"ticker": "T001"}, {"ticker": "INTC"}]
    holding_repository = SimpleNamespace(
        identity=lambda ticker: (
            SimpleNamespace(
                ticker="INTC",
                name="Intel Corporation",
                exchange="NASDAQ",
                sector="Technology",
                cik="0000050863",
                listing_state="active",
            )
            if ticker == "INTC"
            else None
        )
    )
    service = NewsUniverseService(
        _Screenings(_screening_payload(2)),
        _Data(_universe_frame(2)),
        repository,
        portfolio=SimpleNamespace(
            default=lambda _mode: {"mode": "live", "positions": list(positions)}
        ),
        holding_repository=holding_repository,
        clock=lambda: NOW,
    )

    base = service.resolve(DataMode.LIVE)
    by_ticker = {item.ticker: item for item in base.identities}

    assert tuple(item.ticker for item in base.identities) == ("INTC", "T001", "T002")
    assert by_ticker["INTC"].name == "Intel Corporation"
    assert by_ticker["INTC"].rank is None
    assert by_ticker["INTC"].is_top30 is False
    assert by_ticker["INTC"].is_holding is True
    assert by_ticker["T001"].name == "Ticker 001 Incorporated"
    assert by_ticker["T001"].rank == 1
    assert by_ticker["T001"].is_top30 is True

    positions[:] = [{"ticker": "T001"}]
    next_universe = service.resolve(DataMode.LIVE)

    assert tuple(item.ticker for item in next_universe.identities) == ("T001", "T002")
    assert next_universe.snapshot_id != base.snapshot_id


def test_demo_universe_never_merges_live_holding_overlay() -> None:
    data = _Data(_universe_frame(2))
    data.snapshot = SnapshotRef(
        "market-live-1",
        DataMode.DEMO,
        date(2026, 8, 7),
        DataState.FRESH,
    )
    service = NewsUniverseService(
        _Screenings({**_screening_payload(2), "mode": "demo"}),
        data,
        _Repository(),
        portfolio=SimpleNamespace(
            default=lambda _mode: {"mode": "demo", "positions": [{"ticker": "INTC"}]}
        ),
        holding_repository=SimpleNamespace(
            identity=lambda _ticker: (_ for _ in ()).throw(AssertionError("live overlay read"))
        ),
        clock=lambda: NOW,
    )

    universe = service.resolve(DataMode.DEMO)

    assert "INTC" not in {item.ticker for item in universe.identities}


def test_universe_resolution_is_deterministic_and_idempotent() -> None:
    repository = _Repository()
    service = NewsUniverseService(
        _Screenings(_screening_payload(2)),
        _Data(_universe_frame(2)),
        repository,
        clock=lambda: NOW,
    )

    first = service.resolve(DataMode.LIVE)
    second = service.resolve(DataMode.LIVE)

    assert first == second
    assert first.snapshot_id.startswith("news-universe-live-")
    assert len(first.snapshot_id) == len("news-universe-live-") + 20
    assert len(repository.saved) == 1


def test_universe_reuses_persisted_creation_time_on_repeat_resolution() -> None:
    repository = _Repository()
    times = iter((NOW, NOW + timedelta(minutes=1)))
    service = NewsUniverseService(
        _Screenings(_screening_payload(2)),
        _Data(_universe_frame(2)),
        repository,
        clock=lambda: next(times),
    )

    first = service.resolve(DataMode.LIVE)
    second = service.resolve(DataMode.LIVE)

    assert second == first
    assert second.created_at == NOW


def test_universe_ignores_default_portfolio_from_the_wrong_mode() -> None:
    service = NewsUniverseService(
        _Screenings(_screening_payload(2)),
        _Data(_universe_frame(2)),
        _Repository(),
        portfolio=SimpleNamespace(
            default=lambda _mode: {"mode": "demo", "positions": [{"ticker": "T001"}]}
        ),
        clock=lambda: NOW,
    )

    assert all(not item.is_holding for item in service.resolve(DataMode.LIVE).identities)


def test_universe_falls_back_only_to_previous_success() -> None:
    previous = NewsUniverseSnapshotRecord(
        id="news-universe-live-previous",
        screening_id="old-screen",
        market_snapshot_id="old-market",
        mode=DataMode.LIVE,
        source_state="latest_screening",
        identities=(
            UniverseSymbolRecord("AAPL", "Apple Inc.", "Technology", "320193", 1, True, True),
        ),
        created_at=NOW,
    )
    repository = _Repository(previous)

    universe = NewsUniverseService(
        _Screenings(None, RuntimeError("screening read failed")),
        _Data(_universe_frame(1)),
        repository,
        clock=lambda: NOW,
    ).resolve(DataMode.LIVE)

    assert universe.source_state == "previous_success"
    assert universe.snapshot_id == "news-universe-live-previous"
    assert universe.identities[0].ticker == "AAPL"
    assert repository.saved == {}


@pytest.mark.parametrize("failure_boundary", ["portfolio", "clock", "persist"])
def test_universe_does_not_fallback_for_non_source_failures(failure_boundary: str) -> None:
    previous = NewsUniverseSnapshotRecord(
        id="news-universe-live-previous",
        screening_id="old-screen",
        market_snapshot_id="old-market",
        mode=DataMode.LIVE,
        source_state="latest_screening",
        identities=(UniverseSymbolRecord("AAPL", "Apple Inc.", "Technology", None, 1, True, True),),
        created_at=NOW - timedelta(days=1),
    )
    portfolio = SimpleNamespace(default=lambda _mode: {"mode": "live", "positions": []})

    def healthy_clock() -> datetime:
        return NOW

    clock = healthy_clock
    repository = _Repository(previous)
    if failure_boundary == "portfolio":
        portfolio = SimpleNamespace(
            default=lambda _mode: (_ for _ in ()).throw(RuntimeError("portfolio"))
        )
    elif failure_boundary == "clock":

        def failing_clock() -> datetime:
            raise RuntimeError("clock")

        clock = failing_clock
    else:
        repository = _Repository(previous, save_error=RuntimeError("persist"))

    with pytest.raises(RuntimeError, match=f"^{failure_boundary}$"):
        NewsUniverseService(
            _Screenings(_screening_payload(2)),
            _Data(_universe_frame(2)),
            repository,
            portfolio=portfolio,
            clock=clock,
        ).resolve(DataMode.LIVE)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"id": "screen", "snapshot_id": "wrong", "mode": "live", "rows": []},
        {"id": "screen", "snapshot_id": "market-live-1", "mode": "demo", "rows": []},
        {
            "id": "screen",
            "snapshot_id": "market-live-1",
            "mode": "live",
            "rows": [{"ticker": "MISSING", "eligible": True, "rank": 1}],
        },
    ],
)
def test_universe_malformed_live_source_uses_no_partial_data(
    payload: dict[str, object] | None,
) -> None:
    with pytest.raises(NewsUniverseUnavailableError) as captured:
        NewsUniverseService(
            _Screenings(payload),
            _Data(_universe_frame(1)),
            _Repository(),
            clock=lambda: NOW,
        ).resolve(DataMode.LIVE)

    assert captured.value.code == "news_universe_unavailable"
    assert captured.value.details == {}


def test_universe_rejects_duplicate_tickers_in_screening() -> None:
    payload = _screening_payload(2)
    rows = list(payload["rows"])
    rows[1] = {**rows[1], "ticker": "T001"}
    payload["rows"] = rows

    with pytest.raises(NewsUniverseUnavailableError):
        NewsUniverseService(
            _Screenings(payload),
            _Data(_universe_frame(2)),
            _Repository(),
            clock=lambda: NOW,
        ).resolve(DataMode.LIVE)


def test_universe_rejects_duplicate_eligible_ranks() -> None:
    payload = _screening_payload(31)
    rows = list(payload["rows"])
    rows[1] = {**rows[1], "rank": 1}
    payload["rows"] = rows

    with pytest.raises(NewsUniverseUnavailableError):
        NewsUniverseService(
            _Screenings(payload),
            _Data(_universe_frame(31)),
            _Repository(),
            clock=lambda: NOW,
        ).resolve(DataMode.LIVE)


def test_universe_uses_cik_map_when_frame_value_is_missing() -> None:
    frame = _universe_frame(1)
    frame.loc[0, "cik"] = pd.NA

    universe = NewsUniverseService(
        _Screenings(_screening_payload(1)),
        _Data(frame),
        _Repository(),
        cik_by_ticker={"T001": "999"},
        clock=lambda: NOW,
    ).resolve(DataMode.LIVE)

    assert universe.identities[0].cik == "0000000999"
