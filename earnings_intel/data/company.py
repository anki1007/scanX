"""
Company search + rich fundamentals from Screener (the Fundamental Screener tab).

  search(q)            -> [{name, code, url}]   (Screener search API; name OR BSE code)
  fundamentals(code)   -> overview, growth, quarters, pros/cons, full statements
                          (P&L / balance sheet / cash flow / ratios), shareholding,
                          and AUTOMATIC analysis: trends, cyclical, growth-vs-price,
                          money flow, and an auto two-stage DCF / reverse-DCF.

Uses the cached Screener session. Read-only.
"""
from __future__ import annotations

import logging
import re
import urllib.parse
from typing import Optional

from .orders import _UA, _SCREENER
from . import analytics as A

try:
    import requests
    from bs4 import BeautifulSoup
except ImportError:  # pragma: no cover
    requests = None
    BeautifulSoup = None

log = logging.getLogger("technofunda.company")

_FCACHE = {}  # code -> (ts, result), 60s TTL to dedupe repeated lookups


def _client(session_id: Optional[str]):
    s = requests.Session()
    s.headers.update({"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"})
    if session_id:
        s.cookies.set("sessionid", session_id, domain=".screener.in")
    return s


#: Attempts for a rate-limited page, and the base backoff in seconds.
_RETRY_ATTEMPTS = 4
_RETRY_BACKOFF = 2.0


def _retry_get(url: str, session_id: Optional[str], timeout: int):
    """GET a page, retrying only the statuses that mean "not yet".

    Returns the last response, or None if every attempt raised.

    429 and 5xx are transient: the page exists and we were throttled. Retrying
    is the difference between a correct number and a silently wrong one, so it
    is worth the wall clock. 404 and every other status return immediately --
    a missing page will still be missing in four seconds.

    Honours Retry-After when the server sends it, since guessing shorter than
    the server's own answer just burns another attempt.
    """
    import time

    last = None
    for attempt in range(_RETRY_ATTEMPTS):
        try:
            last = _client(session_id).get(url, timeout=timeout)
        except Exception:
            last = None
        if last is not None and last.status_code not in (429, 500, 502, 503, 504):
            return last
        if attempt == _RETRY_ATTEMPTS - 1:
            break
        wait = _RETRY_BACKOFF * (2 ** attempt)
        # Not every response object carries headers -- test doubles and some
        # adapters do not. A missing Retry-After just means we use our own
        # backoff; it must never turn a rate limit into an AttributeError.
        try:
            headers = getattr(last, "headers", None) or {}
            wait = max(wait, min(float(headers.get("Retry-After", 0) or 0), 30.0))
        except (TypeError, ValueError, AttributeError):
            pass
        time.sleep(wait)
    return last


def search(q: str, session_id: Optional[str] = None, timeout: int = 15) -> list:
    """Screener company search (autocomplete). Matches company name OR BSE code."""
    if not q or requests is None:
        return []
    try:
        r = _client(session_id).get(
            f"{_SCREENER}/api/company/search/?q=" + urllib.parse.quote(q), timeout=timeout)
        if r.status_code != 200:
            return []
        out = []
        for item in r.json():
            m = re.search(r"/company/([^/]+)/", item.get("url", ""))
            if m:
                out.append({"name": item.get("name", ""), "code": m.group(1),
                            "url": item.get("url", "")})
        return out
    except Exception as e:  # noqa: BLE001
        log.warning("company search failed: %s", e)
        return []


# ------------------------------------------------------------------ parsers
def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ")).strip().rstrip("+").strip()


def _overview(soup) -> dict:
    o = {}
    for li in soup.select("#top-ratios li"):
        nm = li.select_one(".name"); vl = li.select_one(".value")
        if nm:
            o[_clean(nm.get_text(" "))] = _clean(vl.get_text(" ")) if vl else ""
    return o


def _growth(soup) -> dict:
    out = {}
    for t in soup.select("table.ranges-table"):
        th = t.select_one("th")
        if not th:
            continue
        title = th.get_text(strip=True)
        vals = {}
        for tr in t.select("tr"):
            tds = tr.select("td")
            if len(tds) >= 2:
                vals[tds[0].get_text(strip=True).rstrip(":")] = tds[1].get_text(strip=True)
        if vals:
            out[title] = vals
    return out


def _statement(soup, sec_id: str, n: int = 12) -> dict:
    """Generic Screener statement table (#profit-loss/#balance-sheet/#cash-flow/#ratios)."""
    tbl = soup.select_one(f"#{sec_id} table")
    if not tbl:
        return {"headers": [], "rows": {}}
    head = [_clean(c.get_text(" ")) for c in tbl.select("thead th")]
    head = [h for h in head[1:]]  # drop leading blank label column
    rows = {}
    for tr in tbl.select("tbody tr"):
        cells = tr.select("td")
        if not cells:
            continue
        label = _clean(cells[0].get_text(" "))
        if not label:
            continue
        rows[label] = [c.get_text(strip=True) for c in cells[1:]][-n:]
    return {"headers": head[-n:], "rows": rows}


def _quarters(soup, n: int = 12) -> dict:
    st = _statement(soup, "quarters", n)
    keep = {}
    for lab in ("Sales", "OPM", "Net Profit", "EPS"):
        for k in st["rows"]:
            if k.lower().startswith(lab.lower()):
                keep[lab] = st["rows"][k]
                break
    return {"headers": st["headers"], "rows": keep}


def _shareholding(soup, n: int = 12) -> dict:
    """First (quarterly) shareholding table: Promoters/FIIs/DIIs/Government/Public."""
    tbl = soup.select_one("#shareholding table")
    if not tbl:
        return {"headers": [], "rows": {}}
    head = [_clean(c.get_text(" ")) for c in tbl.select("thead th")][1:]
    rows = {}
    for tr in tbl.select("tbody tr"):
        cells = tr.select("td")
        if not cells:
            continue
        rows[_clean(cells[0].get_text(" "))] = [c.get_text(strip=True) for c in cells[1:]][-n:]
    return {"headers": head[-n:], "rows": rows}


def _row(stmt: dict, *prefixes) -> list:
    """Find a statement row whose label starts with any prefix (case-insensitive)."""
    for p in prefixes:
        for k, v in (stmt.get("rows") or {}).items():
            if k.lower().startswith(p.lower()):
                return v
    return []


#: The classification breadcrumb, coarsest first. Four levels deep:
#:
#:   Energy > Oil, Gas & Consumable Fuels > Petroleum Products > Refineries & Marketing
#:
#: This is the industry taxonomy the site has been missing. scanX groups
#: everything into 22 SECTORS, which is too coarse to compare a speciality
#: chemicals maker with a fertiliser maker; this carries ~190 industries.
_CLASS_LEVELS = ("sector", "industry", "group", "subgroup")
_CLASS_HREF = re.compile(r"^/market/(?:[A-Z0-9]+/)+$")


def _classification(soup) -> dict:
    """Sector / industry / group / sub-industry for one company. PURE.

    Read from the breadcrumb links already on the page we fetch anyway, so it
    costs no extra request.

    Only the NAMES are kept. The hrefs are the data provider's own URL scheme
    and the site never discloses where a number came from, so storing them
    would smuggle the vendor into every bundle.

    Depth is nesting depth, not link order: the levels are distinguished by how
    many path segments the href has, which is stable even if the markup moves.
    """
    out: dict = {}
    for a in soup.select("a[href]"):
        href = str(a.get("href") or "")
        if not _CLASS_HREF.match(href):
            continue
        depth = len([p for p in href.split("/") if p]) - 1   # drop "market"
        if not 1 <= depth <= len(_CLASS_LEVELS):
            continue
        name = _clean(a.get_text(" "))
        if name:
            out.setdefault(_CLASS_LEVELS[depth - 1], name)
    return out


def _insights(soup) -> dict:
    """Screener AI 'Insights' (operational KPIs) - yearly + quarterly grids.

    Premium-gated on Screener: only rows whose values contain digits are kept, so
    a non-subscribed / masked session yields {} (and the UI hides the panel),
    while a subscribed session returns the real operational metrics.
    """
    def _grid(sec_id):
        sec = soup.select_one(f"#{sec_id}")
        t = sec.find("table") if sec else None
        if not t:
            return None
        periods = [th.get_text(strip=True) for th in t.select("thead th")]
        if periods and not periods[0]:
            periods = periods[1:]
        rows = []
        for tr in t.select("tbody tr"):
            cells = tr.find_all(["td", "th"], recursive=False)
            if len(cells) < 2:
                continue
            parts = [x.strip() for x in cells[0].get_text("\n").split("\n") if x.strip()]
            if not parts:
                continue
            metric = parts[0]
            sub = parts[1] if len(parts) > 1 else ""
            unit = sub.split("\u00b7")[0].strip() if sub else ""
            vals = [c.get_text(strip=True) for c in cells[1:]]
            if not any(re.search(r"\d", v) for v in vals):     # masked 'xx.xx' / empty -> skip
                continue
            n = min(len(vals), len(periods))
            valmap = {periods[len(periods) - n + i]: vals[len(vals) - n + i] for i in range(n)}
            rows.append({"metric": metric, "unit": unit, "values": valmap})
        return {"periods": periods, "rows": rows} if rows else None

    grids = {k: v for k, v in (("yearly", _grid("yearly-insights")),
                               ("quarterly", _grid("quarterly-insights"))) if v}
    return grids


def _analyze(overview, growth, quarters, pl, bs, cf, ratios, sh) -> dict:
    inst = []
    fii = _row(sh, "FII"); dii = _row(sh, "DII")
    if fii and dii:
        ff = A.floats(fii); dd = A.floats(dii)
        inst = [None if (a is None or b is None) else round(a + b, 2)
                for a, b in zip(ff, dd)]
    yearly = {
        "Sales": _row(pl, "Sales"), "Net Profit": _row(pl, "Net Profit"),
        "OPM%": _row(pl, "OPM"), "EPS": _row(pl, "EPS"),
        "Reserves": _row(bs, "Reserves"),
        "Net Cash Flow": _row(cf, "Net Cash Flow"),
        "Operating Cash Flow": _row(cf, "Cash from Operating"),
        "ROCE": _row(ratios, "ROCE"),
    }
    quarterly = {
        "Sales": quarters["rows"].get("Sales", []),
        "Net Profit": quarters["rows"].get("Net Profit", []),
        "OPM%": quarters["rows"].get("OPM", []),
        "EPS": quarters["rows"].get("EPS", []),
        "Promoter Holding": _row(sh, "Promoter"),
        "Institutional Holding": inst,
    }
    yearly = {k: v for k, v in yearly.items() if v}
    quarterly = {k: v for k, v in quarterly.items() if v}
    pcagr = (growth.get("Compounded Profit Growth", {}) or {})
    scagr = (growth.get("Stock Price CAGR", {}) or {})
    return {
        "trends": A.classify_trends(yearly, quarterly),
        "cyclical": A.cyclical(quarters["headers"], quarters["rows"].get("Net Profit", [])),
        "growth_insight": A.growth_vs_price(
            pcagr.get("5 Years"), scagr.get("5 Years"),
            pcagr.get("TTM"), scagr.get("1 Year")),
        "money_flow": A.money_flow(sh.get("headers", []), fii, dii),
        "dcf": A.auto_dcf(overview, growth, pl),
        "health": A.health_ratios(bs, cf, pl),
    }


_HAS_DIGIT = re.compile(r"\d")


def _completeness(overview: dict, quarters: dict) -> int:
    """How much of a statement page actually arrived. PURE.

    Screener fills a consolidated page in DEGREES, not all-or-nothing, so one
    test is not enough. Three real shapes, all answering HTTP 200:

        overview  quarters
           no        no      files no consolidated statement at all
           yes       no      partial: ratios and an annual column, no quarters
           yes       yes     a genuine consolidated statement

    The middle case is the one that got through the first fix, which only
    checked the overview: 121 companies kept a consolidated page carrying no
    quarterly table while their standalone page had twelve. That costs the
    charts, the computed P/E, and the debate's freshness fingerprint, all of
    which are built from quarters.
    """
    score = 1 if _has_values(overview) else 0
    if isinstance(quarters, dict) and quarters.get("headers"):
        score += 1
    return score


_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}

#: A consolidated page whose newest quarter ended this many months ago is worth
#: checking against the standalone page. Seven, because a half-yearly filer
#: legitimately still shows March until mid-November.
_STALE_MONTHS = 7
#: ...and standalone wins only when it is at least this much newer. A single
#: quarter is ordinary reporting lag, and flipping on it would put a holding
#: company on its standalone P/E.
_NEWER_MONTHS = 6


def _last_quarter(quarters: dict) -> Optional[int]:
    """Newest quarter on the page as a month count (year * 12 + month). PURE."""
    for h in reversed((quarters or {}).get("headers") or []):
        m = re.match(r"([A-Za-z]{3})[a-z]*\s+(\d{4})", str(h).strip())
        if m and m.group(1).lower() in _MONTHS:
            return int(m.group(2)) * 12 + _MONTHS[m.group(1).lower()]
    return None


def _is_abandoned(quarters: dict, today=None) -> bool:
    """Has this statement stopped being filed, as far as its dates show? PURE."""
    from datetime import date
    last = _last_quarter(quarters)
    today = today or date.today()
    return last is not None and today.year * 12 + today.month - last >= _STALE_MONTHS


def _much_newer(alt: dict, cur: dict) -> bool:
    """Does `alt` run at least _NEWER_MONTHS past `cur`? PURE."""
    a, c = _last_quarter(alt), _last_quarter(cur)
    return a is not None and c is not None and a - c >= _NEWER_MONTHS


def _has_values(overview: dict) -> bool:
    """Does this overview carry actual NUMBERS, or only units? PURE.

    Screener renders a company's ratio cards even when it has nothing to put in
    them, so a scrape can come back structurally perfect and semantically empty:

        {"Market Cap": "Rs Cr.", "ROCE": "%", "Stock P/E": "", "Face Value": "Rs"}

    Every key present, every key non-empty as a string, every value useless.
    A truthiness check passes it. Only a digit test catches it -- which is why
    613 such bundles were published before anyone looked at the page.
    """
    if not isinstance(overview, dict):
        return False
    return any(_HAS_DIGIT.search(str(v)) for v in overview.values())


def fundamentals(code: str, session_id: Optional[str] = None, timeout: int = 20) -> dict:
    if requests is None or BeautifulSoup is None:
        return {"error": "requests+bs4 required"}
    import time
    ck = str(code).upper()
    hit = _FCACHE.get(ck)
    if hit and (time.time() - hit[0] < 60) and "error" not in hit[1]:
        return hit[1]
    try:
        # CONSOLIDATED FIRST. The bare /company/<code>/ page is the STANDALONE
        # statement, and for a holding or conglomerate structure that excludes
        # the operating subsidiaries entirely. Verified against BSE and an
        # independent reference on 78 large caps: standalone gave Grasim a P/E
        # of 500 against a real 42, Adani Ports 141 against 29, Bajaj Finserv
        # 146 against 27. Eleven of the 78 were more than 50% out, and every
        # one of them was a holding structure.
        #
        # Standalone remains the fallback, because a company with no
        # subsidiaries publishes no consolidated statement and that URL 404s.
        # A 404 and a 429 mean OPPOSITE things here, and treating them alike is
        # how a P/E ends up 5x wrong:
        #
        #   404 -> this company genuinely files no consolidated statement.
        #          Standalone IS the right answer. Fall back.
        #   429 -> we are being rate limited. The consolidated statement exists
        #          and we simply have not got it yet. Falling back produces a
        #          STANDALONE P/E silently labelled as the company's headline
        #          multiple. Measured on a rapid 30-company sweep, 7 came back
        #          429; those got BAJAJFINSV 146 instead of 31.6 and ADANIENSOL
        #          426 instead of 67.7. Bulk baking makes this the common case,
        #          not the rare one, so it must be retried rather than absorbed.
        basis = "consolidated"
        r = _retry_get(f"{_SCREENER}/company/{code}/consolidated/", session_id, timeout)
        if r is not None and r.status_code == 404:
            basis = "standalone"
            r = _retry_get(f"{_SCREENER}/company/{code}/", session_id, timeout)
        if r is None or r.status_code != 200:
            # Deliberately an error, not a standalone fallback. A missing P/E is
            # recoverable on the next pass; a wrong one gets published, scored,
            # ranked and argued over.
            code_txt = "timeout" if r is None else r.status_code
            return {"error": f"http {code_txt}"}
        soup = BeautifulSoup(r.text, "lxml")
        overview = _overview(soup)

        # A 404 is NOT the only way a company can lack a consolidated statement.
        # For most such companies the consolidated URL answers 200 with a page
        # that has every ratio LABEL and no value: the overview parses to
        # {"Market Cap": "Rs Cr.", "ROCE": "%", "Stock P/E": ""} and the
        # quarters table is empty. 84KB of HTML instead of 166KB.
        #
        # Falling back only on 404 therefore published 613 companies -- 11% of
        # the universe -- with every number blank and empty charts, which is
        # exactly what a reader sees on the page. Small caps overwhelmingly,
        # because they are the ones with no subsidiaries to consolidate.
        #
        # So the test is whether the page actually CARRIES numbers, not what
        # status code it returned.
        quarters = _quarters(soup)
        # A complete page can still be a dead one. A company that sold or merged
        # its last subsidiary stops filing consolidated results, and the page
        # stays up frozen: Tata Elxsi's ended at Mar 2015 and UCO Bank's at
        # Mar 2025 while both kept reporting standalone every quarter.
        if basis == "consolidated" and (_completeness(overview, quarters) < 2
                                        or _is_abandoned(quarters)):
            fallback = _retry_get(f"{_SCREENER}/company/{code}/", session_id, timeout)
            if fallback is not None and fallback.status_code == 200:
                alt = BeautifulSoup(fallback.text, "lxml")
                alt_overview, alt_quarters = _overview(alt), _quarters(alt)
                # STRICTLY better only. A holding company's consolidated page is
                # the right answer even when standalone happens to look similar,
                # so an equal score must never flip it -- that would undo the
                # whole point and hand Grasim back its standalone P/E of 500.
                # The one other reason is that consolidated reporting stopped.
                if (_completeness(alt_overview, alt_quarters) > _completeness(overview, quarters)
                        or (_has_values(alt_overview) and _much_newer(alt_quarters, quarters))):
                    basis, r, soup = "standalone", fallback, alt
                    overview, quarters = alt_overview, alt_quarters

        h1 = soup.select_one("h1")
        growth = _growth(soup)
        # `quarters` was parsed above to decide which statement to keep, and the
        # decision may have swapped `soup`. Re-parsing here would be harmless
        # but wasteful; using the value from the chosen page is the point.
        pl = _statement(soup, "profit-loss")
        bs = _statement(soup, "balance-sheet")
        cf = _statement(soup, "cash-flow")
        ratios = _statement(soup, "ratios")
        sh = _shareholding(soup)
        result = {
            "code": code,
            "name": h1.get_text(strip=True) if h1 else code,
            "url": f"{_SCREENER}/company/{code}/",
            # Which statement these numbers came from. A P/E means nothing
            # without it, and the two differ by 10x on a holding company.
            "basis": basis,
            # Sector / industry / group / sub-industry, from the breadcrumb on
            # the page we already fetched. Nothing else in the repo carries an
            # industry label -- only 22 coarse sectors -- so this is what the
            # industries board is built from.
            "classification": _classification(soup),
            "overview": overview,
            "growth": growth,
            "quarters": quarters,
            "profit_loss": pl,
            "balance_sheet": bs,
            "cash_flow": cf,
            "ratios": ratios,
            "shareholding": sh,
            "insights": _insights(soup),
            "pros": [li.get_text(" ", strip=True) for li in soup.select(".pros li")],
            "cons": [li.get_text(" ", strip=True) for li in soup.select(".cons li")],
            "analysis": _analyze(overview, growth, quarters, pl, bs, cf, ratios, sh),
        }
        _FCACHE[ck] = (time.time(), result)
        return result
    except Exception as e:  # noqa: BLE001
        log.warning("fundamentals failed (%s): %s", code, e)
        return {"error": str(e)}
