"""Look up NZ property titles by owner name or address using LINZ Data Service WFS.

Usage:
  python owner_lookup.py                       (interactive form, arrow keys)
  python owner_lookup.py --surname Smith --first John
  python owner_lookup.py --company "Example Holdings"
  python owner_lookup.py --address "12 Example Street, Wellington"
  python owner_lookup.py --title NA1A/1        (all owners of one title)

In the interactive form, pick a property from the results and press Enter to
list everyone who owns it. Press Enter on an owner to search for their properties.

API key: LINZ_KEY environment variable, or key.txt next to this script
(env var wins if both are set).
"""
import argparse
import json
import os
import re
import shutil
import sys
import unicodedata
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor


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


OWNERS = "table-51564"     # NZ Property Titles Owners List
TITLES = "layer-50804"     # NZ Property Titles (with polygons)
ADDRESSES = "layer-123113"  # NZ Addresses (points)


def wfs(type_name, cql, count=1000, props=None, srs="EPSG:4326", start=None, sort=None):
    params = {
        "service": "WFS", "version": "2.0.0", "request": "GetFeature",
        "typeNames": type_name, "outputFormat": "json", "count": count,
        "cql_filter": cql, "srsName": srs,
    }
    if props:
        params["propertyName"] = ",".join(props)
    if start is not None:
        params["startIndex"] = start
    if sort:
        params["sortBy"] = sort
    url = f"https://data.linz.govt.nz/services;key={load_key()}/wfs/?" + urllib.parse.urlencode(params)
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


def owner_name(o):
    if o.get("corporate_name"):
        return o["corporate_name"]
    parts = (o.get("prime_other_names"), o.get("prime_surname"), o.get("name_suffix"))
    return " ".join(p for p in parts if p)


def wfs_all(type_name, cql, page=1000):
    """Every matching feature, however many there are, fetched in pages."""
    found = {}
    start = 0
    while True:
        feats = wfs(type_name, cql, count=page, start=start, sort="id")
        for f in feats:
            found[f["properties"]["id"]] = f
        if len(feats) < page:
            return list(found.values())
        start += page


def owners_of_titles(title_nos):
    """{title_no: every owner entry on that title, sorted by name}."""
    out = {n: [] for n in title_nos}
    nos = sorted(out)
    for i in range(0, len(nos), 50):
        cql = "title_no IN (" + ",".join(q(n) for n in nos[i:i + 50]) + ")"
        for f in wfs_all(OWNERS, cql):
            out[f["properties"]["title_no"]].append(f["properties"])
    for owners in out.values():
        owners.sort(key=lambda o: (
            (o.get("corporate_name") or o.get("prime_surname") or "").lower(),
            (o.get("prime_other_names") or "").lower()))
    return out


def owners_of_title(title_no):
    return owners_of_titles([title_no])[title_no]


# abbreviations that are not simply the start of the full word ("St", "Ave", "Cres" already are)
ROAD_ABBREVIATIONS = {"rd": "Road", "tce": "Terrace", "hwy": "Highway", "ln": "Lane",
                      "ct": "Court", "pde": "Parade", "blvd": "Boulevard", "gr": "Grove"}


def find_addresses(text, limit=1000):
    """Addresses matching what was typed: words in order, macrons and commas optional."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    words = [ROAD_ABBREVIATIONS.get(w.lower().rstrip("."), w.rstrip("."))
             for w in re.split(r"[\s,%_]+", text) if w.strip(".")]
    if not words:
        return []
    if words[0][0].isdigit() and len(words) > 1:
        # a street number must match exactly; also find units at it ("34 X St" -> "2/34 X St")
        pattern = words[0] + " " + "% ".join(words[1:]) + "%"
        cql = f"full_address_ascii ILIKE {q(pattern)}"
        if "/" not in words[0]:
            cql += f" OR full_address_ascii ILIKE {q('%/' + pattern)}"
    else:
        cql = f"full_address_ascii ILIKE {q('%' + '% '.join(words) + '%')}"
    return wfs(ADDRESSES, cql, count=limit)


def titles_at(address_feats):
    """{title_no: title feature} for every title whose land contains one of the address points."""
    points = sorted({tuple(f["geometry"]["coordinates"][:2]) for f in address_feats if f.get("geometry")})
    out = {}
    for i in range(0, len(points), 50):
        # unlike BBOX above, INTERSECTS geometry is read in lat/lon order
        pts = ",".join(f"({y} {x})" for x, y in points[i:i + 50])
        for f in wfs_all(TITLES, f"INTERSECTS(shape,MULTIPOINT({pts}))"):
            out[f["properties"]["title_no"]] = f
    return out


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


def address_text(props):
    a = props["full_address"]
    town = props.get("town_city")
    return f"{a}, {town}" if town and not a.endswith(town) else a


def unit_of(legal_description):
    """'16E' from '..., Unit 16E and Accessory Unit 12 Deposited Plan ...', else None."""
    m = re.search(r"(?<!Accessory )\b(?:Unit|Flat) (\w+)", legal_description or "")
    return m.group(1) if m else None


def natural_key(text):
    """Sort key that puts 9 before 10."""
    return [(0, int(p), "") if p.isdecimal() else (1, 0, p.lower()) for p in re.findall(r"\d+|\D+", text)]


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
            res.append(address_text(f["properties"]))
    return sorted(set(res))


# ---------------------------------------------------------------- interactive form

def getkey():
    """Return a key name: 'up','down','left','right','enter','esc','backspace','tab' or a character."""
    if os.name == "nt":
        import msvcrt
        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):
            return {"H": "up", "P": "down", "K": "left", "M": "right",
                    "I": "pgup", "Q": "pgdn", "G": "home", "O": "end"}.get(msvcrt.getwch(), "")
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
    ("mode", "Search for", "choice", ["Person", "Company", "Address"]),
    ("surname", "Surname", "text", None),
    ("first", "First name(s)", "text", None),
    ("company", "Company name", "text", None),
    ("street", "Address", "text", None),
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
    if key == "street":
        return vals["mode"] == "Address"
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
    vals = vals or {"mode": "Person", "surname": "", "first": "", "company": "", "street": "",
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
            elif vals["mode"] == "Address" and not vals["street"].strip():
                msg = "Address is required."
                cur = 4
            else:
                return vals
        elif len(k) == 1 and k.isprintable():
            if kind == "text":
                vals[key] += k
            elif kind == "number" and k.isdigit() and len(vals[key]) < 5:
                vals[key] += k


def browse(title, rows, hint, cur=0, first=0):
    """Scrollable list. Returns the chosen row index, or None on Esc.

    Rows before `first` are information only: they can be scrolled to but not chosen.
    """
    top = 0
    while True:
        width, height = shutil.get_terminal_size((100, 30))
        page = max(1, height - 5)
        last_top = max(0, len(rows) - page)
        cur = max(0, min(cur, len(rows) - 1))
        top = max(0, cur - page + 1, min(top, cur, last_top))
        out = ["\x1b[H\x1b[2J", f"{BOLD}{title[:width - 1]}{RST}\n\n"]
        for i in range(top, min(top + page, len(rows))):
            sel = i == cur
            text = (("> " if sel else "  ") + rows[i])[:width - 1]
            out.append((REV + text + RST if sel else text) + "\n")
        pos = f"{top + 1}-{min(top + page, len(rows))} of {len(rows)}   " if last_top else ""
        out.append(f"\n{DIM}{(pos + hint)[:width - 1]}{RST}")
        sys.stdout.write("".join(out))
        sys.stdout.flush()
        k = getkey()
        if k == "esc":
            return None
        if k == "enter" and cur >= first:
            return cur
        cur += {"up": -1, "down": 1, "pgup": -page, "pgdn": page,
                "home": -len(rows), "end": len(rows)}.get(k, 0)


def busy(text):
    sys.stdout.write(f"\x1b[H\x1b[2J{text}\n")
    sys.stdout.flush()


def result_rows(results):
    """Title, owner and address in lined-up columns."""
    cells = []
    for r in results:
        if "owners" in r:
            names = [o["owner"] for o in r["owners"]]
            more = f" +{len(names) - 1} more" if len(names) > 1 else ""
            who = (names[0][:40 - len(more)] + more) if names else "(no owner listed)"
        else:
            who = r["owner"][:40]
        place = (r.get("addresses") or [None])[0] or r["legal_description"] or "(no title record)"
        unit = unit_of(r["legal_description"])
        if "owners" in r and unit and r.get("addresses"):
            place = f"[Unit {unit}] {place}"
        cells.append((r["title_no"], who, place))
    w_title = max(len(c[0]) for c in cells)
    w_who = max(len(c[1]) for c in cells)
    return [f"{t:<{w_title}}  {who:<{w_who}}  {place}" for t, who, place in cells]


def pick_property(results, a, heading="", back="Esc new search"):
    """Choose a property from the search results; Enter lists all of its owners."""
    rows = result_rows(results)
    cur = 0
    while True:
        cur = browse(f"{heading}{len(results)} title holding(s) found - select a property", rows,
                     f"Up/Down move   Enter list all owners   {back}", cur)
        if cur is None:
            return
        show_property(results[cur], a)


def show_property(r, a):
    """Property details and all owners; Enter on an owner finds that owner's properties."""
    busy(f'Loading owners of {r["title_no"]}...')
    title = f'Title {r["title_no"]}  [{r["land_district"]}]'
    try:
        owners = owners_of_title(r["title_no"])
        if "owners" in r and not a.no_address:
            # an address search only knows the addresses that matched; get the rest
            t = get_titles([r["title_no"]]).get(r["title_no"])
            r = {**r, "addresses": addresses_for(t["geometry"]) if t else r["addresses"]}
    except Exception as e:  # noqa: BLE001
        browse(title, [f"Could not load owners: {e}"], "Esc back to results", first=1)
        return
    extra = len(r.get("addresses", [])) - 5
    if extra > 0:  # keep the owners on the first screen for large buildings
        r = {**r, "addresses": r["addresses"][:5] + [f"(and {extra} more addresses)"]}
    lines = property_lines(r, owners)
    first = len(lines) - len(owners)
    cur = first
    while True:
        cur = browse(title, lines, "Up/Down/PgUp/PgDn move   Enter search this owner   Esc back",
                     cur, first)
        if cur is None:
            return
        o = owners[cur - first]
        name = owner_name(o)
        busy(f"Searching for {name}...")
        try:
            found = search(argparse.Namespace(
                surname=o.get("prime_surname"), first=o.get("prime_other_names"),
                company=o.get("corporate_name"), address=None,
                limit=a.limit, no_address=a.no_address))
        except Exception as e:  # noqa: BLE001
            browse(name, [f"Search failed: {e}"], "Esc back", first=1)
            continue
        if found:
            pick_property(found, a, f"{name}: ", "Esc back")
        else:
            browse(name, ["No matching properties."], "Esc back", first=1)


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
        company = vals["mode"] == "Company"
        a = argparse.Namespace(
            surname=vals["surname"].strip() if person else None,
            first=(vals["first"].strip() or None) if person else None,
            company=vals["company"].strip() if company else None,
            address=vals["street"].strip() if vals["mode"] == "Address" else None,
            limit=int(vals["limit"] or 100),
            no_address=vals["address"] == "No",
            json=vals["output"] == "JSON",
        )
        sys.stdout.write("\x1b[H\x1b[2JSearching...\n\n")
        sys.stdout.flush()
        try:
            results = search(a)
            if results and not a.json:
                pick_property(results, a)
                continue
            print_results(results, a.json)
        except Exception as e:  # noqa: BLE001
            print(f"{RED}Search failed: {e}{RST}")
        print(f"\n{DIM}Press any key to search again, Esc to quit{RST}")
        if getkey() == "esc":
            return


# ---------------------------------------------------------------- CLI

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) == 1 and sys.stdin.isatty():
        load_key()  # stop now, not after the form is filled in, if there is no key
        try:
            interactive()
        except KeyboardInterrupt:
            pass
        return
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--surname")
    ap.add_argument("--first", help="first/other names (prefix match)")
    ap.add_argument("--company", help="corporate name (contains match)")
    ap.add_argument("--address", help="find titles at a street address")
    ap.add_argument("--title", help="list all owners of this title number")
    ap.add_argument("--limit", type=int, default=1000)
    ap.add_argument("--no-address", action="store_true", help="skip address lookup (faster)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.title:
        show_title(a)
        return
    if not (a.surname or a.company or a.address):
        ap.error("give --surname, --company, --address or --title")
    print_results(search(a), a.json)


def title_info(title_no, t, no_address):
    """Title details (plus addresses unless skipped) for one title feature, which may be None."""
    tp = t["properties"] if t else {}
    r = {
        "title_no": title_no,
        "land_district": tp.get("land_district"),
        "title_status": tp.get("status"),
        "type": tp.get("type"),
        "legal_description": tp.get("estate_description"),
        "number_owners": tp.get("number_owners"),
    }
    if not no_address and t:
        try:
            r["addresses"] = addresses_for(t.get("geometry"))
        except Exception as e:  # noqa: BLE001
            r["addresses"] = [f"(address lookup failed: {e})"]
    return r


def property_lines(r, owners):
    """Text lines describing a property and every owner entry on its title."""
    lines = [f'{r["type"] or "?"} / {r["title_status"] or "?"}',
             r["legal_description"] or "(no title record)"]
    lines += [f"-> {ad}" for ad in r.get("addresses", [])]
    head = f"All owners: {len(owners)} entries"
    if r["number_owners"] is not None and r["number_owners"] != len(owners):
        head += f' (title record says {r["number_owners"]} owners)'
    lines += ["", head]
    lines += [f'{i:>5}. {owner_name(o)}  share {o.get("estate_share") or "?"}'
              for i, o in enumerate(owners, 1)]
    return lines


def show_title(a):
    title_no = a.title.strip().upper()
    owners = owners_of_title(title_no)
    t = get_titles([title_no]).get(title_no)
    if not owners and not t:
        print("[]" if a.json else "No such title.")
        return
    r = title_info(title_no, t, a.no_address)
    if owners and not r["land_district"]:
        r["land_district"] = owners[0].get("land_district")
    if a.json:
        r["owners"] = [{"owner": owner_name(o), "share": o.get("estate_share")} for o in owners]
        json.dump(r, sys.stdout, indent=2, ensure_ascii=False)
        print()
        return
    print(f'{title_no}  [{r["land_district"]}]')
    print("\n".join(property_lines(r, owners)))


def search_address(a):
    """One result per title at the matching addresses, each with all of its owners."""
    feats = find_addresses(a.address, a.limit)
    a.hit_limit = len(feats) >= a.limit
    titles = titles_at(feats)
    owners = owners_of_titles(titles)
    results = []
    for title_no, t in titles.items():
        r = title_info(title_no, t, True)
        r["addresses"] = sorted({
            address_text(f["properties"]) for f in feats
            if f.get("geometry") and _in_geom(*f["geometry"]["coordinates"][:2], t.get("geometry"))
        }, key=natural_key)
        r["owners"] = [{"owner": owner_name(o), "share": o.get("estate_share")} for o in owners[title_no]]
        results.append(r)
    # Every unit title in a building covers the same land, so put the unit asked for first.
    asked = re.match(r"\s*(\w+)\s*/", a.address)
    asked = asked.group(1).upper() if asked else None

    def order(r):
        unit = unit_of(r["legal_description"]) or ""
        return (not (asked and unit.upper() == asked), natural_key((r["addresses"] or ["~"])[0]),
                natural_key(unit), natural_key(r["title_no"]))
    return sorted(results, key=order)


def search(a):
    if a.address:
        return search_address(a)
    owners = find_owners(a.surname, a.first, a.company, a.limit)
    a.hit_limit = len(owners) >= a.limit
    titles = get_titles(o["title_no"] for o in owners)
    nos = sorted({o["title_no"] for o in owners})
    with ThreadPoolExecutor(6) as pool:  # each title needs its own address query
        infos = dict(zip(nos, pool.map(lambda n: title_info(n, titles.get(n), a.no_address), nos)))
    results = []
    seen = set()
    for o in owners:
        key = (o["title_no"], o.get("prime_other_names"), o.get("corporate_name"))
        if key in seen:
            continue
        seen.add(key)
        info = dict(infos[o["title_no"]])
        info["land_district"] = o.get("land_district")
        results.append({"owner": owner_name(o), "share": o.get("estate_share"), **info})
    return results


def print_results(results, as_json):
    if not results:
        print("No matching properties.")
        return
    if as_json:
        json.dump(results, sys.stdout, indent=2, ensure_ascii=False)
        print()
        return
    print(f"{len(results)} title holding(s) found\n")
    for r in results:
        if "owners" in r:
            print(f'{r["title_no"]}  [{r["land_district"]}]')
            for ad in r["addresses"]:
                print(f"   -> {ad}")
            print(f'   {r["legal_description"] or "(no title record)"}')
            for o in r["owners"]:
                print(f'   {o["owner"]}  share {o["share"]}')
            print()
            continue
        print(f'{r["title_no"]}  [{r["land_district"]}]  {r["owner"]}  share {r["share"]}')
        print(f'   {r["type"] or "?"} / {r["title_status"] or "?"}  owners: {r["number_owners"]}')
        print(f'   {r["legal_description"] or "(no title record)"}')
        for ad in r.get("addresses", []):
            print(f"   -> {ad}")
        print()


if __name__ == "__main__":
    main()
