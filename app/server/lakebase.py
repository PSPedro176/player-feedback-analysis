"""Access to Lakebase (Postgres) — registration of monitored games (OLTP).

The App writes/removes games here; Lakebase CDF materializes the changes into a
Delta table in UC (`lb_games_history`), from which the `games_current` view that the jobs read is derived.

The connection uses the App's service principal (permission granted by the `database` binding
in app.yaml): instance host + short-lived OAuth token generated via the SDK.
"""
import os
from functools import lru_cache

import psycopg2

from .config import get_workspace_client

# Lakebase Autoscaling — the registration lives here (CDF requires this tier). Branch and database are the
# ones auto-created by the project; the endpoint has an auto-generated id and is discovered via list_endpoints.
LAKEBASE_PROJECT = os.environ.get("LAKEBASE_PROJECT", "pf-games")
LAKEBASE_BRANCH = os.environ.get("LAKEBASE_BRANCH", "production")
LAKEBASE_DATABASE = os.environ.get("LAKEBASE_DATABASE", "databricks_postgres")

_BRANCH_PATH = f"projects/{LAKEBASE_PROJECT}/branches/{LAKEBASE_BRANCH}"


@lru_cache(maxsize=1)
def _endpoint_path() -> str:
    from databricks.sdk.service import postgres as pg

    w = get_workspace_client()
    eps = list(w.postgres.list_endpoints(parent=_BRANCH_PATH))
    rw = [e for e in eps
          if e.spec and e.spec.endpoint_type == pg.EndpointType.ENDPOINT_TYPE_READ_WRITE]
    return (rw or eps)[0].name


@lru_cache(maxsize=1)
def _host() -> str:
    w = get_workspace_client()
    return w.postgres.get_endpoint(name=_endpoint_path()).status.hosts.host


def _connect():
    """New psycopg2 connection to the Autoscaling endpoint (OAuth token is short-lived — reconnects per operation).

    The App connects with the service principal's identity (Postgres role created in pf_setup)
    and an OAuth token generated for the discovered endpoint.
    """
    w = get_workspace_client()
    token = w.postgres.generate_database_credential(endpoint=_endpoint_path()).token
    user = w.current_user.me().user_name
    conn = psycopg2.connect(
        host=_host(), port=5432, dbname=LAKEBASE_DATABASE,
        user=user, password=token, sslmode="require",
    )
    conn.autocommit = True
    return conn


def ensure_games_table() -> None:
    """Creates the registration table if it does not exist yet (idempotent). Called at startup."""
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS public.games (
                package_name text PRIMARY KEY,
                game         text NOT NULL,
                active       boolean NOT NULL DEFAULT true,
                added_at     timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        # REPLICA IDENTITY can only be changed by the table's owner. If the table was
        # created by pf_setup (another role), we ignore it — setup has already handled it.
        try:
            cur.execute("ALTER TABLE public.games REPLICA IDENTITY FULL")
        except Exception as e:  # noqa: BLE001
            print(f"[lakebase] ALTER REPLICA IDENTITY ignored (not the owner): {e}")


def list_games() -> list[dict]:
    """Registered active games (immediate source for the UI — no CDF lag)."""
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT game, package_name FROM public.games WHERE active ORDER BY game"
        )
        return [{"name": g, "package": p} for g, p in cur.fetchall()]


def add_games(items: list[dict]) -> int:
    """Inserts/reactivates several games at once. `items` = [{name, package}, ...]."""
    rows = [
        (i["package"].strip(), i["name"].strip())
        for i in items
        if i.get("package", "").strip() and i.get("name", "").strip()
    ]
    if not rows:
        return 0
    with _connect() as conn, conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO public.games (package_name, game, active)
            VALUES (%s, %s, true)
            ON CONFLICT (package_name)
            DO UPDATE SET game = EXCLUDED.game, active = true
            """,
            rows,
        )
    return len(rows)


def remove_game(package: str) -> None:
    """Removes a game from the registration (hard delete → CDF propagates the removal)."""
    with _connect() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM public.games WHERE package_name = %s", (package,))
