from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import func, select

from us_stock_quant.domain.account_ledger import (
    AccountTransaction,
    LedgerState,
    TransactionType,
    replay_ledger,
)
from us_stock_quant.domain.execution_profile import ExecutionProfile, ShareMode
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    AccountActiveExecutionProfileORM,
    AccountTransactionORM,
    ExecutionProfileORM,
    InvestmentAccountORM,
)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class AccountRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def create_account(
        self, name: str, *, portfolio_id: str | None = None
    ) -> dict[str, object]:
        normalized_name = name.strip()
        if not normalized_name:
            raise ValueError("account name is required")
        now = datetime.now(UTC)
        row = InvestmentAccountORM(
            id=f"account-{uuid4().hex}",
            name=normalized_name,
            currency="USD",
            portfolio_id=portfolio_id,
            activated_at=now,
            created_at=now,
        )
        with self.database.session_factory.begin() as session:
            session.add(row)
        return self._account_json(row)

    def list_accounts(self) -> tuple[dict[str, object], ...]:
        with self.database.session_factory() as session:
            rows = session.scalars(
                select(InvestmentAccountORM).order_by(InvestmentAccountORM.created_at)
            ).all()
        return tuple(self._account_json(row) for row in rows)

    @staticmethod
    def _account_json(row: InvestmentAccountORM) -> dict[str, object]:
        return {
            "id": row.id,
            "name": row.name,
            "currency": row.currency,
            "portfolio_id": row.portfolio_id,
            "activated_at": _aware(row.activated_at),
            "created_at": _aware(row.created_at),
        }

    def append_transaction(
        self,
        transaction: AccountTransaction,
        *,
        idempotency_key: str,
        metadata: dict[str, object] | None = None,
    ) -> dict[str, object]:
        if not idempotency_key.strip():
            raise ValueError("idempotency key is required")
        with self.database.session_factory.begin() as session:
            account = session.get(InvestmentAccountORM, transaction.account_id)
            if account is None:
                raise ValueError("account was not found")
            existing = session.scalar(
                select(AccountTransactionORM).where(
                    AccountTransactionORM.account_id == transaction.account_id,
                    AccountTransactionORM.idempotency_key == idempotency_key,
                )
            )
            if existing is not None:
                if existing.id != transaction.id:
                    raise ValueError("idempotency key is already used by another transaction")
                return self._transaction_json(existing)
            if transaction.reversal_of is not None:
                target = session.get(AccountTransactionORM, transaction.reversal_of)
                if target is None or target.account_id != transaction.account_id:
                    raise ValueError("reversal target must belong to the same account")
            row = AccountTransactionORM(
                id=transaction.id,
                account_id=transaction.account_id,
                sequence=transaction.sequence,
                occurred_at=transaction.occurred_at,
                type=transaction.type.value,
                ticker=transaction.ticker,
                quantity=None if transaction.quantity is None else str(transaction.quantity),
                price=None if transaction.price is None else str(transaction.price),
                amount=None if transaction.amount is None else str(transaction.amount),
                currency=transaction.currency,
                reversal_of=transaction.reversal_of,
                idempotency_key=idempotency_key,
                metadata_json=metadata or {},
                created_at=datetime.now(UTC),
            )
            session.add(row)
        return self._transaction_json(row)

    def next_sequence(self, account_id: str) -> int:
        with self.database.session_factory() as session:
            maximum = session.scalar(
                select(func.max(AccountTransactionORM.sequence)).where(
                    AccountTransactionORM.account_id == account_id
                )
            )
        return int(maximum or 0) + 1

    def list_transactions(self, account_id: str) -> tuple[dict[str, object], ...]:
        with self.database.session_factory() as session:
            rows = session.scalars(
                select(AccountTransactionORM)
                .where(AccountTransactionORM.account_id == account_id)
                .order_by(AccountTransactionORM.occurred_at, AccountTransactionORM.sequence)
            ).all()
        return tuple(self._transaction_json(row) for row in rows)

    @staticmethod
    def _transaction_json(row: AccountTransactionORM) -> dict[str, object]:
        return {
            "id": row.id,
            "account_id": row.account_id,
            "sequence": row.sequence,
            "occurred_at": _aware(row.occurred_at),
            "type": row.type,
            "ticker": row.ticker,
            "quantity": row.quantity,
            "price": row.price,
            "amount": row.amount,
            "currency": row.currency,
            "reversal_of": row.reversal_of,
            "idempotency_key": row.idempotency_key,
            "metadata": row.metadata_json,
            "created_at": _aware(row.created_at),
        }

    def ledger(self, account_id: str) -> LedgerState:
        transactions = tuple(
            AccountTransaction(
                id=str(item["id"]),
                account_id=str(item["account_id"]),
                sequence=int(item["sequence"]),
                occurred_at=item["occurred_at"],  # type: ignore[arg-type]
                type=TransactionType(str(item["type"])),
                ticker=item["ticker"],  # type: ignore[arg-type]
                quantity=None
                if item["quantity"] is None
                else Decimal(str(item["quantity"])),
                price=None if item["price"] is None else Decimal(str(item["price"])),
                amount=None if item["amount"] is None else Decimal(str(item["amount"])),
                currency=str(item["currency"]),
                reversal_of=item["reversal_of"],  # type: ignore[arg-type]
            )
            for item in self.list_transactions(account_id)
        )
        return replay_ledger(transactions)

    def save_execution_profile(self, profile: ExecutionProfile) -> dict[str, object]:
        now = datetime.now(UTC)
        with self.database.session_factory.begin() as session:
            if session.get(InvestmentAccountORM, profile.account_id) is None:
                raise ValueError("account was not found")
            existing = session.scalar(
                select(ExecutionProfileORM).where(
                    ExecutionProfileORM.account_id == profile.account_id,
                    ExecutionProfileORM.checksum == profile.checksum,
                )
            )
            if existing is None:
                maximum = session.scalar(
                    select(func.max(ExecutionProfileORM.version)).where(
                        ExecutionProfileORM.account_id == profile.account_id
                    )
                )
                existing = ExecutionProfileORM(
                    id=profile.id,
                    account_id=profile.account_id,
                    version=int(maximum or 0) + 1,
                    share_mode=profile.share_mode.value,
                    quantity_increment=str(profile.quantity_increment),
                    minimum_order_notional=str(profile.minimum_order_notional),
                    cash_buffer_ratio=str(profile.cash_buffer_ratio),
                    rebalance_band_ratio=str(profile.rebalance_band_ratio),
                    fee_fixed=str(profile.fee_fixed),
                    fee_rate=str(profile.fee_rate),
                    allow_unsettled_sale_proceeds=profile.allow_unsettled_sale_proceeds,
                    checksum=profile.checksum,
                    created_at=now,
                )
                session.add(existing)
                session.flush()
            active = session.get(AccountActiveExecutionProfileORM, profile.account_id)
            if active is None:
                session.add(
                    AccountActiveExecutionProfileORM(
                        account_id=profile.account_id,
                        profile_id=existing.id,
                        updated_at=now,
                    )
                )
            else:
                active.profile_id = existing.id
                active.updated_at = now
        return self._profile_json(existing)

    def list_execution_profiles(self, account_id: str) -> tuple[dict[str, object], ...]:
        with self.database.session_factory() as session:
            rows = session.scalars(
                select(ExecutionProfileORM)
                .where(ExecutionProfileORM.account_id == account_id)
                .order_by(ExecutionProfileORM.version.desc())
            ).all()
        return tuple(self._profile_json(row) for row in rows)

    def active_execution_profile(self, account_id: str) -> ExecutionProfile | None:
        with self.database.session_factory() as session:
            row = session.scalar(
                select(ExecutionProfileORM)
                .join(
                    AccountActiveExecutionProfileORM,
                    AccountActiveExecutionProfileORM.profile_id == ExecutionProfileORM.id,
                )
                .where(AccountActiveExecutionProfileORM.account_id == account_id)
            )
        if row is None:
            return None
        return ExecutionProfile(
            id=row.id,
            account_id=row.account_id,
            share_mode=ShareMode(row.share_mode),
            quantity_increment=Decimal(row.quantity_increment),
            minimum_order_notional=Decimal(row.minimum_order_notional),
            cash_buffer_ratio=Decimal(row.cash_buffer_ratio),
            rebalance_band_ratio=Decimal(row.rebalance_band_ratio),
            fee_fixed=Decimal(row.fee_fixed),
            fee_rate=Decimal(row.fee_rate),
            allow_unsettled_sale_proceeds=row.allow_unsettled_sale_proceeds,
            checksum=row.checksum,
        )

    @staticmethod
    def _profile_json(row: ExecutionProfileORM) -> dict[str, object]:
        return {
            "id": row.id,
            "account_id": row.account_id,
            "version": row.version,
            "share_mode": row.share_mode,
            "quantity_increment": row.quantity_increment,
            "minimum_order_notional": row.minimum_order_notional,
            "cash_buffer_ratio": row.cash_buffer_ratio,
            "rebalance_band_ratio": row.rebalance_band_ratio,
            "fee_fixed": row.fee_fixed,
            "fee_rate": row.fee_rate,
            "allow_unsettled_sale_proceeds": row.allow_unsettled_sale_proceeds,
            "checksum": row.checksum,
            "created_at": _aware(row.created_at),
        }

