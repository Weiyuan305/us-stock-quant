from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select

from us_stock_quant.domain.account_ledger import (
    AccountTransaction,
    TransactionType,
    replay_ledger,
)
from us_stock_quant.infrastructure.account_repositories import AccountRepository
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    AccountTransactionORM,
    InvestmentAccountORM,
    TransactionImportORM,
)


def _optional_decimal(value: str | None) -> Decimal | None:
    normalized = "" if value is None else value.strip()
    if not normalized:
        return None
    try:
        return Decimal(normalized)
    except InvalidOperation as error:
        raise ValueError("numeric value is invalid") from error


class AccountImportService:
    def __init__(self, database: Database) -> None:
        self.database = database

    @staticmethod
    def _rows(content: str) -> list[dict[str, str]]:
        if not content.strip():
            raise ValueError("import content is empty")
        sample = content[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(io.StringIO(content), dialect=dialect)
        if reader.fieldnames is None:
            raise ValueError("import header is missing")
        return [
            {
                str(key).strip(): ("" if value is None else value.strip())
                for key, value in row.items()
            }
            for row in reader
        ]

    def preview(self, account_id: str, *, source: str, content: str) -> dict[str, object]:
        if source not in {"csv", "paste"}:
            raise ValueError("import source is invalid")
        raw_rows = self._rows(content)
        normalized: list[dict[str, object]] = []
        errors: list[dict[str, object]] = []
        for index, row in enumerate(raw_rows, start=2):
            try:
                occurred_at = datetime.fromisoformat(row.get("occurred_at", ""))
                transaction_type = TransactionType(row.get("type", ""))
                idempotency_key = row.get("idempotency_key", "").strip()
                if not idempotency_key:
                    raise ValueError("idempotency_key is required")
                transaction = AccountTransaction(
                    id=f"preview-{index}",
                    account_id=account_id,
                    sequence=index - 1,
                    occurred_at=occurred_at,
                    type=transaction_type,
                    ticker=row.get("ticker") or None,
                    quantity=_optional_decimal(row.get("quantity")),
                    price=_optional_decimal(row.get("price")),
                    amount=_optional_decimal(row.get("amount")),
                    currency=row.get("currency") or "USD",
                    reversal_of=row.get("reversal_of") or None,
                )
                normalized.append(
                    {
                        "occurred_at": transaction.occurred_at.isoformat(),
                        "type": transaction.type.value,
                        "ticker": transaction.ticker,
                        "quantity": None
                        if transaction.quantity is None
                        else str(transaction.quantity),
                        "price": None if transaction.price is None else str(transaction.price),
                        "amount": None if transaction.amount is None else str(transaction.amount),
                        "currency": transaction.currency,
                        "reversal_of": transaction.reversal_of,
                        "idempotency_key": idempotency_key,
                    }
                )
            except (ValueError, TypeError) as error:
                errors.append({"row": index, "message": str(error)})
        payload = {"account_id": account_id, "source": source, "rows": normalized}
        checksum = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return {
            "valid": not errors and bool(normalized),
            "row_count": len(raw_rows),
            "rows": normalized,
            "errors": errors,
            "checksum": checksum,
        }

    def confirm(
        self,
        account_id: str,
        *,
        source: str,
        content: str,
        preview_checksum: str,
    ) -> tuple[dict[str, object], bool]:
        preview = self.preview(account_id, source=source, content=content)
        if not preview["valid"]:
            raise ValueError("import preview contains invalid rows")
        if preview["checksum"] != preview_checksum:
            raise ValueError("import content changed after preview")
        rows = preview["rows"]
        assert isinstance(rows, list)
        with self.database.session_factory.begin() as session:
            if session.get(InvestmentAccountORM, account_id) is None:
                raise ValueError("account was not found")
            existing_import = session.scalar(
                select(TransactionImportORM).where(
                    TransactionImportORM.account_id == account_id,
                    TransactionImportORM.checksum == preview_checksum,
                )
            )
            if existing_import is not None:
                return self._import_json(existing_import), False
            keys = {str(row["idempotency_key"]) for row in rows}
            if len(keys) != len(rows):
                raise ValueError("import idempotency keys must be unique")
            collisions = session.scalars(
                select(AccountTransactionORM.idempotency_key).where(
                    AccountTransactionORM.account_id == account_id,
                    AccountTransactionORM.idempotency_key.in_(keys),
                )
            ).all()
            if collisions:
                raise ValueError("import contains transactions already recorded")
            sequence = int(
                session.scalar(
                    select(func.max(AccountTransactionORM.sequence)).where(
                        AccountTransactionORM.account_id == account_id
                    )
                )
                or 0
            )
            now = datetime.now().astimezone()
            transaction_ids: list[str] = []
            imported_transactions: list[AccountTransaction] = []
            for offset, item in enumerate(rows, start=1):
                transaction_id = f"tx-{preview_checksum[:20]}-{offset}"
                transaction_ids.append(transaction_id)
                imported_transactions.append(
                    AccountTransaction(
                        id=transaction_id,
                        account_id=account_id,
                        sequence=sequence + offset,
                        occurred_at=datetime.fromisoformat(str(item["occurred_at"])),
                        type=TransactionType(str(item["type"])),
                        ticker=item["ticker"],  # type: ignore[arg-type]
                        quantity=(
                            None
                            if item["quantity"] is None
                            else Decimal(str(item["quantity"]))
                        ),
                        price=(
                            None if item["price"] is None else Decimal(str(item["price"]))
                        ),
                        amount=(
                            None if item["amount"] is None else Decimal(str(item["amount"]))
                        ),
                        currency=str(item["currency"]),
                        reversal_of=item["reversal_of"],  # type: ignore[arg-type]
                    )
                )
            existing_rows = session.scalars(
                select(AccountTransactionORM).where(
                    AccountTransactionORM.account_id == account_id
                )
            ).all()
            replay_ledger(
                tuple(AccountRepository._domain_transaction(item) for item in existing_rows)
                + tuple(imported_transactions)
            )
            for transaction, item, transaction_id in zip(
                imported_transactions, rows, transaction_ids, strict=True
            ):
                session.add(
                    AccountTransactionORM(
                        id=transaction_id,
                        account_id=account_id,
                        sequence=transaction.sequence,
                        occurred_at=transaction.occurred_at,
                        type=transaction.type.value,
                        ticker=transaction.ticker,
                        quantity=(
                            None if transaction.quantity is None else str(transaction.quantity)
                        ),
                        price=None if transaction.price is None else str(transaction.price),
                        amount=None if transaction.amount is None else str(transaction.amount),
                        currency=transaction.currency,
                        reversal_of=transaction.reversal_of,
                        idempotency_key=str(item["idempotency_key"]),
                        metadata_json={"import_checksum": preview_checksum},
                        created_at=now,
                    )
                )
            import_row = TransactionImportORM(
                id=f"transaction-import-{preview_checksum[:24]}",
                account_id=account_id,
                source=source,
                checksum=preview_checksum,
                row_count=len(rows),
                transaction_ids_json=transaction_ids,
                created_at=now,
            )
            session.add(import_row)
        return self._import_json(import_row), True

    @staticmethod
    def _import_json(row: TransactionImportORM) -> dict[str, object]:
        return {
            "id": row.id,
            "account_id": row.account_id,
            "source": row.source,
            "checksum": row.checksum,
            "row_count": row.row_count,
            "transaction_ids": row.transaction_ids_json,
            "created_at": row.created_at,
        }
