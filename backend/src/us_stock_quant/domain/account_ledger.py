from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum


class TransactionType(StrEnum):
    OPENING_POSITION = "opening_position"
    OPENING_CASH = "opening_cash"
    BUY = "buy"
    SELL = "sell"
    DEPOSIT = "deposit"
    WITHDRAWAL = "withdrawal"
    DIVIDEND = "dividend"
    FEE = "fee"
    REFUND = "refund"
    TAX = "tax"
    SPLIT_ADJUSTMENT = "split_adjustment"
    REVERSAL = "reversal"


_POSITION_TYPES = frozenset(
    {TransactionType.OPENING_POSITION, TransactionType.BUY, TransactionType.SELL}
)
_CASH_TYPES = frozenset(
    {
        TransactionType.OPENING_CASH,
        TransactionType.DEPOSIT,
        TransactionType.WITHDRAWAL,
        TransactionType.DIVIDEND,
        TransactionType.FEE,
        TransactionType.REFUND,
        TransactionType.TAX,
    }
)


@dataclass(frozen=True, slots=True)
class AccountTransaction:
    id: str
    account_id: str
    sequence: int
    occurred_at: datetime
    type: TransactionType
    currency: str
    ticker: str | None = None
    quantity: Decimal | None = None
    price: Decimal | None = None
    amount: Decimal | None = None
    reversal_of: str | None = None

    def __post_init__(self) -> None:
        if not self.id or not self.account_id:
            raise ValueError("transaction identity is invalid")
        if type(self.sequence) is not int or self.sequence < 1:
            raise ValueError("transaction sequence is invalid")
        if self.occurred_at.tzinfo is None or self.occurred_at.utcoffset() is None:
            raise ValueError("transaction timestamp must be timezone-aware")
        if self.currency != "USD":
            raise ValueError("only USD account transactions are supported")
        ticker = None if self.ticker is None else self.ticker.strip().upper().replace(".", "-")
        if ticker is not None and (not ticker or len(ticker) > 16):
            raise ValueError("transaction ticker is invalid")
        object.__setattr__(self, "ticker", ticker)
        if self.type in _POSITION_TYPES:
            if ticker is None or self.quantity is None or self.price is None:
                raise ValueError("position transaction fields are required")
            if self.quantity <= 0 or self.price <= 0:
                raise ValueError("position quantity and price must be positive")
            if self.amount is not None or self.reversal_of is not None:
                raise ValueError("position transaction fields are inconsistent")
        elif self.type in _CASH_TYPES:
            if self.amount is None or self.amount <= 0:
                raise ValueError("cash amount must be positive")
            if self.quantity is not None or self.price is not None or self.reversal_of is not None:
                raise ValueError("cash transaction fields are inconsistent")
        elif self.type is TransactionType.SPLIT_ADJUSTMENT:
            if ticker is None or self.quantity is None or self.quantity <= 0:
                raise ValueError("split ratio must be positive")
            if self.price is not None or self.amount is not None or self.reversal_of is not None:
                raise ValueError("split transaction fields are inconsistent")
        elif self.type is TransactionType.REVERSAL:
            if not self.reversal_of:
                raise ValueError("reversal target is required")
            if any(value is not None for value in (ticker, self.quantity, self.price, self.amount)):
                raise ValueError("reversal transaction fields are inconsistent")


@dataclass(frozen=True, slots=True)
class PositionState:
    ticker: str
    quantity: Decimal
    average_cost: Decimal


@dataclass(frozen=True, slots=True)
class LedgerState:
    cash: Decimal
    positions: dict[str, PositionState]
    realized_profit: Decimal
    fees: Decimal
    taxes: Decimal
    reversed_transaction_ids: frozenset[str]
    applied_transaction_ids: tuple[str, ...]


@dataclass(slots=True)
class _Lot:
    quantity: Decimal
    price: Decimal


def replay_ledger(transactions: tuple[AccountTransaction, ...]) -> LedgerState:
    ordered = tuple(sorted(transactions, key=lambda item: (item.occurred_at, item.sequence)))
    sequences = [item.sequence for item in ordered]
    if len(sequences) != len(set(sequences)):
        raise ValueError("transaction sequence must be unique")
    by_id = {item.id: item for item in ordered}
    if len(by_id) != len(ordered):
        raise ValueError("transaction id must be unique")
    if len({item.account_id for item in ordered}) > 1:
        raise ValueError("ledger transactions must belong to one account")
    reversal_targets = tuple(
        item.reversal_of for item in ordered if item.type is TransactionType.REVERSAL
    )
    if len(reversal_targets) != len(set(reversal_targets)):
        raise ValueError("transaction was already reversed")
    for identifier in reversal_targets:
        target = by_id.get(identifier)
        if target is None:
            raise ValueError("reversal target was not found")
        if target.type is TransactionType.REVERSAL:
            raise ValueError("reversal transaction cannot be reversed")
    reversed_ids = frozenset(reversal_targets)
    lots: dict[str, list[_Lot]] = {}
    cash = Decimal("0")
    realized = Decimal("0")
    fees = Decimal("0")
    taxes = Decimal("0")
    applied: list[str] = []
    for item in ordered:
        if item.type is TransactionType.REVERSAL or item.id in reversed_ids:
            continue
        if item.type in {
            TransactionType.OPENING_CASH,
            TransactionType.DEPOSIT,
            TransactionType.REFUND,
        }:
            cash += item.amount or Decimal("0")
        elif item.type in {TransactionType.WITHDRAWAL, TransactionType.FEE, TransactionType.TAX}:
            cash -= item.amount or Decimal("0")
            if item.type is TransactionType.FEE:
                fees += item.amount or Decimal("0")
            if item.type is TransactionType.TAX:
                taxes += item.amount or Decimal("0")
        elif item.type is TransactionType.DIVIDEND:
            cash += item.amount or Decimal("0")
        elif item.type in {TransactionType.OPENING_POSITION, TransactionType.BUY}:
            assert item.ticker is not None and item.quantity is not None and item.price is not None
            lots.setdefault(item.ticker, []).append(_Lot(item.quantity, item.price))
            if item.type is TransactionType.BUY:
                cash -= item.quantity * item.price
        elif item.type is TransactionType.SELL:
            assert item.ticker is not None and item.quantity is not None and item.price is not None
            remaining = item.quantity
            ticker_lots = lots.setdefault(item.ticker, [])
            if sum((lot.quantity for lot in ticker_lots), Decimal("0")) < remaining:
                raise ValueError(f"insufficient shares for {item.ticker}")
            while remaining > 0:
                lot = ticker_lots[0]
                consumed = min(lot.quantity, remaining)
                realized += consumed * (item.price - lot.price)
                lot.quantity -= consumed
                remaining -= consumed
                if lot.quantity == 0:
                    ticker_lots.pop(0)
            cash += item.quantity * item.price
        elif item.type is TransactionType.SPLIT_ADJUSTMENT:
            assert item.ticker is not None and item.quantity is not None
            for lot in lots.setdefault(item.ticker, []):
                lot.quantity *= item.quantity
                lot.price /= item.quantity
        applied.append(item.id)
    positions: dict[str, PositionState] = {}
    for ticker, ticker_lots in lots.items():
        quantity = sum((lot.quantity for lot in ticker_lots), Decimal("0"))
        if quantity <= 0:
            continue
        total_cost = sum((lot.quantity * lot.price for lot in ticker_lots), Decimal("0"))
        positions[ticker] = PositionState(ticker, quantity, total_cost / quantity)
    return LedgerState(
        cash=cash,
        positions=positions,
        realized_profit=realized,
        fees=fees,
        taxes=taxes,
        reversed_transaction_ids=reversed_ids,
        applied_transaction_ids=tuple(applied),
    )
