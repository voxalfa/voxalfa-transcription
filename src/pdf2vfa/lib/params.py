import bisect
import re

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from .header import normalize_key, parse_tempo
from .types import (
    LabeledPage,
    RowLabel,
    SVGPathKind,
    SystemContext,
    TextPage,
)
from .versions import Version, version_rows

DYNAMICS = {"ppp", "pp", "p", "mp", "mf", "f", "ff", "fff", "sfz", "sf"}

TEMPO_MARKERS = {
    "rit": "rit",
    "ritard": "rit",
    "ritardando": "rit",
    "rall": "rall",
    "rallentando": "rall",
    "accel": "accel",
    "accelerando": "accel",
}

TIME_MARKER_RE = re.compile(r"(\d{1,2})\s*/\s*(\d{1,2})")
SEGNO_RE = re.compile(r"\$(\d*)")
JUMP_RE = re.compile(r"^D\.?\s*([CS])", re.I)
KEY_MARKER_RE = re.compile(r"^([A-G])\s*([b#])?$", re.I)
BPM_MARKER_RE = re.compile(r"^P\s*=\s*(\d+)$", re.I)
PROGRESSIVE_TEMPOS = {"rit", "rall", "accel"}


@dataclass()
class Marker:
    kind: str
    value: str
    index: int
    page: int
    x: float
    y: float
    end_x: Optional[float] = None


@dataclass()
class SectionParams:
    time: Optional[Tuple[int, int]] = None
    voices: Optional[List[int]] = None
    keys: List[Tuple[str, int]] = field(default_factory=list)
    tempos: List[Tuple[str, float, Optional[float]]] = field(default_factory=list)
    double_barlines: List[float] = field(default_factory=list)
    dynamics: List[Tuple[str, float, Optional[float]]] = field(default_factory=list)
    marks: List[Tuple[str, float]] = field(default_factory=list)
    jumps: List[Tuple[str, Optional[float]]] = field(default_factory=list)
    touches: List[Tuple[str, int]] = field(default_factory=list)


def format_index(value: float) -> str:
    if abs(value - round(value)) < 1e-4:
        return str(int(round(value)))

    return f"{value:.3f}".rstrip("0").rstrip(".")


def sort_unique(items):
    return sorted(
        set(items),
        key=lambda item: (item[1] is None, item[1] or 0),
    )


def context_positions(context: SystemContext, positions):
    result = []
    end_section = context.start_section + context.measure_count

    for section_index in range(context.start_section, end_section):
        if section_index >= len(positions):
            continue

        for x, note_index in positions[section_index]:
            result.append((x, section_index, note_index))

    return result


def section_notes(note_positions, section_index: int):
    if note_positions is None or section_index >= len(note_positions):
        return []

    return note_positions[section_index]


def parse_marker(label, text: str, page: int, x: float, y: float):
    text = text.strip()

    if label == RowLabel.MARKER:
        match = TIME_MARKER_RE.fullmatch(text)

        if match:
            return Marker("time", f"{match.group(1)},{match.group(2)}", 0, page, x, y)

    match = SEGNO_RE.search(text)

    if match:
        index = int(match.group(1)) if match.group(1) else 0
        return Marker("mark", "S", index, page, x, y)

    match = JUMP_RE.match(text)

    if match:
        value = "DC" if match.group(1).upper() == "C" else "DS"
        return Marker("jump", value, 0, page, x, y)

    word = text.strip(".,;:…").lower()

    if word in TEMPO_MARKERS:
        return Marker("tempo", TEMPO_MARKERS[word], 0, page, x, y)

    dynamic = text.strip(".,;:")

    if dynamic in DYNAMICS:
        return Marker("dynamic", dynamic, 0, page, x, y)

    return None


def parse_key_markers(words, page: int, y: float) -> List[Marker]:
    markers = []
    items = sorted(words, key=lambda word: word.box.x1)
    index = 0

    while index + 2 < len(items):
        first = items[index].text.strip().lower()
        second = items[index + 1].text.strip().lower()

        if first not in ("do", "dô") or second != "dia":
            index += 1
            continue

        raw_key = items[index + 2].text.strip()
        match = KEY_MARKER_RE.match(raw_key)

        if not match:
            index += 1
            continue

        consumed = 3

        if not match.group(2) and index + 3 < len(items):
            accidental = items[index + 3].text.strip().lower()

            if accidental in ("b", "#"):
                raw_key += accidental
                consumed = 4

        key = normalize_key(raw_key)

        if key is None:
            index += 1
            continue

        markers.append(Marker("key", key, 0, page, items[index].box.x1, y))
        index += consumed

    return markers


def parse_tempo_markers(words, page: int, y: float) -> List[Marker]:
    items = sorted(words, key=lambda word: word.box.x1)
    bpm_markers = []

    for word in items:
        match = BPM_MARKER_RE.match(word.text.strip())

        if match:
            bpm_markers.append(
                Marker("tempo", match.group(1), 0, page, word.box.x1, y)
            )

    if bpm_markers:
        return bpm_markers

    for word in items:
        bpm = parse_tempo(word.text)

        if bpm is not None:
            return [Marker("tempo", str(bpm), 0, page, word.box.x1, y)]

    return []


def collect_markers(
    pages,
    text_pages: List[TextPage],
    labeled_pages: List[LabeledPage],
    version: Version,
    next_version: Optional[Version],
) -> List[Marker]:
    page_by_id = {page.id: page for page in pages}
    markers = []
    solfa_seen = False

    for page_id, row_index, label, _ in version_rows(
        text_pages, labeled_pages, version, next_version
    ):
        if label == RowLabel.SOLFA:
            solfa_seen = True
            continue
        if label not in (RowLabel.MARKER, RowLabel.META):
            continue

        page = page_by_id.get(page_id)

        if page is None or row_index >= len(page.rows):
            continue

        row = page.rows[row_index]
        markers.extend(parse_key_markers(row.words, page_id, row.baseline))

        if solfa_seen:
            markers.extend(parse_tempo_markers(row.words, page_id, row.baseline))

        for word in sorted(row.words, key=lambda item: item.box.x1):
            marker = parse_marker(
                label, word.text, page_id, word.box.x1, row.baseline
            )

            if marker is not None:
                markers.append(marker)

    return markers


def collect_touch_markers(symbols):
    markers = []

    for symbol in symbols:
        if symbol.kind != SVGPathKind.FERMATA:
            continue

        x = (symbol.box.x1 + symbol.box.x2) / 2
        y = (symbol.box.y1 + symbol.box.y2) / 2
        markers.append(Marker("touch", "fermata", 0, symbol.page, x, y))

    return markers


def collect_hairpin_markers(symbols):
    markers = []

    for symbol in symbols:
        if symbol.kind != SVGPathKind.HAIRPIN or symbol.direction is None:
            continue

        box = symbol.box
        y = (box.y1 + box.y2) / 2

        markers.append(
            Marker(
                "hairpin",
                symbol.direction,
                0,
                symbol.page,
                box.x1,
                y,
                box.x2,
            )
        )

    return markers


def collect_repeat_bar_markers(symbols):
    markers = []

    for symbol in symbols:
        if symbol.kind != SVGPathKind.REPEAT_BAR:
            continue

        box = symbol.box
        x = (box.x1 + box.x2) / 2
        y = (box.y1 + box.y2) / 2
        markers.append(Marker("repeat_bar", "", 0, symbol.page, x, y))

    return sorted(markers, key=lambda marker: (marker.page, marker.y, marker.x))


def closest_context(marker: Marker, contexts: List[SystemContext]):
    candidates = [
        context for context in contexts if context.page == marker.page
    ]

    if not candidates:
        return None

    return min(
        candidates,
        key=lambda context: min(
            abs(marker.y - baseline) for baseline in context.baselines
        ),
    )


def closest_top_context(marker: Marker, contexts: List[SystemContext]):
    candidates = [
        context
        for context in contexts
        if context.page == marker.page and context.baselines
    ]

    if not candidates:
        return None

    return min(
        candidates,
        key=lambda context: abs(marker.y - context.baselines[0]),
    )


def local_bar_index(bars: List[float], x: float, measure_count: int) -> int:
    if len(bars) < 2 or x < bars[0]:
        return 0

    index = bisect.bisect_right(bars, x) - 1
    return min(max(index, 0), measure_count - 1)


def locate_marker(
    marker: Marker,
    contexts: List[SystemContext],
    pulse_positions,
    note_positions=None,
):
    context = closest_context(marker, contexts)

    if context is None:
        return None

    local_index = local_bar_index(
        context.bars, marker.x, context.measure_count
    )
    section_index = context.start_section + local_index

    if marker.kind == "key":
        return section_index, 0

    if marker.kind == "tempo" and note_positions is not None:
        notes = section_notes(note_positions, section_index)

        if not notes:
            return section_index, 0

        _, note_index = min(notes, key=lambda item: abs(item[0] - marker.x))
        return section_index, note_index

    positions = (
        pulse_positions[section_index]
        if section_index < len(pulse_positions)
        else []
    )

    if positions:
        note_index = min(
            range(len(positions)),
            key=lambda index: abs(positions[index] - marker.x),
        )
    else:
        note_index = 0

    return section_index, note_index


def locate_hairpin(
    marker: Marker,
    contexts: List[SystemContext],
    column_positions,
    section_lengths,
):
    context = closest_top_context(marker, contexts)

    if context is None:
        return None

    columns = context_positions(context, column_positions)

    if not columns:
        return None

    start_index = min(
        range(len(columns)),
        key=lambda index: abs(columns[index][0] - marker.x),
    )
    start = columns[start_index]
    end_x = marker.end_x if marker.end_x is not None else marker.x
    end = min(columns[start_index:], key=lambda item: abs(item[0] - end_x))
    offset = sum(section_lengths[start[1] : end[1]])

    return start[1], start[2], offset + end[2]


def preceding_position(positions, section_index: int):
    for index in range(section_index - 1, -1, -1):
        if positions[index]:
            return index, positions[index][-1][1]

    return None


def locate_repeat_bar_targets(marker: Marker, contexts, positions):
    context = closest_top_context(marker, contexts)

    if context is None:
        return None

    local = context_positions(context, positions)

    if not local:
        return None

    closest = min(
        local,
        key=lambda item: (abs(item[0] - marker.x), item[0]),
    )
    left_local = [item for item in local if item[0] <= marker.x]

    if left_local:
        left = max(left_local, key=lambda item: item[0])[1:]
    else:
        left = preceding_position(positions, context.start_section)
        left = left or closest[1:]

    return closest[1:], left


def snap_position(target, shared_positions):
    if target is None or shared_positions is None:
        return target

    section_index, note_index = target

    if section_index >= len(shared_positions):
        return target

    allowed = shared_positions[section_index]

    if not allowed or round(note_index, 4) in allowed:
        return target

    nearest = min(allowed, key=lambda value: abs(value - note_index))
    return section_index, nearest


def bind_repeat_bar_markers(
    markers,
    contexts,
    positions,
    shared_positions,
    params,
):
    targets = []

    for marker in markers:
        target = locate_repeat_bar_targets(marker, contexts, positions)

        if target is not None:
            targets.append(target)

    if not targets:
        return

    single_segno = len(targets) <= 2

    def add_mark(target, name: str):
        target = snap_position(target, shared_positions)
        section_index, note_index = target
        section_params = params.setdefault(section_index, SectionParams())
        section_params.marks.append((name, note_index))

    def add_jump(target, name: str):
        target = snap_position(target, shared_positions)
        section_index, note_index = target
        section_params = params.setdefault(section_index, SectionParams())
        section_params.jumps.append((name, note_index))

    for index, (closest, left) in enumerate(targets, start=1):
        pair = (index + 1) // 2
        suffix = "" if single_segno else str(pair)

        if index % 2 == 1:
            add_mark(closest, f"S{suffix}")

            if index == len(targets):
                last_section = len(positions) - 1
                params.setdefault(last_section, SectionParams()).jumps.append(
                    (f"DS{suffix}", None)
                )
        else:
            add_jump(left, f"DS{suffix}")

    for section_params in params.values():
        section_params.marks = sort_unique(section_params.marks)
        section_params.jumps = sort_unique(section_params.jumps)


def jump_value(marker: Marker, current_segno: int, segno_indices: List[int]) -> str:
    if marker.value != "DS":
        return marker.value

    target = current_segno

    if target == 0:
        nonzero = [index for index in segno_indices if index > 0]

        if len(nonzero) == 1:
            target = nonzero[0]

    return f"DS{target}" if target else "DS"


def bind_markers(
    markers: List[Marker],
    contexts: List[SystemContext],
    pulse_positions,
    initial_key: Optional[str] = None,
    note_positions=None,
    column_positions=None,
    section_lengths=None,
):
    params = {}
    current_segno = 0
    current_key = initial_key
    segno_indices = sorted({marker.index for marker in markers if marker.kind == "mark"})

    for marker in markers:
        if marker.kind == "time":
            continue

        if marker.kind == "mark":
            current_segno = marker.index

        if marker.kind == "key":
            if marker.value == current_key:
                continue

            current_key = marker.value

        if marker.kind == "hairpin":
            location = locate_hairpin(
                marker,
                contexts,
                column_positions or [],
                section_lengths or [],
            )

            if location is None:
                continue

            section_index, start_index, end_index = location
            section_params = params.setdefault(section_index, SectionParams())
            section_params.dynamics.append(
                (marker.value, start_index, end_index)
            )
            continue

        location = locate_marker(
            marker, contexts, pulse_positions, note_positions
        )

        if location is None:
            continue

        section_index, note_index = location
        section_params = params.setdefault(section_index, SectionParams())

        if marker.kind == "key":
            section_params.keys.append((marker.value, 0))
        elif marker.kind == "tempo":
            notes = section_notes(note_positions, section_index)
            end_index = (
                notes[-1][1]
                if marker.value in PROGRESSIVE_TEMPOS and notes
                else None
            )
            section_params.tempos.append((marker.value, note_index, end_index))
        elif marker.kind == "dynamic":
            section_params.dynamics.append((marker.value, note_index, None))
        elif marker.kind == "mark":
            name = f"S{marker.index}" if marker.index else "S"
            section_params.marks.append((name, note_index))
        elif marker.kind == "jump":
            value = jump_value(marker, current_segno, segno_indices)
            section_params.jumps.append((value, note_index))
        elif marker.kind == "touch":
            section_params.touches.append((marker.value, note_index))

    for section_params in params.values():
        section_params.keys = sort_unique(section_params.keys)
        section_params.tempos = sort_unique(section_params.tempos)
        section_params.dynamics = sort_unique(section_params.dynamics)
        section_params.marks = sort_unique(section_params.marks)
        section_params.jumps = sort_unique(section_params.jumps)
        section_params.touches = sort_unique(section_params.touches)

    return params


def format_timed(name: str, start: float, end=None) -> str:
    if end is None:
        return f"{name}:{format_index(start)}"

    return f"{name}:{format_index(start)}..{format_index(end)}"


def format_section_params(params: SectionParams) -> str:
    parts = []

    if params.time:
        parts.append(f"time={{{params.time[0]},{params.time[1]}}}")

    if params.voices:
        items = ",".join(str(index) for index in params.voices)
        parts.append(f"voices={{{items}}}")

    if params.keys:
        items = ", ".join(
            key if index == 0 else f"{key}:{format_index(index)}"
            for key, index in sorted(params.keys, key=lambda item: item[1])
        )
        parts.append(f"key={{{items}}}")

    if params.tempos:
        items = [
            name if end is None and start == 0 else format_timed(name, start, end)
            for name, start, end in params.tempos
        ]
        parts.append(f"tempo={{{', '.join(items)}}}")

    if params.double_barlines:
        items = ", ".join(
            f"double:{format_index(index)}"
            for index in sorted(params.double_barlines)
        )
        parts.append(f"barline={{{items}}}")

    if params.dynamics:
        items = ", ".join(
            format_timed(name, start, end)
            for name, start, end in params.dynamics
        )
        parts.append(f"dynamics={{{items}}}")

    if params.marks:
        items = ", ".join(
            f"{name}:{format_index(index)}" for name, index in params.marks
        )
        parts.append(f"mark={{{items}}}")

    if params.jumps:
        items = ", ".join(
            name if index is None else f"{name}:{format_index(index)}"
            for name, index in params.jumps
        )
        parts.append(f"jump={{{items}}}")

    if params.touches:
        items = ", ".join(f"{name}:{index}" for name, index in params.touches)
        parts.append(f"touches={{{items}}}")

    return " | ".join(parts)
