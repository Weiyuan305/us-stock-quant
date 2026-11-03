from __future__ import annotations

import hashlib
import sqlite3
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import event, func, select

from us_stock_quant.application.corporate_action_evidence import (
    CorporateActionCoverage,
    CorporateActionEvidenceService,
    build_split_adjustment_check,
)
from us_stock_quant.domain.market_evidence import (
    CorporateActionCandidate,
    CorporateActionSupport,
    EvidenceRequest,
    SplitAdjustmentCheck,
)
from us_stock_quant.infrastructure.alpaca_corporate_actions_provider import CorporateActionCapture
from us_stock_quant.infrastructure.alpaca_sip_provider import CapturedPage, EvidenceProviderError
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.market_evidence_repositories import MarketEvidenceRepository
from us_stock_quant.infrastructure.market_evidence_store import MarketEvidenceStore
from us_stock_quant.infrastructure.orm import (
    CorporateActionEventORM,
    CorporateActionMatchORM,
    MarketEvidenceReceiptORM,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError

NOW = datetime(2024, 6, 12, 12, tzinfo=UTC)


def split(
    provider: str,
    ratio: str = "10",
    *,
    received_at: datetime = NOW,
    declaration_date: date = date(2024, 5, 22),
) -> CorporateActionCandidate:
    return CorporateActionCandidate.create(
        provider=provider,
        provider_event_id=f"{provider}-split-{ratio}",
        ticker="NVDA",
        action_type="split",
        declaration_date=declaration_date,
        effective_date=date(2024, 6, 10),
        record_date=date(2024, 6, 7),
        payable_date=date(2024, 6, 7),
        ratio=Decimal(ratio),
        cash=None,
        currency=None,
        received_at=received_at,
    )


def dividend(provider: str, cash: str = "0.25", currency: str = "USD") -> CorporateActionCandidate:
    return CorporateActionCandidate.create(
        provider=provider,
        provider_event_id=f"{provider}-dividend",
        ticker="AAPL",
        action_type="dividend",
        declaration_date=date(2024, 5, 2),
        effective_date=date(2024, 5, 10),
        record_date=date(2024, 5, 13),
        payable_date=date(2024, 5, 16),
        ratio=None,
        cash=Decimal(cash),
        currency=currency,
        received_at=NOW,
    )


def service(tmp_path: Path, *, fail_before_commit=None) -> CorporateActionEvidenceService:  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    with database.session_factory.begin() as session:
        for sequence, (receipt_id, provider) in enumerate(
            (
                ("a" * 64, "alpaca_corporate_actions"),
                ("b" * 64, "massive_corporate_actions"),
            )
        ):
            session.add(
                MarketEvidenceReceiptORM(
                    id=receipt_id,
                    provider=provider,
                    kind="corporate_actions",
                    request_checksum=("c" if sequence == 0 else "f") * 64,
                    content_checksum=("d" if sequence == 0 else "0") * 64,
                    request_json={},
                    page_checksums_json=["e" * 64],
                    parser_version="test-v1",
                    relative_path=f"market-evidence/{receipt_id}",
                    received_at=NOW,
                    created_at=NOW,
                )
            )
    return CorporateActionEvidenceService(database, fail_before_commit=fail_before_commit)


def test_two_exact_sources_confirm_split_and_dividend_atomically(tmp_path: Path) -> None:
    evidence = service(tmp_path)
    result = evidence.persist(
        alpaca=(split("alpaca_corporate_actions"), dividend("alpaca_corporate_actions")),
        massive=(split("massive_corporate_actions"), dividend("massive_corporate_actions")),
        receipt_ids={"alpaca_corporate_actions": "a" * 64, "massive_corporate_actions": "b" * 64},
        as_of=NOW,
    )
    assert isinstance(result, CorporateActionCoverage)
    assert result.formal_available is True
    assert [item.status for item in result.matches] == ["confirmed", "confirmed"]
    assert str(next(item for item in result.matches if item.action_type == "split").ratio) == "1E+1"
    assert {item.record_date for item in result.records} == {
        date(2024, 5, 13),
        date(2024, 6, 7),
    }
    assert {item.payable_date for item in result.records} == {
        date(2024, 5, 16),
        date(2024, 6, 7),
    }
    with evidence.database.session_factory() as session:
        stored = session.scalars(select(CorporateActionEventORM)).all()
    assert {item.record_date for item in stored} == {
        date(2024, 5, 13),
        date(2024, 6, 7),
    }
    assert {item.payable_date for item in stored} == {
        date(2024, 5, 16),
        date(2024, 6, 7),
    }
    restored = evidence.confirmed_coverage(
        symbols=("AAPL", "NVDA"),
        start=date(2024, 5, 1),
        end=date(2024, 6, 30),
        as_of=NOW,
    )
    assert restored == result


def test_primary_dividend_round_trips_unknown_settlement_dates(tmp_path: Path) -> None:
    evidence = service(tmp_path)
    candidate = CorporateActionCandidate.create(
        provider="alpaca_corporate_actions",
        provider_event_id="alpaca-dividend-without-settlement-dates",
        ticker="AAPL",
        action_type="dividend",
        declaration_date=date(2024, 5, 2),
        effective_date=date(2024, 5, 10),
        record_date=None,
        payable_date=None,
        ratio=None,
        cash=Decimal("0.25"),
        currency="USD",
        received_at=NOW,
    )

    persisted = evidence.persist(
        alpaca=(candidate,),
        receipt_ids={"alpaca_corporate_actions": "a" * 64},
        as_of=NOW,
    )
    restored = evidence.confirmed_coverage(
        symbols=("AAPL",),
        start=date(2024, 5, 1),
        end=date(2024, 5, 31),
        as_of=NOW,
    )

    assert persisted.formal_available is True
    assert restored.records[0].record_date is None
    assert restored.records[0].payable_date is None


def test_primary_foreign_dividend_without_currency_is_incomplete(tmp_path: Path) -> None:
    evidence = service(tmp_path)
    candidate = CorporateActionCandidate.create(
        provider="alpaca_corporate_actions",
        provider_event_id="alpaca-foreign-dividend-without-currency",
        ticker="ACN",
        action_type="dividend",
        declaration_date=date(2024, 5, 2),
        effective_date=date(2024, 5, 10),
        record_date=date(2024, 5, 13),
        payable_date=date(2024, 5, 16),
        ratio=None,
        cash=Decimal("0.25"),
        currency=None,
        received_at=NOW,
    )

    result = evidence.persist(
        alpaca=(candidate,),
        receipt_ids={"alpaca_corporate_actions": "a" * 64},
        as_of=NOW,
    )

    assert result.formal_available is False
    assert result.matches[0].status == "incomplete"
    assert result.matches[0].currency is None


def test_primary_duplicate_dividend_economics_preserve_all_source_records(
    tmp_path: Path,
) -> None:
    def candidate(event_id: str, payable_date: date) -> CorporateActionCandidate:
        return CorporateActionCandidate.create(
            provider="alpaca_corporate_actions",
            provider_event_id=event_id,
            ticker="QQQ",
            action_type="dividend",
            declaration_date=date(2022, 9, 1),
            effective_date=date(2022, 9, 19),
            record_date=date(2022, 9, 20),
            payable_date=payable_date,
            ratio=None,
            cash=Decimal("0.51856"),
            currency="USD",
            received_at=NOW,
        )

    service_instance = service(tmp_path)
    result = service_instance.persist(
        alpaca=(
            candidate("alpaca-qqq-dividend-original", date(2022, 9, 23)),
            candidate("alpaca-qqq-dividend-corrected", date(2022, 10, 31)),
        ),
        receipt_ids={"alpaca_corporate_actions": "a" * 64},
        as_of=NOW,
    )

    assert result.formal_available is True
    assert result.matches[0].status == "confirmed_primary"
    assert len(result.matches[0].source_event_checksums) == 2
    assert len(result.records) == 2
    restored = service_instance.confirmed_coverage(
        symbols=("QQQ",),
        start=date(2022, 9, 19),
        end=date(2022, 9, 19),
        as_of=NOW,
    )
    assert restored.matches == result.matches


def test_primary_same_day_dividends_with_different_cash_remain_ambiguous(
    tmp_path: Path,
) -> None:
    result = service(tmp_path).persist(
        alpaca=(
            dividend("alpaca_corporate_actions", "0.25"),
            CorporateActionCandidate.create(
                provider="alpaca_corporate_actions",
                provider_event_id="alpaca-special-dividend",
                ticker="AAPL",
                action_type="dividend",
                declaration_date=date(2024, 5, 2),
                effective_date=date(2024, 5, 10),
                record_date=date(2024, 5, 13),
                payable_date=date(2024, 5, 16),
                ratio=None,
                cash=Decimal("0.50"),
                currency="USD",
                received_at=NOW,
            ),
        ),
        receipt_ids={"alpaca_corporate_actions": "a" * 64},
        as_of=NOW,
    )

    assert result.formal_available is False
    assert result.matches[0].status == "ambiguous"
    assert len(result.matches[0].source_event_checksums) == 2


def test_dual_source_same_day_dividends_are_confirmed_as_distinct_events(
    tmp_path: Path,
) -> None:
    alpaca_regular = dividend("alpaca_corporate_actions", "0.25", currency="USD")
    alpaca_special = CorporateActionCandidate.create(
        provider="alpaca_corporate_actions",
        provider_event_id="alpaca-special-dividend",
        ticker="AAPL",
        action_type="dividend",
        declaration_date=date(2024, 5, 2),
        effective_date=date(2024, 5, 10),
        record_date=date(2024, 5, 13),
        payable_date=date(2024, 5, 16),
        ratio=None,
        cash=Decimal("0.50"),
        currency=None,
        received_at=NOW,
    )

    def massive(event_id: str, cash: str) -> CorporateActionCandidate:
        return CorporateActionCandidate.create(
            provider="massive_corporate_actions",
            provider_event_id=event_id,
            ticker="AAPL",
            action_type="dividend",
            declaration_date=None,
            effective_date=date(2024, 5, 10),
            record_date=date(2024, 5, 13),
            payable_date=date(2024, 5, 17),
            ratio=None,
            cash=Decimal(cash),
            currency="USD",
            received_at=NOW,
        )

    evidence = service(tmp_path)
    result = evidence.persist(
        alpaca=(alpaca_regular, alpaca_special),
        massive_confirmations=(
            massive("massive-regular-dividend", "0.25"),
            massive("massive-special-dividend", "0.50"),
        ),
        twelve_split_checks=(),
        support_records=(),
        receipt_ids={
            "alpaca_corporate_actions": "a" * 64,
            "massive_corporate_actions": "b" * 64,
        },
        as_of=NOW,
    )

    assert result.formal_available is True
    assert [match.status for match in result.matches] == ["confirmed", "confirmed"]
    assert [match.cash for match in result.matches] == [Decimal("0.25"), Decimal("0.5")]
    restored = evidence.confirmed_coverage(
        symbols=("AAPL",),
        start=date(2024, 5, 10),
        end=date(2024, 5, 10),
        as_of=NOW,
    )
    assert restored.matches == result.matches


def test_dual_source_unmatched_dividend_stays_incomplete(tmp_path: Path) -> None:
    evidence = service(tmp_path)
    result = evidence.persist(
        alpaca=(dividend("alpaca_corporate_actions", "0.25"),),
        massive_confirmations=(),
        twelve_split_checks=(),
        support_records=(),
        receipt_ids={
            "alpaca_corporate_actions": "a" * 64,
            "massive_corporate_actions": "b" * 64,
        },
        as_of=NOW,
    )

    assert result.formal_available is False
    assert result.matches[0].status == "incomplete"


def test_sources_can_confirm_economics_with_different_processing_dates(tmp_path: Path) -> None:
    result = service(tmp_path).persist(
        alpaca=(
            split(
                "alpaca_corporate_actions",
                declaration_date=date(2024, 6, 12),
            ),
        ),
        massive=(split("massive_corporate_actions"),),
        receipt_ids={
            "alpaca_corporate_actions": "a" * 64,
            "massive_corporate_actions": "b" * 64,
        },
        as_of=NOW,
    )

    assert result.formal_available is True
    assert result.matches[0].status == "confirmed"


@pytest.mark.parametrize(
    "alpaca,massive,status",
    [
        (
            (dividend("alpaca_corporate_actions"),),
            (dividend("massive_corporate_actions", "0.26"),),
            "conflict",
        ),
        ((split("alpaca_corporate_actions"),), (), "single_source"),
        (
            (split("alpaca_corporate_actions", received_at=NOW + timedelta(days=1)),),
            (split("massive_corporate_actions"),),
            "late",
        ),
        (
            (split("alpaca_corporate_actions"), split("alpaca_corporate_actions", "2")),
            (split("massive_corporate_actions"),),
            "ambiguous",
        ),
    ],
)
def test_non_exact_evidence_never_becomes_formal(
    tmp_path: Path, alpaca, massive, status: str
) -> None:  # type: ignore[no-untyped-def]
    result = service(tmp_path).persist(
        alpaca=alpaca,
        massive=massive,
        receipt_ids={"alpaca_corporate_actions": "a" * 64, "massive_corporate_actions": "b" * 64},
        as_of=NOW,
    )
    assert result.formal_available is False
    assert result.matches[0].status == status


def test_persistence_failure_rolls_back_events_and_matches(tmp_path: Path) -> None:
    def fail() -> None:
        raise RuntimeError("injected match failure")

    evidence = service(tmp_path, fail_before_commit=fail)
    with pytest.raises(RuntimeError, match="injected"):
        evidence.persist(
            alpaca=(split("alpaca_corporate_actions"),),
            massive=(split("massive_corporate_actions"),),
            receipt_ids={
                "alpaca_corporate_actions": "a" * 64,
                "massive_corporate_actions": "b" * 64,
            },
            as_of=NOW,
        )
    with evidence.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(CorporateActionEventORM)) == 0
        assert session.scalar(select(func.count()).select_from(CorporateActionMatchORM)) == 0


def test_exact_retry_is_idempotent_and_returns_same_match(tmp_path: Path) -> None:
    evidence = service(tmp_path)
    arguments = {
        "alpaca": (split("alpaca_corporate_actions"),),
        "massive": (split("massive_corporate_actions"),),
        "receipt_ids": {
            "alpaca_corporate_actions": "a" * 64,
            "massive_corporate_actions": "b" * 64,
        },
        "as_of": NOW,
    }
    first = evidence.persist(**arguments)
    second = evidence.persist(**arguments)
    assert second == first
    with evidence.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(CorporateActionEventORM)) == 2
        assert session.scalar(select(func.count()).select_from(CorporateActionMatchORM)) == 1


def test_formal_retry_with_new_receipt_time_reuses_immutable_event(tmp_path: Path) -> None:
    evidence = service(tmp_path)
    first_candidate = dividend("alpaca_corporate_actions")
    second_candidate = CorporateActionCandidate.create(
        provider=first_candidate.provider,
        provider_event_id=first_candidate.provider_event_id,
        ticker=first_candidate.ticker,
        action_type=first_candidate.action_type,
        declaration_date=first_candidate.declaration_date,
        effective_date=first_candidate.effective_date,
        record_date=first_candidate.record_date,
        payable_date=first_candidate.payable_date,
        ratio=first_candidate.ratio,
        cash=first_candidate.cash,
        currency=first_candidate.currency,
        received_at=NOW + timedelta(minutes=1),
    )
    first = evidence.persist(
        alpaca=(first_candidate,),
        receipt_ids={"alpaca_corporate_actions": "a" * 64},
        as_of=NOW,
    )
    second = evidence.persist(
        alpaca=(second_candidate,),
        receipt_ids={"alpaca_corporate_actions": "a" * 64},
        as_of=NOW + timedelta(minutes=1),
    )

    assert second.matches == first.matches
    assert second.records == first.records
    with evidence.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(CorporateActionEventORM)) == 1
        assert session.scalar(select(func.count()).select_from(CorporateActionMatchORM)) == 1


def test_formal_persist_reserves_sqlite_writer_before_receipt_reads(tmp_path: Path) -> None:
    evidence = service(tmp_path)
    database_path = tmp_path / "quant.sqlite3"
    with sqlite3.connect(database_path) as setup:
        setup.execute("CREATE TABLE corporate_action_writer_probe (id INTEGER PRIMARY KEY)")
    competing = sqlite3.connect(database_path)
    competing.execute("PRAGMA busy_timeout=0")
    observed: list[str] = []

    def attempt_competing_write(
        _connection,  # type: ignore[no-untyped-def]
        _cursor,  # type: ignore[no-untyped-def]
        statement: str,
        _parameters,  # type: ignore[no-untyped-def]
        _context,  # type: ignore[no-untyped-def]
        _executemany: bool,
    ) -> None:
        if observed or "FROM market_evidence_receipts" not in statement:
            return
        try:
            competing.execute("INSERT INTO corporate_action_writer_probe DEFAULT VALUES")
            competing.commit()
        except sqlite3.OperationalError as error:
            competing.rollback()
            if "locked" not in str(error).lower():
                raise
            observed.append("writer_reserved")
        else:
            observed.append("competing_write_committed")

    event.listen(evidence.database.engine, "after_cursor_execute", attempt_competing_write)
    try:
        result = evidence.persist(
            alpaca=(dividend("alpaca_corporate_actions"),),
            receipt_ids={"alpaca_corporate_actions": "a" * 64},
            as_of=NOW,
        )
    finally:
        event.remove(evidence.database.engine, "after_cursor_execute", attempt_competing_write)
        competing.close()

    assert observed == ["writer_reserved"]
    assert len(result.records) == 1


def test_formal_persist_chunks_identity_lookup_below_sqlite_variable_limit(
    tmp_path: Path,
) -> None:
    evidence = service(tmp_path)
    engine = evidence.database.engine
    engine.dispose()

    def lower_variable_limit(dbapi_connection, _connection_record) -> None:  # type: ignore[no-untyped-def]
        dbapi_connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 600)

    event.listen(engine, "connect", lower_variable_limit)
    candidates = tuple(
        CorporateActionCandidate.create(
            provider="alpaca_corporate_actions",
            provider_event_id=f"event-{index:04d}",
            ticker=f"T{index:04d}",
            action_type="dividend",
            declaration_date=date(2024, 5, 2),
            effective_date=date(2024, 5, 10),
            record_date=date(2024, 5, 13),
            payable_date=date(2024, 5, 16),
            ratio=None,
            cash=Decimal("0.25"),
            currency="USD",
            received_at=NOW,
        )
        for index in range(700)
    )
    try:
        result = evidence.persist(
            alpaca=candidates,
            receipt_ids={"alpaca_corporate_actions": "a" * 64},
            as_of=NOW,
        )
    finally:
        event.remove(engine, "connect", lower_variable_limit)

    assert len(result.records) == 700
    assert len(result.matches) == 700
    restored = evidence.confirmed_coverage(
        symbols=tuple(candidate.ticker for candidate in candidates),
        start=date(2024, 5, 10),
        end=date(2024, 5, 10),
        as_of=NOW,
    )
    assert len(restored.records) == 700
    assert len(restored.matches) == 700


def test_formal_retry_rejects_changed_economics_for_same_provider_event(
    tmp_path: Path,
) -> None:
    evidence = service(tmp_path)
    original = dividend("alpaca_corporate_actions")
    evidence.persist(
        alpaca=(original,),
        receipt_ids={"alpaca_corporate_actions": "a" * 64},
        as_of=NOW,
    )
    changed = CorporateActionCandidate.create(
        provider=original.provider,
        provider_event_id=original.provider_event_id,
        ticker=original.ticker,
        action_type=original.action_type,
        declaration_date=original.declaration_date,
        effective_date=original.effective_date,
        record_date=original.record_date,
        payable_date=original.payable_date,
        ratio=None,
        cash=Decimal("0.30"),
        currency=original.currency,
        received_at=NOW + timedelta(minutes=1),
    )

    with pytest.raises(ValueError, match="immutable corporate action event conflict"):
        evidence.persist(
            alpaca=(changed,),
            receipt_ids={"alpaca_corporate_actions": "a" * 64},
            as_of=NOW + timedelta(minutes=1),
        )


def test_later_two_source_confirmation_supersedes_prior_single_source_state(
    tmp_path: Path,
) -> None:
    evidence = service(tmp_path)
    partial = evidence.persist(
        alpaca=(),
        massive=(split("massive_corporate_actions", received_at=NOW - timedelta(minutes=2)),),
        receipt_ids={"massive_corporate_actions": "b" * 64},
        as_of=NOW - timedelta(minutes=1),
    )
    confirmed = evidence.persist(
        alpaca=(split("alpaca_corporate_actions"),),
        massive=(split("massive_corporate_actions"),),
        receipt_ids={
            "alpaca_corporate_actions": "a" * 64,
            "massive_corporate_actions": "b" * 64,
        },
        as_of=NOW,
    )

    assert partial.matches[0].status == "single_source"
    assert confirmed.matches[0].status == "confirmed"
    restored = evidence.confirmed_coverage(
        symbols=("NVDA",),
        start=date(2024, 6, 10),
        end=date(2024, 6, 10),
        as_of=NOW,
    )
    assert restored.formal_available is True
    assert [item.status for item in restored.matches] == ["confirmed"]


def test_same_timestamp_confirmation_supersedes_partial_source_record(tmp_path: Path) -> None:
    evidence = service(tmp_path)

    def candidate(provider: str) -> CorporateActionCandidate:
        return CorporateActionCandidate.create(
            provider=provider,
            provider_event_id=f"{provider}-same-time-0",
            ticker="AAPL",
            action_type="dividend",
            declaration_date=date(2024, 5, 2),
            effective_date=date(2024, 5, 10),
            record_date=date(2024, 5, 13),
            payable_date=date(2024, 5, 16),
            ratio=None,
            cash=Decimal("0.25"),
            currency="USD",
            received_at=NOW,
        )

    alpaca = candidate("alpaca_corporate_actions")
    massive = candidate("massive_corporate_actions")
    partial = evidence.persist(
        alpaca=(),
        massive_confirmations=(massive,),
        receipt_ids={"massive_corporate_actions": "b" * 64},
        as_of=NOW,
    )
    confirmed = evidence.persist(
        alpaca=(alpaca,),
        massive_confirmations=(massive,),
        receipt_ids={
            "alpaca_corporate_actions": "a" * 64,
            "massive_corporate_actions": "b" * 64,
        },
        as_of=NOW,
    )

    assert partial.matches[0].status == "incomplete"
    assert confirmed.matches[0].status == "confirmed"
    restored = evidence.confirmed_coverage(
        symbols=("AAPL",),
        start=date(2024, 5, 10),
        end=date(2024, 5, 10),
        as_of=NOW,
    )
    assert restored.formal_available is True
    assert [item.status for item in restored.matches] == ["confirmed"]


def test_only_public_ticker_and_date_scope_is_exposed_to_providers(tmp_path: Path) -> None:
    calls: list[tuple[tuple[str, ...], date, date]] = []

    class Provider:
        def fetch(self, *, symbols: tuple[str, ...], start: date, end: date):  # type: ignore[no-untyped-def]
            calls.append((symbols, start, end))
            return ()

    evidence = service(tmp_path)
    evidence.refresh(
        symbols=("AAPL", "NVDA"),
        start=date(2024, 5, 1),
        end=date(2024, 6, 30),
        alpaca=Provider(),
        massive=Provider(),
    )
    assert calls == [
        (("AAPL", "NVDA"), date(2024, 5, 1), date(2024, 6, 30)),
        (("AAPL", "NVDA"), date(2024, 5, 1), date(2024, 6, 30)),
    ]


def test_refresh_persists_two_raw_receipts_before_confirmed_match(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    repository = MarketEvidenceRepository(database, MarketEvidenceStore(tmp_path / "runtime"))
    evidence = CorporateActionEvidenceService(database, receipt_repository=repository)

    class Provider:
        def __init__(self, provider: str, candidate: CorporateActionCandidate) -> None:
            request = EvidenceRequest.corporate_actions(
                provider, ("NVDA",), date(2024, 5, 1), date(2024, 6, 30)
            )
            raw = f'{{"provider":"{provider}"}}'.encode()
            self.capture = CorporateActionCapture(
                request=request,
                pages=(CapturedPage(1, raw, hashlib.sha256(raw).hexdigest()),),
                items=(candidate,),
                received_at=NOW,
                parser_version=f"{provider}-v1",
            )

        def fetch(self, **_scope: object) -> CorporateActionCapture:
            return self.capture

    result = evidence.refresh(
        symbols=("NVDA",),
        start=date(2024, 5, 1),
        end=date(2024, 6, 30),
        alpaca=Provider("alpaca_corporate_actions", split("alpaca_corporate_actions")),
        massive=Provider("massive_corporate_actions", split("massive_corporate_actions")),
    )

    assert result.formal_available is True
    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(MarketEvidenceReceiptORM)) == 2
        receipt_ids = tuple(session.scalars(select(MarketEvidenceReceiptORM.id)))
    assert len(receipt_ids) == 2
    assert all(repository.receipt_path(receipt_id).is_file() for receipt_id in receipt_ids)


def test_refresh_persists_massive_when_alpaca_entitlement_is_unavailable(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    repository = MarketEvidenceRepository(database, MarketEvidenceStore(tmp_path / "runtime"))
    evidence = CorporateActionEvidenceService(database, receipt_repository=repository)

    class UnavailableAlpaca:
        def fetch(self, **_scope: object) -> CorporateActionCapture:
            raise EvidenceProviderError("evidence_entitlement_unavailable", False)

    class AvailableMassive:
        def fetch(self, **_scope: object) -> CorporateActionCapture:
            request = EvidenceRequest.corporate_actions(
                "massive_corporate_actions", ("NVDA",), date(2024, 5, 1), date(2024, 6, 30)
            )
            raw = b'{"provider":"massive_corporate_actions"}'
            return CorporateActionCapture(
                request=request,
                pages=(CapturedPage(1, raw, hashlib.sha256(raw).hexdigest()),),
                items=(split("massive_corporate_actions"),),
                received_at=NOW,
                parser_version="massive-corporate-actions-v2",
            )

    result = evidence.refresh(
        symbols=("NVDA",),
        start=date(2024, 5, 1),
        end=date(2024, 6, 30),
        alpaca=UnavailableAlpaca(),
        massive=AvailableMassive(),
    )

    assert result.formal_available is False
    assert [item.status for item in result.matches] == ["single_source"]
    assert [(item.provider, item.code) for item in result.provider_failures] == [
        ("alpaca_corporate_actions", "evidence_entitlement_unavailable")
    ]
    with database.session_factory() as session:
        receipts = session.scalars(select(MarketEvidenceReceiptORM)).all()
        events = session.scalars(select(CorporateActionEventORM)).all()
    assert [item.provider for item in receipts] == ["massive_corporate_actions"]
    assert [item.provider for item in events] == ["massive_corporate_actions"]


def test_split_requires_alpaca_primary_and_twelve_split_confirmation(
    tmp_path: Path,
) -> None:
    evidence = service(tmp_path)
    primary = CorporateActionCandidate.create(
        provider="alpaca_corporate_actions",
        provider_event_id="alpaca-intc-split",
        ticker="INTC",
        action_type="split",
        declaration_date=date(2024, 5, 1),
        effective_date=date(2024, 6, 1),
        record_date=date(2024, 6, 1),
        payable_date=date(2024, 6, 1),
        ratio=Decimal("2"),
        cash=None,
        currency=None,
        received_at=NOW,
    )
    secondary = SplitAdjustmentCheck.create(
        ticker="INTC",
        effective_date=date(2024, 6, 1),
        ratio=Decimal("2"),
        raw_receipt_id="b" * 64,
        adjusted_receipt_id="c" * 64,
        observed_at=NOW,
    )

    coverage = evidence.persist(
        alpaca=(primary,),
        twelve_split_checks=(secondary,),
        support_records=(),
        receipt_ids={"alpaca_corporate_actions": "a" * 64},
        as_of=NOW,
    )

    assert coverage.formal_available
    assert coverage.matches[0].status == "confirmed"
    assert secondary.checksum in coverage.matches[0].source_event_checksums


def test_formal_refresh_builds_split_checks_after_capturing_alpaca(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    repository = MarketEvidenceRepository(database, MarketEvidenceStore(tmp_path / "runtime"))
    evidence = CorporateActionEvidenceService(database, receipt_repository=repository)
    primary = split("alpaca_corporate_actions")

    class Provider:
        def fetch(self, **_scope: object) -> CorporateActionCapture:
            request = EvidenceRequest.corporate_actions(
                "alpaca_corporate_actions", ("NVDA",), date(2024, 5, 1), date(2024, 6, 30)
            )
            raw = b'{"provider":"alpaca_corporate_actions"}'
            return CorporateActionCapture(
                request=request,
                pages=(CapturedPage(1, raw, hashlib.sha256(raw).hexdigest()),),
                items=(primary,),
                received_at=NOW,
                parser_version="alpaca-corporate-actions-v4",
            )

    calls: list[tuple[tuple[CorporateActionCandidate, ...], datetime]] = []

    def build_checks(
        candidates: tuple[CorporateActionCandidate, ...], observed_at: datetime
    ) -> tuple[SplitAdjustmentCheck, ...]:
        calls.append((candidates, observed_at))
        return (
            SplitAdjustmentCheck.create(
                ticker="NVDA",
                effective_date=primary.effective_date,
                ratio=Decimal("10"),
                raw_receipt_id="b" * 64,
                adjusted_receipt_id="c" * 64,
                observed_at=observed_at,
            ),
        )

    result = evidence.refresh(
        symbols=("NVDA",),
        start=date(2024, 5, 1),
        end=date(2024, 6, 30),
        alpaca=Provider(),
        split_check_builder=build_checks,
    )

    assert calls == [((primary,), NOW)]
    assert result.formal_available is True
    assert [item.status for item in result.matches] == ["confirmed"]


def test_alpaca_dividend_with_complete_economics_is_confirmed_primary(
    tmp_path: Path,
) -> None:
    evidence = service(tmp_path)

    coverage = evidence.persist(
        alpaca=(dividend("alpaca_corporate_actions"),),
        twelve_split_checks=(),
        support_records=(),
        receipt_ids={"alpaca_corporate_actions": "a" * 64},
        as_of=NOW,
    )

    assert coverage.formal_available
    assert coverage.matches[0].status == "confirmed_primary"


def test_optional_twelve_absence_keeps_valid_alpaca_split_as_confirmed_primary(
    tmp_path: Path,
) -> None:
    evidence = service(tmp_path)

    coverage = evidence.persist(
        alpaca=(split("alpaca_corporate_actions"),),
        twelve_split_checks=(),
        support_records=(),
        receipt_ids={"alpaca_corporate_actions": "a" * 64},
        as_of=NOW,
    )

    assert coverage.formal_available
    assert coverage.matches[0].status == "confirmed_primary"


def test_support_record_without_exact_dividend_date_never_creates_an_action(
    tmp_path: Path,
) -> None:
    support = CorporateActionSupport.create(
        provider="sec_edgar",
        ticker="INTC",
        action_type="dividend",
        effective_date=None,
        evidence_id="d" * 64,
        available_at=NOW,
    )

    coverage = service(tmp_path).persist(
        alpaca=(),
        twelve_split_checks=(),
        support_records=(support,),
        receipt_ids={},
        as_of=NOW,
    )

    assert coverage.matches == ()
    assert not coverage.formal_available


def test_formal_refresh_fetches_only_alpaca_and_uses_twelve_split_check(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    repository = MarketEvidenceRepository(database, MarketEvidenceStore(tmp_path / "runtime"))
    evidence = CorporateActionEvidenceService(database, receipt_repository=repository)
    candidate = split("alpaca_corporate_actions")
    check = SplitAdjustmentCheck.create(
        ticker="NVDA",
        effective_date=candidate.effective_date,
        ratio=Decimal("10"),
        raw_receipt_id="b" * 64,
        adjusted_receipt_id="c" * 64,
        observed_at=NOW,
    )

    class Alpaca:
        def fetch(self, **_scope: object) -> CorporateActionCapture:
            request = EvidenceRequest.corporate_actions(
                "alpaca_corporate_actions",
                ("NVDA",),
                date(2024, 5, 1),
                date(2024, 6, 30),
            )
            raw = b'{"provider":"alpaca_corporate_actions"}'
            return CorporateActionCapture(
                request=request,
                pages=(CapturedPage(1, raw, hashlib.sha256(raw).hexdigest()),),
                items=(candidate,),
                received_at=NOW,
                parser_version="alpaca-corporate-actions-v1",
            )

    result = evidence.refresh(
        symbols=("NVDA",),
        start=date(2024, 5, 1),
        end=date(2024, 6, 30),
        alpaca=Alpaca(),
        twelve_split_checks=(check,),
    )

    assert result.formal_available
    assert result.matches[0].status == "confirmed"
    assert result.receipt_by_provider[0][0] == "alpaca_corporate_actions"
    with database.session_factory() as session:
        providers = tuple(session.scalars(select(MarketEvidenceReceiptORM.provider)))
    assert providers == ("alpaca_corporate_actions",)


def test_formal_refresh_automatically_captures_massive_dividend_confirmation(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    repository = MarketEvidenceRepository(database, MarketEvidenceStore(tmp_path / "runtime"))
    alpaca_candidate = CorporateActionCandidate.create(
        provider="alpaca_corporate_actions",
        provider_event_id="alpaca-acn-dividend",
        ticker="ACN",
        action_type="dividend",
        declaration_date=date(2024, 5, 2),
        effective_date=date(2024, 5, 10),
        record_date=date(2024, 5, 13),
        payable_date=date(2024, 5, 16),
        ratio=None,
        cash=Decimal("1.29"),
        currency=None,
        received_at=NOW,
    )
    massive_candidate = CorporateActionCandidate.create(
        provider="massive_corporate_actions",
        provider_event_id="massive-acn-dividend",
        ticker="ACN",
        action_type="dividend",
        declaration_date=None,
        effective_date=date(2024, 5, 10),
        record_date=date(2024, 5, 13),
        payable_date=date(2024, 5, 17),
        ratio=None,
        cash=Decimal("1.29"),
        currency="USD",
        received_at=NOW,
    )

    class Provider:
        def __init__(self, provider: str, item: CorporateActionCandidate) -> None:
            self.provider = provider
            self.item = item

        def fetch(self, **_scope: object) -> CorporateActionCapture:
            request = EvidenceRequest.corporate_actions(
                self.provider,  # type: ignore[arg-type]
                ("ACN",),
                date(2024, 5, 1),
                date(2024, 5, 31),
            )
            raw = f'{{"provider":"{self.provider}"}}'.encode()
            return CorporateActionCapture(
                request=request,
                pages=(CapturedPage(1, raw, hashlib.sha256(raw).hexdigest()),),
                items=(self.item,),
                received_at=NOW,
                parser_version=f"{self.provider}-test-v1",
            )

    evidence = CorporateActionEvidenceService(
        database,
        receipt_repository=repository,
        alpaca_provider=Provider("alpaca_corporate_actions", alpaca_candidate),
        massive_provider=Provider("massive_corporate_actions", massive_candidate),
    )

    result = evidence.refresh(
        symbols=("ACN",),
        start=date(2024, 5, 1),
        end=date(2024, 5, 31),
    )

    assert result.formal_available is True
    assert result.matches[0].status == "confirmed"
    assert result.matches[0].currency == "USD"
    assert tuple(provider for provider, _ in result.receipt_by_provider) == (
        "alpaca_corporate_actions",
        "massive_corporate_actions",
    )


def test_split_adjustment_check_is_derived_from_raw_and_adjusted_prices() -> None:
    candidate = CorporateActionCandidate.create(
        provider="alpaca_corporate_actions",
        provider_event_id="alpaca-intc-split",
        ticker="INTC",
        action_type="split",
        declaration_date=date(2024, 5, 1),
        effective_date=date(2024, 6, 1),
        record_date=date(2024, 6, 1),
        payable_date=date(2024, 6, 1),
        ratio=Decimal("2"),
        cash=None,
        currency=None,
        received_at=NOW,
    )
    raw = pd.DataFrame(
        [
            {
                "session": date(2024, 5, 31),
                "ticker": "INTC",
                "open": 100.0,
                "high": 102.0,
                "low": 98.0,
                "close": 100.0,
            },
            {
                "session": date(2024, 6, 3),
                "ticker": "INTC",
                "open": 50.0,
                "high": 51.0,
                "low": 49.0,
                "close": 50.0,
            },
        ]
    )
    adjusted = raw.copy()
    adjusted.loc[0, ["open", "high", "low", "close"]] /= 2

    check = build_split_adjustment_check(
        candidate,
        raw,
        adjusted,
        raw_receipt_id="b" * 64,
        adjusted_receipt_id="c" * 64,
        observed_at=NOW,
    )

    assert check.ratio == Decimal("2")


def test_split_adjustment_mismatch_has_the_exact_authority_state() -> None:
    candidate = split("alpaca_corporate_actions", ratio="10")
    raw = pd.DataFrame(
        [
            {
                "session": date(2024, 6, 7),
                "ticker": "NVDA",
                "open": 1000.0,
                "high": 1010.0,
                "low": 990.0,
                "close": 1000.0,
            },
            {
                "session": date(2024, 6, 10),
                "ticker": "NVDA",
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
            },
        ]
    )

    with pytest.raises(ProviderError) as captured:
        build_split_adjustment_check(
            candidate,
            raw,
            raw.copy(),
            raw_receipt_id="b" * 64,
            adjusted_receipt_id="c" * 64,
            observed_at=NOW,
        )

    assert captured.value.category == "evidence_mismatch"
