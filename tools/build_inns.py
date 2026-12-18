"""Generates KalimdorZugZugRadio/Inns.lua: the data behind the "Inn" condition.

Developer tool, NOT for players: the generated file is committed to the repository.

How the addon tells an inn from a city (both make IsResting() true):
- Outside the capitals the rested area is only the inn building (a small area trigger;
  a few outposts rest as a whole). So resting outside a capital = in an inn.
- In a capital the whole city rests. There only a subzone named like an inn counts
  (GetSubZoneText(), compared with the exact localized names written here).

Data from wago.tools DB2 exports, branch `wowf` (WoW Forever) and `wow` (Retail):
1. AreaTable in every client language. An area is a "city" when its flags have 0x100
   (capitals, sanctuaries, class halls). Inn names = areas in a city (the area or one of its
   parents is a city area) whose English name has an inn word (INN_WORDS) or that are listed
   in EXTRA_INN_AREAS (inns named otherwise).
2. Forever's city maps (uiMapID) come from UiMapAssignment: maps whose areas are all city
   areas. Retail's are listed by hand in RETAIL_CITY_MAPS (its assignments are too mixed).
3. Inn spots: capital inns with no subzone of their own (all of Forever's; Thunder Bluff,
   Undercity and Darnassus on Retail) are a circle around a point. The points are world
   positions (the innkeeper, from the CMaNGOS classic database, shifted towards the middle of
   the room where the NPCs inside show it), converted to map coordinates with each map's
   UiMapAssignment region; the radius is in yards. The addon compares them with
   C_Map.GetPlayerMapPosition.
Downloads are cached in tools/.inn-cache/ (gitignored); --refresh downloads them again.

Usage:  python tools/build_inns.py [--refresh]
"""
from __future__ import annotations

import argparse
import csv
import io
import re
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "KalimdorZugZugRadio" / "Inns.lua"
CACHE = Path(__file__).resolve().parent / ".inn-cache"
DB2_URL = "https://wago.tools/db2/{table}/csv?branch={branch}&locale={locale}"
USER_AGENT = "KalimdorZugZugRadio-inns/1.0 (+https://github.com/MikeAymeric/KalimdorZugZugRadio)"
LOCALES = ["enUS", "deDE", "frFR", "esES", "esMX", "ptBR", "itIT", "ruRU", "zhCN", "zhTW", "koKR"]
BRANCHES = {"forever": "wowf", "retail": "wow"}
CITY_FLAG = 0x100

INN_WORDS = re.compile(r"\b(inn|tavern|pub|saloon|alehouse)\b", re.I)
# City subzones that are inns without an inn word in the name (Retail area IDs).
EXTRA_INN_AREAS = {
    8618,  # The Broken Tusk (Orgrimmar)
    8698,  # Cask 'n' Anvil (Ironforge)
    8052, 8140,  # One More Glass, The Legerdemain Lounge (Dalaran)
    6484, 11452, 12778,  # The Golden Lantern (Shrine of Seven Stars)
    6519, 11444,  # Summer's Rest (Shrine of Two Moons)
    8620, 11442,  # The Keggary (Shrine of Two Moons)
    16645,  # Wayfarer's Rest (Silvermoon City)
}
# Retail maps where the whole city rests (uiMapID).
RETAIL_CITY_MAPS = {
    84: "Stormwind City", 85: "Orgrimmar", 86: "Orgrimmar (Cleft of Shadow)", 87: "Ironforge",
    88: "Thunder Bluff", 89: "Darnassus", 90: "Undercity", 103: "The Exodar", 110: "Silvermoon City",
    111: "Shattrath City", 125: "Dalaran", 126: "Dalaran", 391: "Shrine of Two Moons",
    392: "Shrine of Two Moons", 393: "Shrine of Seven Stars", 394: "Shrine of Seven Stars",
    622: "Stormshield", 624: "Warspear", 627: "Dalaran", 628: "Dalaran", 629: "Dalaran",
    1161: "Boralus", 1163: "Dazar'alor", 1164: "Dazar'alor", 1165: "Dazar'alor",
    1670: "Oribos", 1671: "Oribos", 1672: "Oribos", 1673: "Oribos",
    2112: "Valdrakken", 2339: "Dornogal", 2393: "Silvermoon City",
}


# Capital inns without a subzone: uiMapID by flavor -> (name, world x, world y, radius in yards).
# World positions of the innkeepers (CMaNGOS classic-db), checked against Wowhead Classic's map
# coordinates; Ironforge's point is moved into the Stonefire Tavern's room (the bar is at its edge).
INN_SPOTS = {
    "forever": {
        1453: ("The Gilded Rose (Innkeeper Allison)", -8867.79, 673.673, 14),
        1454: ("Orgrimmar inn (Innkeeper Gryshka)", 1633.99, -4439.37, 12),
        1455: ("Stonefire Tavern (Innkeeper Firebrew)", -4847.0, -864.0, 18),
        1456: ("Thunder Bluff inn (Innkeeper Pala)", -1300.28, 38.4858, 12),
        1457: ("Darnassus inn (Innkeeper Saelienne)", 10127.9, 2224.79, 12),
        1458: ("Undercity inn (Innkeeper Norman)", 1635.4, 223.331, 10),
    },
    "retail": {
        88: ("Thunder Bluff inn (Innkeeper Pala)", -1300.28, 38.4858, 12),
        89: ("Darnassus inn (Innkeeper Saelienne)", 10127.9, 2224.79, 12),
        90: ("Undercity inn (Innkeeper Norman)", 1635.4, 223.331, 10),
    },
}


def map_regions(assignments: list[dict]) -> dict[int, tuple[float, float, float, float]]:
    """World region (min x, min y, max x, max y) covered by each whole map (the assignment from UI
    corner 0,0 to 1,1)."""
    regions = {}
    for r in assignments:
        if (float(r["UiMin_0"]), float(r["UiMin_1"]), float(r["UiMax_0"]), float(r["UiMax_1"])) == (0, 0, 1, 1):
            regions.setdefault(int(r["UiMapID"]), tuple(float(r[k]) for k in ("Region_0", "Region_1", "Region_3", "Region_4")))
    return regions


def map_spots(flavor: str, regions: dict) -> list[str]:
    """Lua entries `[uiMapID] = { {x, y, r}, ... }`: x/y map coordinates (0-1), r radius in yards."""
    out = []
    for m, (name, wx, wy, radius) in sorted(INN_SPOTS[flavor].items()):
        x0, y0, x1, y1 = regions[m]
        x, y = (y1 - wy) / (y1 - y0), (x1 - wx) / (x1 - x0)
        assert 0 < x < 1 and 0 < y < 1, (flavor, m, x, y)
        out.append(f"      [{m}] = {{ {{ {x:.4f}, {y:.4f}, {radius} }} }}, -- {name}")
        print(f"  {flavor} spot {m} {name}: {x * 100:.1f}, {y * 100:.1f} r {radius} yd")
    return out


def fetch(table: str, branch: str, locale: str, refresh: bool) -> list[dict]:
    path = CACHE / f"{branch}_{table}_{locale}.csv"
    if refresh or not path.exists():
        url = DB2_URL.format(table=table, branch=branch, locale=locale)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
        if not data.startswith(b"ID,") and b",ID," not in data[:400] and not data.startswith(b"UiMin"):
            raise SystemExit(f"Unexpected answer for {url}: {data[:120]!r}")
        CACHE.mkdir(exist_ok=True)
        path.write_bytes(data)
        time.sleep(1)
    return list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8"))))


def lua_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--refresh", action="store_true", help="download the tables again")
    args = ap.parse_args()

    names: dict[str, set[str]] = {loc: set() for loc in LOCALES}
    cities: dict[str, dict[int, str]] = {"forever": {}, "retail": dict(RETAIL_CITY_MAPS)}
    report, spots, sizes = [], {}, {}
    for flavor, branch in BRANCHES.items():
        area = {int(r["ID"]): r for r in fetch("AreaTable", branch, "enUS", args.refresh)}
        city = {i for i, r in area.items() if int(r["Flags_0"]) & CITY_FLAG}

        def in_city(i: int) -> bool:  # the area or one of its parents is a city
            for _ in range(6):
                if i in city:
                    return True
                i = int(area[i]["ParentAreaID"]) if i in area else 0
                if not i:
                    return False
            return False

        inns = sorted(i for i in area if in_city(i)
                      and (INN_WORDS.search(area[i]["AreaName_lang"]) or i in EXTRA_INN_AREAS))
        for i in inns:
            report.append(f"  {flavor} {i} {area[i]['AreaName_lang']}")
        for loc in LOCALES:
            local = {int(r["ID"]): r["AreaName_lang"] for r in fetch("AreaTable", branch, loc, args.refresh)}
            names[loc].update(local[i].strip() for i in inns if local.get(i, "").strip())
        assignments = fetch("UiMapAssignment", branch, "enUS", args.refresh)
        regions = map_regions(assignments)
        spots[flavor] = map_spots(flavor, regions)
        sizes[flavor] = {m: (y1 - y0, x1 - x0) for m, (x0, y0, x1, y1) in regions.items()}
        if flavor == "forever":
            maps = {int(r["ID"]): r["Name_lang"] for r in fetch("UiMap", branch, "enUS", args.refresh)}
            assigned: dict[int, set[int]] = {}
            for r in assignments:
                assigned.setdefault(int(r["UiMapID"]), set()).add(int(r["AreaID"]))
            for m, areas in assigned.items():
                if m in maps and areas and areas <= city:
                    cities["forever"][m] = maps[m]

    out = ["-- GENERATED by tools/build_inns.py from the game's area tables: do not edit by hand.",
           "-- cities: maps where the whole city rests (uiMapID) -> { width, height } of the map in yards",
           "-- (true: size unknown). names: subzones of those cities that are inns, per client language",
           "-- (GetSubZoneText()). spots: city inns without a subzone: { x, y (map coordinates 0-1), radius (yards) }.",
           "KZZR_Inns = {", "  cities = {"]
    for flavor in ("forever", "retail"):
        ids = ", ".join(f"[{m}] = " + ("{ %.1f, %.1f }" % sizes[flavor][m] if m in sizes[flavor] else "true")
                        for m in sorted(cities[flavor]))
        out.append(f"    {flavor} = {{ {ids} }}, -- " + ", ".join(sorted(set(cities[flavor].values()))))
    out += ["  },", "  names = {"]
    for loc in LOCALES:
        entries = ", ".join(f"[{lua_str(n)}] = true" for n in sorted(names[loc]))
        out.append(f"    {loc} = {{ {entries} }},")
    out += ["  },", "  spots = {"]
    for flavor in ("forever", "retail"):
        out += [f"    {flavor} = {{"] + spots[flavor] + ["    },"]
    out += ["  },", "}", ""]
    OUTPUT.write_text("\n".join(out), encoding="utf-8", newline="\n")
    sys.stdout.reconfigure(encoding="utf-8")
    print("Inn subzones in cities:")
    print("\n".join(report))
    print(f"Cities: {len(cities['forever'])} on Forever, {len(cities['retail'])} on Retail")
    print(f"Wrote {OUTPUT}")


if __name__ == "__main__":
    main()
