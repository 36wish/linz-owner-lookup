"""Look up NZ property titles by owner name using LINZ Data Service WFS.

Usage:
  python owner_lookup.py                       (interactive form, arrow keys)
  python owner_lookup.py --surname Smith --first John
  python owner_lookup.py --company "Example Holdings"

API key: LINZ_KEY environment variable, or key.txt next to this script
(env var wins if both are set).
"""
import argparse
import json
import os
import sys
import urllib.parse
import urllib.request

def load_key():
    """API key from LINZ_KEY env var, else key.txt (script folder, then current folder)."""
    key = os.environ.get("LINZ_KEY", "").strip()
    if key:
        return key
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "key.txt"), "key.txt"):
        if os.path.isfile(path):
            with open(path, encoding="utf-8-sig") as f:
                key = f.read().strip()
            if key:
                return key
    sys.exit("No LINZ API key found. Set the LINZ_KEY environment variable "
             "or put the key in key.txt next to this script.")


KEY = load_key()
BASE = f"https://data.linz.govt.nz/services;key={KEY}/wfs/"
OWNERS = "table-51564"     # NZ Property Titles Owners List
TITLES = "layer-50804"     # NZ Property Titles (with polygons)
ADDRESSES = "layer-123113"  # NZ Addresses (points)


def wfs(type_name, cql, count=1000, props=None, srs="EPSG:4326"):
    params = {
        "service": "WFS", "version": "2.0.0", "request": "GetFeature",
        "typeNames": type_name, "outputFormat": "json", "count": count,
        "cql_filter": cql, "srsName": srs,
    }
    if props:
        params["propertyName"] = ",".join(props)
    url = BASE + "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=120) as r:
        return json.load(r)["features"]


def q(s):
    return "'" + s.replace("'", "''") + "'"


def find_owners(surname=None, first=None, company=None, limit=1000):
    if company:
        cql = f"corporate_name ILIKE {q('%' + company + '%')}"
    else:
        cql = f"prime_surname ILIKE {q(surname)}"
        if first:
            cql += f" AND prime_other_names ILIKE {q(first + '%')}"
    return [f["properties"] for f in wfs(OWNERS, cql, count=limit)]


def get_titles(title_nos):
    out = {}
    nos = sorted(set(title_nos))
    for i in range(0, len(nos), 50):
        chunk = nos[i:i + 50]
        cql = "title_no IN (" + ",".join(q(n) for n in chunk) + ")"
        for f in wfs(TITLES, cql):
            out[f["properties"]["title_no"]] = f
    return out


def _rings(geom):
    if not geom:
        return []
    polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
    return polys


def _in_ring(x, y, ring):
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i][:2]
        xj, yj = ring[j][:2]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _in_geom(x, y, geom):
    for poly in _rings(geom):
        if poly and _in_ring(x, y, poly[0]) and not any(_in_ring(x, y, h) for h in poly[1:]):
            return True
    return False


def addresses_for(geom, max_addr=200):
    """Addresses whose point falls inside the title polygon (bbox query + exact check)."""
    pts = [p for poly in _rings(geom) for ring in poly for p in ring]
    if not pts:
        return []
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    # GeoServer CQL BBOX with EPSG:4326 uses lon/lat order when srs is given explicitly
    cql = f"BBOX(shape,{min(xs)},{min(ys)},{max(xs)},{max(ys)},'CRS:84')"
    feats = wfs(ADDRESSES, cql, count=max_addr, props=["full_address", "town_city", "shape"])
    res = []
    for f in feats:
        g = f.get("geometry")
        if g and _in_geom(g["coordinates"][0], g["coordinates"][1], geom):
            a = f["properties"]["full_address"]
            if f["properties"].get("town_city"):
                a += ", " + f["properties"]["town_city"]
            res.append(a)
    return sorted(set(res))


# ---------------------------------------------------------------- interactive form

def getkey():
    """Return a key name: 'up','down','left','right','enter','esc','backspace','tab' or a character."""
    if os.name == "nt":
        import msvcrt
        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):
            return {"H": "up", "P": "down", "K": "left", "M": "right"}.get(msvcrt.getwch(), "")
    else:
        import termios
        import tty
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            ch = sys.stdin.read(1)
            if ch == "\x1b":
                import select
                if select.select([sys.stdin], [], [], 0.05)[0]:
                    seq = sys.stdin.read(2)
                    return {"[A": "up", "[B": "down", "[D": "left", "[C": "right"}.get(seq, "")
                return "esc"
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
    return {"\r": "enter", "\n": "enter", "\x1b": "esc", "\x08": "backspace", "\x7f": "backspace",
            "\t": "tab", "\x03": "esc"}.get(ch, ch)


FIELDS = [
    # key, label, kind, choices
    ("mode", "Search for", "choice", ["Person", "Company"]),
    ("surname", "Surname", "text", None),
    ("first", "First name(s)", "text", None),
    ("company", "Company name", "text", None),
    ("limit", "Max results", "number", None),
    ("address", "Look up addresses", "choice", ["Yes", "No"]),
    ("output", "Output", "choice", ["Text", "JSON"]),
    ("search", "[ Search ]", "button", None),
]
BOLD, DIM, REV, RST, RED = "\x1b[1m", "\x1b[2m", "\x1b[7m", "\x1b[0m", "\x1b[31m"


def _active(key, vals):
    if key in ("surname", "first"):
        return vals["mode"] == "Person"
    if key == "company":
        return vals["mode"] == "Company"
    return True


def _draw(vals, cur, msg):
    out = ["\x1b[H\x1b[2J", f"{BOLD}NZ Property Owner Lookup{RST}  (LINZ Data Service)\n\n"]
    for i, (key, label, kind, choices) in enumerate(FIELDS):
        sel = i == cur
        ptr = "> " if sel else "  "
        if not _active(key, vals):
            out.append(f"{DIM}  {label:<20} -{RST}\n")
            continue
        if kind == "button":
            out.append("\n" + ptr + (REV if sel else BOLD) + label + RST + "\n")
            continue
        if kind == "choice":
            v = "  ".join((REV + c + RST) if c == vals[key] else c for c in choices)
            v = ("< " + v + " >") if sel else v
        else:
            v = vals[key] + ("_" if sel else "")
        out.append(f"{ptr}{BOLD if sel else ''}{label:<20}{RST} {v}\n")
    out.append(f"\n{RED}{msg}{RST}\n" if msg else "\n\n")
    out.append(f"{DIM}Up/Down move   Left/Right change option   type to edit   Enter next/search   Esc quit{RST}\n")
    sys.stdout.write("".join(out))
    sys.stdout.flush()


def form(vals=None):
    """Show the form; return filled values dict, or None if the user quits."""
    vals = vals or {"mode": "Person", "surname": "", "first": "", "company": "",
                    "limit": "100", "address": "Yes", "output": "Text"}
    cur, msg = 1, ""

    def move(step):
        nonlocal cur
        n = len(FIELDS)
        cur = (cur + step) % n
        while not _active(FIELDS[cur][0], vals):
            cur = (cur + step) % n

    while True:
        _draw(vals, cur, msg)
        msg = ""
        k = getkey()
        key, _, kind, choices = FIELDS[cur]
        if k == "esc":
            return None
        if k in ("up",):
            move(-1)
        elif k in ("down", "tab"):
            move(1)
        elif k in ("left", "right") and kind == "choice":
            i = choices.index(vals[key]) + (1 if k == "right" else -1)
            vals[key] = choices[i % len(choices)]
        elif k == " " and kind == "choice":
            vals[key] = choices[(choices.index(vals[key]) + 1) % len(choices)]
        elif k == "backspace" and kind in ("text", "number"):
            vals[key] = vals[key][:-1]
        elif k == "enter":
            if kind != "button":
                move(1)
                continue
            if vals["mode"] == "Person" and not vals["surname"].strip():
                msg = "Surname is required."
                cur = 1
            elif vals["mode"] == "Company" and not vals["company"].strip():
                msg = "Company name is required."
                cur = 3
            else:
                return vals
        elif len(k) == 1 and k.isprintable():
            if kind == "text":
                vals[key] += k
            elif kind == "number" and k.isdigit() and len(vals[key]) < 5:
                vals[key] += k


def interactive():
    if os.name == "nt":
        os.system("")  # enable ANSI escape codes in Windows console
    vals = None
    while True:
        vals = form(vals)
        if vals is None:
            sys.stdout.write("\x1b[H\x1b[2J")
            return
        person = vals["mode"] == "Person"
        a = argparse.Namespace(
            surname=vals["surname"].strip() if person else None,
            first=(vals["first"].strip() or None) if person else None,
            company=None if person else vals["company"].strip(),
            limit=int(vals["limit"] or 100),
            no_address=vals["address"] == "No",
            json=vals["output"] == "JSON",
        )
        sys.stdout.write("\x1b[H\x1b[2JSearching...\n\n")
        sys.stdout.flush()
        try:
            run(a)
        except Exception as e:  # noqa: BLE001
            print(f"{RED}Search failed: {e}{RST}")
        print(f"\n{DIM}Press any key to search again, Esc to quit{RST}")
        if getkey() == "esc":
            return


# ---------------------------------------------------------------- CLI

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) == 1 and sys.stdin.isatty():
        try:
            interactive()
        except KeyboardInterrupt:
            pass
        return
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--surname")
    ap.add_argument("--first", help="first/other names (prefix match)")
    ap.add_argument("--company", help="corporate name (contains match)")
    ap.add_argument("--limit", type=int, default=1000)
    ap.add_argument("--no-address", action="store_true", help="skip address lookup (faster)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if not (a.surname or a.company):
        ap.error("give --surname or --company")
    run(a)


def run(a):
    owners = find_owners(a.surname, a.first, a.company, a.limit)
    if not owners:
        print("No matching owners.")
        return
    titles = get_titles(o["title_no"] for o in owners)

    results = []
    seen = set()
    for o in owners:
        key = (o["title_no"], o.get("prime_other_names"), o.get("corporate_name"))
        if key in seen:
            continue
        seen.add(key)
        t = titles.get(o["title_no"])
        tp = t["properties"] if t else {}
        name = o.get("corporate_name") or f'{o.get("prime_other_names") or ""} {o.get("prime_surname") or ""}'.strip()
        r = {
            "owner": name,
            "share": o.get("estate_share"),
            "title_no": o["title_no"],
            "land_district": o.get("land_district"),
            "title_status": tp.get("status"),
            "type": tp.get("type"),
            "legal_description": tp.get("estate_description"),
            "number_owners": tp.get("number_owners"),
        }
        if not a.no_address and t:
            try:
                r["addresses"] = addresses_for(t.get("geometry"))
            except Exception as e:  # noqa: BLE001
                r["addresses"] = [f"(address lookup failed: {e})"]
        results.append(r)

    if a.json:
        json.dump(results, sys.stdout, indent=2, ensure_ascii=False)
        print()
        return
    print(f"{len(results)} title holding(s) found\n")
    for r in results:
        print(f'{r["title_no"]}  [{r["land_district"]}]  {r["owner"]}  share {r["share"]}')
        print(f'   {r["type"] or "?"} / {r["title_status"] or "?"}  owners: {r["number_owners"]}')
        print(f'   {r["legal_description"] or "(no title record)"}')
        for ad in r.get("addresses", []):
            print(f"   -> {ad}")
        print()


if __name__ == "__main__":
    main()
