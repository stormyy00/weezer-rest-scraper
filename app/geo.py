"""
Geocoding for UCR campus event locations.

Maps free-text location strings (e.g. "HUB 302", "Winston Chung Hall 205/206")
to (latitude, longitude) coordinates using a curated dictionary of campus
buildings, and classifies each location as on_campus / off_campus / virtual.
"""

import re
from typing import Optional, Tuple


LocationType = str  # "on_campus" | "off_campus" | "virtual"


# Coordinates manually looked up via OpenStreetMap, centered on UCR campus
# (33.9737, -117.3281). Each building maps to a (lat, lng) tuple.
# Multiple aliases share the same coordinates.
UCR_BUILDINGS: dict[str, Tuple[float, float]] = {
    # Highlander Union Building (HUB) - main student union
    "hub": (33.974284, -117.328797),
    "highlander union building": (33.974284, -117.328797),
    "highlander union hub": (33.974284, -117.328797),
    "the hub": (33.974284, -117.328797),

    # Student Success Center (SSC)
    "ssc": (33.974201, -117.330594),
    "student success center": (33.974201, -117.330594),
    "student support center": (33.974201, -117.330594),
    "student success building": (33.974201, -117.330594),

    # Winston Chung Hall (WCH) - engineering
    "wch": (33.975236, -117.326026),
    "winston chung": (33.975236, -117.326026),
    "winston chung hall": (33.975236, -117.326026),
    "chung hall": (33.975236, -117.326026),
    "spoc": (33.975236, -117.326026),  # SPOC is in WCH

    # Costo Hall - student programs (APSP, LGBTRC, MESC, NASP)
    "costo": (33.974106, -117.329232),
    "costo hall": (33.974106, -117.329232),
    "apsp": (33.974106, -117.329232),
    "asian pacific student programs": (33.974106, -117.329232),
    "lgbtrc": (33.974106, -117.329232),
    "mesc": (33.974106, -117.329232),
    "nasp": (33.974106, -117.329232),
    "native american student programs": (33.974106, -117.329232),

    # Bourns Hall - engineering
    "bourns": (33.975216, -117.326981),
    "bourns hall": (33.975216, -117.326981),

    # Student Recreation Center (SRC)
    "src": (33.975216, -117.326981),
    "student rec": (33.975216, -117.326981),
    "student rec center": (33.975216, -117.326981),
    "student recreation center": (33.975216, -117.326981),
    "student recreational center": (33.975216, -117.326981),
    "src north": (33.978888, -117.328153),
    "src north mpr": (33.978888, -117.328153),
    "src north mprc": (33.978888, -117.328153),

    # Bell Tower - iconic landmark
    "bell tower": (33.973329, -117.328167),
    "belltower": (33.973329, -117.328167),
    "bellower": (33.973329, -117.328167),  # common typo
    "campus bell tower": (33.973329, -117.328167),
    "ucr bell tower": (33.973329, -117.328167),

    # Sproul Hall - CHASS
    "sproul": (33.973329, -117.328167),
    "sproul hall": (33.973329, -117.328167),

    # Humanities & Social Sciences (HMNSS)
    "hmnss": (33.973329, -117.328167),
    "humanities and social sciences": (33.973329, -117.328167),

    # Humanities Building (separate from HMNSS)
    "humanities": (33.972804, -117.331190),
    "humn": (33.972804, -117.331190),
    "humanities building": (33.972804, -117.331190),
    "humentes": (33.972804, -117.331190),  # observed typo

    # Skye Hall
    "skye": (33.972804, -117.331190),
    "skye hall": (33.972804, -117.331190),
    "sky hall": (33.972804, -117.331190),  # observed typo

    # Watkins Hall
    "watkins": (33.972896, -117.329006),
    "watkins hall": (33.972896, -117.329006),

    # Interdisciplinary North/South (INTS / CHASS Interdisciplinary)
    "ints": (33.974889, -117.330377),
    "interdisciplinary": (33.974889, -117.330377),
    "chass interdisciplinary": (33.974889, -117.330377),
    "chass ints": (33.974889, -117.330377),
    "chass north": (33.975285, -117.330425),
    "chass interdisciplinary north": (33.975285, -117.330425),
    "chass interdisciplinary south": (33.974889, -117.330377),
    # Glen Mor - residence halls
    "glen mor": (33.977745, -117.319994),
    "glenmor": (33.977745, -117.319994),
    "glen mor pool": (33.976695, -117.320128),
    "glen mor pools": (33.976695, -117.320128),
    "glen mor fields": (33.977745, -117.319994),
    "glen mor upper fields": (33.977745, -117.319994),
    "glen mor upper field": (33.977745, -117.319994),
    "glen mor fire pit": (33.976695, -117.320128),
    "glen mor fire pits": (33.976695, -117.320128),
    "glen mor pits": (33.976695, -117.320128),

    # North District - residence halls
    "north district": (33.980067, -117.326710),
    "nd": (33.980067, -117.326710),
    "nd mpr": (33.980067, -117.326710),
    "nd mpr 1": (33.980067, -117.326710),
    "north district mpr": (33.980067, -117.326710),
    "north district field": (33.98040, -117.32510),
    "north district fields": (33.98040, -117.32510),
    "north district courtyard": (33.980067, -117.326710),
    "north district seminar room": (33.980067, -117.326710),
    "north district study lounge": (33.980067, -117.326710),

    # Rivera Library
    "rivera": (33.972495, -117.327504),
    "rivera library": (33.972495, -117.327504),
    "tomas rivera": (33.972495, -117.327504),
    "tomas rivera library": (33.972495, -117.327504),

    # Orbach Library
    "orbach": (33.974444, -117.324500),
    "orbach library": (33.974444, -117.324500),
    "orbach science library": (33.974444, -117.324500),

    # Bear's Den (in HUB)
    "bears den": (33.974568, -117.328620),
    "bear's den": (33.974568, -117.328620),
    "the barn": (33.974568, -117.328620),

    # African Student Programs (in Costo Hall area)
    "asp": (33.97444, -117.32868),
    "african student programs": (33.97444, -117.32868),
    "african students program": (33.97444, -117.32868),

    # R'Garden - community garden
    "r'garden": (33.971134, -117.335079),
    "rgarden": (33.971134, -117.335079),
    "r garden": (33.971134, -117.335079),
    "the r'garden": (33.971134, -117.335079),
    "ucr r'garden": (33.971134, -117.335079),

    # Pierce Hall
    "pierce": (33.974092, -117.327338),
    "pierce hall": (33.974092, -117.327338),

    # Olmsted Hall
    "olmsted": (33.971365, -117.327906),
    "olmsted hall": (33.971365, -117.327906),

    # Materials Science & Engineering
    "mse": (33.976188, -117.328035),
    "materials science and engineering": (33.976188, -117.328035),

    # Tartan & Tweed (in Student Services Building)
    "tartan": (33.974192, -117.329690),
    "tartan & tweed": (33.974192, -117.329690),
    "tartan and tweed": (33.974192, -117.329690),
    "tweed room": (33.974192, -117.329690),

    # Student Services Building (SSB)
    "ssb": (33.974192, -117.329690),
    "student services building": (33.974192, -117.329690),

    # Physics Building
    "physics": (33.974424, -117.325356),
    "physics building": (33.974424, -117.325356),
    "phys": (33.974424, -117.325356),

    # Alumni & Visitors Center
    "avc": (33.976775, -117.331415),
    "alumni": (33.976775, -117.331415),
    "alumni & visitors center": (33.976775, -117.331415),
    "alumni and visitors center": (33.976775, -117.331415),
    "the alumni visitor's center": (33.976775, -117.331415),

    # Pentland Hills - residence halls
    "pentland": (33.977429, -117.322977),
    "pentland hills": (33.977429, -117.322977),
    "pentland bear cave": (33.977429, -117.322977),
    "big bear cave": (33.977429, -117.322977),

    # Lothian Residence Hall
    "lothian": (33.975747, -117.322526),
    "lothian residence hall": (33.975747, -117.322526),
    "lothian den": (33.975747, -117.322526),
    "lothian's path hall": (33.975747, -117.322526),

    # Bannockburn
    "bannockburn": (33.977673, -117.332541),

    # University Lecture Hall (ULH/UNLH)
    "ulh": (33.975632, -117.328368),
    "unlh": (33.975632, -117.328368),
    "university lecture hall": (33.975632, -117.328368),

    # Campbell Hall
    "campbell": (33.971672, -117.325401),
    "campbell hall": (33.971672, -117.325401),

    # Dundee - residence halls
    "dundee": (33.978541, -117.324575),
    "dundee classrooms": (33.978541, -117.324575),

    # Anderson Hall - business / management
    "anderson": (33.97410, -117.32710),
    "anderson hall": (33.97410, -117.32710),

    # Genomics Building
    "genomics": (33.971494, -117.326163),
    "genomics building": (33.971494, -117.326163),

    # Chapman Hall
    "chapman": (33.970249, -117.326292),
    "chapman hall": (33.970249, -117.326292),

    # School of Business (SBB)
    "sbb": (33.97440, -117.32710),
    "school of business": (33.97440, -117.32710),
    "sob": (33.97440, -117.32710),
    "ucr school of business": (33.97440, -117.32710),

    # Habit Burger (on-campus location near HUB)
    "habit burger": (33.974662, -117.328314),
    "the habit": (33.974662, -117.328314),
    "habit burger grill": (33.974662, -117.328314),
    "the habit at ucr": (33.974662, -117.328314),
    "the habit burger grill": (33.974662, -117.328314),
    # Coffee Bean (in HUB)
    "coffee bean": (33.974504, -117.328081),
    "coffee bean & tea leaf": (33.974504, -117.328081),

    # Hinderaker Hall
    "hinderaker": (33.973532, -117.331586),
    "hinderaker hall": (33.973532, -117.331586),

    # Life Sciences
    "life sciences": (33.973074, -117.326732),

    # CHASS (general, when nothing more specific)
    "chass": (33.974938, -117.330422),

    # FSIC (First-gen Scholars / FSIC)
    # "fsic": (33.97398, -117.32757),

    # VRC (Veterans Resource Center)
    "vrc": (33.974233, -117.329309),
    "veterans resource center": (33.974233, -117.329309),

    # SDRC (Student Disability Resource Center)
    "sdrc": (33.974335, -117.330739),

    # Sky Room / Athletics & Dance Building
    "athletics and dance building": (33.974773, -117.329942),
    "athletic and dance building": (33.974773, -117.329942),

    # Geology
    "geo": (33.974399, -117.326211),
    "geology": (33.974399, -117.326211),

    # Chemical Sciences
    "chemical science building": (33.974413, -117.323180),
    "chemical sciences": (33.974413, -117.323180),

    # School of Medicine
    "school of medicine": (33.973745, -117.324012),
    "ucr school of medicine": (33.973745, -117.324012),

    # UCR Botanical Gardens
    "ucr botanical gardens": (33.971570, -117.320144),
    "ucr botanic gardens": (33.971570, -117.320144),
    "botanical gardens": (33.971570, -117.320144),
    "botanic garden": (33.971570, -117.320144),

    # Career Center
    "ucr career center": (33.975382, -117.328266),
    "career center": (33.975382, -117.328266),

    # University Theatre
    "university theatre": (33.971597, -117.328690),
    "university theater": (33.971597, -117.328690),
    "ucr university theatre": (33.971597, -117.328690),

    # Generic UCR campus (whole campus pin)
    "ucr": (33.97370, -117.32815),
    "ucr campus": (33.97370, -117.32815),
    "campus": (33.97370, -117.32815),
    "uc riverside": (33.97370, -117.32815),
    "university of california riverside": (33.97370, -117.32815),
    "university of california, riverside": (33.97370, -117.32815),
    "on campus": (33.97370, -117.32815),

    # AI Knoll / Aberdeen-Inverness landmarks
    "ai knoll": (33.976272, -117.326367),
    "aberdeen inverness knoll": (33.976272, -117.326367),
    "ai bowl": (33.976272, -117.326367),

    # Big Springs Parking Structure
    "big springs parking structure": (33.974938, -117.318975),
    "big springs parking": (33.974938, -117.318975),

    # # UCR Arts (downtown campus extension)
    # "ucr arts": (33.98288, -117.37479),
    # "the cheech": (33.98288, -117.37479),
    # "the cheech museum": (33.98288, -117.37479),

    # SRC Arena / MAC Gym
    "src arena": (33.978808, -117.327890),
    "mac gym": (33.978808, -117.327890),
    "src mac gym": (33.978808, -117.327890),

    # Lot landmarks (used as meet-up points)
    "lot 26": (33.970600, -117.3322460),
    "the lawn at ucr parking lot 26": (33.970600, -117.332246),
    "lot 30": (33.970600, -117.332246),  # adjacent to R'Garden

    # UCR Herbarium
    "ucr herbarium": (33.970269, -117.323910),

    # Intramural Fields
    "intramural fields": (33.977745, -117.319994),

    # School of Business Building (alt spelling)
    "school of business building": (33.969601, -117.325240),
    "ucr new business building": (33.969601, -117.325240),

    # SHCC (Student Health and Counseling Center)
    "shcc": (33.978990, -117.323384),
    "student health and counseling center": (33.978990, -117.323384),

    # ASUCR Offices (in HUB)
    "asucr offices": (33.974631, -117.328679),

    # NSBE Room (in WCH 233)
    "nsbe room": (33.975298, -117.325798),
}


# Keywords that indicate a virtual / online event
_VIRTUAL_KEYWORDS = (
    "zoom",
    "discord",
    "online",
    "virtually",
    "virtual",
    "twitch",
    "via zoom",
    "emailed to",
    "sent to paid",
    "dm us",
    "dm your",
    "@hlg_ucr",
    "twitch.tv",
    "google meet",
    "microsoft teams",
    "ms teams",
)


# Regex to split concatenated names+room numbers like "HUB302" -> "HUB 302",
# "SSC112" -> "SSC 112". Inserts a space before any digit run that follows
# 2+ letters.
_CONCAT_ROOM_RE = re.compile(r"([a-z]{2,})(\d{2,})")
# Regex to strip room numbers like "302", "A265", "1102", "205/206"
_ROOM_NUMBER_RE = re.compile(r"\b[a-z]?-?\d{2,4}[a-z]?(?:\s*/\s*\d{2,4}[a-z]?)?\b")
# Regex to strip "Room X", "Rm. X", "Room: X"
_ROOM_PREFIX_RE = re.compile(r"\b(?:room|rm\.?)\s*:?\s*[a-z]?-?\d+[a-z]?\b")
# Regex to strip parenthesized content like "(UCR)", "(HUB)"
_PARENS_RE = re.compile(r"\([^)]*\)")
# Regex to strip leading "UCR" / "UC Riverside" / "University of California Riverside"
_UCR_PREFIX_RE = re.compile(
    r"^\s*(?:ucr[\s,\-]+|uc\s+riverside[\s,\-]+|university\s+of\s+california,?\s+riverside[\s,\-]+)"
)


def _normalize(text: str) -> str:
    """Lowercase and collapse whitespace."""
    return re.sub(r"\s+", " ", text.lower().strip())


def _is_virtual(text: str) -> bool:
    """True if the location is an online/virtual event."""
    norm = _normalize(text)
    return any(keyword in norm for keyword in _VIRTUAL_KEYWORDS)


def _clean(text: str) -> str:
    """Strip room numbers, prefixes, parens, and UCR markers from a location."""
    norm = _normalize(text)
    norm = _PARENS_RE.sub(" ", norm)
    norm = _CONCAT_ROOM_RE.sub(r"\1 \2", norm)
    norm = _ROOM_PREFIX_RE.sub(" ", norm)
    norm = _ROOM_NUMBER_RE.sub(" ", norm)
    norm = _UCR_PREFIX_RE.sub("", norm)
    # Strip trailing "@ ucr", ", ucr", "- ucr"
    norm = re.sub(r"[\s,\-@]+ucr\b.*$", "", norm)
    # Strip punctuation noise
    norm = re.sub(r"[,.\-—:;]+", " ", norm)
    return re.sub(r"\s+", " ", norm).strip()


def _match_building(cleaned: str) -> Optional[Tuple[float, float]]:
    """Try to match cleaned location text against the building dictionary."""
    if not cleaned:
        return None

    # Exact match
    if cleaned in UCR_BUILDINGS:
        return UCR_BUILDINGS[cleaned]

    # Check each alias as a substring of the cleaned text. Prefer longest
    # alias to avoid "src" matching when the text is "ssc" etc.
    matches: list[Tuple[str, Tuple[float, float]]] = []
    for alias, coords in UCR_BUILDINGS.items():
        if re.search(rf"\b{re.escape(alias)}\b", cleaned):
            matches.append((alias, coords))

    if not matches:
        return None

    # Return the coords for the longest matching alias
    matches.sort(key=lambda m: len(m[0]), reverse=True)
    return matches[0][1]


def geocode_location(location_text: Optional[str]) -> Optional[Tuple[float, float]]:
    """Resolve a location string to (lat, lng) if it matches a known UCR building."""
    if not location_text:
        return None
    cleaned = _clean(location_text)
    return _match_building(cleaned)


def classify_and_geocode(
    location_text: Optional[str],
) -> Tuple[Optional[LocationType], Optional[float], Optional[float]]:
    """
    Classify a location and resolve coordinates.

    Returns (location_type, latitude, longitude):
      - ("on_campus", lat, lng) when the text matches a known UCR building
      - ("virtual", None, None) when the text is an online event
      - ("off_campus", None, None) for real but non-campus locations
      - (None, None, None) when location_text is empty/None
    """
    if not location_text or not location_text.strip():
        return None, None, None

    if _is_virtual(location_text):
        return "virtual", None, None

    coords = geocode_location(location_text)
    if coords is not None:
        return "on_campus", coords[0], coords[1]

    return "off_campus", None, None
