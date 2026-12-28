"""Load selected local settings without executing .env as shell code."""
import os
from pathlib import Path

import uvicorn


def load_settings(path):
    local = {}
    for line in path.read_text().splitlines():
        name, _, value = line.partition("=")
        if name in {"PLATFORM_DB", "ADMIN_API_KEY", "LLM_API_KEY", "LLM_BASE_URL"}:
            local[name] = value.strip().strip("'\"")
    for name in ("PLATFORM_DB", "ADMIN_API_KEY"):
        if local.get(name):
            os.environ.setdefault(name, local[name])
    # Keep the provider URL and credential together to avoid mixing providers.
    if local.get("LLM_API_KEY") and not os.environ.get("LLM_API_KEY"):
        if not local.get("LLM_BASE_URL", "").startswith("https://"):
            raise SystemExit("Set an HTTPS LLM_BASE_URL alongside LLM_API_KEY in .env")
        os.environ["LLM_API_KEY"] = local["LLM_API_KEY"]
        os.environ["LLM_BASE_URL"] = local["LLM_BASE_URL"]
    if not os.environ.get("ADMIN_API_KEY"):
        raise SystemExit("Set ADMIN_API_KEY in .env")


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    os.chdir(root)
    load_settings(root / ".env")
    uvicorn.run("app.main:app", app_dir=str(root), host="127.0.0.1",
                port=8000, access_log=False, proxy_headers=False)
