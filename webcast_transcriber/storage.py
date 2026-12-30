"""Where finished transcripts are stored: S3 and/or a Databricks Unity Catalog volume.

Configure with environment variables; either, both or neither may be set.

  S3:          LOOKVEST_S3_BUCKET   (and optionally LOOKVEST_S3_PREFIX, default "transcripts")
               credentials from the usual AWS variables / profile (boto3)
  Databricks:  DATABRICKS_HOST      e.g. https://dbc-1234.cloud.databricks.com
               DATABRICKS_TOKEN     personal access token
               LOOKVEST_DBX_VOLUME  e.g. /Volumes/main/lookvest/transcripts

Each transcript is written as one JSON file:  {source_type}/{YYYY}/{MM}/{ticker}-{date}-{id}.json
(one object per file, with the full text), which Databricks Auto Loader or Snowflake COPY INTO reads directly.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.request


def configured() -> list[str]:
    out = []
    if os.environ.get("LOOKVEST_S3_BUCKET"):
        out.append("s3")
    if os.environ.get("DATABRICKS_HOST") and os.environ.get("DATABRICKS_TOKEN") and os.environ.get("LOOKVEST_DBX_VOLUME"):
        out.append("databricks")
    return out


def key_for(row: dict) -> str:
    date = (row.get("event_date") or row.get("transcribed_utc") or "0000-00-00")[:10]
    uid = hashlib.sha1((row.get("page_url") or "").encode()).hexdigest()[:10]
    ticker = re.sub(r"[^A-Za-z0-9.-]", "_", row.get("ticker") or "NA")
    return f"{row.get('source_type') or 'other'}/{date[:4]}/{date[5:7]}/{ticker}-{date}-{uid}.json"


def put(row: dict) -> list[str]:
    """Write one transcript record everywhere that is configured. Returns the locations written."""
    body = json.dumps(row, ensure_ascii=False).encode("utf-8")
    key = key_for(row)
    done = []
    if "s3" in configured():
        import boto3
        prefix = os.environ.get("LOOKVEST_S3_PREFIX", "transcripts").strip("/")
        bucket = os.environ["LOOKVEST_S3_BUCKET"]
        boto3.client("s3").put_object(Bucket=bucket, Key=f"{prefix}/{key}", Body=body, ContentType="application/json")
        done.append(f"s3://{bucket}/{prefix}/{key}")
    if "databricks" in configured():
        host = os.environ["DATABRICKS_HOST"].rstrip("/")
        if not host.startswith("http"):
            host = "https://" + host
        path = os.environ["LOOKVEST_DBX_VOLUME"].rstrip("/") + "/" + key
        req = urllib.request.Request(f"{host}/api/2.0/fs/files{path}?overwrite=true", data=body, method="PUT",
                                     headers={"Authorization": f"Bearer {os.environ['DATABRICKS_TOKEN']}",
                                              "Content-Type": "application/octet-stream"})
        urllib.request.urlopen(req, timeout=120).read()
        done.append(f"dbfs:{path}")
    return done
