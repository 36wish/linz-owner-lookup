"""POST /api/lookup: the web version's only endpoint.

Body is JSON with an "action" of "search", "title" or "area". POST keeps the
names people search for out of URLs, and so out of request logs and history.
"""
import argparse
import http.client
import json
import math
import os
import re
import sys
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import owner_lookup as ol  # noqa: E402

MAX_BODY = 4096
MAX_SPAN = 0.03            # widest map area, in degrees, that is looked up
MAX_FEATURES = 2000
MAX_MAP_BYTES = 3_500_000  # Vercel responses stop at 4.5 MB
PROTECTED_FOR = 60         # seconds to trust a successful protection check
_protected = {}            # host -> time of the last successful check


class Problem(Exception):
    """An error whose text is safe to show to the user."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------- access guard

def is_login_wall(status, location):
    """Does this response to an anonymous request come from Vercel's login wall?"""
    return status == 401 or (
        status in (302, 303, 307, 308)
        and re.match(r"https://vercel\.com/", location or "") is not None)


def require_protection(host):
    """Refuse to work unless anonymous visitors to this host are stopped by Vercel.

    Vercel's default setting leaves the production domain public, and code cannot
    change that. So ask for our own address without a login and see what happens.
    Only dev_server.py, which listens on this computer alone, skips the check.
    """
    if os.environ.get("LOOKUP_LOCAL_DEV") == "1":
        return
    if time.monotonic() - _protected.get(host, -math.inf) < PROTECTED_FOR:
        return
    ok = False
    if re.fullmatch(r"[A-Za-z0-9.-]{1,253}", host or ""):
        conn = http.client.HTTPSConnection(host, timeout=8)
        try:
            conn.request("GET", "/api/lookup")  # do_GET below answers 405 if this gets through
            resp = conn.getresponse()
            ok = is_login_wall(resp.status, resp.getheader("Location"))
        except (OSError, http.client.HTTPException):
            pass
        finally:
            conn.close()
    if not ok:
        raise Problem(503, "Lookups are off because this address is not confirmed to be behind a Vercel login. "
                           "In the Vercel project, open Settings > Deployment Protection, turn on Vercel "
                           "Authentication and choose All Deployments.")
    _protected[host] = time.monotonic()


# ---------------------------------------------------------------- input

def text(body, field, limit=120):
    value = body.get(field) or ""
    if not isinstance(value, str) or len(value) > limit:
        raise Problem(400, f"Invalid {field}.")
    # % _ and \ are wildcards or escapes in LINZ's ILIKE
    return " ".join(re.sub(r"[%_\\\x00-\x1f]", " ", value).split())


def title_number(body):
    value = text(body, "title", 40).upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9/ .-]*", value):
        raise Problem(400, "Enter a title number, such as NA1A/1.")
    return value


# ---------------------------------------------------------------- actions

def do_search(body):
    mode = body.get("mode")
    limit = body.get("limit", 100)
    if type(limit) is not int or not 1 <= limit <= 500:
        raise Problem(400, "Max results must be between 1 and 500.")
    a = argparse.Namespace(surname=None, first=None, company=None, address=None,
                           limit=limit, no_address=False, hit_limit=False)
    if mode == "person":
        a.surname, a.first = text(body, "surname"), text(body, "first") or None
        if not a.surname:
            raise Problem(400, "Enter a surname.")
    elif mode == "company":
        a.company = text(body, "company", 200)
        if len(a.company) < 2:
            raise Problem(400, "Enter at least 2 characters of the company name.")
    elif mode == "address":
        a.address = text(body, "address", 200)
        if len(a.address) < 3:
            raise Problem(400, "Enter a longer address.")
    else:
        raise Problem(400, "Unknown search type.")
    results = ol.search(a)
    for r in results:
        r["unit"] = ol.unit_of(r["legal_description"])
    return {"results": results, "hit_limit": a.hit_limit}


def rounded(geom):
    """List of polygons with coordinates cut to about 10 cm."""
    return [[[[round(p[0], 6), round(p[1], 6)] for p in ring] for ring in poly] for poly in ol._rings(geom)]


def do_title(body):
    title_no = title_number(body)
    with ThreadPoolExecutor(2) as pool:
        owners_job = pool.submit(ol.owners_of_title, title_no)
        titles_job = pool.submit(ol.get_titles, [title_no])
        owners, t = owners_job.result(), titles_job.result().get(title_no)
    if not owners and not t:
        raise Problem(404, "No such title.")
    r = ol.title_info(title_no, t, False)
    r["land_district"] = r["land_district"] or (owners[0].get("land_district") if owners else None)
    r["owners"] = [{"owner": ol.owner_name(o), "share": o.get("estate_share"),
                    "surname": o.get("prime_surname"), "first": o.get("prime_other_names"),
                    "company": o.get("corporate_name")} for o in owners]
    r["shape"] = rounded(t.get("geometry")) if t else []
    return r


def do_area(body):
    """Property outlines and street numbers for the map."""
    box = body.get("bbox")
    if (not isinstance(box, list) or len(box) != 4
            or not all(type(v) in (int, float) and math.isfinite(v) for v in box)):
        raise Problem(400, "Invalid map area.")
    x0, y0, x1, y1 = box
    if not (-180 <= x0 < x1 <= 180 and -90 <= y0 < y1 <= 90):
        raise Problem(400, "Invalid map area.")
    if x1 - x0 > MAX_SPAN or y1 - y0 > MAX_SPAN:
        raise Problem(400, "Zoom in to see property lines.")
    cql = f"BBOX(shape,{x0:.7f},{y0:.7f},{x1:.7f},{y1:.7f},'CRS:84')"
    with ThreadPoolExecutor(2) as pool:
        titles_job = pool.submit(ol.wfs, ol.TITLES, cql, MAX_FEATURES, ["title_no", "shape"])
        points_job = pool.submit(ol.wfs, ol.ADDRESSES, cql, MAX_FEATURES, ["full_address", "shape"])
        titles, points = titles_job.result(), points_job.result()
    cut = len(titles) >= MAX_FEATURES or len(points) >= MAX_FEATURES

    parcels, size = {}, 0  # unit titles in one building share an outline: send it once
    for f in titles:
        shape = rounded(f.get("geometry"))
        if not shape:
            continue
        key = json.dumps(shape, separators=(",", ":"))
        if key not in parcels:
            if size + len(key) > MAX_MAP_BYTES:
                cut = True
                continue
            size += len(key)
            parcels[key] = {"titles": [], "shape": shape}
        parcels[key]["titles"].append(f["properties"]["title_no"])

    numbers = {}
    for f in points:
        # "2/34 Example Street, Suburb" -> number 34, road "Example Street"
        m = re.match(r"(?:\S*/)?(\d\S*)\s+([^,]+)", f["properties"].get("full_address") or "")
        if m and f.get("geometry"):
            x, y = f["geometry"]["coordinates"][:2]
            numbers.setdefault((m[1], m[2].strip()), [round(x, 6), round(y, 6)])
    return {"parcels": list(parcels.values()), "cut": cut,
            "numbers": [{"n": n, "road": road, "at": at} for (n, road), at in numbers.items()]}


ACTIONS = {"search": do_search, "title": do_title, "area": do_area}


# ---------------------------------------------------------------- HTTP

class handler(BaseHTTPRequestHandler):  # noqa: N801 (Vercel looks for this name)
    def reply(self, status, data):
        out = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(out)))
        self.send_header("Cache-Control", "private, no-store")
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):
        self.reply(405, {"error": "Use POST."})

    def do_POST(self):
        try:
            self.reply(200, self.run())
        except Problem as e:
            self.reply(e.status, {"error": str(e)})
        except urllib.error.HTTPError as e:
            print(f"LINZ answered HTTP {e.code}", file=sys.stderr)
            if e.code in (401, 403):
                msg = "LINZ refused the API key. Check LINZ_KEY and that it can use all three datasets."
            elif e.code == 429:
                msg = "LINZ is limiting requests. Wait a minute and try again."
            else:
                msg = "LINZ could not answer that search."
            self.reply(502, {"error": msg})
        except Exception as e:  # noqa: BLE001
            # The LINZ URL holds the API key and the search holds names: log the type only.
            print(f"Lookup failed: {type(e).__name__}", file=sys.stderr)
            self.reply(502, {"error": "The lookup failed. Try again, or use a narrower search."})

    def run(self):
        # Browsers cannot send JSON or this header value from another site without permission.
        if self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
            raise Problem(403, "Cross-site requests are not allowed.")
        if self.headers.get_content_type() != "application/json":
            raise Problem(415, "Send JSON.")
        require_protection(self.headers.get("Host"))
        if not os.environ.get("LINZ_KEY", "").strip():
            raise Problem(503, "LINZ_KEY is not set. Add it under Environment Variables in the Vercel project "
                               "and redeploy.")
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise Problem(411, "Length required.") from None
        if not 0 < length <= MAX_BODY:
            raise Problem(413, "Request is too large.")
        try:
            body = json.loads(self.rfile.read(length))
        except ValueError:
            raise Problem(400, "Invalid JSON.") from None
        action = ACTIONS.get(body.get("action")) if isinstance(body, dict) and isinstance(
            body.get("action"), str) else None
        if not action:
            raise Problem(400, "Unknown action.")
        return action(body)
