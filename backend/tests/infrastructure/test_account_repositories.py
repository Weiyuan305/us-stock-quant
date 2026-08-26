from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from us_stock_quant.domain.account_ledger import AccountTransaction, TransactionType
from us_stock_quant.domain.execution_profile import ExecutionProfile, ShareMode
from us_stock_quant.infrastructure.account_repositories import AccountRepository
from us_stock_quant.infrastructure.database import Database


def _repository(path: Path) -> AccountRepository:
    database = Database.from_path(path)
    database.initialize()
    return AccountRepository(database)


def test_repository_appends_transactions_idempotently_and_replays(tmp_path: Path) -> None:
    repository = _repository(tmp_path / "quant.sqlite3")
    account = repository.create_account("Primary")
    transaction = AccountTransaction(
        id="tx-1",
        account_id=account["id"],
        sequence=1,
        occurred_at=datetime(2026, 8, 26, tzinfo=UTC),
        type=TransactionType.OPENING_CASH,
        amount=Decimal("1000"),
        currency="USD",
    )

    first = repository.append_transaction(transaction, idempotency_key="manual-1")
    repeated = repository.append_transaction(transaction, idempotency_key="manual-1")

    assert first == repeated
    assert repository.ledger(account["id"]).cash == Decimal("1000")
    assert len(repository.list_transactions(account["id"])) == 1


def test_repository_rejects_idempotency_collision_and_cross_account_reversal(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path / "quant.sqlite3")
    first_account = repository.create_account("First")
    second_account = repository.create_account("Second")
    first = AccountTransaction(
        id="tx-1",
        account_id=first_account["id"],
        sequence=1,
        occurred_at=datetime(2026, 8, 26, tzinfo=UTC),
        type=TransactionType.OPENING_CASH,
        amount=Decimal("1000"),
        currency="USD",
    )
    repository.append_transaction(first, idempotency_key="same-key")
    collision = AccountTransaction(
        id="tx-2",
        account_id=first_account["id"],
        sequence=2,
        occurred_at=datetime(2026, 8, 27, tzinfo=UTC),
        type=TransactionType.DEPOSIT,
        amount=Decimal("500"),
        currency="USD",
    )
    with pytest.raises(ValueError, match="idempotency"):
        repository.append_transaction(collision, idempotency_key="same-key")
    reversal = AccountTransaction(
        id="tx-3",
        account_id=second_account["id"],
        sequence=1,
        occurred_at=datetime(2026, 8, 28, tzinfo=UTC),
        type=TransactionType.REVERSAL,
        reversal_of="tx-1",
        currency="USD",
    )
    with pytest.raises(ValueError, match="same account"):
        repository.append_transaction(reversal, idempotency_key="reverse-1")


def test_repository_rejects_transactions_that_would_poison_ledger_replay(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path / "quant.sqlite3")
    account = repository.create_account("Valid ledger")
    impossible_sell = AccountTransaction(
        id="tx-impossible",
        account_id=str(account["id"]),
        sequence=1,
        occurred_at=datetime(2026, 8, 26, tzinfo=UTC),
        type=TransactionType.SELL,
        ticker="AAPL",
        quantity=Decimal("1"),
        price=Decimal("100"),
        currency="USD",
    )

    with pytest.raises(ValueError, match="insufficient shares"):
        repository.append_transaction(impossible_sell, idempotency_key="bad-sell")

    assert repository.list_transactions(str(account["id"])) == ()


def test_repository_rejects_transactions_that_would_make_cash_negative(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path / "quant.sqlite3")
    account = repository.create_account("Cash constrained")
    account_id = str(account["id"])
    repository.append_transaction(
        AccountTransaction(
            id="tx-opening",
            account_id=account_id,
            sequence=1,
            occurred_at=datetime(2026, 8, 26, tzinfo=UTC),
            type=TransactionType.OPENING_CASH,
            amount=Decimal("100"),
            currency="USD",
        ),
        idempotency_key="opening",
    )
    unaffordable_buy = AccountTransaction(
        id="tx-unaffordable",
        account_id=account_id,
        sequence=2,
        occurred_at=datetime(2026, 8, 27, tzinfo=UTC),
        type=TransactionType.BUY,
        ticker="AAPL",
        quantity=Decimal("2"),
        price=Decimal("60"),
        currency="USD",
    )

    with pytest.raises(ValueError, match="insufficient cash"):
        repository.append_transaction(unaffordable_buy, idempotency_key="bad-buy")

    assert repository.ledger(account_id).cash == Decimal("100")
    assert len(repository.list_transactions(account_id)) == 1


def test_repository_rejects_changed_payload_and_duplicate_reversal(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path / "quant.sqlite3")
    account = repository.create_account("Idempotent")
    opening = AccountTransaction(
        id="tx-opening",
        account_id=str(account["id"]),
        sequence=1,
        occurred_at=datetime(2026, 8, 26, tzinfo=UTC),
        type=TransactionType.OPENING_CASH,
        amount=Decimal("1000"),
        currency="USD",
    )
    repository.append_transaction(opening, idempotency_key="same")
    changed = AccountTransaction(
        id="tx-opening",
        account_id=str(account["id"]),
        sequence=2,
        occurred_at=opening.occurred_at,
        type=TransactionType.OPENING_CASH,
        amount=Decimal("2000"),
        currency="USD",
    )
    with pytest.raises(ValueError, match="payload"):
        repository.append_transaction(changed, idempotency_key="same")

    first_reversal = AccountTransaction(
        id="tx-reversal-1",
        account_id=str(account["id"]),
        sequence=2,
        occurred_at=datetime(2026, 8, 27, tzinfo=UTC),
        type=TransactionType.REVERSAL,
        reversal_of=opening.id,
        currency="USD",
    )
    repository.append_transaction(first_reversal, idempotency_key="reverse-1")
    duplicate_reversal = AccountTransaction(
        id="tx-reversal-2",
        account_id=str(account["id"]),
        sequence=3,
        occurred_at=datetime(2026, 8, 28, tzinfo=UTC),
        type=TransactionType.REVERSAL,
        reversal_of=opening.id,
        currency="USD",
    )
    with pytest.raises(ValueError, match="already reversed"):
        repository.append_transaction(duplicate_reversal, idempotency_key="reverse-2")


def test_repository_versions_and_activates_execution_profiles(tmp_path: Path) -> None:
    repository = _repository(tmp_path / "quant.sqlite3")
    account = repository.create_account("Primary")
    profile = ExecutionProfile.create(
        account_id=account["id"],
        share_mode=ShareMode.WHOLE,
        quantity_increment=Decimal("1"),
    )

    saved = repository.save_execution_profile(profile)

    assert saved["version"] == 1
    assert repository.active_execution_profile(account["id"]).id == profile.id
    assert repository.list_execution_profiles(account["id"])[0]["checksum"] == profile.checksum


def test_repository_records_daily_valuation_idempotently(tmp_path: Path) -> None:
    repository = _repository(tmp_path / "quant.sqlite3")
    account = repository.create_account("Valued")
    repository.append_transaction(
        AccountTransaction(
            id="tx-opening",
            account_id=str(account["id"]),
            sequence=1,
            occurred_at=datetime(2026, 8, 26, tzinfo=UTC),
            type=TransactionType.OPENING_CASH,
            amount=Decimal("1000"),
            currency="USD",
        ),
        idempotency_key="opening",
    )
    state = {
        "total_value": "1000",
        "cash": "1000",
        "positions": [],
        "benchmark_price": "650",
        "valuation_state": "complete",
    }

    first = repository.save_daily_snapshot(str(account["id"]), date(2026, 8, 26), state)
    repeated = repository.save_daily_snapshot(str(account["id"]), date(2026, 8, 26), state)

    assert repeated == first
    assert first["ledger_sequence"] == 1
    assert repository.list_daily_snapshots(str(account["id"])) == (first,)

    revised = repository.save_daily_snapshot(
        str(account["id"]),
        date(2026, 8, 26),
        {**state, "total_value": "1001"},
    )
    assert revised["id"] != first["id"]
    assert len(repository.list_daily_snapshots(str(account["id"]))) == 2
