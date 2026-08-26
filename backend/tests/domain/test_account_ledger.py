from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from us_stock_quant.domain.account_ledger import AccountTransaction, TransactionType, replay_ledger


def _tx(
    sequence: int,
    kind: TransactionType,
    *,
    ticker: str | None = None,
    quantity: str | None = None,
    price: str | None = None,
    amount: str | None = None,
    reversal_of: str | None = None,
) -> AccountTransaction:
    return AccountTransaction(
        id=f"tx-{sequence}",
        account_id="account-1",
        sequence=sequence,
        occurred_at=datetime(2026, 8, 26, 9, 30, tzinfo=UTC),
        type=kind,
        ticker=ticker,
        quantity=None if quantity is None else Decimal(quantity),
        price=None if price is None else Decimal(price),
        amount=None if amount is None else Decimal(amount),
        currency="USD",
        reversal_of=reversal_of,
    )


def test_fifo_replay_reconstructs_cash_lots_and_realized_profit() -> None:
    state = replay_ledger(
        (
            _tx(1, TransactionType.OPENING_CASH, amount="10000"),
            _tx(2, TransactionType.BUY, ticker="AAPL", quantity="10", price="100"),
            _tx(3, TransactionType.BUY, ticker="AAPL", quantity="5", price="120"),
            _tx(4, TransactionType.SELL, ticker="AAPL", quantity="12", price="150"),
            _tx(5, TransactionType.DIVIDEND, ticker="AAPL", amount="15"),
            _tx(6, TransactionType.FEE, amount="5"),
            _tx(7, TransactionType.TAX, amount="3"),
        )
    )

    assert state.cash == Decimal("10207")
    assert state.positions["AAPL"].quantity == Decimal("3")
    assert state.positions["AAPL"].average_cost == Decimal("120")
    assert state.realized_profit == Decimal("560")
    assert state.fees == Decimal("5")
    assert state.taxes == Decimal("3")


def test_opening_position_split_and_reversal_are_auditable() -> None:
    original = _tx(2, TransactionType.BUY, ticker="NVDA", quantity="2", price="100")
    state = replay_ledger(
        (
            _tx(1, TransactionType.OPENING_CASH, amount="1000"),
            original,
            _tx(3, TransactionType.REVERSAL, reversal_of=original.id),
            _tx(4, TransactionType.OPENING_POSITION, ticker="NVDA", quantity="4", price="50"),
            _tx(5, TransactionType.SPLIT_ADJUSTMENT, ticker="NVDA", quantity="2"),
        )
    )

    assert state.cash == Decimal("1000")
    assert state.positions["NVDA"].quantity == Decimal("8")
    assert state.positions["NVDA"].average_cost == Decimal("25")
    assert state.reversed_transaction_ids == frozenset({original.id})


def test_reversal_transactions_cannot_themselves_be_reversed() -> None:
    original = _tx(1, TransactionType.OPENING_CASH, amount="1000")
    reversal = _tx(2, TransactionType.REVERSAL, reversal_of=original.id)

    with pytest.raises(ValueError, match="reversal transaction cannot be reversed"):
        replay_ledger(
            (
                original,
                reversal,
                _tx(3, TransactionType.REVERSAL, reversal_of=reversal.id),
            )
        )


def test_ledger_rejects_invalid_signs_duplicate_sequences_and_impossible_sell() -> None:
    with pytest.raises(ValueError, match="positive"):
        _tx(1, TransactionType.BUY, ticker="AAPL", quantity="0", price="100")
    with pytest.raises(ValueError, match="sequence"):
        replay_ledger(
            (
                _tx(1, TransactionType.OPENING_CASH, amount="100"),
                _tx(1, TransactionType.DEPOSIT, amount="50"),
            )
        )
    with pytest.raises(ValueError, match="insufficient shares"):
        replay_ledger((_tx(1, TransactionType.SELL, ticker="AAPL", quantity="1", price="100"),))
