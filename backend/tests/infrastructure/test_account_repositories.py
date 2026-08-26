from __future__ import annotations

from datetime import UTC, datetime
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

