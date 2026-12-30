"""Investor-relations site mapping and crawl: finds conference webcast links for every portal ticker."""
from __future__ import annotations

import concurrent.futures as cf
import html
import json
import re
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
WEBCAST_HOSTS = re.compile(
    r"kvgo\.com|knowledgevision\.com|wsw\.com/webcast|veracast\.com|webcasts\.com|edge\.media-server\.com|"
    r"events\.q4inc\.com|app\.webinar\.net|onlinexperiences\.com|gowebcasting\.com|choruscall\.com|"
    r"openbriefing\.com|webcast-eqs\.com|event\.on24\.com|ccwebcast|sidoti|virtualshareholdermeeting|"
    r"/event-details/|/events/detail|/events-and-presentations/events?/[a-z0-9-]*20\d\d", re.I)
EXTERNAL_WEBCAST = re.compile(
    r"kvgo\.com|knowledgevision\.com|wsw\.com/webcast|veracast\.com|webcasts\.com|edge\.media-server\.com|"
    r"events\.q4inc\.com|app\.webinar\.net|onlinexperiences\.com|gowebcasting\.com|choruscall\.com|"
    r"openbriefing\.com|webcast-eqs\.com|event\.on24\.com", re.I)
SKIP_EVENT = re.compile(r"\b(earnings|results|sales release|press release|see details|quarter(ly)?|q[1-4]\b|fy ?20\d\d|annual (general )?meeting|shareholders?.? meeting|agm|dividend)\b", re.I)
EVENT_WORDS = re.compile(r"conference|fireside|summit|symposium|forum|investor day|analyst day|capital markets day|"
                         r"presentation|chat|panel|keynote|teach-?in|roadshow", re.I)


def get(url: str, timeout: int = 20) -> tuple[int, str, str]:
    """Returns (status, final_url, body). Never raises."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,*/*", "Accept-Language": "en-US,en"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.geturl(), r.read(3_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, url, ""
    except Exception:
        return 0, url, ""


def wikidata_websites(tickers: list[str]) -> dict[str, str]:
    """ticker -> official website, from Wikidata (stock exchange listing with that ticker symbol)."""
    out: dict[str, str] = {}
    bases = {t: t.split(".")[0].split(":")[-1].replace("-", ".") if "." in t else t for t in tickers}
    uniq = sorted(set(bases.values()))
    for i in range(0, len(uniq), 150):
        vals = " ".join(json.dumps(t) for t in uniq[i:i + 150])
        q = ("SELECT ?t ?site WHERE { VALUES ?t { %s } ?c p:P414 ?s . ?s pq:P249 ?t . ?c wdt:P856 ?site . }" % vals)
        url = "https://query.wikidata.org/sparql?format=json&query=" + urllib.parse.quote(q)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "transcript-tracker/1.0 (python-urllib)"})
            rows = json.loads(urllib.request.urlopen(req, timeout=90).read())["results"]["bindings"]
        except Exception:
            continue
        for r in rows:
            out.setdefault(r["t"]["value"], r["site"]["value"])
    return {t: out[b] for t, b in bases.items() if b in out}


def find_ir(website: str, name: str) -> str | None:
    """Probe the usual investor-site addresses for a company website."""
    host = urllib.parse.urlparse(website).netloc.lower()
    host = re.sub(r"^www\.", "", host)
    if not host:
        return None
    root = ".".join(host.split(".")[-3:]) if host.count(".") > 1 and len(host.split(".")[-1]) == 2 else ".".join(host.split(".")[-2:])
    cands = [f"https://investors.{root}", f"https://investor.{root}", f"https://ir.{root}",
             f"https://{host}/investors", f"https://www.{root}/investors", f"https://www.{root}/investor-relations",
             f"https://www.{root}/en/investors", f"https://www.{root}/investor"]
    with cf.ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda u: get(u, 12), cands))
    blocked = None
    for (status, final, body), cand in zip(res, cands):
        if status == 200 and re.search(r"investor|shareholder|stock", body[:200_000], re.I):
            return final
        if status in (401, 403, 429) and blocked is None:
            blocked = cand  # exists but refuses plain HTTP: crawl it with the browser
    return blocked


def links_with_context(page_html: str, base: str) -> list[dict]:
    out = []
    for m in re.finditer(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page_html, re.S | re.I):
        href = urllib.parse.urljoin(base, html.unescape(m.group(1)))
        text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", m.group(2)))).strip()
        ctx = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page_html[max(0, m.start() - 500): m.end() + 200]))).strip()
        out.append({"href": href, "text": text[:120], "ctx": ctx[-600:]})
    return out


def event_pages(ir_url: str, page_html: str) -> list[str]:
    host = urllib.parse.urlparse(ir_url).netloc
    urls = []
    for l in links_with_context(page_html, ir_url):
        if urllib.parse.urlparse(l["href"]).netloc == host and re.search(r"event|presentation|webcast|calendar", l["href"] + " " + l["text"], re.I) \
                and not re.search(r"\.(pdf|ics|pptx?)($|\?)", l["href"], re.I):
            urls.append(l["href"].split("#")[0])
    return list(dict.fromkeys(urls))[:4]


def title_from(l: dict) -> str:
    """Best short description of the event a webcast link belongs to."""
    if EVENT_WORDS.search(l["text"]) and len(l["text"]) > 12:
        return l["text"]
    sent = [s.strip() for s in re.split(r"(?<=[a-z0-9)])\s{1,}(?=[A-Z0-9])|\s[|•]\s", l["ctx"]) if EVENT_WORDS.search(s)]
    m = re.findall(r"[^.|•]*?(?:%s)[^.|•]{0,80}" % EVENT_WORDS.pattern, l["ctx"], re.I)
    return (m[-1].strip() if m else (sent[-1] if sent else l["text"]))[-160:]


def crawl_html(ir_url: str, fetcher=get) -> tuple[list[dict], bool]:
    """Returns (webcast links found, ok). ok is False when the site refused or returned nothing."""
    status, final, body = fetcher(ir_url)
    if status != 200 or len(body) < 500:
        return [], False
    pages = [(final, body)]
    for u in event_pages(final, body):
        s, f, b = fetcher(u)
        if s == 200:
            pages.append((f, b))
    found: dict[str, dict] = {}
    for base, body in pages:
        for l in links_with_context(body, base):
            if WEBCAST_HOSTS.search(l["href"]) and l["href"] not in found:
                title = title_from(l)
                blob = title + " " + l["text"]
                if SKIP_EVENT.search(blob) and not EVENT_WORDS.search(title.replace("presentation", "")):
                    continue
                if not EVENT_WORDS.search(l["ctx"]):
                    continue
                found[l["href"]] = {"url": l["href"], "title": title, "ctx": l["ctx"]}
    return list(found.values()), True


def browser_fetcher():
    """A fetcher that renders pages in headless Chromium, for sites that refuse plain HTTP."""
    import os
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    launch = {"headless": True}
    if os.environ.get("LOOKVEST_CHROMIUM"):
        launch["executable_path"] = os.environ["LOOKVEST_CHROMIUM"]
    browser = pw.chromium.launch(**launch)
    ctx = browser.new_context(user_agent=UA)

    def fetch(url: str, timeout: int = 30):
        page = ctx.new_page()
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
            page.wait_for_timeout(3500)
            return (resp.status if resp else 0), page.url, page.content()
        except Exception:
            return 0, url, ""
        finally:
            page.close()

    def close():
        browser.close()
        pw.stop()

    return fetch, close


# ---------------------------------------------------------------- directory build
def wikidata_site_by_name(name: str) -> str | None:
    """Official website of the best Wikidata match for a company name (used when the ticker lookup fails)."""
    try:
        q = urllib.parse.urlencode({"action": "wbsearchentities", "search": name, "language": "en", "format": "json", "limit": 3, "type": "item"})
        req = urllib.request.Request("https://www.wikidata.org/w/api.php?" + q, headers={"User-Agent": "transcript-tracker/1.0 (python-urllib)"})
        hits = json.loads(urllib.request.urlopen(req, timeout=30).read()).get("search", [])
        for h in hits:
            desc = (h.get("description") or "").lower()
            if not re.search(r"compan|corporation|business|retailer|manufactur|bank|brand|chain|firm|enterprise|provider|maker|group|airline|insur|software|platform|operator|producer|developer", desc):
                continue
            q2 = urllib.parse.urlencode({"action": "wbgetclaims", "entity": h["id"], "property": "P856", "format": "json"})
            req = urllib.request.Request("https://www.wikidata.org/w/api.php?" + q2, headers={"User-Agent": "transcript-tracker/1.0 (python-urllib)"})
            claims = json.loads(urllib.request.urlopen(req, timeout=30).read()).get("claims", {}).get("P856", [])
            if claims:
                return claims[0]["mainsnak"]["datavalue"]["value"]
    except Exception:
        return None
    return None


def ir_from_homepage(website: str, body: str | None = None) -> str | None:
    """Follow the 'Investors' link on the company homepage."""
    if body is None:
        status, website, body = get(website, 15)
        if status != 200:
            return None
    best = None
    for l in links_with_context(body, website):
        t = l["text"].lower()
        if re.fullmatch(r"(for )?investors?( relations| information| center| centre| overview)?|ir|shareholders?|investor relations home", t) \
                or re.search(r"//(investors?|ir)\.", l["href"]):
            if not re.search(r"\.(pdf)$|mailto:|linkedin|twitter|facebook", l["href"], re.I):
                if re.search(r"//(investors?|ir)\.", l["href"]):
                    return l["href"]
                best = best or l["href"]
    return best


def directory_row(company: dict, website: str | None) -> dict:
    row = {"ticker": company["ticker"], "name": company["name"], "website": website or "", "ir_url": "", "method": ""}
    if not website:
        website = wikidata_site_by_name(company["name"])
        row["website"] = website or ""
        if not website:
            row["method"] = "no website found"
            return row
    ir = find_ir(website, company["name"])
    if ir:
        row.update(ir_url=ir, method="address probe")
        return row
    ir = ir_from_homepage(website if website.startswith("http") else "https://" + website)
    if ir:
        row.update(ir_url=ir, method="homepage link")
    else:
        row["method"] = "investor site not found"
    return row


# ---------------------------------------------------------------- browser crawl of the directory
MONTHS3 = "jan feb mar apr may jun jul aug sep oct nov dec".split()
DATE_ANY = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d\d)|\b(\d{1,2})/(\d{1,2})/(20\d\d)|\b(20\d\d)-(\d\d)-(\d\d)", re.I)
GRAB = """() => Array.from(document.querySelectorAll('a[href]')).map(a => {
    let n = a, t = '';
    for (let i = 0; i < 6 && n; i++) { t = (n.innerText || '').trim(); if (t.length > 70) break; n = n.parentElement; }
    const h = typeof a.href === 'string' ? a.href : ((a.href && a.href.baseVal) || '');
    return {href: h, text: (a.innerText || '').trim().slice(0, 120), ctx: t.slice(0, 500)};
})"""


def parse_event_date(text: str):
    import datetime as dt
    m = DATE_ANY.search(text)
    if not m:
        return None
    try:
        if m.group(1):
            return dt.date(int(m.group(3)), MONTHS3.index(m.group(1).lower()[:3]) + 1, int(m.group(2)))
        if m.group(4):
            return dt.date(int(m.group(6)), int(m.group(4)), int(m.group(5)))
        return dt.date(int(m.group(7)), int(m.group(8)), int(m.group(9)))
    except ValueError:
        return None


def events_from_links(links: list[dict]) -> list[dict]:
    """Webcast links for conferences / investor days / fireside chats, with a title and date from the page."""
    out: dict[str, dict] = {}
    for l in links:
        href = l["href"]
        if not WEBCAST_HOSTS.search(href) or href in out or "{{" in href:
            continue
        ctx = re.sub(r"[ \t]+", " ", l["ctx"])
        lines = [x.strip() for x in ctx.splitlines() if x.strip()]
        title = next((x for x in lines if EVENT_WORDS.search(x) and len(x) > 12), "")
        if not title:
            if EVENT_WORDS.search(l["text"]) or EVENT_WORDS.search(urllib.parse.unquote(href)):
                title = l["text"] or urllib.parse.unquote(href.rstrip("/").split("/")[-1]).replace("-", " ")
            else:
                continue
        title = " ".join(title.split())
        if len(title) < 15 or re.fullmatch(r"(news)?\s*events?( (&|and) presentations?)?|webcasts?|presentations?", title.strip(), re.I):
            continue  # navigation link, not an event
        kind = "conference"
        if SKIP_EVENT.search(title) and not re.search(r"conference(?! call)|fireside|summit|forum|symposium|investor day|analyst day|capital markets day", title, re.I):
            if re.search(r"earnings|results|quarter", title, re.I) and re.search(r"call|webcast|conference", title + " " + l["text"], re.I):
                kind = "earnings"
            else:
                continue  # shareholder meetings, sales and press releases
        d = parse_event_date(ctx)
        out[href] = {"url": href, "title": title[:200], "date": d.isoformat() if d else None, "kind": kind}
    return list(out.values())


async def _crawl_one(ctx, row: dict, sem) -> dict:
    res = {"ticker": row["ticker"], "ok": False, "events": []}
    async with sem:
        page = await ctx.new_page()
        try:
            links, todo, seen = [], [row["ir_url"]], set()
            host = None
            while todo and len(seen) < 3:
                url = todo.pop(0)
                if url in seen:
                    continue
                seen.add(url)
                try:
                    resp = await page.goto(url, wait_until="domcontentloaded", timeout=35_000)
                    await page.wait_for_timeout(3_500)
                    got = await page.evaluate(GRAB)
                except Exception:
                    continue
                if resp and resp.status < 400:
                    res["ok"] = True
                host = host or urllib.parse.urlparse(page.url).netloc
                links += got
                if len(seen) == 1:
                    nxt = [l["href"].split("#")[0] for l in got
                           if urllib.parse.urlparse(l["href"]).netloc == host
                           and re.search(r"^(events?|events? (&|and) presentations?|events calendar|past events|webcasts?( (&|and) presentations?)?|news (&|and) events)$", l["text"], re.I)]
                    todo += list(dict.fromkeys(nxt))[:2]
            res["events"] = events_from_links([l for l in links if isinstance(l.get("href"), str) and l["href"]])
        except Exception as exc:  # one bad site must never stop the crawl
            res["error"] = str(exc)[:200]
        finally:
            await page.close()
    return res


async def _crawl_all(rows: list[dict], concurrency: int, progress=None) -> list[dict]:
    import asyncio
    import os
    from playwright.async_api import async_playwright
    out = []
    async with async_playwright() as pw:
        launch = {"headless": True}
        if os.environ.get("LOOKVEST_CHROMIUM"):
            launch["executable_path"] = os.environ["LOOKVEST_CHROMIUM"]
        browser = await pw.chromium.launch(**launch)
        ctx = await browser.new_context(user_agent=UA)
        await ctx.route(re.compile(r"\.(png|jpe?g|gif|webp|svg|woff2?|ttf|mp4|ico)(\?|$)", re.I), lambda r: r.abort())
        sem = asyncio.Semaphore(concurrency)
        tasks = [asyncio.create_task(_crawl_one(ctx, r, sem)) for r in rows]
        for i, t in enumerate(asyncio.as_completed(tasks), 1):
            out.append(await t)
            if progress and i % 50 == 0:
                progress(i, len(rows))
        await browser.close()
    return out


def crawl_directory(rows: list[dict], concurrency: int = 6, progress=None) -> list[dict]:
    import asyncio
    return asyncio.run(_crawl_all([r for r in rows if r.get("ir_url")], concurrency, progress))
