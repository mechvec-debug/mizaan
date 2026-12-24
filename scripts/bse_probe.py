"""Find out what BSE accepts.   python scripts/bse_probe.py [BSE_CODE]      (default 532540 = TCS)
BSE answers some requests with HTTP 403 (refused). This tries several ways of asking - the way the program asks, with the cookies a browser
has, with fuller browser headers, and the other announcements endpoint - and prints status, content type and the first characters of each
answer. Read-only. Paste the WHOLE output to your assistant: it decides the fix."""
import sys
from datetime import datetime, timedelta

import requests

code = sys.argv[1] if len(sys.argv) > 1 else "532540"
today = datetime.now()
PARAMS = {"pageno": 1, "strCat": "-1", "subcategory": "-1", "strPrevDate": (today - timedelta(days=365)).strftime("%Y%m%d"),
          "strScrip": code, "strSearch": "P", "strToDate": today.strftime("%Y%m%d"), "strType": "C"}
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
BASE = {"User-Agent": UA, "Referer": "https://www.bseindia.com/corporates/ann.html", "Origin": "https://www.bseindia.com",
        "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9"}
BROWSER = {**BASE, "Sec-Fetch-Dest": "empty", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Site": "same-site", "Cache-Control": "no-cache",
           "Pragma": "no-cache", "Connection": "keep-alive", "sec-ch-ua": '"Chromium";v="124", "Not-A.Brand";v="99"', "sec-ch-ua-mobile": "?0",
           "sec-ch-ua-platform": '"Windows"'}
URL1 = "https://api.bseindia.com/BseIndiaAPI/api/AnnGetData/w"
URL2 = "https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w"


def show(label, res):
    head = " ".join((res.text or "")[:90].split())
    print(f"\n[{label}]\n  HTTP {res.status_code} | {res.headers.get('Content-Type', '?')} | {len(res.content)} bytes\n  starts: {head!r}")
    try:
        data = res.json()
    except ValueError:
        return
    if isinstance(data, str):
        import json
        try:
            data = json.loads(data)
        except ValueError:
            return
    rows = (data.get("Table") or data.get("Table1") or []) if isinstance(data, dict) else []
    if rows:
        print(f"  LISTING OK: {len(rows)} rows; fields: {sorted(rows[0])[:12]} ...")
        for r in rows[:3]:
            print(f"    {r.get('NEWS_DT') or r.get('DissemDT')} | {r.get('ATTACHMENTNAME')} | {str(r.get('NEWSSUB'))[:60]}")


def attempt(label, url, headers, warm=False, **kw):
    s = requests.Session()
    try:
        if warm:
            w = s.get("https://www.bseindia.com/", headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml"}, timeout=25)
            print(f"\n(home page visited first: HTTP {w.status_code}, {len(s.cookies)} cookies)")
        show(label, s.get(url, params=PARAMS, headers=headers, timeout=25, **kw))
    except requests.RequestException as exc:
        print(f"\n[{label}]\n  FAILED: {type(exc).__name__}: {exc}")


print(f"BSE code {code}, python-requests {requests.__version__}")
attempt("A. exactly as the program asked before", URL1, BASE)
attempt("B. after visiting the BSE home page (cookies)", URL1, BASE, warm=True)
attempt("C. fuller browser headers + cookies", URL1, BROWSER, warm=True)
attempt("D. the other announcements endpoint + browser headers + cookies", URL2, BROWSER, warm=True)
attempt("E. library defaults (no custom headers)", URL1, {})
