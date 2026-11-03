from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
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
    AccountDailySnapshotORM,
    AccountTransactionORM,
    ExecutionProfileORM,
    InvestmentAccountORM,
    TodayDecisionExecutionPlanORM,
)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class AccountRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def create_account(self, name: str, *, portfolio_id: str | None = None) -> dict[str, object]:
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

    def account_for_portfolio(self, portfolio_id: str) -> dict[str, object] | None:
        with self.database.session_factory() as session:
            row = session.scalar(
                select(InvestmentAccountORM).where(
                    InvestmentAccountORM.portfolio_id == portfolio_id
                )
            )
        return None if row is None else self._account_json(row)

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
                if not self._same_transaction(existing, transaction):
                    raise ValueError(
                        "idempotency key payload does not match the stored transaction"
                    )
                return self._transaction_json(existing)
            if transaction.reversal_of is not None:
                target = session.get(AccountTransactionORM, transaction.reversal_of)
                if target is None or target.account_id != transaction.account_id:
                    raise ValueError("reversal target must belong to the same account")
                already_reversed = session.scalar(
                    select(AccountTransactionORM.id).where(
                        AccountTransactionORM.account_id == transaction.account_id,
                        AccountTransactionORM.reversal_of == transaction.reversal_of,
                    )
                )
                if already_reversed is not None:
                    raise ValueError("transaction was already reversed")
            current_rows = session.scalars(
                select(AccountTransactionORM).where(
                    AccountTransactionORM.account_id == transaction.account_id
                )
            ).all()
            projected = replay_ledger(
                tuple(self._domain_transaction(item) for item in current_rows) + (transaction,)
            )
            if projected.cash < 0:
                raise ValueError("insufficient cash")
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

    @staticmethod
    def _same_transaction(row: AccountTransactionORM, transaction: AccountTransaction) -> bool:
        stored = AccountRepository._domain_transaction(row)
        return (
            stored.id,
            stored.account_id,
            stored.occurred_at,
            stored.type,
            stored.ticker,
            stored.quantity,
            stored.price,
            stored.amount,
            stored.currency,
            stored.reversal_of,
        ) == (
            transaction.id,
            transaction.account_id,
            _aware(transaction.occurred_at),
            transaction.type,
            transaction.ticker,
            transaction.quantity,
            transaction.price,
            transaction.amount,
            transaction.currency,
            transaction.reversal_of,
        )

    @staticmethod
    def _domain_transaction(row: AccountTransactionORM) -> AccountTransaction:
        return AccountTransaction(
            id=row.id,
            account_id=row.account_id,
            sequence=row.sequence,
            occurred_at=_aware(row.occurred_at),
            type=TransactionType(row.type),
            ticker=row.ticker,
            quantity=None if row.quantity is None else Decimal(row.quantity),
            price=None if row.price is None else Decimal(row.price),
            amount=None if row.amount is None else Decimal(row.amount),
            currency=row.currency,
            reversal_of=row.reversal_of,
        )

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
        with self.database.session_factory() as session:
            rows = session.scalars(
                select(AccountTransactionORM).where(AccountTransactionORM.account_id == account_id)
            ).all()
        transactions = tuple(self._domain_transaction(row) for row in rows)
        return replay_ledger(transactions)

    def save_daily_snapshot(
        self,
        account_id: str,
        session_date: date,
        state: dict[str, object],
    ) -> dict[str, object]:
        canonical = {
            "account_id": account_id,
            "session": session_date.isoformat(),
            "state": state,
        }
        checksum = hashlib.sha256(
            json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        with self.database.session_factory.begin() as session:
            if session.get(InvestmentAccountORM, account_id) is None:
                raise ValueError("account was not found")
            sequence = int(
                session.scalar(
                    select(func.max(AccountTransactionORM.sequence)).where(
                        AccountTransactionORM.account_id == account_id
                    )
                )
                or 0
            )
            existing = session.scalar(
                select(AccountDailySnapshotORM).where(AccountDailySnapshotORM.checksum == checksum)
            )
            if existing is not None:
                return self._daily_snapshot_json(existing)
            row = AccountDailySnapshotORM(
                id=f"account-snapshot-{checksum[:24]}",
                account_id=account_id,
                session=session_date,
                ledger_sequence=sequence,
                state_json=state,
                checksum=checksum,
                created_at=datetime.now(UTC),
            )
            session.add(row)
        return self._daily_snapshot_json(row)

    def list_daily_snapshots(self, account_id: str) -> tuple[dict[str, object], ...]:
        with self.database.session_factory() as session:
            rows = session.scalars(
                select(AccountDailySnapshotORM)
                .where(AccountDailySnapshotORM.account_id == account_id)
                .order_by(AccountDailySnapshotORM.session, AccountDailySnapshotORM.created_at)
            ).all()
        return tuple(self._daily_snapshot_json(row) for row in rows)

    def list_execution_plans(
        self, account_id: str, *, limit: int = 20
    ) -> tuple[dict[str, object], ...]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("execution plan limit is invalid")
        with self.database.session_factory() as session:
            rows = session.scalars(
                select(TodayDecisionExecutionPlanORM)
                .where(TodayDecisionExecutionPlanORM.account_id == account_id)
                .order_by(TodayDecisionExecutionPlanORM.created_at.desc())
                .limit(limit)
            ).all()
        return tuple(
            {
                "id": row.id,
                "decision_id": row.decision_id,
                "checksum": row.checksum,
                "created_at": _aware(row.created_at),
                "recommendations": [
                    {
                        "ticker": str(item.get("ticker", "")),
                        "side": item.get("executable_side"),
                        "quantity": (
                            None
                            if item.get("executable_shares") is None
                            else str(item["executable_shares"])
                        ),
                        "notional": (
                            None
                            if item.get("executable_notional") is None
                            else str(item["executable_notional"])
                        ),
                        "risk_exit": (
                            None if item.get("risk_exit") is None else str(item["risk_exit"])
                        ),
                        "planned_max_loss": (
                            None
                            if item.get("planned_max_loss") is None
                            else str(item["planned_max_loss"])
                        ),
                        "risk_budget": (
                            None if item.get("risk_budget") is None else str(item["risk_budget"])
                        ),
                        "kelly_cap": (
                            None if item.get("kelly_cap") is None else str(item["kelly_cap"])
                        ),
                    }
                    for item in row.recommendations_json
                ],
            }
            for row in rows
        )

    @staticmethod
    def _daily_snapshot_json(row: AccountDailySnapshotORM) -> dict[str, object]:
        return {
            "id": row.id,
            "account_id": row.account_id,
            "session": row.session,
            "ledger_sequence": row.ledger_sequence,
            "state": row.state_json,
            "checksum": row.checksum,
            "created_at": _aware(row.created_at),
        }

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
                    single_trade_risk_ratio=str(profile.single_trade_risk_ratio),
                    daily_loss_halt_ratio=str(profile.daily_loss_halt_ratio),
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
            single_trade_risk_ratio=Decimal(row.single_trade_risk_ratio),
            daily_loss_halt_ratio=Decimal(row.daily_loss_halt_ratio),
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
            "single_trade_risk_ratio": row.single_trade_risk_ratio,
            "daily_loss_halt_ratio": row.daily_loss_halt_ratio,
            "checksum": row.checksum,
            "created_at": _aware(row.created_at),
        }
