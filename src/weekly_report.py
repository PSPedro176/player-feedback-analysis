# Databricks notebook source
# MAGIC %md
# MAGIC # Weekly report per game
# MAGIC
# MAGIC For each game, a random sample of ~700 comments from the last 7 days is taken and
# MAGIC a consolidated text report (20-30 lines) is generated via `ai_query`.
# MAGIC
# MAGIC - `grade` (green/yellow/red) is computed **deterministically** from
# MAGIC   aggregates (average score + bug rate + toxicity), not by the LLM.
# MAGIC - Output goes to `weekly_reports`.

# COMMAND ----------

dbutils.widgets.text("catalog", "player_feedback_catalog")
dbutils.widgets.text("schema", "player_feedback")
dbutils.widgets.text("ai_model", "databricks-meta-llama-3-3-70b-instruct")
dbutils.widgets.text("sample_size", "700")
dbutils.widgets.text("report_window_days", "7")

catalog = dbutils.widgets.get("catalog")
schema = dbutils.widgets.get("schema")
ai_model = dbutils.widgets.get("ai_model")
sample_size = int(dbutils.widgets.get("sample_size"))
window_days = int(dbutils.widgets.get("report_window_days"))

enriched = f"`{catalog}`.`{schema}`.reviews_enriched"
reports = f"`{catalog}`.`{schema}`.weekly_reports"

# COMMAND ----------

from pyspark.sql import functions as F
from datetime import date, timedelta

# Monday of the current week (ISO) as the report key.
today = date.today()
report_week = today - timedelta(days=today.weekday())
print(f"report_week = {report_week} | window = last {window_days} days")

# COMMAND ----------

# MAGIC %md ## Deterministic aggregates per game (7-day window)

# COMMAND ----------

agg = spark.sql(f"""
    WITH win AS (
        SELECT *
        FROM {enriched}
        WHERE at >= current_timestamp() - INTERVAL {window_days} DAYS
          AND content IS NOT NULL
    )
    SELECT
        game,
        COUNT(*)                                         AS n_reviews,
        AVG(score)                                       AS avg_score,
        DATE(MIN(at))                                    AS window_start,
        DATE(MAX(at))                                    AS window_end,
        AVG(CASE WHEN bug_report THEN 1.0 ELSE 0.0 END)  AS bug_rate,
        AVG(CASE WHEN toxicity  THEN 1.0 ELSE 0.0 END)   AS tox_rate,
        AVG(CASE WHEN lower(sentiment) = 'negative' THEN 1.0 ELSE 0.0 END) AS neg_rate
    FROM win
    GROUP BY game
""")
display(agg)

# COMMAND ----------

def grade_of(avg_score, bug_rate, neg_rate):
    """Deterministic grading rule (does not use the LLM)."""
    if avg_score is None:
        return "yellow"
    if avg_score >= 4.0 and bug_rate < 0.15 and neg_rate < 0.30:
        return "green"
    if avg_score < 3.0 or bug_rate >= 0.35 or neg_rate >= 0.55:
        return "red"
    return "yellow"

# COMMAND ----------

# MAGIC %md ## Sample + text report generation per game

# COMMAND ----------

agg_rows = {r["game"]: r for r in agg.collect()}
out_rows = []

for game, a in agg_rows.items():
    # Random sample of up to `sample_size` comments from the window.
    sample = spark.sql(f"""
        SELECT content, score, sentiment,
               bug_report, pricing, game_balance, opinion,
               community, toxicity, visuals
        FROM {enriched}
        WHERE game = '{game}'
          AND at >= current_timestamp() - INTERVAL {window_days} DAYS
          AND content IS NOT NULL
        ORDER BY rand()
        LIMIT {sample_size}
    """)

    # Concatenates the sampled comments into a single blob for the prompt.
    blob = "\n".join(
        f"- ({r['score']}/5, {r['sentiment']}) {r['content']}"
        for r in sample.collect()
    )

    period = f"{a['window_start']} to {a['window_end']}"
    prompt = (
        f"You are a product analyst at a mobile game studio. Below is a random sample "
        f"of player reviews for the game '{game}' collected in the last {window_days} "
        f"days (period covered: {period}). "
        f"Write a consolidated report in Brazilian Portuguese, between 20 and 30 lines, "
        f"covering: overall sentiment, top reported bugs, pricing/monetization feedback, "
        f"game balance and matchmaking, community/social remarks, toxicity signals, and "
        f"visuals. Start by stating the period covered ({period}) and the number of "
        f"reviews analyzed ({int(a['n_reviews'])}). "
        f"End with a section titled 'Principais tópicos da semana' containing 2 to 4 "
        f"bullet points with the most relevant themes that actually stood out in this "
        f"week's reviews. Only include a bullet if there is a real recurring signal — "
        f"if nothing notable stood out, write a single line saying the week was stable "
        f"without notable topics. Do NOT invent topics and do NOT give recommendations. "
        f"Be specific and cite recurring themes. Reviews:\n{blob}"
    )
    # Escape single quotes to embed in the SQL.
    prompt_sql = prompt.replace("'", "''")

    report_text = spark.sql(
        f"SELECT ai_query('{ai_model}', '{prompt_sql}') AS r"
    ).collect()[0]["r"]

    grade = grade_of(a["avg_score"], a["bug_rate"], a["neg_rate"])

    out_rows.append({
        "report_week": report_week,
        "game": game,
        "grade": grade,
        "report": report_text,
        "window_start": a["window_start"],
        "window_end": a["window_end"],
        "n_reviews": int(a["n_reviews"]),
        "avg_score": float(a["avg_score"]) if a["avg_score"] is not None else None,
    })
    print(f"  {game:14s} → grade={grade} | n={a['n_reviews']} "
          f"| {a['window_start']}→{a['window_end']}")

# COMMAND ----------

# MAGIC %md ## Write to weekly_reports (idempotent by report_week+game)

# COMMAND ----------

if not out_rows:
    print("No game with reviews in the window. Nothing to write.")
    dbutils.notebook.exit("sem dados")

from pyspark.sql.types import (
    StructType, StructField, DateType, StringType, IntegerType, DoubleType,
)

out_schema = StructType([
    StructField("report_week", DateType()),
    StructField("game", StringType()),
    StructField("grade", StringType()),
    StructField("report", StringType()),
    StructField("window_start", DateType()),
    StructField("window_end", DateType()),
    StructField("n_reviews", IntegerType()),
    StructField("avg_score", DoubleType()),
])

df = (spark.createDataFrame(out_rows, schema=out_schema)
      .withColumn("_generated_at", F.current_timestamp()))
df.createOrReplaceTempView("new_reports")

# MERGE: re-running in the same week replaces the game's report.
spark.sql(f"""
    MERGE INTO {reports} AS t
    USING new_reports AS s
    ON t.report_week = s.report_week AND t.game = s.game
    WHEN MATCHED THEN UPDATE SET *
    WHEN NOT MATCHED THEN INSERT *
""")

print(f"Wrote {len(out_rows)} reports for the week {report_week}.")
display(spark.sql(
    f"SELECT report_week, game, grade, window_start, window_end, n_reviews, avg_score "
    f"FROM {reports} WHERE report_week = '{report_week}' ORDER BY game"
))
