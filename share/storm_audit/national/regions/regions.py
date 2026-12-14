#!/usr/bin/env python3
"""Thunderstorm regions of South Africa - FIRST DRAFT (2026-12-10).  stdlib only, importable.

    from regions import region, REGIONS
    region(-29.86, 31.03)  ->  "kzn_coast"

THE BOUNDARIES ARE A FIRST DRAFT DRAWN BY JUDGEMENT from general geographic knowledge (straight boxes
and a few sloped lines, no measured data, no official borders).  They follow where thunderstorms are
EXPECTED to behave differently (plateau / escarpment / lowveld / coast / winter-rain area), not the
provincial borders, and must be refined from the recorded national data.  A place within ~30 km of a
boundary could fairly belong to either side.  Lesotho and Eswatini are folded into the neighbouring
region; everything else outside the rough outline of the country (sea, Namibia, Botswana, Zimbabwe,
Mozambique) is "outside".
"""

REGIONS = {
    "gauteng":      "Gauteng / central Highveld (Pretoria, Johannesburg, Vaal Triangle), ~1300-1700 m",
    "mpu_highveld": "Mpumalanga Highveld and the escarpment edge (Witbank, Ermelo, Belfast, Lydenburg), ~1500-2000 m",
    "lowveld":      "Lowveld below the escarpment incl. Kruger and Eswatini (Nelspruit, Skukuza, Phalaborwa), ~200-800 m",
    "limpopo":      "Limpopo plateau and bushveld (Polokwane, Lephalale, Bela-Bela, Musina, Tzaneen)",
    "north_west":   "North West / western Highveld (Rustenburg, Mafikeng, Klerksdorp, Vryburg)",
    "free_state":   "Free State, Kimberley area and the Lesotho lowlands (Bloemfontein, Welkom, Bethlehem, Maseru)",
    "kzn_interior": "KZN Midlands, northern KZN interior, Drakensberg and the Lesotho highlands (Pietermaritzburg, Ladysmith, Newcastle)",
    "kzn_coast":    "KZN coastal belt, within ~60 km of the sea (Durban, Richards Bay, Port Shepstone)",
    "ecape":        "Eastern Cape interior and Wild Coast (East London, Mthatha, Queenstown, Cradock)",
    "south_coast":  "South coast / Garden Route / Little Karoo, all-year rain (George, Knysna, Oudtshoorn, Gqeberha)",
    "karoo_ncape":  "Northern Cape, Kalahari and Great Karoo (Upington, Springbok, Kuruman, De Aar, Beaufort West)",
    "wcape":        "South-western Cape, winter-rain area (Cape Town, Worcester, Vredenburg, Swellendam)",
    "outside":      "Sea and neighbouring countries (catch-all)",
}

# Rough outline of South Africa incl. Lesotho and Eswatini, (lat, lon); the coast is pushed ~10-15 km out to sea
# so that coastal towns fall inside.
_OUTLINE = [
    (-28.60, 16.30), (-28.20, 17.20), (-28.35, 20.00), (-24.75, 20.00), (-26.45, 20.60), (-26.90, 20.70),
    (-26.80, 22.00), (-25.95, 22.75), (-25.55, 23.50), (-25.80, 25.00), (-25.60, 25.60), (-24.70, 25.85),
    (-24.25, 26.45), (-23.65, 27.00), (-23.00, 27.90), (-22.15, 29.20), (-22.10, 30.00), (-22.30, 31.35),
    (-23.90, 31.95), (-25.45, 32.05), (-26.80, 32.15), (-26.80, 33.05), (-27.50, 32.85), (-28.40, 32.58),
    (-28.85, 32.25), (-29.90, 31.20), (-30.80, 30.62), (-31.70, 29.70), (-33.10, 28.08), (-33.72, 26.95),
    (-34.15, 25.80), (-34.32, 24.85), (-34.20, 23.40), (-34.30, 22.20), (-34.95, 20.00), (-34.55, 19.20),
    (-34.50, 18.35), (-33.90, 18.20), (-33.05, 17.70), (-32.10, 18.15), (-31.00, 17.55), (-30.30, 17.10),
    (-29.25, 16.70),
]

# Longitude of the KZN coastline at a few latitudes (for the "within ~60 km of the sea" belt)
_KZN_COAST = [(-31.10, 30.15), (-30.75, 30.46), (-29.87, 31.05), (-29.30, 31.45), (-28.80, 32.10),
              (-28.40, 32.42), (-27.50, 32.70), (-26.85, 32.90)]


def _inside(lat, lon, poly):
    ins, j = False, len(poly) - 1
    for i in range(len(poly)):
        (ya, xa), (yb, xb) = poly[i], poly[j]
        if (xa > lon) != (xb > lon) and lat < (yb - ya) * (lon - xa) / ((xb - xa) or 1e-12) + ya:
            ins = not ins
        j = i
    return ins


def _kzn_coast_lon(lat):
    c = _KZN_COAST
    if lat <= c[0][0]:
        return c[0][1]
    for (la0, lo0), (la1, lo1) in zip(c, c[1:]):
        if la0 <= lat <= la1:
            return lo0 + (lo1 - lo0) * (lat - la0) / (la1 - la0)
    return c[-1][1]


def region(lat, lon):
    """Short region name for a position (decimal degrees, south negative)."""
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return "outside"
    if not _inside(lat, lon, _OUTLINE):
        return "outside"
    # ---- the Cape ----
    if (lat < -33.2 and lon < 20.5) or (lat < -31.0 and lon < 19.6):
        return "wcape"
    if lat < -33.3 and lon < 26.5:
        return "south_coast"
    if lon < 24.0 or (lat < -30.6 and lon < 25.5):
        return "karoo_ncape"
    if lat < -31.1 or (lat < -30.6 and lon < 29.0):
        return "ecape"
    # ---- north-east low ground ----
    if lat >= -27.4 and lon >= (30.75 if lat >= -26.0 else 31.0):
        return "lowveld"
    # ---- KZN (south of -27.4, east of the Free State line) ----
    fs_east = 29.5 if lat >= -28.6 else 28.3          # Harrismith stays Free State; Lesotho highlands go with the Drakensberg
    if lat < -27.4 and lon >= fs_east:
        return "kzn_coast" if lon >= _kzn_coast_lon(lat) - 0.6 else "kzn_interior"
    # ---- the plateau ----
    if lon < 27.4:
        if lat >= -24.6:
            return "limpopo"
        return "north_west" if lat >= -27.5 else "free_state"
    if lon < 28.9:
        if lat >= -25.1:
            return "limpopo"
        return "gauteng" if lat >= -27.0 else "free_state"
    if lat >= -24.9:
        return "limpopo"
    if lat >= -27.4:
        return "mpu_highveld"
    return "free_state"


_TOWNS = [  # (name, lat, lon, region expected by the author) - approximate town positions from memory
    ("Pretoria", -25.75, 28.19, "gauteng"), ("Johannesburg", -26.20, 28.04, "gauteng"), ("Vereeniging", -26.67, 27.93, "gauteng"),
    ("Witbank/eMalahleni", -25.87, 29.23, "mpu_highveld"), ("Ermelo", -26.53, 29.98, "mpu_highveld"), ("Lydenburg", -25.10, 30.45, "mpu_highveld"),
    ("Nelspruit/Mbombela", -25.47, 30.97, "lowveld"), ("Skukuza", -24.99, 31.59, "lowveld"), ("Phalaborwa", -23.94, 31.14, "lowveld"),
    ("Polokwane", -23.90, 29.45, "limpopo"), ("Musina", -22.34, 30.04, "limpopo"), ("Lephalale", -23.68, 27.70, "limpopo"),
    ("Rustenburg", -25.67, 27.24, "north_west"), ("Mafikeng", -25.86, 25.64, "north_west"), ("Klerksdorp", -26.87, 26.67, "north_west"),
    ("Bloemfontein", -29.12, 26.21, "free_state"), ("Welkom", -27.98, 26.73, "free_state"), ("Bethlehem", -28.23, 28.31, "free_state"),
    ("Kimberley", -28.74, 24.76, "free_state"), ("Harrismith", -28.27, 29.13, "free_state"),
    ("Pietermaritzburg", -29.60, 30.38, "kzn_interior"), ("Ladysmith", -28.56, 29.78, "kzn_interior"), ("Newcastle", -27.76, 29.93, "kzn_interior"),
    ("Durban", -29.86, 31.03, "kzn_coast"), ("Richards Bay", -28.78, 32.04, "kzn_coast"), ("Port Shepstone", -30.74, 30.45, "kzn_coast"),
    ("East London", -33.02, 27.90, "ecape"), ("Mthatha", -31.59, 28.78, "ecape"), ("Queenstown", -31.90, 26.88, "ecape"),
    ("Gqeberha/Port Elizabeth", -33.96, 25.60, "south_coast"), ("George", -33.96, 22.46, "south_coast"),
    ("Upington", -28.45, 21.25, "karoo_ncape"), ("Springbok", -29.66, 17.89, "karoo_ncape"), ("Beaufort West", -32.35, 22.58, "karoo_ncape"),
    ("De Aar", -30.65, 24.01, "karoo_ncape"),
    ("Cape Town", -33.92, 18.42, "wcape"), ("Worcester", -33.65, 19.45, "wcape"),
    ("Maseru (Lesotho)", -29.31, 27.48, "free_state"), ("Mbabane (Eswatini)", -26.32, 31.14, "lowveld"),
    ("Gaborone (Botswana)", -24.65, 25.91, "outside"), ("Maputo (Mozambique)", -25.97, 32.57, "outside"),
    ("Windhoek (Namibia)", -22.56, 17.08, "outside"), ("Sea 100 km off Durban", -30.20, 32.00, "outside"),
]


def selftest():
    bad = 0
    print("Region table - FIRST DRAFT by judgement, to be refined from data\n")
    print("%-26s %8s %8s  %-13s %s" % ("town", "lat", "lon", "region", "check"))
    for name, la, lo, want in _TOWNS:
        got = region(la, lo)
        ok = got == want
        bad += not ok
        print("%-26s %8.2f %8.2f  %-13s %s" % (name, la, lo, got, "ok" if ok else "EXPECTED " + want))
    print("\n%d towns, %d not as the author expected" % (len(_TOWNS), bad))
    print("\nRegions:")
    for k, v in REGIONS.items():
        print("  %-13s %s" % (k, v))
    return bad


if __name__ == "__main__":
    import sys
    if len(sys.argv) == 3:
        print(region(float(sys.argv[1]), float(sys.argv[2])))
    else:
        sys.exit(1 if selftest() else 0)
