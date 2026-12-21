"""Replay the committed demo recording through one `FakeLlm` per role (spec 019, design §11.1).

The same mechanism as the evals' offline replay: no network, zero cost. The recording is
written for `seed.FIXTURE_DATE`; `today` moves that date to the demo's today.
"""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from backend.app.features.demo.seed import FIXTURE_DATE
from backend.app.features.evals.runner import OFFLINE_MODEL, ROLES, RoleLlms, parse_recording
from backend.app.features.llm.fake import FakeLlm

DEMO_RECORDING = Path(__file__).parent / "recordings" / "today.json"


def role_llms(path: Path, *, today: date | None = None) -> RoleLlms:
    """One `FakeLlm` per role from `path`; a role with no reply raises when it is called."""
    raw = path.read_text(encoding="utf-8")
    if today is not None:
        raw = raw.replace(FIXTURE_DATE.isoformat(), today.isoformat())
    entries = parse_recording(json.loads(raw))
    fakes = {
        role: FakeLlm(
            [reply for r, reply in entries if r == role], model=OFFLINE_MODEL, cost=Decimal("0")
        )
        for role in ROLES
    }
    return RoleLlms(fakes["briefing"], fakes["classifier"], fakes["judge"])
