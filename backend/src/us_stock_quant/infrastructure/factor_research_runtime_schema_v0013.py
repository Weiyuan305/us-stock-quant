from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, UniqueConstraint
from sqlalchemy.schema import CreateIndex, CreateTable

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
    "research_context_snapshots",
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

# Explicit historical schema.  This module must remain independent of the live
# declarative Base so future ORM columns cannot rewrite revision 0013.
V0013_METADATA = sa.MetaData()
sa.Table(
    "research_context_snapshots",
    V0013_METADATA,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column(
        "run_id",
        sa.String(64),
        sa.ForeignKey("quant_research_runs.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("checksum", sa.String(64), nullable=False),
    sa.Column("relative_path", sa.Text(), nullable=False),
    sa.Column("manifest_json", sa.JSON(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint("run_id", name="uq_research_context_run"),
)
sa.Index(
    "ix_research_context_snapshots_run_id",
    V0013_METADATA.tables["research_context_snapshots"].c.run_id,
)
sa.Table(
    "runs",
    V0013_METADATA,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("kind", sa.String(40), nullable=False),
    sa.Column("state", sa.String(16), nullable=False),
    sa.Column("progress", sa.Float(), nullable=False),
    sa.Column("result_id", sa.String(64)),
    sa.Column("error_json", sa.JSON()),
    sa.Column("completed_at", sa.DateTime(timezone=True)),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)
sa.Index("ix_runs_state", V0013_METADATA.tables["runs"].c.state)
sa.Table(
    "quant_research_runs",
    V0013_METADATA,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("mode", sa.String(8), nullable=False),
    sa.Column("question", sa.String(2000), nullable=False),
    sa.Column("max_rounds", sa.Integer(), nullable=False),
    sa.Column("include_trading_reports", sa.Boolean(), nullable=False),
    sa.Column("state", sa.String(24), nullable=False),
    sa.Column("current_node", sa.String(64), nullable=False),
    sa.Column("completed_rounds", sa.Integer(), nullable=False),
    sa.Column("runtime_round_offset", sa.Integer(), nullable=False),
    sa.Column("formal_state", sa.String(32), nullable=False),
    sa.Column("execution_owner_id", sa.String(64)),
    sa.Column("execution_fence", sa.Integer(), nullable=False),
    sa.Column("context_id", sa.String(64)),
    sa.Column("campaign_id", sa.String(96)),
    sa.Column("stop_reason", sa.String(1000)),
    sa.Column("error_json", sa.JSON()),
    sa.Column("report_json", sa.JSON()),
    sa.Column("formal_factor_version_ids_json", sa.JSON()),
    sa.Column("formal_evaluation_ids_json", sa.JSON()),
    sa.Column(
        "formal_strategy_version_id",
        sa.String(64),
        sa.ForeignKey("strategy_versions.id", ondelete="RESTRICT"),
    ),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("mode = 'live'", name="ck_quant_research_run_live_mode"),
    sa.CheckConstraint(
        "state IN ('queued', 'running', 'awaiting_approval', 'paused', "
        "'cancel_requested', 'stopped_early', 'succeeded', 'rejected', 'cancelled', 'failed')",
        name="ck_quant_research_run_state",
    ),
    sa.CheckConstraint(
        "max_rounds >= 3 AND max_rounds <= 20",
        name="ck_quant_research_run_round_budget",
    ),
    sa.CheckConstraint(
        "completed_rounds >= 0 AND completed_rounds <= max_rounds",
        name="ck_quant_research_run_completed_rounds",
    ),
    sa.CheckConstraint(
        "runtime_round_offset >= 0 AND runtime_round_offset <= max_rounds",
        name="ck_quant_research_run_runtime_offset",
    ),
    sa.CheckConstraint(
        "formal_state IN ('pending', 'agent_running', 'agent_completed', 'formalizing', "
        "'candidate_completed', 'strategy_compiled', 'completed')",
        name="ck_quant_research_run_formal_state",
    ),
    sa.CheckConstraint("execution_fence >= 0", name="ck_quant_research_run_execution_fence"),
)
for _column in ("mode", "state", "created_at"):
    sa.Index(
        f"ix_quant_research_runs_{_column}",
        V0013_METADATA.tables["quant_research_runs"].c[_column],
    )
sa.Table(
    "factor_versions",
    V0013_METADATA,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("name", sa.String(120), nullable=False),
    sa.Column("family", sa.String(80), nullable=False),
    sa.Column("source_dependencies_json", sa.JSON(), nullable=False),
    sa.Column("expression_json", sa.JSON(), nullable=False),
    sa.Column("observation_policy_json", sa.JSON(), nullable=False),
    sa.Column("expected_direction", sa.Integer(), nullable=False),
    sa.Column("primary_horizon", sa.Integer(), nullable=False),
    sa.Column("code_checksum", sa.String(64), nullable=False),
    sa.Column(
        "parent_factor_version_id",
        sa.String(64),
        sa.ForeignKey("factor_versions.id", ondelete="RESTRICT"),
    ),
    sa.Column(
        "created_by_run_id",
        sa.String(64),
        sa.ForeignKey("quant_research_runs.id", ondelete="RESTRICT"),
    ),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("expected_direction IN (-1, 1)", name="ck_factor_version_direction"),
    sa.CheckConstraint("primary_horizon IN (1, 5, 20, 60)", name="ck_factor_version_horizon"),
)
for _column in ("family", "created_at"):
    sa.Index(
        f"ix_factor_versions_{_column}",
        V0013_METADATA.tables["factor_versions"].c[_column],
    )
sa.Table(
    "strategy_versions",
    V0013_METADATA,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column(
        "parent_version_id",
        sa.String(64),
        sa.ForeignKey("strategy_versions.id", ondelete="RESTRICT"),
    ),
    sa.Column("target_size", sa.Integer(), nullable=False),
    sa.Column("rebalance_rule", sa.String(16), nullable=False),
    sa.Column("hard_risk_policy_id", sa.String(64), nullable=False),
    sa.Column(
        "created_by_run_id",
        sa.String(64),
        sa.ForeignKey("quant_research_runs.id", ondelete="RESTRICT"),
    ),
    sa.Column("content_checksum", sa.String(64), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint("content_checksum", name="uq_strategy_version_content_checksum"),
    sa.CheckConstraint(
        "target_size >= 5 AND target_size <= 40",
        name="ck_strategy_version_target_size",
    ),
    sa.CheckConstraint(
        "rebalance_rule IN ('weekly', 'biweekly', 'monthly')",
        name="ck_strategy_version_rebalance_rule",
    ),
    sa.CheckConstraint(
        "hard_risk_policy_id = 'northstar-hard-risk-v1'",
        name="ck_strategy_version_hard_risk",
    ),
)
sa.Index(
    "ix_strategy_versions_created_at",
    V0013_METADATA.tables["strategy_versions"].c.created_at,
)
sa.Table(
    "factor_evaluations",
    V0013_METADATA,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column(
        "factor_version_id",
        sa.String(64),
        sa.ForeignKey("factor_versions.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column(
        "context_snapshot_id",
        sa.String(64),
        sa.ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("data_manifest_checksum", sa.String(64), nullable=False),
    sa.Column("judge_policy_version", sa.String(64), nullable=False),
    sa.Column("metrics_json", sa.JSON(), nullable=False),
    sa.Column("gates_json", sa.JSON(), nullable=False),
    sa.Column("artifacts_manifest_json", sa.JSON(), nullable=False),
    sa.Column("verdict", sa.String(16), nullable=False),
    sa.Column("checksum", sa.String(64), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint("checksum", name="uq_factor_evaluation_checksum"),
    sa.CheckConstraint(
        "verdict IN ('blocked', 'failed', 'limited', 'qualified')",
        name="ck_factor_evaluation_verdict",
    ),
)
for _column in ("factor_version_id", "context_snapshot_id", "verdict", "created_at"):
    sa.Index(
        f"ix_factor_evaluations_{_column}",
        V0013_METADATA.tables["factor_evaluations"].c[_column],
    )
sa.Table(
    "factor_judge_attempts",
    V0013_METADATA,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column(
        "context_snapshot_id",
        sa.String(64),
        sa.ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column(
        "factor_version_id",
        sa.String(64),
        sa.ForeignKey("factor_versions.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("sequence", sa.Integer(), nullable=False),
    sa.Column("idempotency_key", sa.String(64), nullable=False),
    sa.Column("panel_manifest_checksum", sa.String(64), nullable=False),
    sa.Column("panel_manifest_json", sa.JSON(), nullable=False),
    sa.Column("panel_evidence_json", sa.JSON(), nullable=False),
    sa.Column("panel_evidence_checksum", sa.String(64), nullable=False),
    sa.Column("factor_recipe_checksum", sa.String(64), nullable=False),
    sa.Column("factor_code_checksum", sa.String(64), nullable=False),
    sa.Column("judge_policy_version", sa.String(64), nullable=False),
    sa.Column("judge_policy_checksum", sa.String(64), nullable=False),
    sa.Column("context_checksum", sa.String(64), nullable=False),
    sa.Column("context_manifest_checksum", sa.String(64), nullable=False),
    sa.Column("existing_factors_json", sa.JSON(), nullable=False),
    sa.Column("existing_factor_registry_checksum", sa.String(64), nullable=False),
    sa.Column("completed_trials_json", sa.JSON(), nullable=False),
    sa.Column("completed_trial_registry_checksum", sa.String(64), nullable=False),
    sa.Column("authority_parent_checksum", sa.String(64), nullable=False),
    sa.Column("penalty_floor", sa.Float(), nullable=False),
    sa.Column("dispersion_floor", sa.Float(), nullable=False),
    sa.Column("reservation_checksum", sa.String(64), nullable=False),
    sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint("context_snapshot_id", "sequence", name="uq_factor_judge_attempt_sequence"),
    sa.UniqueConstraint("idempotency_key", name="uq_factor_judge_attempt_idempotency"),
    sa.UniqueConstraint("reservation_checksum", name="uq_factor_judge_attempt_checksum"),
    sa.CheckConstraint("sequence >= 1", name="ck_factor_judge_attempt_sequence"),
    sa.CheckConstraint(
        "penalty_floor >= 0 AND dispersion_floor >= 0",
        name="ck_factor_judge_attempt_floors",
    ),
)
for _column in ("context_snapshot_id", "factor_version_id"):
    sa.Index(
        f"ix_factor_judge_attempts_{_column}",
        V0013_METADATA.tables["factor_judge_attempts"].c[_column],
    )
sa.Table(
    "factor_judge_attempt_completions",
    V0013_METADATA,
    sa.Column(
        "attempt_id",
        sa.String(64),
        sa.ForeignKey("factor_judge_attempts.id", ondelete="RESTRICT"),
        primary_key=True,
    ),
    sa.Column(
        "evaluation_id",
        sa.String(64),
        sa.ForeignKey("factor_evaluations.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("evaluation_checksum", sa.String(64), nullable=False),
    sa.Column("observed_oos_sharpe", sa.Float()),
    sa.Column("metrics_checksum", sa.String(64), nullable=False),
    sa.Column("gates_checksum", sa.String(64), nullable=False),
    sa.Column("holdout_checksum", sa.String(64), nullable=False),
    sa.Column("factor_values_json", sa.JSON(), nullable=False),
    sa.Column("factor_values_checksum", sa.String(64), nullable=False),
    sa.Column("completion_checksum", sa.String(64), nullable=False),
    sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint("evaluation_id", name="uq_factor_judge_completion_evaluation"),
    sa.UniqueConstraint("completion_checksum", name="uq_factor_judge_completion_checksum"),
)
sa.Index(
    "ix_factor_judge_attempt_completions_evaluation_id",
    V0013_METADATA.tables["factor_judge_attempt_completions"].c.evaluation_id,
)
sa.Table(
    "factor_judge_attempt_failures",
    V0013_METADATA,
    sa.Column(
        "attempt_id",
        sa.String(64),
        sa.ForeignKey("factor_judge_attempts.id", ondelete="RESTRICT"),
        primary_key=True,
    ),
    sa.Column("terminal_state", sa.String(16), nullable=False),
    sa.Column("safe_error_code", sa.String(64), nullable=False),
    sa.Column("failure_checksum", sa.String(64), nullable=False),
    sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint(
        "terminal_state IN ('cancelled', 'failed')",
        name="ck_factor_judge_failure_terminal_state",
    ),
    sa.CheckConstraint(
        "safe_error_code IN ('run_cancelled', 'judge_panel_failed', "
        "'judge_execution_failed', 'judge_artifact_failed', 'judge_serialization_failed')",
        name="ck_factor_judge_failure_safe_error",
    ),
    sa.UniqueConstraint("failure_checksum", name="uq_factor_judge_failure_checksum"),
)


def _runtime_table(name: str, *items: sa.SchemaItem) -> sa.Table:
    return sa.Table(name, V0013_METADATA, *items)


_runtime_table(
    "agent_trial_attempts",
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column(
        "run_id",
        sa.String(64),
        sa.ForeignKey("quant_research_runs.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column(
        "context_snapshot_id",
        sa.String(64),
        sa.ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("sequence", sa.Integer(), nullable=False),
    sa.Column("reservation_checksum", sa.String(64), nullable=False),
    sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint("run_id", "sequence", name="uq_agent_trial_run_sequence"),
    sa.UniqueConstraint("context_snapshot_id", "sequence", name="uq_agent_trial_context_sequence"),
    sa.UniqueConstraint("reservation_checksum", name="uq_agent_trial_reservation_checksum"),
    sa.CheckConstraint("sequence >= 1", name="ck_agent_trial_sequence"),
)
for _column in ("run_id", "context_snapshot_id"):
    sa.Index(
        f"ix_agent_trial_attempts_{_column}",
        V0013_METADATA.tables["agent_trial_attempts"].c[_column],
    )
_runtime_table(
    "agent_trial_proposals",
    sa.Column(
        "attempt_id",
        sa.String(64),
        sa.ForeignKey("agent_trial_attempts.id", ondelete="RESTRICT"),
        primary_key=True,
    ),
    sa.Column("proposal_json", sa.JSON(), nullable=False),
    sa.Column("proposal_checksum", sa.String(64), nullable=False),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
)
_runtime_table(
    "agent_trial_attempt_completions",
    sa.Column(
        "attempt_id",
        sa.String(64),
        sa.ForeignKey("agent_trial_attempts.id", ondelete="RESTRICT"),
        primary_key=True,
    ),
    sa.Column("verdict", sa.String(16), nullable=False),
    sa.Column("safe_error_code", sa.String(64)),
    sa.Column("evaluation_checksum", sa.String(64), nullable=False),
    sa.Column("completion_checksum", sa.String(64), nullable=False),
    sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint("completion_checksum", name="uq_agent_trial_completion_checksum"),
    sa.CheckConstraint(
        "verdict IN ('KEEP', 'REVERT', 'CRASH', 'INVALID', 'FAILED')",
        name="ck_agent_trial_completion_verdict",
    ),
)
_runtime_table(
    "autoquant_continuations",
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column(
        "run_id",
        sa.String(64),
        sa.ForeignKey("quant_research_runs.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column(
        "context_snapshot_id",
        sa.String(64),
        sa.ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("round_offset", sa.Integer(), nullable=False),
    sa.Column("generation", sa.Integer(), nullable=False),
    sa.Column("workspace_relative", sa.String(512), nullable=False),
    sa.Column("staging_relative", sa.String(512), nullable=False),
    sa.Column("boundary_checksum", sa.String(64), nullable=False),
    sa.Column("prepared_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint("run_id", "round_offset", name="uq_autoquant_continuation_round"),
    sa.UniqueConstraint("boundary_checksum", name="uq_autoquant_continuation_checksum"),
    sa.CheckConstraint("round_offset >= 0", name="ck_autoquant_continuation_offset"),
    sa.CheckConstraint("generation >= 1", name="ck_autoquant_continuation_generation"),
)
for _column in ("run_id", "context_snapshot_id"):
    sa.Index(
        f"ix_autoquant_continuations_{_column}",
        V0013_METADATA.tables["autoquant_continuations"].c[_column],
    )
_runtime_table(
    "autoquant_continuation_sessions",
    sa.Column(
        "continuation_id",
        sa.String(64),
        sa.ForeignKey("autoquant_continuations.id", ondelete="RESTRICT"),
        primary_key=True,
    ),
    sa.Column("session_id", sa.String(128), nullable=False),
    sa.Column("session_checksum", sa.String(64), nullable=False),
    sa.Column("bound_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint("session_id", name="uq_autoquant_continuation_session_id"),
    sa.UniqueConstraint("session_checksum", name="uq_autoquant_continuation_session_checksum"),
)
_runtime_table(
    "autoquant_workspace_publications",
    sa.Column(
        "continuation_id",
        sa.String(64),
        sa.ForeignKey("autoquant_continuations.id", ondelete="RESTRICT"),
        primary_key=True,
    ),
    sa.Column("canonical_relative", sa.String(512), nullable=False),
    sa.Column("staging_relative", sa.String(512), nullable=False),
    sa.Column("tree_checksum", sa.String(64), nullable=False),
    sa.Column("publication_checksum", sa.String(64), nullable=False),
    sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint("publication_checksum", name="uq_autoquant_workspace_publication_checksum"),
)
_runtime_table(
    "factor_development_evaluations",
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column(
        "factor_version_id",
        sa.String(64),
        sa.ForeignKey("factor_versions.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column(
        "context_snapshot_id",
        sa.String(64),
        sa.ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column(
        "run_id",
        sa.String(64),
        sa.ForeignKey("quant_research_runs.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column(
        "agent_attempt_id",
        sa.String(64),
        sa.ForeignKey("agent_trial_attempts.id", ondelete="RESTRICT"),
    ),
    sa.Column("protocol", sa.String(16), nullable=False),
    sa.Column("data_manifest_checksum", sa.String(64), nullable=False),
    sa.Column("metrics_json", sa.JSON(), nullable=False),
    sa.Column("checksum", sa.String(64), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint(
        "agent_attempt_id",
        "factor_version_id",
        name="uq_factor_development_attempt_factor",
    ),
    sa.UniqueConstraint("checksum", name="uq_factor_development_checksum"),
    sa.CheckConstraint("protocol = 'development'", name="ck_factor_development_protocol"),
)
for _column in (
    "factor_version_id",
    "context_snapshot_id",
    "run_id",
    "agent_attempt_id",
    "created_at",
):
    sa.Index(
        f"ix_factor_development_evaluations_{_column}",
        V0013_METADATA.tables["factor_development_evaluations"].c[_column],
    )
_runtime_table(
    "factor_candidate_locks",
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column(
        "run_id",
        sa.String(64),
        sa.ForeignKey("quant_research_runs.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column(
        "context_snapshot_id",
        sa.String(64),
        sa.ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("context_checksum", sa.String(64), nullable=False),
    sa.Column("generation", sa.Integer(), nullable=False),
    sa.Column("proposal_checksum", sa.String(64), nullable=False),
    sa.Column("proposal_json", sa.JSON(), nullable=False),
    sa.Column("factor_version_ids_json", sa.JSON(), nullable=False),
    sa.Column("lock_checksum", sa.String(64), nullable=False),
    sa.Column("locked_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint("run_id", name="uq_factor_candidate_lock_run"),
    sa.UniqueConstraint("lock_checksum", name="uq_factor_candidate_lock_checksum"),
    sa.CheckConstraint("generation >= 1", name="ck_factor_candidate_lock_generation"),
)
for _column in ("run_id", "context_snapshot_id"):
    sa.Index(
        f"ix_factor_candidate_locks_{_column}",
        V0013_METADATA.tables["factor_candidate_locks"].c[_column],
    )
_runtime_table(
    "factor_candidate_lock_completions",
    sa.Column(
        "lock_id",
        sa.String(64),
        sa.ForeignKey("factor_candidate_locks.id", ondelete="RESTRICT"),
        primary_key=True,
    ),
    sa.Column("evaluation_ids_json", sa.JSON(), nullable=False),
    sa.Column("completion_checksum", sa.String(64), nullable=False),
    sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint("completion_checksum", name="uq_factor_candidate_completion_checksum"),
)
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
    check_data: bool = True,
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
    if check_data and any(
        bind.exec_driver_sql(f"PRAGMA foreign_key_check('{table}')").first() is not None
        for table in _AUDITED_TABLES
    ):
        raise RuntimeError("factor research runtime current ORM parity failed for foreign keys")
