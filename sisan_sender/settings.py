"""Only read installation-specific settings from the operator's private directory."""
import json
import os
from pathlib import Path
import re

HOME = Path(os.getenv("SISAN_HOME", Path.home() / ".sisan-sender")).expanduser().resolve()
DATA = Path(os.getenv("SISAN_DATA", str(HOME / "state"))).expanduser().resolve()
CONFIG = Path(os.getenv("SISAN_CONFIG", str(HOME / "config.json"))).expanduser().resolve()
PROFILE = Path(os.getenv("SISAN_PROFILE", str(HOME / "profile"))).expanduser().resolve()
OPTIONS = json.loads(CONFIG.read_text("utf-8-sig")) if CONFIG.is_file() else {}
TARGETS = OPTIONS.get("targets", {})


def validate(options):
    sheet = options.get("sheet_id", "")
    if sheet.startswith("REPLACE") or not re.fullmatch(r"[A-Za-z0-9_-]{20,120}", sheet):
        raise ValueError("CHECK_SHEET_ID")
    targets = options.get("targets", {})
    ids = set()
    for group, values in targets.items():
        if not group.strip() or not isinstance(values, list) or not values:
            raise ValueError("CHECK_GROUP")
        for gid in values:
            if not re.fullmatch(r"g[0-9]+", gid) or gid in ids:
                raise ValueError("CHECK_GROUP_ID")
            ids.add(gid)
    groups = [r["group"] for r in options.get("routes", [])]
    if not groups or len(set(groups)) != len(groups) or "Test" in groups or set(groups) | {"Test"} != set(targets):
        raise ValueError("CHECK_ROUTES")
    for route in options["routes"]:
        selectors = [k for k in ("district", "max_price") if k in route]
        if len(selectors) + int(route.get("label") == "CTV") != 1:
            raise ValueError("AMBIGUOUS_ROUTE")
        if any(not route[k] for k in selectors):
            raise ValueError("EMPTY_FILTER")


def require_sender():
    if os.getenv("CODESPACES") or os.getenv("CI"):
        raise ValueError("DEVELOPMENT_ONLY")
    validate(OPTIONS)
