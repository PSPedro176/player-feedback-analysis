"""Monitored games — now dynamic, read from the registration in Lakebase.

The UI receives {name, package, icon, accent}. The icon is served from the Volume via
`/api/logo/{package}`. Short cache (TTL) so we don't hit Postgres on every request.
"""
import time
from urllib.parse import quote

from . import lakebase

# Accent palette (decorative only), cycled by registration order.
_ACCENTS = ["#FF4D6D", "#4DD0FF", "#FFB84D", "#7CFF4D", "#B980FF", "#4DFFC3"]

_CACHE: dict = {"ts": 0.0, "games": []}
_TTL_S = 15.0


def _build(rows: list[dict]) -> list[dict]:
    out = []
    for i, r in enumerate(rows):
        pkg = r["package"]
        out.append({
            "name": r["name"],
            "package": pkg,
            "icon": f"/api/logo/{quote(pkg, safe='')}",
            "accent": _ACCENTS[i % len(_ACCENTS)],
        })
    return out


def list_games_meta() -> list[dict]:
    """List of games with metadata for the UI (cached for _TTL_S).

    Resilient: if Lakebase is not yet accessible (fresh deploy,
    table not created), returns [] instead of raising — the UI shows the
    "no monitored games" state. Does not cache the failure (retries on the next request).
    """
    now = time.time()
    if now - _CACHE["ts"] > _TTL_S:
        try:
            _CACHE["games"] = _build(lakebase.list_games())
            _CACHE["ts"] = now
        except Exception as e:  # noqa: BLE001
            print(f"[games] list_games failed (returning empty): {e}")
            return []
    return _CACHE["games"]


def game_names() -> list[str]:
    return [g["name"] for g in list_games_meta()]


def invalidate_cache() -> None:
    _CACHE["ts"] = 0.0
