from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from backend.app.models import User


def test_initial_migration_round_trip_on_empty_database(tmp_path: Path) -> None:
    database_path = tmp_path / "syllo.db"
    config = Config(str(Path("backend/alembic.ini").resolve()))
    config.set_main_option("script_location", str(Path("backend/alembic").resolve()))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{database_path.as_posix()}")

    command.upgrade(config, "head")
    engine = create_engine(f"sqlite:///{database_path.as_posix()}")
    tables = set(inspect(engine).get_table_names())
    assert {
        "users",
        "subjects",
        "units",
        "lessons",
        "study_sessions",
        "plans",
        "stripe_events",
        "oauth_login_codes",
        "circles",
        "circle_members",
        "circle_goals",
        "paddle_accounts",
        "paddle_payments",
        "paddle_events",
    }.issubset(tables)
    assert (
        engine.connect().exec_driver_sql("SELECT COUNT(*) FROM users").scalar_one() == 0
    )
    assert (
        engine.connect().exec_driver_sql("SELECT COUNT(*) FROM plans").scalar_one() == 3
    )
    rows = (
        engine.connect()
        .exec_driver_sql("SELECT plan_id, price_cents, credits FROM plans")
        .all()
    )
    plan_rows = {row[0]: (row[1], row[2]) for row in rows}
    assert plan_rows == {
        "freshman": (0, 10),
        "scholar": (899, 250),
        "deans_list": (1399, 800),
    }
    usage_columns = {
        column["name"] for column in inspect(engine).get_columns("ai_usage_logs")
    }
    assert {
        "model",
        "input_tokens",
        "output_tokens",
        "estimated_cost_microusd",
        "latency_ms",
        "error_code",
        "thinking_tokens",
        "cached_input_tokens",
        "total_tokens",
        "finish_reason",
        "plan_id",
    }.issubset(usage_columns)
    assert "bonus_credits_remaining" in {
        column["name"] for column in inspect(engine).get_columns("users")
    }
    command.check(config)

    command.downgrade(config, "base")
    assert inspect(engine).get_table_names() == ["alembic_version"]

    command.upgrade(config, "head")
    assert "users" in inspect(engine).get_table_names()
    engine.dispose()


def test_rich_notebook_migration_preserves_existing_notes(tmp_path: Path) -> None:
    database_path = tmp_path / "notebook-upgrade.db"
    config = Config(str(Path("backend/alembic.ini").resolve()))
    config.set_main_option("script_location", str(Path("backend/alembic").resolve()))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{database_path.as_posix()}")
    command.upgrade(config, "20261005_0009")
    engine = create_engine(f"sqlite:///{database_path.as_posix()}")
    with engine.begin() as connection:
        connection.execute(
            User.__table__.insert().values(
                user_id="legacy-owner",
                email="legacy@example.com",
                normalized_email="legacy@example.com",
                name="Legacy",
            )
        )
        connection.execute(
            text(
                "INSERT INTO notebooks (notebook_id, user_id, title, content, created_at, updated_at) VALUES ('legacy-note', 'legacy-owner', 'Legacy title', :content, '2026-10-01 00:00:00', '2026-10-02 00:00:00')"
            ),
            {"content": "Literal <text>\n\nLast line"},
        )
    command.upgrade(config, "head")
    with engine.connect() as connection:
        note = connection.execute(
            text(
                "SELECT content, rich_content, paper_style, font_style, user_id FROM notebooks"
            )
        ).one()
        assert tuple(note) == (
            "Literal <text>\n\nLast line",
            None,
            "plain",
            "sans",
            "legacy-owner",
        )
    command.downgrade(config, "20261005_0009")
    assert {
        column["name"] for column in inspect(engine).get_columns("notebooks")
    }.isdisjoint({"rich_content", "paper_style", "font_style"})
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT title, content, user_id FROM notebooks")
        ).one() == ("Legacy title", "Literal <text>\n\nLast line", "legacy-owner")
    command.upgrade(config, "head")
    command.check(config)
    engine.dispose()


def test_focus_timer_migration_is_additive_and_preserves_study_logs(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "focus-timer.db"
    config = Config(str(Path("backend/alembic.ini").resolve()))
    config.set_main_option("script_location", str(Path("backend/alembic").resolve()))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{database_path.as_posix()}")
    command.upgrade(config, "20261010_0010")
    engine = create_engine(f"sqlite:///{database_path.as_posix()}")
    with engine.begin() as connection:
        connection.execute(
            User.__table__.insert().values(
                user_id="timer-migration-owner",
                email="timer-migration@example.com",
                normalized_email="timer-migration@example.com",
                name="Timer",
            )
        )
        connection.execute(
            text(
                "INSERT INTO study_sessions (session_id, user_id, duration_seconds, mode, note, started_at, created_at, updated_at) VALUES ('old-study', 'timer-migration-owner', 120, 'pomodoro', '', '2026-10-01 08:00:00', '2026-10-01 08:00:00', '2026-10-01 08:00:00')"
            )
        )
    command.upgrade(config, "head")
    assert {"focus_timers", "focus_timer_requests"}.issubset(
        inspect(engine).get_table_names()
    )
    command.check(config)
    with engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT duration_seconds FROM study_sessions WHERE session_id = 'old-study'"
                )
            ).scalar_one()
            == 120
        )
    command.downgrade(config, "20261010_0010")
    assert "focus_timers" not in inspect(engine).get_table_names()
    with engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT duration_seconds FROM study_sessions WHERE session_id = 'old-study'"
                )
            ).scalar_one()
            == 120
        )
    engine.dispose()


def test_study_workflow_migration_preserves_notes_tasks_and_timer(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "study-workflow.db"
    config = Config(str(Path("backend/alembic.ini").resolve()))
    config.set_main_option("script_location", str(Path("backend/alembic").resolve()))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{database_path.as_posix()}")
    command.upgrade(config, "20261010_0011")
    engine = create_engine(f"sqlite:///{database_path.as_posix()}")
    with engine.begin() as connection:
        connection.execute(
            User.__table__.insert().values(
                user_id="workflow-owner",
                email="workflow@example.com",
                normalized_email="workflow@example.com",
                name="Workflow",
            )
        )
        connection.execute(
            text(
                "INSERT INTO notebooks (notebook_id, user_id, title, content, rich_content, created_at, updated_at) VALUES ('old-note', 'workflow-owner', 'Keep', :content, :rich, '2026-10-01', '2026-10-01')"
            ),
            {
                "content": "Literal <notes>\n\nEnd",
                "rich": '[{"type":"paragraph","content":"Rich"}]',
            },
        )
        connection.execute(
            text(
                "INSERT INTO tasks (task_id, user_id, title, priority, notes, completed, created_at, updated_at) VALUES ('old-task', 'workflow-owner', 'Existing Today work', 'normal', '', 0, '2026-10-01', '2026-10-01')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO focus_timers (user_id, revision, timer, created_at, updated_at) VALUES ('workflow-owner', 5, :timer, '2026-10-01', '2026-10-01')"
            ),
            {"timer": '{"timer_id":"keep-timer","status":"paused"}'},
        )
    command.upgrade(config, "head")
    assert {
        "notebook_versions",
        "study_questions",
        "study_attempts",
        "revision_plans",
        "revision_plan_items",
    }.issubset(inspect(engine).get_table_names())
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT content, rich_content, revision, deleted_at FROM notebooks")
        ).one() == (
            "Literal <notes>\n\nEnd",
            '[{"type":"paragraph","content":"Rich"}]',
            1,
            None,
        )
        assert (
            connection.execute(text("SELECT title FROM tasks")).scalar_one()
            == "Existing Today work"
        )
        assert connection.execute(
            text("SELECT revision, timer FROM focus_timers")
        ).one() == (5, '{"timer_id":"keep-timer","status":"paused"}')
    command.check(config)
    command.downgrade(config, "20261010_0011")
    assert "study_attempts" not in inspect(engine).get_table_names()
    with engine.connect() as connection:
        assert (
            connection.execute(text("SELECT content FROM notebooks")).scalar_one()
            == "Literal <notes>\n\nEnd"
        )
        assert connection.execute(text("SELECT COUNT(*) FROM tasks")).scalar_one() == 1
    engine.dispose()


def test_daily_workflow_upgrade_preserves_cards_ledger_and_item_durations(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "daily-workflow.db"
    config = Config(str(Path("backend/alembic.ini").resolve()))
    config.set_main_option("script_location", str(Path("backend/alembic").resolve()))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{database_path.as_posix()}")
    command.upgrade(config, "20261010_0012")
    engine = create_engine(f"sqlite:///{database_path.as_posix()}")
    with engine.begin() as connection:
        connection.execute(
            User.__table__.insert().values(
                user_id="daily-owner",
                email="daily@example.com",
                normalized_email="daily@example.com",
                name="Daily",
            )
        )
        connection.execute(
            text(
                "INSERT INTO study_questions (question_id,user_id,kind,prompt,answer,mistake,correction,interval_days,next_review_at,attempts,successes,revision,created_at,updated_at) VALUES ('legacy-card','daily-owner','question','Keep <prompt>','Literal answer','','',2,'2026-10-15',1,1,2,'2026-10-10','2026-10-10')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO study_attempts (user_id,request_id,question_id,topic_title,quality,payload,created_at) VALUES ('daily-owner','legacy-request','legacy-card','Legacy topic','good',:payload,'2026-10-10')"
            ),
            {"payload": '{"quality":"good","expected_revision":1}'},
        )
        connection.execute(
            text(
                "INSERT INTO revision_plans (plan_id,user_id,title,exam_date,daily_minutes,study_days,minutes_per_lesson,created_at,updated_at) VALUES ('legacy-plan','daily-owner','Exam','2026-11-01',90,'[0,1,2]',45,'2026-10-10','2026-10-10')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO tasks (task_id,user_id,title,priority,notes,completed,created_at,updated_at) VALUES ('legacy-revision','daily-owner','Keep task','normal','Original note',1,'2026-10-10','2026-10-10')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO revision_plan_items (task_id,plan_id) VALUES ('legacy-revision','legacy-plan')"
            )
        )
    command.upgrade(config, "head")
    with engine.connect() as connection:
        assert connection.execute(
            text(
                "SELECT format,time_limit_seconds,max_marks,prompt,attempts,successes,revision FROM study_questions"
            )
        ).one() == ("basic", None, None, "Keep <prompt>", 1, 1, 2)
        assert connection.execute(
            text(
                "SELECT elapsed_seconds,earned_marks,max_marks,quality FROM study_attempts"
            )
        ).one() == (None, None, None, "good")
        assert (
            connection.execute(
                text("SELECT minutes FROM revision_plan_items")
            ).scalar_one()
            == 45
        )
        assert connection.execute(text("SELECT notes,completed FROM tasks")).one() == (
            "Original note",
            1,
        )
    command.check(config)
    command.downgrade(config, "20261010_0012")
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT prompt,revision FROM study_questions")
        ).one() == ("Keep <prompt>", 2)
        assert (
            connection.execute(text("SELECT COUNT(*) FROM study_attempts")).scalar_one()
            == 1
        )
    command.upgrade(config, "head")
    command.check(config)
    engine.dispose()


def test_paddle_migration_carries_existing_billing_rows_over(tmp_path: Path) -> None:
    database_path = tmp_path / "paddle.db"
    config = Config(str(Path("backend/alembic.ini").resolve()))
    config.set_main_option("script_location", str(Path("backend/alembic").resolve()))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{database_path.as_posix()}")
    command.upgrade(config, "20261027_0014")
    engine = create_engine(f"sqlite:///{database_path.as_posix()}")
    stamp = "'2026-10-10 00:00:00', '2026-10-10 00:00:00'"
    with engine.begin() as connection:
        for user_id in ("payer", "leaver", "starter", "gifted", "member"):
            connection.execute(User.__table__.insert().values(user_id=user_id, email=f"{user_id}@example.com", normalized_email=f"{user_id}@example.com", name=user_id))
        connection.execute(text(
            "INSERT INTO paddle_accounts (user_id, customer_id, subscription_id, plan_id, status, paid_through, scheduled_change, created_at, updated_at) VALUES "
            f"('payer', 'ctm_1', 'sub_1', 'scholar', 'active', '2026-11-10 00:00:00', 'cancel', {stamp}), "
            f"('leaver', 'ctm_2', 'sub_2', 'deans_list', 'canceled', '2026-11-10 00:00:00', NULL, {stamp}), "
            f"('starter', NULL, NULL, NULL, 'pending', NULL, NULL, {stamp})"))
        connection.execute(text(
            "INSERT INTO paddle_payments (reference, user_id, plan_id, transaction_id, status, created_at, updated_at) VALUES "
            f"('r1', 'payer', 'scholar', 'txn_1', 'paid', {stamp}), ('r2', 'starter', 'scholar', 'txn_2', 'pending', {stamp})"))
        connection.execute(text(f"INSERT INTO paddle_events (event_id, event_type, created_at, updated_at) VALUES ('evt_1', 'transaction.completed', {stamp})"))
        connection.execute(text("UPDATE users SET plan_id = 'scholar' WHERE user_id = 'payer'"))
        connection.execute(text("UPDATE users SET plan_id = 'deans_list' WHERE user_id = 'gifted'"))
    command.upgrade(config, "head")
    command.check(config)
    with engine.connect() as connection:
        kept = dict(connection.execute(text("SELECT user_id, kept_plan_id FROM users")).all())
        assert kept == {"payer": None, "leaver": None, "starter": None, "gifted": "deans_list", "member": None}
        rows = connection.execute(text("SELECT subscription_id, user_id, status, scheduled_action, canceled_at IS NOT NULL FROM paddle_subscriptions ORDER BY subscription_id")).all()
        assert [tuple(row) for row in rows] == [("sub_1", "payer", "active", "cancel", 0), ("sub_2", "leaver", "canceled", None, 1)]
        paid = connection.execute(text("SELECT subscription_id, total, currency, refunded, access_revoked, period_end FROM paddle_payments WHERE reference = 'r1'")).one()
        assert tuple(paid)[:5] == ("sub_1", 899, "USD", 0, 0) and str(paid[5]).startswith("2026-11-10")
        assert connection.execute(text("SELECT subscription_id, status FROM paddle_payments WHERE reference = 'r2'")).one() == (None, "pending")
        assert connection.execute(text("SELECT outcome FROM paddle_events")).scalar_one() == "processed"
    command.downgrade(config, "20261027_0014")
    assert "paddle_subscriptions" not in inspect(engine).get_table_names()
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM paddle_accounts")).scalar_one() == 3
        assert connection.execute(text("SELECT COUNT(*) FROM paddle_payments")).scalar_one() == 2
        assert connection.execute(text("SELECT COUNT(*) FROM users")).scalar_one() == 5
    command.upgrade(config, "head")
    engine.dispose()
