"""Where results land: local Parquet/CSV always; Snowflake or Databricks when asked."""
from __future__ import annotations

import logging
import os
from pathlib import Path

import pandas as pd

log = logging.getLogger("lookvest.storage")
PREFIX = "LOOKVEST_DEMAND_"


def save_local(tables: dict[str, pd.DataFrame], data_dir: Path, run_ts: pd.Timestamp) -> Path:
    """data/runs/<timestamp>/ keeps history (Parquet); data/latest/ is the newest run as CSV."""
    run_dir = data_dir / "runs" / run_ts.strftime("%Y%m%dT%H%M%SZ")
    latest = data_dir / "latest"
    run_dir.mkdir(parents=True, exist_ok=True)
    latest.mkdir(parents=True, exist_ok=True)
    for name, df in tables.items():
        df = df.assign(run_ts=run_ts)
        df.to_parquet(run_dir / f"{name}.parquet", index=False)
        df.to_csv(latest / f"{name}.csv", index=False)
    return run_dir


def to_snowflake(tables: dict[str, pd.DataFrame], run_ts: pd.Timestamp) -> list[str]:
    """Append each table to LOOKVEST_DEMAND_<NAME>. Reads SNOWFLAKE_ACCOUNT / USER / PASSWORD (or
    SNOWFLAKE_AUTHENTICATOR) / WAREHOUSE / DATABASE / SCHEMA / ROLE from the environment."""
    import snowflake.connector
    from snowflake.connector.pandas_tools import write_pandas

    keys = ("account", "user", "password", "authenticator", "warehouse", "database", "schema", "role")
    conn = snowflake.connector.connect(**{k: os.environ[f"SNOWFLAKE_{k.upper()}"] for k in keys
                                          if os.getenv(f"SNOWFLAKE_{k.upper()}")})
    written = []
    try:
        for name, df in tables.items():
            if df.empty:
                continue
            df = df.assign(run_ts=run_ts.tz_localize(None))
            df.columns = [c.upper() for c in df.columns]
            table = f"{PREFIX}{name.upper()}"
            write_pandas(conn, df, table, auto_create_table=True, use_logical_type=True)
            written.append(table)
    finally:
        conn.close()
    return written


def to_delta(spark, tables: dict[str, pd.DataFrame], run_ts: pd.Timestamp, schema: str = "lookvest") -> list[str]:
    """Databricks: append each table to <schema>.demand_<name> as Delta. Pass the notebook's `spark`."""
    spark.sql(f"CREATE SCHEMA IF NOT EXISTS {schema}")
    written = []
    for name, df in tables.items():
        if df.empty:
            continue
        table = f"{schema}.demand_{name}"
        (spark.createDataFrame(df.assign(run_ts=run_ts.tz_localize(None)))
         .write.format("delta").mode("append").option("mergeSchema", "true").saveAsTable(table))
        written.append(table)
    return written
