"""Fixture script: echoes selected environment variables back as its result.

Reads request.json, writes a response whose ``result.output`` is the value of ``ENGINE``
(or ``"<unset>"``) and whose ``result`` also carries ``env`` (the variables named in
``GAVEL_ECHO_VARS``, comma separated, default ``ENGINE``) and the request's
``variant_id``, then exits 0.
"""

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List


def main() -> None:
    request_path: Path = Path("request.json")
    request: Dict[str, Any] = (
        json.loads(request_path.read_text(encoding="utf-8")) if request_path.exists() else {}
    )
    names: List[str] = [
        name for name in os.environ.get("GAVEL_ECHO_VARS", "ENGINE").split(",") if name
    ]
    response: Dict[str, Any] = {
        "status": "ok",
        "result": {
            "output": os.environ.get("ENGINE", "<unset>"),
            "env": {name: os.environ.get(name) for name in names},
            "variant_id": (request.get("metadata") or {}).get("variant_id"),
        },
        "metadata": {},
        "trace_id": request.get("trace_id"),
    }
    Path("response.json").write_text(json.dumps(response), encoding="utf-8")
    sys.exit(0)


if __name__ == "__main__":
    main()
