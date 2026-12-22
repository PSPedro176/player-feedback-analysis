# Databricks notebook source
# MAGIC %md
# MAGIC # Play Store review extraction
# MAGIC
# MAGIC Collects reviews for the **registered** games (read from `games_current`) in all languages via
# MAGIC `google-play-scraper`, paginating with `continuation_token` (200/page, `Sort.NEWEST`).
# MAGIC
# MAGIC **Dedup and filtering AT THE SOURCE:**
# MAGIC - Watermark per game = `last_comment = MAX(at)` in `reviews_raw`.
# MAGIC - **Existing game** → incremental collection: stops when it reaches `at < last_comment`.
# MAGIC - **New game** (no reviews yet) → DATE-based backfill: watermark = `today - backfill_months`,
# MAGIC   with a safety cap on pages (`backfill_max_per_game`). Stops at the date OR the cap.
# MAGIC - Deduplicates by `review_id` (within the run and against the table).
# MAGIC
# MAGIC At the end, signals via the `new_games` taskValue how many games still have no report — the job
# MAGIC uses this to conditionally trigger the weekly report (which also collects the logos).

# COMMAND ----------

# MAGIC %pip install google-play-scraper
# MAGIC %restart_python

# COMMAND ----------

import json
import time
from datetime import datetime, timedelta

from google_play_scraper import reviews, Sort
from pyspark.sql import functions as F
from pyspark.sql.types import (
    StructType, StructField, StringType, IntegerType, TimestampType,
)

# COMMAND ----------

dbutils.widgets.text("catalog", "player_feedback_catalog")
dbutils.widgets.text("schema", "player_feedback")
dbutils.widgets.text("languages", '["pt", "en", "es"]')
dbutils.widgets.text("country", "br")
dbutils.widgets.text("page_count", "200")
dbutils.widgets.text("sleep_ms", "300")
dbutils.widgets.text("backfill_months", "3")
dbutils.widgets.text("backfill_max_per_game", "3000")

catalog = dbutils.widgets.get("catalog")
schema = dbutils.widgets.get("schema")
country = dbutils.widgets.get("country")
page_count = int(dbutils.widgets.get("page_count"))
sleep_s = int(dbutils.widgets.get("sleep_ms")) / 1000.0
backfill_months = int(dbutils.widgets.get("backfill_months"))
backfill_max = int(dbutils.widgets.get("backfill_max_per_game"))

languages = json.loads(dbutils.widgets.get("languages"))

target_table = f"`{catalog}`.`{schema}`.reviews_raw"
games_current = f"`{catalog}`.`{schema}`.games_current"
reports_table = f"`{catalog}`.`{schema}`.weekly_reports"

# Backfill cutoff date for new games (approximates months as 30 days).
backfill_cutoff = datetime.now() - timedelta(days=backfill_months * 30)

# Safety cap on pages per game/language (for new games).
max_pages = max(1, (backfill_max + page_count - 1) // page_count)

# COMMAND ----------

# MAGIC %md ## Registered games (from `games_current`)

# COMMAND ----------

# Source of truth for the games: the registration managed by the App (Lakebase → CDF → games_current).
games = {
    r["game"]: r["package_name"]
    for r in spark.sql(
        f"SELECT game, package_name FROM {games_current} WHERE active"
    ).collect()
}

if not games:
    print("No games registered in games_current. Nothing to collect.")
    dbutils.jobs.taskValues.set(key="new_games", value=0)
    dbutils.notebook.exit("sem jogos")

print(f"Games: {games}")
print(f"Languages: {languages} | country: {country}")
print(f"Backfill (new games): up to {backfill_cutoff.date()} | cap {max_pages} pages/language")

# COMMAND ----------

# MAGIC %md ## Watermark per game — `last_comment = MAX(at)`

# COMMAND ----------

last_comment = {}
existing = spark.sql(
    f"SELECT game, MAX(at) AS last_at FROM {target_table} GROUP BY game"
).collect()
for row in existing:
    if row["last_at"] is not None:
        last_comment[row["game"]] = row["last_at"]

print(f"last_comment per game: {last_comment}")

# COMMAND ----------

# MAGIC %md ## Paginated collection with source-side cutoff

# COMMAND ----------

schema_struct = StructType([
    StructField("review_id", StringType()),
    StructField("game", StringType()),
    StructField("package_name", StringType()),
    StructField("language", StringType()),
    StructField("user_name", StringType()),
    StructField("content", StringType()),
    StructField("score", IntegerType()),
    StructField("thumbs_up_count", IntegerType()),
    StructField("review_created_version", StringType()),
    StructField("at", TimestampType()),
    StructField("reply_content", StringType()),
    StructField("replied_at", TimestampType()),
    StructField("app_version", StringType()),
])


def flush(rows):
    """Writes a batch to Delta (append), deduplicating by review_id against the table."""
    if not rows:
        return 0
    df = (spark.createDataFrame(rows, schema=schema_struct)
          .dropDuplicates(["review_id"]))
    existing_ids = spark.sql(f"SELECT review_id FROM {target_table}")
    df_new = df.join(existing_ids, on="review_id", how="left_anti") \
               .withColumn("_ingested_at", F.current_timestamp())
    n = df_new.count()
    if n > 0:
        (df_new.select(
            "review_id", "game", "package_name", "language", "user_name",
            "content", "score", "thumbs_up_count", "review_created_version",
            "at", "reply_content", "replied_at", "app_version", "_ingested_at",
        ).write.mode("append").saveAsTable(target_table))
    return n


def collect_game_language(game, package_name, lang):
    """Paginates reviews of a game/language, cutting at the watermark and writing per page.

    - New game (not in last_comment): watermark = backfill_cutoff (by date) +
      page cap (safety).
    - Existing game: watermark = last_comment[game] (incremental, no cap).
    """
    game_is_new = game not in last_comment
    watermark = backfill_cutoff if game_is_new else last_comment.get(game)

    token = None
    stop = False
    page = 0
    written = 0

    while not stop:
        result, token = reviews(
            package_name,
            lang=lang,
            country=country,
            sort=Sort.NEWEST,     # essential: default MOST_RELEVANT is truncated
            count=page_count,
            continuation_token=token,
        )
        page += 1
        buffer = []

        for r in result:
            at = r["at"]  # datetime
            # Source-side cutoff: since the sort is NEWEST, once at < watermark is reached
            # everything else is older → we stop. The boundary one (at == watermark)
            # is kept and then removed by the dedup by review_id.
            if watermark is not None and at < watermark:
                stop = True
                break
            buffer.append({
                "review_id": r["reviewId"],
                "game": game,
                "package_name": package_name,
                "language": lang,
                "user_name": r["userName"],
                "content": r["content"],
                "score": r["score"],
                "thumbs_up_count": r["thumbsUpCount"],
                "review_created_version": r["reviewCreatedVersion"],
                "at": at,
                "reply_content": r["replyContent"],
                "replied_at": r["repliedAt"],
                "app_version": r["appVersion"],
            })

        # Incremental checkpoint: writes the buffer after every page.
        written += flush(buffer)

        # Safety cap only for new games (backfill).
        if game_is_new and page >= max_pages:
            stop = True

        if token is None:
            stop = True

        if not stop:
            time.sleep(sleep_s)

    return written

# COMMAND ----------

total_written = 0
for game, package_name in games.items():
    for lang in languages:
        n = collect_game_language(game, package_name, lang)
        print(f"  {game:16s} [{lang}] → {n} reviews written")
        total_written += n

print(f"\nTotal written (post-dedup): {total_written}")

# COMMAND ----------

# MAGIC %md ## Signal new games (without a report) to the job's conditional gate

# COMMAND ----------

# "New game" (to trigger the weekly report) = registered and active, with no
# row in weekly_reports yet. LEFT ANTI JOIN by game.
new_games = spark.sql(f"""
    SELECT count(*) AS n
    FROM {games_current} g
    WHERE g.active
      AND NOT EXISTS (SELECT 1 FROM {reports_table} w WHERE w.game = g.game)
""").collect()[0]["n"]

print(f"Games without a report (new_games): {new_games}")
dbutils.jobs.taskValues.set(key="new_games", value=int(new_games))

# COMMAND ----------

display(spark.sql(
    f"SELECT game, COUNT(*) AS n, MIN(at) AS oldest, MAX(at) AS newest "
    f"FROM {target_table} GROUP BY game ORDER BY game"
))
