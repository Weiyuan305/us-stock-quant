from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, UniqueConstraint
from sqlalchemy.schema import CreateIndex, CreateTable

from us_stock_quant.infrastructure.orm import Base

RUNTIME_AUTHORITY_TABLES = (
    "factor_judge_attempt_failures",
    "agent_trial_attempts",
    "agent_trial_proposals",
    "agent_trial_attempt_completions",
    "autoquant_continuations",
    "autoquant_continuation_sessions",
    "autoquant_workspace_publications",
    "factor_development_evaluations",
    "factor_candidate_locks",
    "factor_candidate_lock_completions",
)
_EXISTING_IMMUTABLE_TABLES = (
    "factor_versions",
    "factor_evaluations",
    "factor_judge_attempts",
    "factor_judge_attempt_completions",
    "strategy_versions",
)
_AUDITED_TABLES = (
    *RUNTIME_AUTHORITY_TABLES,
    *_EXISTING_IMMUTABLE_TABLES,
    "quant_research_runs",
    "runs",
)

# Freeze the exact Task-6 head schema once, independently of later mutations to
# the application's live ORM metadata.  Both Alembic 0013 and production startup
# consume this same authority.
V0013_METADATA = sa.MetaData()
for _table in Base.metadata.tables.values():
    _table.to_metadata(V0013_METADATA)
_ACTIVE_RUN_INSERT_TRIGGERS = {
    "trg_factor_judge_attempts_require_running": (
        "factor_judge_attempts",
        "NOT EXISTS (SELECT 1 FROM research_context_snapshots c "
        "JOIN quant_research_runs r ON r.id = c.run_id "
        "WHERE c.id = NEW.context_snapshot_id AND r.state = 'running')",
    ),
    "trg_factor_evaluations_require_running": (
        "factor_evaluations",
        "NOT EXISTS (SELECT 1 FROM research_context_snapshots c "
        "JOIN quant_research_runs r ON r.id = c.run_id "
        "WHERE c.id = NEW.context_snapshot_id AND r.state = 'running') "
        "OR EXISTS (SELECT 1 FROM factor_judge_attempt_failures f "
        "WHERE f.attempt_id = NEW.id)",
    ),
    "trg_factor_judge_completions_require_running": (
        "factor_judge_attempt_completions",
        "NOT EXISTS (SELECT 1 FROM factor_judge_attempts a "
        "JOIN research_context_snapshots c ON c.id = a.context_snapshot_id "
        "JOIN quant_research_runs r ON r.id = c.run_id "
        "WHERE a.id = NEW.attempt_id AND r.state = 'running') "
        "OR EXISTS (SELECT 1 FROM factor_judge_attempt_failures f "
        "WHERE f.attempt_id = NEW.attempt_id)",
    ),
    "trg_factor_judge_failures_require_open": (
        "factor_judge_attempt_failures",
        "EXISTS (SELECT 1 FROM factor_judge_attempt_completions c "
        "WHERE c.attempt_id = NEW.attempt_id)",
    ),
    "trg_factor_candidate_locks_require_running": (
        "factor_candidate_locks",
        "NOT EXISTS (SELECT 1 FROM quant_research_runs r "
        "WHERE r.id = NEW.run_id AND r.state = 'running')",
    ),
    "trg_autoquant_workspace_publications_require_running": (
        "autoquant_workspace_publications",
        "NOT EXISTS (SELECT 1 FROM autoquant_continuations c "
        "JOIN quant_research_runs r ON r.id = c.run_id "
        "WHERE c.id = NEW.continuation_id AND r.state = 'running')",
    ),
    "trg_factor_candidate_completions_require_running": (
        "factor_candidate_lock_completions",
        "NOT EXISTS (SELECT 1 FROM factor_candidate_locks l "
        "JOIN quant_research_runs r ON r.id = l.run_id "
        "WHERE l.id = NEW.lock_id AND r.state = 'running')",
    ),
    "trg_strategy_versions_require_running_creator": (
        "strategy_versions",
        "NEW.created_by_run_id IS NOT NULL AND NOT EXISTS "
        "(SELECT 1 FROM quant_research_runs r "
        "WHERE r.id = NEW.created_by_run_id AND r.state = 'running')",
    ),
}


def _normalize(value: object) -> str:
    return " ".join(str(value).replace('"', "").split()).lower()


def _canonical_table_ddl(value: object) -> tuple[str, ...]:
    normalized = _normalize(value)
    start = normalized.find("(")
    end = normalized.rfind(")")
    if start < 0 or end <= start or normalized[end + 1 :].strip():
        raise RuntimeError("factor research runtime current ORM parity failed for table SQL")
    body = normalized[start + 1 : end]
    clauses: list[str] = []
    clause_start = 0
    depth = 0
    in_string = False
    index = 0
    while index < len(body):
        character = body[index]
        if character == "'":
            if in_string and index + 1 < len(body) and body[index + 1] == "'":
                index += 2
                continue
            in_string = not in_string
        elif not in_string:
            if character == "(":
                depth += 1
            elif character == ")":
                depth -= 1
                if depth < 0:
                    raise RuntimeError(
                        "factor research runtime current ORM parity failed for table SQL"
                    )
            elif character == "," and depth == 0:
                clauses.append(body[clause_start:index].strip())
                clause_start = index + 1
        index += 1
    if in_string or depth != 0:
        raise RuntimeError("factor research runtime current ORM parity failed for table SQL")
    clauses.append(body[clause_start:].strip())
    if any(not clause for clause in clauses):
        raise RuntimeError("factor research runtime current ORM parity failed for table SQL")
    return tuple(sorted(clauses))


def _metadata_signature(table: sa.Table, dialect: sa.engine.Dialect) -> tuple[object, ...]:
    columns = tuple(
        (
            column.name,
            str(column.type.compile(dialect=dialect)).upper(),
            column.nullable,
            column.primary_key,
            None if column.server_default is None else _normalize(column.server_default.arg),
            None
            if column.computed is None
            else (_normalize(column.computed.sqltext), column.computed.persisted),
        )
        for column in table.columns
    )
    foreign_keys = {
        (
            tuple(element.parent.name for element in constraint.elements),
            constraint.referred_table.name,
            tuple(element.column.name for element in constraint.elements),
            (constraint.onupdate or "NO ACTION").upper(),
            (constraint.ondelete or "NO ACTION").upper(),
            (constraint.match or "NONE").upper(),
            constraint.deferrable,
            None if constraint.initially is None else constraint.initially.upper(),
        )
        for constraint in table.foreign_key_constraints
    }
    uniques = {
        (constraint.name, tuple(column.name for column in constraint.columns))
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    checks = {
        (constraint.name, _normalize(constraint.sqltext))
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }
    indexes = {
        (
            index.name,
            tuple(column.name for column in index.columns),
            index.unique,
            _normalize(CreateIndex(index).compile(dialect=dialect)),
        )
        for index in table.indexes
    }
    primary_key = (
        table.primary_key.name,
        tuple(column.name for column in table.primary_key.columns),
    )
    return columns, primary_key, foreign_keys, uniques, checks, indexes


def _database_signature(
    inspector: sa.Inspector, table: str, dialect: sa.engine.Dialect
) -> tuple[object, ...]:
    primary_key = set(inspector.get_pk_constraint(table).get("constrained_columns") or ())
    columns = tuple(
        (
            column["name"],
            str(column["type"].compile(dialect=dialect)).upper(),
            column["nullable"],
            column["name"] in primary_key,
            None if column.get("default") is None else _normalize(column["default"]),
            None
            if column.get("computed") is None
            else (
                _normalize(column["computed"]["sqltext"]),
                column["computed"].get("persisted"),
            ),
        )
        for column in inspector.get_columns(table)
    )
    foreign_keys = {
        (
            tuple(item["constrained_columns"]),
            item["referred_table"],
            tuple(item["referred_columns"]),
            (item.get("options", {}).get("onupdate") or "NO ACTION").upper(),
            (item.get("options", {}).get("ondelete") or "NO ACTION").upper(),
            (item.get("options", {}).get("match") or "NONE").upper(),
            item.get("options", {}).get("deferrable"),
            None
            if item.get("options", {}).get("initially") is None
            else str(item["options"]["initially"]).upper(),
        )
        for item in inspector.get_foreign_keys(table)
    }
    uniques = {
        (item["name"], tuple(item["column_names"]))
        for item in inspector.get_unique_constraints(table)
    }
    checks = {
        (item["name"], _normalize(item["sqltext"]))
        for item in inspector.get_check_constraints(table)
    }
    index_sql = {
        name: _normalize(sql)
        for name, sql in inspector.bind.execute(
            sa.text(
                "SELECT name,sql FROM sqlite_master WHERE type='index' "
                "AND tbl_name=:table AND sql IS NOT NULL"
            ),
            {"table": table},
        ).all()
    }
    indexes = {
        (
            item["name"],
            tuple(item["column_names"]),
            bool(item["unique"]),
            index_sql[item["name"]],
        )
        for item in inspector.get_indexes(table)
    }
    pk = inspector.get_pk_constraint(table)
    return (
        columns,
        (pk.get("name"), tuple(pk.get("constrained_columns") or ())),
        foreign_keys,
        uniques,
        checks,
        indexes,
    )


def _expected_trigger_sql(table: str, operation: str) -> str:
    return _normalize(
        f"""
        CREATE TRIGGER trg_{table}_{operation.lower()}_immutable
        BEFORE {operation} ON {table}
        BEGIN
            SELECT RAISE(ABORT, '{table} is immutable');
        END
        """
    )


def _expected_active_trigger_sql(name: str, table: str, predicate: str) -> str:
    return _normalize(
        f"""
        CREATE TRIGGER {name}
        BEFORE INSERT ON {table}
        WHEN {predicate}
        BEGIN
            SELECT RAISE(ABORT, 'research run is not active');
        END
        """
    )


def _expected_table(name: str) -> sa.Table:
    return V0013_METADATA.tables[name]


def _allowed_table_ddl(name: str, expected_sql: object) -> set[tuple[str, ...]]:
    canonical = _canonical_table_ddl(expected_sql)
    allowed = {canonical}
    if name == "quant_research_runs":
        unnamed = (
            "foreign key(formal_strategy_version_id) references strategy_versions (id) "
            "on delete restrict"
        )
        named = f"constraint fk_quant_research_run_formal_strategy {unnamed}"
        if unnamed in canonical:
            allowed.add(
                tuple(sorted(named if clause == unnamed else clause for clause in canonical))
            )
    return allowed


def assert_current_factor_research_runtime_schema_v0013(
    bind: sa.engine.Connection,
    *,
    require_active_triggers: bool = True,
) -> None:
    inspector = sa.inspect(bind)
    if not set(_AUDITED_TABLES) <= set(inspector.get_table_names()):
        raise RuntimeError("factor research runtime current ORM parity failed")
    for name in _AUDITED_TABLES:
        expected = _expected_table(name)
        actual_signature = _database_signature(inspector, name, bind.dialect)
        expected_signature = _metadata_signature(expected, bind.dialect)
        for part, actual, wanted in zip(
            ("columns", "primary key", "foreign keys", "unique constraints", "checks", "indexes"),
            actual_signature,
            expected_signature,
            strict=True,
        ):
            if actual != wanted:
                raise RuntimeError(
                    f"factor research runtime current ORM parity failed for {name} {part}"
                )
        actual_table_sql = bind.execute(
            sa.text("SELECT sql FROM sqlite_master WHERE type='table' AND name=:table"),
            {"table": name},
        ).scalar_one()
        expected_table_sql = CreateTable(expected).compile(dialect=bind.dialect)
        if _canonical_table_ddl(actual_table_sql) not in _allowed_table_ddl(
            name, expected_table_sql
        ):
            raise RuntimeError(
                f"factor research runtime current ORM parity failed for {name} table SQL"
            )
    trigger_rows = bind.execute(
        sa.text("SELECT tbl_name,name,sql FROM sqlite_master WHERE type='trigger'")
    ).all()
    actual_triggers = {
        name: _normalize(sql) for table, name, sql in trigger_rows if table in set(_AUDITED_TABLES)
    }
    expected_triggers = {}
    for table in (*RUNTIME_AUTHORITY_TABLES, *_EXISTING_IMMUTABLE_TABLES):
        for operation in ("UPDATE", "DELETE"):
            name = f"trg_{table}_{operation.lower()}_immutable"
            expected_triggers[name] = _expected_trigger_sql(table, operation)
    with_active = dict(expected_triggers)
    for name, (table, predicate) in _ACTIVE_RUN_INSERT_TRIGGERS.items():
        with_active[name] = _expected_active_trigger_sql(name, table, predicate)
    allowed = (with_active,) if require_active_triggers else (expected_triggers, with_active)
    if actual_triggers not in allowed:
        raise RuntimeError("factor research runtime current ORM parity failed for triggers")
    if bind.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
        raise RuntimeError("factor research runtime current ORM parity failed for foreign keys")
