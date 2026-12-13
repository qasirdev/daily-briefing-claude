from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from backend.app.features.briefing.schema import Briefing, BriefingItem


def _item(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "text": "Standup at 09:30",
        "label": "observed",
        "sources": [{"kind": "event", "id": "e1"}],
        "priority": 1,
    }
    return {**base, **over}


def test_item_needs_a_source() -> None:
    with pytest.raises(ValidationError):
        BriefingItem.model_validate(_item(sources=[]))


def test_label_values() -> None:
    BriefingItem.model_validate(_item(label="suggested"))
    with pytest.raises(ValidationError):
        BriefingItem.model_validate(_item(label="guess"))


def test_max_items() -> None:
    ok = {"date": date(2026, 12, 14), "items": [_item(text=f"t{i}") for i in range(15)]}
    Briefing.model_validate(ok)
    with pytest.raises(ValidationError):
        Briefing.model_validate({**ok, "items": [_item(text=f"t{i}") for i in range(16)]})
