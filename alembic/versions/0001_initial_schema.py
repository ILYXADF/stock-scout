"""Create alert_rules, price_snapshots, and alert_events tables

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-22 19:20:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0001_initial_schema"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    rule_type_enum = sa.Enum(
        "PRICE_ABOVE",
        "PRICE_BELOW",
        "PCT_CHANGE_UP",
        "PCT_CHANGE_DOWN",
        name="rule_type",
        create_constraint=True,
    )
    rule_status_enum = sa.Enum(
        "ARMED",
        "COOLDOWN",
        "PAUSED",
        name="rule_status",
        create_constraint=True,
    )
    delivery_status_enum = sa.Enum(
        "PENDING",
        "SENT",
        "FAILED",
        name="delivery_status",
        create_constraint=True,
    )

    op.create_table(
        "alert_rules",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("symbol", sa.String(length=16), nullable=False),
        sa.Column("rule_type", rule_type_enum, nullable=False),
        sa.Column("threshold_value", sa.Numeric(precision=12, scale=4), nullable=False),
        sa.Column("window_minutes", sa.Integer(), nullable=True),
        sa.Column(
            "cooldown_minutes",
            sa.Integer(),
            server_default=sa.text("60"),
            nullable=False,
        ),
        sa.Column(
            "status",
            rule_status_enum,
            server_default=sa.text("'ARMED'"),
            nullable=False,
        ),
        sa.Column("last_triggered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cooldown_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "threshold_value > 0",
            name="ck_alert_rules_threshold_positive",
        ),
        sa.CheckConstraint(
            "cooldown_minutes >= 0",
            name="ck_alert_rules_cooldown_non_negative",
        ),
        sa.CheckConstraint(
            "window_minutes IS NULL OR window_minutes > 0",
            name="ck_alert_rules_window_positive",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_alert_rules"),
    )
    op.create_index(
        "ix_alert_rules_symbol_status",
        "alert_rules",
        ["symbol", "status"],
        unique=False,
    )
    op.create_index(
        "ix_alert_rules_status_cooldown_until",
        "alert_rules",
        ["status", "cooldown_until"],
        unique=False,
    )

    op.create_table(
        "price_snapshots",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("symbol", sa.String(length=16), nullable=False),
        sa.Column("price", sa.Numeric(precision=12, scale=4), nullable=False),
        sa.Column(
            "fetched_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("price > 0", name="ck_price_snapshots_price_positive"),
        sa.PrimaryKeyConstraint("id", name="pk_price_snapshots"),
    )
    op.create_index(
        "ix_price_snapshots_symbol_fetched_at",
        "price_snapshots",
        ["symbol", sa.desc("fetched_at")],
        unique=False,
    )

    op.create_table(
        "alert_events",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("rule_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("symbol", sa.String(length=16), nullable=False),
        sa.Column("triggered_price", sa.Numeric(precision=12, scale=4), nullable=False),
        sa.Column("baseline_price", sa.Numeric(precision=12, scale=4), nullable=True),
        sa.Column("pct_change", sa.Numeric(precision=8, scale=4), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "delivery_status",
            delivery_status_enum,
            server_default=sa.text("'PENDING'"),
            nullable=False,
        ),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "triggered_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["rule_id"],
            ["alert_rules.id"],
            name="fk_alert_events_rule_id_alert_rules",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_alert_events"),
    )
    op.create_index(
        "ix_alert_events_rule_id",
        "alert_events",
        ["rule_id"],
        unique=False,
    )
    op.create_index(
        "ix_alert_events_triggered_at",
        "alert_events",
        [sa.desc("triggered_at")],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_alert_events_triggered_at", table_name="alert_events")
    op.drop_index("ix_alert_events_rule_id", table_name="alert_events")
    op.drop_table("alert_events")

    op.drop_index("ix_price_snapshots_symbol_fetched_at", table_name="price_snapshots")
    op.drop_table("price_snapshots")

    op.drop_index("ix_alert_rules_status_cooldown_until", table_name="alert_rules")
    op.drop_index("ix_alert_rules_symbol_status", table_name="alert_rules")
    op.drop_table("alert_rules")

    bind = op.get_bind()
    sa.Enum(name="delivery_status").drop(bind, checkfirst=True)
    sa.Enum(name="rule_status").drop(bind, checkfirst=True)
    sa.Enum(name="rule_type").drop(bind, checkfirst=True)
