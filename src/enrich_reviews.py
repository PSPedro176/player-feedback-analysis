# ---------------------------------------------------------------------------
# SDP — Review enrichment with AI functions
#
# Streaming table reading the append-only bronze layer (reviews_raw) and classifying each
# comment into 7 dimensions + sentiment. Being streaming, it only processes new rows:
# each review is enriched exactly once (AI functions are expensive).
#
# The dimensions are classified in ONE ai_query call with structured output
# (responseFormat json_schema) — cheaper than 7 separate ai_classify calls.
# Sentiment uses ai_analyze_sentiment (a dedicated built-in function).
# ---------------------------------------------------------------------------
import dlt
from pyspark.sql import functions as F

CATALOG = spark.conf.get("pf.catalog")
SCHEMA = spark.conf.get("pf.schema")
AI_MODEL = "databricks-meta-llama-3-3-70b-instruct"

SOURCE = f"`{CATALOG}`.`{SCHEMA}`.reviews_raw"

DIMENSIONS = [
    "bug_report", "pricing", "game_balance",
    "opinion", "community", "toxicity", "visuals",
]

# JSON schema enforced on the LLM response: one boolean per dimension.
_props = ",".join(f'\\"{d}\\":{{\\"type\\":\\"boolean\\"}}' for d in DIMENSIONS)
_RESPONSE_FORMAT = (
    '{\\"type\\":\\"json_schema\\",\\"json_schema\\":{\\"name\\":\\"dims\\",'
    '\\"strict\\":true,\\"schema\\":{\\"type\\":\\"object\\",\\"properties\\":{'
    + _props +
    '},\\"required\\":[' + ",".join(f'\\"{d}\\"' for d in DIMENSIONS) + ']}}}'
)

_PROMPT = (
    "You are analyzing a mobile game review. Decide, for each dimension, whether "
    "the review is about it (true/false). Dimensions: "
    "bug_report (crashes, errors, technical issues), "
    "pricing (cost, in-app purchases, refunds, value for money), "
    "game_balance (difficulty, fairness, matchmaking, pay-to-win), "
    "opinion (general like/dislike without specifics), "
    "community (players, chat, teams, social features), "
    "toxicity (offensive, abusive or hateful language), "
    "visuals (graphics, art, UI, animations). Review: "
)


@dlt.table(
    name=f"{CATALOG}.{SCHEMA}.reviews_enriched",
    comment=(
        "Reviews enriched with AI functions: 7 boolean dimensions + "
        "sentiment. Incremental streaming table (one inference per review)."
    ),
    table_properties={"quality": "silver"},
)
def reviews_enriched():
    src = spark.readStream.table(SOURCE)

    # Only classifies reviews with text. Reviews without content pass through with null flags.
    has_text = F.col("content").isNotNull() & (F.length(F.trim(F.col("content"))) > 0)

    # ai_query with structured output → JSON STRING; we parse it into a struct.
    dims_json = F.expr(
        f"ai_query('{AI_MODEL}', concat('{_PROMPT}', content), "
        f"responseFormat => '{_RESPONSE_FORMAT}')"
    )

    dims_schema = "struct<" + ",".join(f"{d}:boolean" for d in DIMENSIONS) + ">"

    enriched = (
        src
        .withColumn(
            "_dims_json",
            F.when(has_text, dims_json).otherwise(F.lit(None)),
        )
        .withColumn("_dims", F.from_json(F.col("_dims_json"), dims_schema))
        .withColumn(
            "sentiment",
            F.when(has_text, F.expr("ai_analyze_sentiment(content)")).otherwise(F.lit(None)),
        )
    )

    # Expands the dimensions struct into top-level boolean columns.
    for d in DIMENSIONS:
        enriched = enriched.withColumn(d, F.col(f"_dims.{d}"))

    return (
        enriched
        .withColumn("_enriched_at", F.current_timestamp())
        .drop("_dims_json", "_dims")
    )
