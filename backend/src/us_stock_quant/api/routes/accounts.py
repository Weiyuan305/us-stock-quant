from __future__ import annotations

from fastapi import APIRouter, Depends, Response

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import (
    AccountCreateRequest,
    AccountImportConfirmRequest,
    AccountImportRequest,
    AccountReversalRequest,
    AccountTransactionRequest,
    ExecutionProfileRequest,
)
from us_stock_quant.application.container import Container
from us_stock_quant.domain.account_ledger import TransactionType

router = APIRouter(prefix="/api/v1/accounts", tags=["accounts"])


def _validation(error: ValueError) -> ApiError:
    return ApiError(422, "validation_error", str(error))


@router.post("", status_code=201)
def create_account(
    request: AccountCreateRequest,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        return container.personal_accounts.create_account(
            request.name,
            portfolio_id=request.portfolio_id,
            activate_legacy=request.activate_legacy,
        )
    except ValueError as error:
        raise _validation(error) from error


@router.get("")
def list_accounts(container: Container = Depends(get_container)) -> dict[str, object]:
    return {"items": list(container.personal_accounts.repository.list_accounts())}


@router.post("/{account_id}/transactions", status_code=201)
def append_transaction(
    account_id: str,
    request: AccountTransactionRequest,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        return container.personal_accounts.append_transaction(
            account_id,
            transaction_type=TransactionType(request.type),
            occurred_at=request.occurred_at,
            idempotency_key=request.idempotency_key,
            ticker=request.ticker,
            quantity=request.quantity,
            price=request.price,
            amount=request.amount,
            execution_plan_id=request.execution_plan_id,
        )
    except ValueError as error:
        raise _validation(error) from error


@router.get("/{account_id}/transactions")
def list_transactions(
    account_id: str,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return {
        "items": list(
            container.personal_accounts.repository.list_transactions(account_id)
        )
    }


@router.post("/{account_id}/transactions/{transaction_id}/reverse", status_code=201)
def reverse_transaction(
    account_id: str,
    transaction_id: str,
    request: AccountReversalRequest,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        return container.personal_accounts.reverse(
            account_id, transaction_id, idempotency_key=request.idempotency_key
        )
    except ValueError as error:
        raise _validation(error) from error


@router.get("/{account_id}/ledger")
def ledger(
    account_id: str,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return container.personal_accounts.ledger_json(account_id)


@router.get("/{account_id}/performance")
def performance(
    account_id: str,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return container.personal_accounts.performance(account_id)


@router.get("/{account_id}/snapshots")
def daily_snapshots(
    account_id: str,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return {
        "items": list(
            container.personal_accounts.repository.list_daily_snapshots(account_id)
        )
    }


@router.get("/{account_id}/execution-plans")
def execution_plans(
    account_id: str,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return {
        "items": list(
            container.personal_accounts.repository.list_execution_plans(account_id)
        )
    }


@router.get("/{account_id}/reconciliation")
def reconciliation(
    account_id: str,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return container.personal_accounts.reconciliation(account_id)


@router.post("/{account_id}/imports/preview")
def preview_import(
    account_id: str,
    request: AccountImportRequest,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        return container.personal_accounts.imports.preview(
            account_id, source=request.source, content=request.content
        )
    except ValueError as error:
        raise _validation(error) from error


@router.post("/{account_id}/imports/confirm", status_code=201)
def confirm_import(
    account_id: str,
    request: AccountImportConfirmRequest,
    response: Response,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        result, created = container.personal_accounts.imports.confirm(
            account_id,
            source=request.source,
            content=request.content,
            preview_checksum=request.preview_checksum,
        )
    except ValueError as error:
        raise _validation(error) from error
    if not created:
        response.status_code = 200
    return result


@router.put("/{account_id}/execution-profile")
def save_execution_profile(
    account_id: str,
    request: ExecutionProfileRequest,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        return container.personal_accounts.save_execution_profile(
            account_id, request.model_dump()
        )
    except ValueError as error:
        raise _validation(error) from error


@router.get("/{account_id}/execution-profile")
def active_execution_profile(
    account_id: str,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    profile = container.personal_accounts.repository.active_execution_profile(account_id)
    if profile is None:
        raise ApiError(404, "not_found", "Execution profile was not found.")
    versions = container.personal_accounts.repository.list_execution_profiles(account_id)
    return next(item for item in versions if item["id"] == profile.id)


@router.get("/{account_id}/execution-profiles")
def execution_profile_versions(
    account_id: str,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return {
        "items": list(
            container.personal_accounts.repository.list_execution_profiles(account_id)
        )
    }
