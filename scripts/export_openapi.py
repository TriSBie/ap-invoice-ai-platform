"""Exports the FastAPI OpenAPI contract without starting a server or touching a database.

The React portal (apps/hitl-react) generates its TypeScript types from this snapshot, and CI
re-exports it to fail the build when the backend contract changes without the frontend:

    python scripts/export_openapi.py apps/hitl-react/openapi.json
"""

import json
import sys
from pathlib import Path

from pydantic import SecretStr

from finance_ai_lab.core.config import Settings
from finance_ai_lab.main import create_app


def main() -> None:
    output = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("openapi.json")
    # The schema does not depend on secrets: placeholder keys plus _env_file=None keep the
    # local .env (real keys, AI gateway) out of the export and make it identical on every machine.
    settings = Settings(
        _env_file=None,
        n8n_api_key=SecretStr("export-placeholder-n8n-key-0000000"),
        portal_api_key=SecretStr("export-placeholder-portal-key-00000"),
        database_url=None,
        ai_provider="local",
    )
    schema = create_app(settings).openapi()
    output.write_text(
        json.dumps(schema, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"OpenAPI {schema['info']['version']} -> {output}")


if __name__ == "__main__":
    main()
