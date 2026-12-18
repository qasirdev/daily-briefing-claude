"""Card notices that must not outlive the state they describe (spec 014; no database)."""

import uuid
from datetime import UTC, datetime, timedelta

from backend.app.features.approvals.cards import STATUS_MESSAGES, _card
from backend.app.features.approvals.repo import AuditEntry, ExecutionEntry, ProposalView

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def _view(status: str, error_code: str | None = None) -> ProposalView:
    return ProposalView(
        id=uuid.uuid4(),
        run_id=uuid.uuid4(),
        position=0,
        kind="remember",
        args={"line": "x"},
        reason="r",
        sources=[],
        status=status,
        effective_status=status,
        error_code=error_code,
        expires_at=NOW + timedelta(days=1),
        created_at=NOW,
        decided_at=NOW,
    )


def _audit(view: ProposalView) -> AuditEntry:
    done = ExecutionEntry("apply", "executed", None, NOW, NOW - timedelta(hours=1))
    return AuditEntry(view.id, view.kind, view.status, None, NOW, NOW, [done])


def test_commit_unknown_notice_hidden_on_executed_card_with_only_undo() -> None:
    view = _view("executed")
    card = _card(view, _audit(view), NOW, "commit_unknown")
    assert card["can_undo"] and not card["can_retry"]
    assert card["message"] is None


def test_commit_unknown_notice_shown_while_card_offers_retry() -> None:
    view = _view("unknown", "commit_unknown")
    card = _card(view, None, NOW, "commit_unknown")
    assert card["can_retry"]
    assert card["message"] == STATUS_MESSAGES["commit_unknown"]


def test_db_unavailable_notice_still_shown_on_undo_card() -> None:
    view = _view("executed")
    card = _card(view, _audit(view), NOW, "db_unavailable")
    assert card["message"] == STATUS_MESSAGES["db_unavailable"]


def test_memory_io_notice_shown_on_executed_card_with_undo() -> None:
    view = _view("executed")
    card = _card(view, _audit(view), NOW, "memory_io")
    assert card["can_undo"] and not card["can_retry"]
    assert card["message"] == STATUS_MESSAGES["memory_io"]
