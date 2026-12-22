"""Config and auth. Dual-mode: local profile, service principal in Databricks Apps.

All configs arrive via env injected by the bundle (resources.apps.pf_app.config.env):
resource IDs via the bundle's automatic references.
"""
import os
from functools import lru_cache

from databricks.sdk import WorkspaceClient

# In Databricks Apps the DATABRICKS_APP_NAME env var is injected automatically.
IS_DATABRICKS_APP = bool(os.environ.get("DATABRICKS_APP_NAME"))

# IDs / configs (defaults match the bundle; in production they come from the bindings).
WAREHOUSE_ID = os.environ.get("SQL_WAREHOUSE_ID", "")
INGEST_JOB_ID = os.environ.get("INGEST_JOB_ID", "")
DASHBOARD_ID = os.environ.get("DASHBOARD_ID", "")
CATALOG = os.environ.get("CATALOG", "player_feedback_catalog")
SCHEMA = os.environ.get("SCHEMA", "player_feedback")
GAME_LOGOS_VOLUME = os.environ.get("GAME_LOGOS_VOLUME", "game_logos")

REVIEWS_TABLE = f"{CATALOG}.{SCHEMA}.reviews_enriched"
REPORTS_TABLE = f"{CATALOG}.{SCHEMA}.weekly_reports"
GAMES_CURRENT_TABLE = f"{CATALOG}.{SCHEMA}.games_current"
LOGOS_VOLUME_PATH = f"/Volumes/{CATALOG}/{SCHEMA}/{GAME_LOGOS_VOLUME}"


@lru_cache(maxsize=1)
def get_workspace_client() -> WorkspaceClient:
    """WorkspaceClient authenticated in both modes."""
    if IS_DATABRICKS_APP:
        return WorkspaceClient()
    profile = os.environ.get("DATABRICKS_PROFILE", "TODO-preencher-com-seu-profile-cli")
    return WorkspaceClient(profile=profile)


def get_workspace_host() -> str:
    """Workspace host with an https:// prefix."""
    if IS_DATABRICKS_APP:
        host = os.environ.get("DATABRICKS_HOST", "")
        if host and not host.startswith("http"):
            host = f"https://{host}"
        return host
    return get_workspace_client().config.host


def get_dashboard_id() -> str:
    """AI/BI Dashboard ID, injected by the bundle (${resources.dashboards.pf_dashboard.dashboard_id})."""
    return DASHBOARD_ID


def get_dashboard_embed_url() -> str:
    if not DASHBOARD_ID:
        return ""
    return f"{get_workspace_host()}/embed/dashboardsv3/{DASHBOARD_ID}"
