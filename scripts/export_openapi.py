"""Regenerate the checked-in API contract without touching real run state."""

import json
import tempfile
from pathlib import Path

from local_coder.app import create_app
from local_coder.core.constants import ROOT

with tempfile.TemporaryDirectory() as temporary:
    app = create_app(control=Path(temporary), token="schema-generation-only")
    document = app.openapi()
    target = ROOT / "openapi" / "openapi.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(document, indent=2) + "\n")
    app.state.service.close()
    print(target)
