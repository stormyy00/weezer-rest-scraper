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
    "hub": (33.97291, -117.32867),
    "highlander union building": (33.97291, -117.32867),
    "highlander union hub": (33.97291, -117.32867),
    "the hub": (33.97291, -117.32867),

    # Student Success Center (SSC)
    "ssc": (33.97398, -117.32757),
    "student success center": (33.97398, -117.32757),
    "student support center": (33.97398, -117.32757),
    "student success building": (33.97398, -117.32757),

    # Winston Chung Hall (WCH) - engineering
    "wch": (33.97561, -117.32826),
    "winston chung": (33.97561, -117.32826),
    "winston chung hall": (33.97561, -117.32826),
    "chung hall": (33.97561, -117.32826),
    "spoc": (33.97561, -117.32826),  # SPOC is in WCH

    # Costo Hall - student programs (APSP, LGBTRC, MESC, NASP)
    "costo": (33.97444, -117.32868),
    "costo hall": (33.97444, -117.32868),
    "apsp": (33.97444, -117.32868),
    "asian pacific student programs": (33.97444, -117.32868),
    "lgbtrc": (33.97444, -117.32868),
    "mesc": (33.97444, -117.32868),
    "nasp": (33.97444, -117.32868),
    "native american student programs": (33.97444, -117.32868),

    # Bourns Hall - engineering
    "bourns": (33.97488, -117.32856),
    "bourns hall": (33.97488, -117.32856),

    # Student Recreation Center (SRC)
    "src": (33.97529, -117.32543),
    "student rec": (33.97529, -117.32543),
    "student rec center": (33.97529, -117.32543),
    "student recreation center": (33.97529, -117.32543),
    "student recreational center": (33.97529, -117.32543),
    "src north": (33.97582, -117.32505),
    "src north mpr": (33.97582, -117.32505),
    "src north mprc": (33.97582, -117.32505),

    # Bell Tower - iconic landmark
    "bell tower": (33.97380, -117.32815),
    "belltower": (33.97380, -117.32815),
    "bellower": (33.97380, -117.32815),  # common typo
    "campus bell tower": (33.97380, -117.32815),
    "ucr bell tower": (33.97380, -117.32815),

    # Sproul Hall - CHASS
    "sproul": (33.97462, -117.32937),
    "sproul hall": (33.97462, -117.32937),

    # Humanities & Social Sciences (HMNSS)
    "hmnss": (33.97410, -117.32955),
    "humanities and social sciences": (33.97410, -117.32955),

    # Humanities Building (separate from HMNSS)
    "humanities": (33.97447, -117.32970),
    "humn": (33.97447, -117.32970),
    "humanities building": (33.97447, -117.32970),
    "humentes": (33.97447, -117.32970),  # observed typo

    # Skye Hall
    "skye": (33.97415, -117.32785),
    "skye hall": (33.97415, -117.32785),
    "sky hall": (33.97415, -117.32785),  # observed typo

    # Watkins Hall
    "watkins": (33.97350, -117.32925),
    "watkins hall": (33.97350, -117.32925),

    # Interdisciplinary North/South (INTS / CHASS Interdisciplinary)
    "ints": (33.97376, -117.32895),
    "interdisciplinary": (33.97376, -117.32895),
    "chass interdisciplinary": (33.97376, -117.32895),
    "chass ints": (33.97376, -117.32895),
    "chass north": (33.97385, -117.32905),
    "chass interdisciplinary north": (33.97385, -117.32905),
    "chass interdisciplinary south": (33.97365, -117.32885),

    # Glen Mor - residence halls
    "glen mor": (33.97645, -117.32355),
    "glenmor": (33.97645, -117.32355),
    "glen mor pool": (33.97645, -117.32355),
    "glen mor pools": (33.97645, -117.32355),
    "glen mor fields": (33.97670, -117.32395),
    "glen mor upper fields": (33.97680, -117.32400),
    "glen mor upper field": (33.97680, -117.32400),
    "glen mor fire pit": (33.97650, -117.32380),
    "glen mor fire pits": (33.97650, -117.32380),
    "glen mor pits": (33.97650, -117.32380),

    # North District - residence halls
    "north district": (33.97810, -117.32475),
    "nd": (33.97810, -117.32475),
    "nd mpr": (33.97810, -117.32475),
    "nd mpr 1": (33.97810, -117.32475),
    "north district mpr": (33.97810, -117.32475),
    "north district field": (33.97840, -117.32510),
    "north district fields": (33.97840, -117.32510),
    "north district courtyard": (33.97810, -117.32475),
    "north district seminar room": (33.97810, -117.32475),
    "north district study lounge": (33.97810, -117.32475),

    # Rivera Library
    "rivera": (33.97410, -117.32820),
    "rivera library": (33.97410, -117.32820),
    "tomas rivera": (33.97410, -117.32820),
    "tomas rivera library": (33.97410, -117.32820),

    # Orbach Library
    "orbach": (33.97485, -117.32815),
    "orbach library": (33.97485, -117.32815),
    "orbach science library": (33.97485, -117.32815),

    # Bear's Den (in HUB)
    "bears den": (33.97291, -117.32867),
    "bear's den": (33.97291, -117.32867),
    "the barn": (33.97291, -117.32867),

    # African Student Programs (in Costo Hall area)
    "asp": (33.97444, -117.32868),
    "african student programs": (33.97444, -117.32868),
    "african students program": (33.97444, -117.32868),

    # R'Garden - community garden
    "r'garden": (33.97870, -117.33270),
    "rgarden": (33.97870, -117.33270),
    "r garden": (33.97870, -117.33270),
    "the r'garden": (33.97870, -117.33270),
    "ucr r'garden": (33.97870, -117.33270),

    # Pierce Hall
    "pierce": (33.97370, -117.32890),
    "pierce hall": (33.97370, -117.32890),

    # Olmsted Hall
    "olmsted": (33.97515, -117.32890),
    "olmsted hall": (33.97515, -117.32890),

    # Materials Science & Engineering
    "mse": (33.97525, -117.32790),
    "materials science and engineering": (33.97525, -117.32790),

    # Tartan & Tweed (in Student Services Building)
    "tartan": (33.97398, -117.32757),
    "tartan & tweed": (33.97398, -117.32757),
    "tartan and tweed": (33.97398, -117.32757),
    "tweed room": (33.97398, -117.32757),

    # Student Services Building (SSB)
    "ssb": (33.97398, -117.32757),
    "student services building": (33.97398, -117.32757),

    # Physics Building
    "physics": (33.97540, -117.32835),
    "physics building": (33.97540, -117.32835),
    "phys": (33.97540, -117.32835),

    # Alumni & Visitors Center
    "avc": (33.97640, -117.33015),
    "alumni": (33.97640, -117.33015),
    "alumni & visitors center": (33.97640, -117.33015),
    "alumni and visitors center": (33.97640, -117.33015),
    "the alumni visitor's center": (33.97640, -117.33015),

    # Pentland Hills - residence halls
    "pentland": (33.97735, -117.32285),
    "pentland hills": (33.97735, -117.32285),
    "pentland bear cave": (33.97735, -117.32285),
    "big bear cave": (33.97735, -117.32285),

    # Lothian Residence Hall
    "lothian": (33.97670, -117.32310),
    "lothian residence hall": (33.97670, -117.32310),
    "lothian den": (33.97670, -117.32310),
    "lothian's path hall": (33.97670, -117.32310),

    # Bannockburn
    "bannockburn": (33.97720, -117.32340),

    # University Lecture Hall (ULH/UNLH)
    "ulh": (33.97345, -117.32835),
    "unlh": (33.97345, -117.32835),
    "university lecture hall": (33.97345, -117.32835),

    # Campbell Hall
    "campbell": (33.97505, -117.32935),
    "campbell hall": (33.97505, -117.32935),

    # Dundee - residence halls
    "dundee": (33.97705, -117.32395),
    "dundee classrooms": (33.97705, -117.32395),

    # Anderson Hall - business / management
    "anderson": (33.97410, -117.32710),
    "anderson hall": (33.97410, -117.32710),

    # Genomics Building
    "genomics": (33.97625, -117.33165),
    "genomics building": (33.97625, -117.33165),

    # Chapman Hall
    "chapman": (33.97480, -117.32905),
    "chapman hall": (33.97480, -117.32905),

    # School of Business (SBB)
    "sbb": (33.97440, -117.32710),
    "school of business": (33.97440, -117.32710),
    "sob": (33.97440, -117.32710),
    "ucr school of business": (33.97440, -117.32710),

    # Habit Burger (on-campus location near HUB)
    "habit burger": (33.97275, -117.32850),
    "the habit": (33.97275, -117.32850),
    "habit burger grill": (33.97275, -117.32850),
    "the habit at ucr": (33.97275, -117.32850),
    "the habit burger grill": (33.97275, -117.32850),

    # Coffee Bean (in HUB)
    "coffee bean": (33.97291, -117.32867),
    "coffee bean & tea leaf": (33.97291, -117.32867),

    # Hinderaker Hall
    "hinderaker": (33.97385, -117.32830),
    "hinderaker hall": (33.97385, -117.32830),

    # Life Sciences
    "life sciences": (33.97570, -117.32905),

    # CHASS (general, when nothing more specific)
    "chass": (33.97410, -117.32955),

    # FSIC (First-gen Scholars / FSIC)
    "fsic": (33.97398, -117.32757),

    # VRC (Veterans Resource Center)
    "vrc": (33.97398, -117.32757),
    "veterans resource center": (33.97398, -117.32757),

    # SDRC (Student Disability Resource Center)
    "sdrc": (33.97398, -117.32757),

    # Sky Room / Athletics & Dance Building
    "athletics and dance building": (33.97565, -117.32525),
    "athletic and dance building": (33.97565, -117.32525),

    # Geology
    "geo": (33.97565, -117.32905),
    "geology": (33.97565, -117.32905),

    # Chemical Sciences
    "chemical science building": (33.97540, -117.32955),
    "chemical sciences": (33.97540, -117.32955),

    # School of Medicine
    "school of medicine": (33.97505, -117.33240),
    "ucr school of medicine": (33.97505, -117.33240),

    # UCR Botanical Gardens
    "ucr botanical gardens": (33.96900, -117.32160),
    "ucr botanic gardens": (33.96900, -117.32160),
    "botanical gardens": (33.96900, -117.32160),
    "botanic garden": (33.96900, -117.32160),

    # Career Center
    "ucr career center": (33.97398, -117.32757),
    "career center": (33.97398, -117.32757),

    # University Theatre
    "university theatre": (33.97480, -117.32910),
    "university theater": (33.97480, -117.32910),
    "ucr university theatre": (33.97480, -117.32910),

    # Generic UCR campus (whole campus pin)
    "ucr": (33.97370, -117.32815),
    "ucr campus": (33.97370, -117.32815),
    "campus": (33.97370, -117.32815),
    "uc riverside": (33.97370, -117.32815),
    "university of california riverside": (33.97370, -117.32815),
    "university of california, riverside": (33.97370, -117.32815),
    "on campus": (33.97370, -117.32815),

    # AI Knoll / Aberdeen-Inverness landmarks
    "ai knoll": (33.97600, -117.32650),
    "aberdeen inverness knoll": (33.97600, -117.32650),
    "ai bowl": (33.97600, -117.32650),

    # Big Springs Parking Structure
    "big springs parking structure": (33.97900, -117.33200),
    "big springs parking": (33.97900, -117.33200),

    # UCR Arts (downtown campus extension)
    "ucr arts": (33.98288, -117.37479),
    "the cheech": (33.98288, -117.37479),
    "the cheech museum": (33.98288, -117.37479),

    # SRC Arena / MAC Gym
    "src arena": (33.97529, -117.32543),
    "mac gym": (33.97529, -117.32543),
    "src mac gym": (33.97529, -117.32543),

    # Lot landmarks (used as meet-up points)
    "lot 26": (33.97225, -117.32700),
    "the lawn at ucr parking lot 26": (33.97225, -117.32700),
    "lot 30": (33.97870, -117.33270),  # adjacent to R'Garden

    # UCR Herbarium
    "ucr herbarium": (33.97560, -117.33135),

    # Intramural Fields
    "intramural fields": (33.97580, -117.32430),

    # School of Business Building (alt spelling)
    "school of business building": (33.97440, -117.32710),
    "ucr new business building": (33.97440, -117.32710),

    # SHCC (Student Health and Counseling Center)
    "shcc": (33.97520, -117.32550),
    "student health and counseling center": (33.97520, -117.32550),

    # ASUCR Offices (in HUB)
    "asucr offices": (33.97291, -117.32867),

    # NSBE Room (in WCH 233)
    "nsbe room": (33.97561, -117.32826),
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
