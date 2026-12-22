# Player Feedback Analysis

Databricks demo that monitors reviews of **any game** on the Google Play Store: it collects the
comments, enriches them with **AI Functions** (7 dimensions + sentiment), generates weekly reports
per game, and serves everything in a **Databricks App** (with an embedded **AI/BI Dashboard + Genie**).
Monitored games are registered **through the App's own interface** — no code edits needed. Everything
is provisioned via **Databricks Asset Bundles (DABs)**.

## 1. Architecture

```mermaid
flowchart TD
    subgraph App["Databricks App (FastAPI + React)"]
      UI["Games tab — add/remove + collect"]
      RPT["Reports / AI-BI tab"]
    end
    UI -->|INSERT / DELETE| LB[("Lakebase Postgres<br/>public.games")]
    LB -->|Lakebase CDF| HIST[["lb_games_history<br/>(Delta, UC)"]]
    HIST --> GC["view games_current"]

    UI -->|collect now| ING
    GC -->|game list| ING["Job pf_ingest_and_enrich<br/>extract → enrich"]
    PS(("Google Play<br/>Store")) -->|google-play-scraper| ING
    ING --> RAW[["reviews_raw (bronze)"]]
    RAW -->|SDP + AI Functions| ENR[["reviews_enriched (silver)"]]
    ING -.->|new game?| WK["Job pf_weekly_report<br/>ai_query → report + logos"]
    ENR --> WK
    WK --> WR[["weekly_reports"]]
    WK --> VOL[("Volume game_logos")]
    ENR --> DASH["AI/BI Dashboard + Genie"]
    WR --> RPT
    ENR --> RPT
    DASH --> RPT
    VOL --> UI
```

- **Game registration**: the App writes to **Lakebase** (Postgres). **Lakebase CDF** materializes the
  changes into the Delta table `lb_games_history`, from which the view `games_current` is derived — the
  source of truth read by the jobs. When you click "collect now", the App waits for CDF to reflect the
  registration and then triggers **one** run of the collection job.
- **Collection + enrichment** (`pf_ingest_and_enrich`): extracts reviews (dedup/filter at the source;
  date backfill for new games), enriches them via SDP and, if there is a new game, triggers the report.
- **Weekly report + logos** (`pf_weekly_report`): `ai_query` generates the per-game summary and downloads
  the logos to the Volume. Runs on the weekly schedule and on demand (new games).
- **App**: per-game reports, embedded AI/BI dashboard + Genie, and the game management screen.

## 2. Repository structure

```
player_feedback/
├── databricks.yml            # bundle + variables + dev target
├── resources/                # segmented by workflow, not by object type
│   ├── pf_compute.yml         # serverless SQL Warehouse (2X-Small)
│   ├── pf_daily.yml           # setup + ingestion/enrichment (job + SDP pipeline)
│   ├── pf_weekly.yml          # weekly report + logo collection
│   └── pf_frontend.yml        # AI/BI Dashboard + App (SP bindings/permissions)
├── src/                      # notebooks (flattened)
│   ├── setup.py               # Lakebase Autoscaling+CDF, schema, volume, tables, view, grants
│   ├── extract_reviews.py     # collection (reads games_current)
│   ├── enrich_reviews.py      # SDP (reviews_raw → reviews_enriched)
│   ├── weekly_report.py       # weekly report
│   ├── extract_logos.py       # logos → Volume
│   └── player_feedback.lvdash.json  # AI/BI Dashboard
└── app/                      # FastAPI (server/) + React/Vite (frontend/)
```

## 3. Deploy

Only one prerequisite: a **catalog** in the workspace (`pf_setup` tries to create `player_feedback_catalog`
on a best-effort basis; if you don't have metastore permissions, create it beforehand or adjust the
`catalog` variable).
`databricks.yml` includes `workspace.host` and `run_as.user_name` as placeholders (`<YOUR_WORKSPACE>`,
`<your.email@company.com>`) — replace them with your own workspace details before deploying.
The serverless warehouse, jobs, pipeline, dashboard, App and the SP permissions (bindings) are included in
the bundle; the **Lakebase Autoscaling** (project/branch/endpoint/database + CDF) is provisioned by `pf_setup`
via `w.postgres` — the Autoscaling tier has no DAB resource and is the only one that supports CDF.

```bash
# -p <profile> = your CLI profile
databricks bundle validate -t dev -p <profile>
databricks bundle deploy   -t dev -p <profile>

databricks bundle run pf_setup -t dev -p <profile>   # schema, volume, tables, Postgres, CDF, view, grants
databricks bundle run pf_app   -t dev -p <profile>   # starts the App
```

Then just open the App → **Games** tab → add one or more games → **Trigger collection now**.

## 4. Adding a game from the App

In the App's **Games** tab:

1. Under **Add games**, enter the **name** and the **Play Store ID** of each game (you can add several at
   once) and click **Save games**.
2. Click **Trigger collection now** — a single run collects the reviews of all registered games. New games
   are backfilled with the last few months and generate the first weekly report.

**What the ID is and how to find it:** it is the app identifier on Google Play (the *package name*), which
appears in the game's page URL, in the `id` parameter:

```
https://play.google.com/store/apps/details?id=com.king.candycrushsaga
                                               └──────────┬─────────┘
                                                    ID (package name)
```

Open the game's page on the Play Store (website or app), copy the value after `id=` and paste it into the
ID field.
