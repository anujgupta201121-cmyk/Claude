"""YouTube interviews: find videos with the YouTube Data API and read the transcript YouTube already has.

No audio is downloaded. Needs:
    YOUTUBE_API_KEY                      (Google Cloud, YouTube Data API v3)
    pip install youtube-transcript-api

YouTube refuses transcript requests from most cloud servers ("sign in to confirm you're not a bot"),
so run this part from your own computer or another address YouTube accepts.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import urllib.parse
import urllib.request

API = "https://www.googleapis.com/youtube/v3"


def _get(path: str, **params) -> dict:
    params["key"] = os.environ["YOUTUBE_API_KEY"]
    with urllib.request.urlopen(f"{API}/{path}?{urllib.parse.urlencode(params)}", timeout=40) as r:
        return json.loads(r.read())


def iso_duration_minutes(s: str) -> float:
    m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", s or "")
    return (int(m.group(1) or 0) * 60 + int(m.group(2) or 0) + int(m.group(3) or 0) / 60) if m else 0.0


def details(video_ids: list[str]) -> dict[str, dict]:
    out = {}
    for i in range(0, len(video_ids), 50):
        for v in _get("videos", part="snippet,contentDetails", id=",".join(video_ids[i:i + 50])).get("items", []):
            out[v["id"]] = {"id": v["id"], "title": v["snippet"]["title"], "channel": v["snippet"]["channelTitle"],
                            "description": v["snippet"].get("description", "")[:3000],
                            "published": v["snippet"]["publishedAt"][:10],
                            "minutes": iso_duration_minutes(v["contentDetails"]["duration"])}
    return out


def search(query: str, days: int, limit: int = 10) -> list[dict]:
    """Videos for a query published in the last `days` days. Costs 100 API quota units per call."""
    after = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    res = _get("search", part="id", q=query, type="video", order="date", publishedAfter=after, maxResults=limit)
    return list(details([i["id"]["videoId"] for i in res.get("items", [])]).values())


def channel_uploads(channel_id: str, days: int, limit: int = 50) -> list[dict]:
    """Recent uploads of one channel. Costs 2-3 quota units, so prefer this for channels you follow."""
    ch = _get("channels", part="contentDetails", id=channel_id).get("items", [])
    if not ch:
        return []
    pl = ch[0]["contentDetails"]["relatedPlaylists"]["uploads"]
    ids = [i["contentDetails"]["videoId"] for i in
           _get("playlistItems", part="contentDetails", playlistId=pl, maxResults=limit).get("items", [])]
    cutoff = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    return [v for v in details(ids).values() if v["published"] >= cutoff]


def resolve_channel(handle_or_id: str) -> str | None:
    if handle_or_id.startswith("UC") and len(handle_or_id) == 24:
        return handle_or_id
    items = _get("channels", part="id", forHandle=handle_or_id.lstrip("@")).get("items", [])
    return items[0]["id"] if items else None


def transcript(video_id: str) -> list[dict] | None:
    """YouTube's own transcript (manual captions first, else auto-generated), as [{start, text}]."""
    from youtube_transcript_api import YouTubeTranscriptApi
    try:
        api = YouTubeTranscriptApi()
        if hasattr(api, "fetch"):  # youtube-transcript-api 1.x
            return [{"start": round(s.start, 1), "text": s.text} for s in api.fetch(video_id, languages=["en", "en-US", "en-GB"])]
        return [{"start": round(s["start"], 1), "text": s["text"]}
                for s in YouTubeTranscriptApi.get_transcript(video_id, languages=["en", "en-US", "en-GB"])]
    except Exception as exc:
        print(f"[youtube] no transcript for {video_id}: {str(exc)[:160]}")
        return None


def as_paragraphs(segs: list[dict], every: float = 60.0) -> str:
    out, cur, t0 = [], [], 0.0
    for s in segs:
        if cur and s["start"] - t0 >= every:
            out.append(f"[{int(t0) // 3600}:{int(t0) % 3600 // 60:02d}:{int(t0) % 60:02d}] " + " ".join(cur))
            cur = []
        if not cur:
            t0 = s["start"]
        cur.append(s["text"].replace("\n", " "))
    if cur:
        out.append(f"[{int(t0) // 3600}:{int(t0) % 3600 // 60:02d}:{int(t0) % 60:02d}] " + " ".join(cur))
    return "\n\n".join(out)
