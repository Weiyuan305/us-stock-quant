from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select

from us_stock_quant.domain.provider_configuration import (
    DesktopSetting,
    OnboardingCheckpoint,
    PersistedValue,
    ProviderConfiguration,
    ProviderId,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    DesktopSettingORM,
    OnboardingCheckpointORM,
    ProviderConfigurationORM,
)


def _db_time(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _provider_from_row(row: ProviderConfigurationORM) -> ProviderConfiguration:
    return ProviderConfiguration.create(
        row.provider_id,
        row.non_secret_json,
        enabled=row.enabled,
        secret_present=row.secret_present_json,
        secret_suffix=row.secret_suffix_json,
        updated_at=_aware(row.updated_at),
    )


class DesktopConfigurationRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def put_provider(self, value: ProviderConfiguration) -> ProviderConfiguration:
        with self.database.session_factory.begin() as session:
            row = session.get(ProviderConfigurationORM, value.provider_id)
            payload = {
                "enabled": value.enabled,
                "non_secret_json": dict(value.non_secret),
                "secret_present_json": dict(value.secret_present),
                "secret_suffix_json": dict(value.secret_suffix),
                "updated_at": _db_time(value.updated_at),
            }
            if row is None:
                row = ProviderConfigurationORM(provider_id=value.provider_id, **payload)
                session.add(row)
            else:
                for key, item in payload.items():
                    setattr(row, key, item)
            session.flush()
            return _provider_from_row(row)

    def put_provider_values(
        self,
        provider_id: ProviderId | str,
        *,
        enabled: bool,
        non_secret: dict[str, PersistedValue],
        secret_present: dict[str, bool],
        secret_suffix: dict[str, str | None],
        updated_at: datetime,
    ) -> ProviderConfiguration:
        return self.put_provider(
            ProviderConfiguration.create(
                provider_id,
                non_secret,
                enabled=enabled,
                secret_present=secret_present,
                secret_suffix=secret_suffix,
                updated_at=updated_at,
            )
        )

    def get_provider(self, provider_id: ProviderId | str) -> ProviderConfiguration | None:
        with self.database.session_factory() as session:
            row = session.get(ProviderConfigurationORM, provider_id)
            return None if row is None else _provider_from_row(row)

    def list_providers(self) -> tuple[ProviderConfiguration, ...]:
        with self.database.session_factory() as session:
            rows = session.scalars(
                select(ProviderConfigurationORM).order_by(ProviderConfigurationORM.provider_id)
            )
            return tuple(_provider_from_row(row) for row in rows)

    def put_setting(self, value: DesktopSetting) -> DesktopSetting:
        with self.database.session_factory.begin() as session:
            row = session.get(DesktopSettingORM, value.setting_key)
            if row is None:
                row = DesktopSettingORM(
                    setting_key=value.setting_key,
                    value_json=value.value,
                    updated_at=_db_time(value.updated_at),
                )
                session.add(row)
            else:
                row.value_json = value.value
                row.updated_at = _db_time(value.updated_at)
            session.flush()
            return DesktopSetting(row.setting_key, row.value_json, _aware(row.updated_at))

    def get_setting(self, setting_key: str) -> DesktopSetting | None:
        with self.database.session_factory() as session:
            row = session.get(DesktopSettingORM, setting_key)
            return (
                None
                if row is None
                else DesktopSetting(row.setting_key, row.value_json, _aware(row.updated_at))
            )

    def put_checkpoint(self, value: OnboardingCheckpoint) -> OnboardingCheckpoint:
        with self.database.session_factory.begin() as session:
            row = session.get(OnboardingCheckpointORM, value.checkpoint_key)
            if row is None:
                row = OnboardingCheckpointORM(
                    checkpoint_key=value.checkpoint_key,
                    status=value.status,
                    updated_at=_db_time(value.updated_at),
                )
                session.add(row)
            else:
                row.status = value.status
                row.updated_at = _db_time(value.updated_at)
            session.flush()
            return OnboardingCheckpoint(row.checkpoint_key, row.status, _aware(row.updated_at))

    def get_checkpoint(self, checkpoint_key: str) -> OnboardingCheckpoint | None:
        with self.database.session_factory() as session:
            row = session.get(OnboardingCheckpointORM, checkpoint_key)
            return (
                None
                if row is None
                else OnboardingCheckpoint(row.checkpoint_key, row.status, _aware(row.updated_at))
            )


__all__ = ["DesktopConfigurationRepository"]
