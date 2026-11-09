"""Write the /api/v1 OpenAPI document generated from the code to docs/openapi-v1.json.

    python -m scripts.export_openapi           # regenerate
    python -m scripts.export_openapi --check   # exit 1 if the committed file is stale (used in CI)

The SDK in the devforgeict repo is typed from this file, so regenerate it whenever /api/v1 changes.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "docs" / "openapi-v1.json"


def generate() -> str:
    os.environ["CORTEXMODS_SKIP_DOTENV"] = "1"
    os.environ["CORTEXMODS_DATA_DIR"] = tempfile.mkdtemp(prefix="openapi-export-")
    from shelf.llm import FakeLLM, SpendLedger
    from web.main import create_app
    data = Path(os.environ["CORTEXMODS_DATA_DIR"])
    app = create_app(llm_factory=lambda: FakeLLM([]), budget=SpendLedger(data / "spend.db", daily_limit_usd=1),
                     background_jobs=False, alert_background=False)
    return json.dumps(app.state.v1_app.openapi(), indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    text = generate()
    if "--check" in sys.argv:
        if not OUT.exists() or OUT.read_text() != text:
            print("docs/openapi-v1.json is stale; run: python -m scripts.export_openapi")
            sys.exit(1)
        print("docs/openapi-v1.json is up to date")
    else:
        OUT.write_text(text)
        print(f"wrote {OUT.relative_to(OUT.parent.parent)} ({len(text)} bytes)")
