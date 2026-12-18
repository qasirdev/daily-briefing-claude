"""Acceptance checks for the idempotency keys in specs/014-approvals.md."""

import hashlib
import uuid

from backend.app.features.approvals.executor import canonical_json, idempotency_key, undo_key


def test_key_is_sha256_of_id_and_canonical_args() -> None:
    proposal_id = uuid.UUID("12345678-1234-5678-1234-567812345678")
    args = {"title": "Café", "priority": 2}
    canonical = '{"priority":2,"title":"Café"}'
    assert canonical_json(args) == canonical
    assert canonical_json({"priority": 2, "title": "Café"}) == canonical  # order-free
    expected = hashlib.sha256(f"{proposal_id}:{canonical}".encode()).hexdigest()
    assert idempotency_key(proposal_id, args) == expected
    assert idempotency_key(uuid.uuid4(), args) != expected


def test_undo_key_differs_from_apply_key() -> None:
    apply_key = idempotency_key(uuid.uuid4(), {"title": "x"})
    assert undo_key(apply_key) == hashlib.sha256(f"undo:{apply_key}".encode()).hexdigest()
    assert undo_key(apply_key) != apply_key
    assert len(undo_key(apply_key)) == 64
