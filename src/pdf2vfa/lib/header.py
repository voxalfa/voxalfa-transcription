import re

from typing import List, Optional, Tuple

from .types import Header, LabeledPage, RowLabel, TextPage, TimeSignature
from .versions import Version, slice_version

HEADER_LABELS = {RowLabel.TITLE, RowLabel.IDENTIFIER, RowLabel.AUTHOR, RowLabel.META}
PERSON_LABELS = {RowLabel.AUTHOR, RowLabel.IDENTIFIER}
STOP_LABELS = {RowLabel.SOLFA, RowLabel.LYRICS, RowLabel.VERSE, RowLabel.NOTE}

TITLE_PREFIX_RE = re.compile(r"^\s*\d+\.\s*")
TITLE_SUFFIX_RE = re.compile(r"\s*=\s*\d+\s*$")
KEY_RE = re.compile(r"D[oô]\s+dia\s+([A-G])\s*([b#])?", re.I)
KEY_TIME_RE = re.compile(
    r"D[oô]\s+dia\s+.*?\s(\d{1,2})\s*/\s*(\d{1,2})", re.I
)
KEY_TEXT_RE = re.compile(r"D[oô]\s+dia", re.I)
BPM_RE = re.compile(r"\bP\s*=\s*(\d+)")

NAMED_METER_RE = re.compile(
    r"(?<![A-Za-z])([SCLPD])\s*\.?\s*M\s*\.?\s*(?:\.|D\s*\.?)?(?=\s|$|\()", re.I
)

NUM_METER_RE = re.compile(
    r"(?<![\d/])(\d{1,2}(?:\s*\.\s*\d{1,2})+)(?:\s*\.)?(?:\s*(D)\s*\.?)?(?![\d/])",
    re.I,
)

METER_COLUMN_RE = re.compile(
    r"^(?:[SCLPD]\s*\.?\s*M\s*\.?(?:D\.?)?|\.?\d{1,2}(?:\.\d{1,2})+\.?|"
    r"\.?\d{1,2}\.?)\s*(?:\([^)]*\))?\s*\.?$",
    re.I,
)

TRAILING_METER_RE = re.compile(
    r"\s*(?:[SCLPD]\.?M\.?(?:\.?D\.?)?|(?<!\d)\d{1,2}(?:\.\d{1,2})+\.?\s*D?\.?)\s*$",
    re.I,
)

TEMPO_GROUPS = {
    60: ["mangingina", "mitalaho", "mitaraina", "miadanadana"],
    70: ["miadana", "malefadefaka", "malefaka"],
    76: ["moramora", "mamelovelo"],
    80: ["mieritreritra"],
    84: ["milantolanto", "milanto"],
    90: ["milamindamina", "milamina", "malaladalaka", "antonontonona"],
    96: ["antonony", "moderato", "matotra", "matomatotra", "manainga", "manantena"],
    100: ["vonona"],
    108: ["marisika", "marisidrisika"],
    112: ["mavitrika", "mavitribitrika", "mientanentana", "faly", "falifaly", "kinga"],
    120: ["tsotsotra", "faingana"],
    132: ["faingampaingana", "faingampaigana"],
}

TEMPO_BPM = {name: bpm for bpm, names in TEMPO_GROUPS.items() for name in names}
TEMPO_LABELS = "|".join(sorted(TEMPO_BPM, key=len, reverse=True))
TEMPO_RE = re.compile(rf"\b({TEMPO_LABELS})\b", re.I)
IGNORED_RE = re.compile(r"^(?:D\.?\s?[CS]\.?|Farany|ppp?|ff{1,2}|mp|mf|p|f)$", re.I)


RIGHT_COLUMN_INDENT = 35
DEFAULT_TEMPO = 100


def split_columns(text: str) -> List[Tuple[int, str]]:
    return [
        (match.start(), match.group().strip())
        for match in re.finditer(r"\S.*?(?=\s{3,}|$)", text)
    ]


def normalize_key(raw: str) -> Optional[str]:
    match = re.match(r"([A-G])\s*([b#])?", raw.strip(), re.I)

    if not match:
        return None

    note, accidental = match.groups()

    return note.upper() + (accidental.lower() if accidental == "b" else accidental or "")


def normalize_meter(raw: str) -> Optional[str]:
    text = " ".join(raw.split())

    named = re.match(r"^([SCLPD])\s*\.?\s*M\s*\.?\s*(D)?", text, re.I)

    if named:
        return f"{named.group(1).upper()}.M" + (".D" if named.group(2) else "")

    doubled = bool(re.search(r"\bD\.?$", text, re.I))
    text = re.sub(r"\bD\.?$", "", text, flags=re.I)
    groups = re.findall(r"\d{1,2}", text)

    if not groups:
        return None

    if all(len(group) == 2 and int(group) > 20 for group in groups):
        groups = [digit for group in groups for digit in group]

    return ".".join(groups) + (".D" if doubled else "")


def is_meter_column(column: str) -> bool:
    return bool(METER_COLUMN_RE.match(column.strip()))


def extract_meter(columns: List[Tuple[int, str]]) -> Optional[str]:
    for _, column in columns:
        if is_meter_column(column):
            for pattern in (NAMED_METER_RE, NUM_METER_RE):
                match = pattern.search(column)

                if match:
                    meter = normalize_meter(match.group(0))

                    if meter:
                        return meter
        else:
            match = TRAILING_METER_RE.search(column)

            if match:
                meter = normalize_meter(match.group(0))

                if meter:
                    return meter

    return None


def parse_tempo(text: str) -> Optional[int]:
    bpm = BPM_RE.search(text)

    if bpm:
        return int(bpm.group(1))

    tempo = TEMPO_RE.search(text)

    if tempo:
        return TEMPO_BPM[tempo.group(1).lower()]

    return None


def parse_meta(text: str):
    match = KEY_RE.search(text)

    if not match:
        return None, None, None

    key = normalize_key(match.group(1) + (match.group(2) or ""))
    time_match = KEY_TIME_RE.search(text)
    time_signature = (
        TimeSignature(int(time_match.group(1)), int(time_match.group(2)))
        if time_match
        else None
    )

    return key, time_signature, parse_tempo(text)


def is_meta_field(column: str) -> bool:
    return bool(
        KEY_TEXT_RE.search(column)
        or re.fullmatch(r"\d{1,2}\s*/\s*\d{1,2}", column)
        or BPM_RE.search(column)
        or TEMPO_RE.search(column)
        or IGNORED_RE.match(column)
    )


def clean_person(column: str) -> str:
    if not column or re.fullmatch(r"\(\d+\)", column) or IGNORED_RE.match(column):
        return ""
    if is_meter_column(column):
        return ""
    return TRAILING_METER_RE.sub("", column).strip()


def add_person(part: str, target: List[str]):
    if not part:
        return

    cont = bool(target) and (
        part.startswith(("(", "-")) or part[0].isdigit() or target[-1].endswith(",")
    )

    if cont:
        target[-1] = f"{target[-1]} {part}"
    elif any(char.isalpha() for char in part):
        target.append(part)


def collect_people(
    columns: List[Tuple[int, str]], label: RowLabel, authors: List[str], composers: List[str]
):
    if label == RowLabel.META:
        for _, column in columns:
            if is_meta_field(column) or is_meter_column(column):
                continue
            add_person(clean_person(column), composers)
        return

    for offset, column in columns:
        part = clean_person(column)
        if not part:
            continue
        target = composers if offset >= RIGHT_COLUMN_INDENT else authors
        add_person(part, target)


def extract_header(
    text_page: TextPage,
    labeled_page: LabeledPage,
    params=None,
    skip_marker_line: bool = False,
) -> Header:
    title = ""
    authors: List[str] = []
    composers: List[str] = []
    key = None
    time_signature = None
    meter = None
    tempo = None

    for row_index, (text, label) in enumerate(zip(text_page.rows, labeled_page.rows)):
        if label in STOP_LABELS:
            break
        if label == RowLabel.MARKER:
            tempo = tempo if tempo is not None else parse_tempo(text)
            continue
        if label not in HEADER_LABELS:
            continue
        if skip_marker_line and row_index == 0 and label == RowLabel.IDENTIFIER:
            continue

        columns = split_columns(text)

        if label == RowLabel.TITLE:
            title = TITLE_PREFIX_RE.sub("", " ".join(text.split()))
            title = " ".join(TITLE_SUFFIX_RE.sub("", title).split())
            continue

        if meter is None:
            meter = extract_meter(columns)

        if label == RowLabel.META and (
            key is None or time_signature is None or tempo is None
        ):
            parsed_key, parsed_time, parsed_tempo = parse_meta(text)
            key = key or parsed_key
            time_signature = time_signature or parsed_time
            tempo = tempo if tempo is not None else parsed_tempo

        if label in PERSON_LABELS or label == RowLabel.META:
            if not re.match(r"^\s*\d+\.\s+", text):
                collect_people(columns, label, authors, composers)

    if params is not None and getattr(params, "time_signature", None):
        time_signature = params.time_signature

    return Header(
        title=title,
        author=authors or None,
        composer=composers or None,
        key=key or "C",
        time_signature=time_signature or TimeSignature(4, 4),
        meter=meter,
        tempo=tempo,
    )


def extract_headers(
    text_pages: List[TextPage],
    labeled_pages: List[LabeledPage],
    versions: List[Version],
    params=None,
) -> List[Header]:
    headers = []
    for index, version in enumerate(versions):
        next_version = versions[index + 1] if index + 1 < len(versions) else None
        version_text, version_labels = slice_version(
            text_pages, labeled_pages, version, next_version
        )
        header = extract_header(
            version_text, version_labels, params, skip_marker_line=index > 0
        )

        if not header.title and headers:
            header.title = headers[0].title
        headers.append(header)

    return headers


def quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def format_names(names: List[str]) -> str:
    if len(names) == 1:
        return quote(names[0])
    return "{" + ", ".join(quote(name) for name in names) + "}"


def format_header(header: Header) -> str:
    lines = [f"[#] title={quote(header.title)}"]

    for name in ("author", "composer"):
        value = getattr(header, name)
        if value:
            lines.append(f"[#] {name}={format_names(value)}")

    if header.meter is not None:
        lines.append(f"[#] meter={quote(header.meter)}")

    lines.append('[#] language="mg"')

    tempo = header.tempo if header.tempo is not None else DEFAULT_TEMPO

    params = [
        f"key={{{header.key}}}",
        f"time={{{header.time_signature.top},{header.time_signature.bottom}}}",
        f"tempo={{{tempo}}}",
        f"voices={{{','.join(header.voices)}}}",
    ]

    lines.append("")
    lines.append("[$] " + " | ".join(params))
    lines.append("")
    lines.append("---")

    return "\n".join(lines) + "\n"
