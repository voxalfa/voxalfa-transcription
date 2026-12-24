import bisect

from typing import List, Optional, Tuple

from .barlines import (
    double_bar_index,
    normalize_systems,
    resolve_bars,
    section_column_indices,
    section_pulse_positions,
)
from .merge import MergedRow
from .params import (
    Marker,
    SectionParams,
    bind_markers,
    bind_repeat_bar_markers,
    collect_hairpin_markers,
    collect_markers,
    collect_repeat_bar_markers,
    collect_touch_markers,
    format_section_params,
    local_bar_index,
)
from .solfa import Pulse, SolfaRow, format_pulses, parse_row, pulse_accent
from .types import (
    LabeledPage,
    Page,
    RowLabel,
    SectionData,
    SVGPath,
    SVGPathKind,
    SystemContext,
    TextPage,
    TimeSignature,
    VersionBody,
)
from .utils import logger
from .versions import Version, version_rows

VOICE_SETS = {
    1: ["S"],
    2: ["S", "A"],
    3: ["S", "A", "T"],
    4: ["S", "A", "T", "B"],
    5: ["D", "S", "A", "T", "B"],
}

BASE_VOICES = VOICE_SETS[4]
FULL_VOICE_COUNTS = {4, 5}
BRACE_TOLERANCE = 5.0
BRACE_COVERAGE = 0.75


def collect_voices(sections) -> List[str]:
    used = {
        voice for groups in sections for group in groups for voice, _ in group
    }

    return list(VOICE_SETS[5] if "D" in used else BASE_VOICES)


def accent_pattern(top: int) -> List[str]:
    return [pulse_accent(top, position) for position in range(top)]


def empty_measure(top: int) -> List[Pulse]:
    return [Pulse(accent) for accent in accent_pattern(top)]


def split_row_measures(row: SolfaRow, bars: List[float]):
    if len(bars) < 2:
        return [], [row.pulses]

    pickup = []
    measures = [[] for _ in range(len(bars) - 1)]

    for pulse in row.pulses:
        if pulse.x < bars[0]:
            pickup.append(pulse)
            continue

        index = bisect.bisect_right(bars, pulse.x) - 1
        index = min(max(index, 0), len(measures) - 1)
        measures[index].append(pulse)

    return pickup, measures


def fill_measure(pulses: List[Pulse], top: int, target: int) -> List[Pulse]:
    accents = accent_pattern(top)

    if not pulses and target == 0:
        return empty_measure(top)

    if len(pulses) < target:
        pulses = pulses + [
            Pulse(accents[position % top])
            for position in range(len(pulses), target)
        ]

    for position, pulse in enumerate(pulses):
        pulse.accent = accents[position % top]

    return pulses


def brace_spans(symbols: List[SVGPath]):
    # Each brace spans the music rows of one system.
    spans = []
    braces = sorted(
        (symbol for symbol in symbols if symbol.kind == SVGPathKind.CURLY),
        key=lambda symbol: (symbol.page, symbol.box.y1),
    )

    for brace in braces:
        page = brace.page
        y1, y2 = brace.box.y1, brace.box.y2

        same_system = spans and spans[-1][0] == page and y1 < spans[-1][2]

        if same_system:
            _, old_y1, old_y2 = spans[-1]
            spans[-1] = (page, min(old_y1, y1), max(old_y2, y2))
        else:
            spans.append((page, y1, y2))

    return spans


def span_distance(y: float, span):
    return max(span[1] - y, 0, y - span[2])


def inside_span(y: float, span):
    return span[1] - BRACE_TOLERANCE <= y <= span[2] + BRACE_TOLERANCE


def parse_braced_systems(entries, symbols, merged_by_key, underlines_by_page):
    spans = brace_spans(symbols)

    if not spans:
        return None

    solfa = [entry for entry in entries if entry[2] == RowLabel.SOLFA]

    mapped = sum(
        any(
            span[0] == page and y is not None and inside_span(y, span)
            for span in spans
        )
        for page, _, _, y in solfa
    )

    if not solfa or mapped / len(solfa) < BRACE_COVERAGE:
        return None

    rows_by_system = [[] for _ in spans]

    for entry in entries:
        page, _, label, y = entry

        if y is None:
            return None

        same_page = [
            index for index, span in enumerate(spans) if span[0] == page
        ]

        if not same_page:
            continue

        if label == RowLabel.SOLFA:
            index = next(
                (
                    index
                    for index in same_page
                    if inside_span(y, spans[index])
                ),
                None,
            )
        else:
            index = None

        if index is None:
            index = min(
                same_page,
                key=lambda index: span_distance(y, spans[index]),
            )

        rows_by_system[index].append(entry)

    systems = []

    for entries_in_system in rows_by_system:
        count = sum(entry[2] == RowLabel.SOLFA for entry in entries_in_system)

        if count == 0:
            continue

        if count not in VOICE_SETS:
            return None

        systems.append(
            build_groups(entries_in_system, merged_by_key, underlines_by_page)
        )

    return systems or None


def build_groups(entries, merged_by_key, underlines_by_page):
    groups = []
    group = []

    for page, row_index, label, _ in entries:
        if label == RowLabel.SOLFA:
            merged = merged_by_key.get((page, row_index))

            if merged is not None:
                parsed = parse_row(merged, underlines_by_page.get(page, []))
                group.append(parsed)

            continue

        if group:
            groups.append(group)
            group = []

    if group:
        if groups:
            groups[-1].extend(group)
        else:
            groups.append(group)

    return groups


def parse_by_voice_count(entries, merged_by_key, underlines_by_page):
    groups = build_groups(entries, merged_by_key, underlines_by_page)
    systems = []
    current = []
    count = 0

    for group in groups:
        current.append(group)
        count += len(group)

        if count in FULL_VOICE_COUNTS:
            systems.append(current)
            current = []
            count = 0
        elif count > max(FULL_VOICE_COUNTS):
            return None

    return systems if not current else None


def parse_version_rows(
    text_pages: List[TextPage],
    labeled_pages: List[LabeledPage],
    version: Version,
    next_version: Optional[Version],
    merged_rows: List[MergedRow],
    symbols: List[SVGPath],
    pages: Optional[List[Page]] = None,
):
    merged_by_key = {(row.page, row.row): row for row in merged_rows}
    underlines_by_page = {}

    for symbol in symbols:
        if symbol.kind == SVGPathKind.UNDERLINE:
            underlines_by_page.setdefault(symbol.page, []).append(symbol)

    baselines = {
        (page.id, row_index): row.baseline
        for page in pages or []
        for row_index, row in enumerate(page.rows)
    }

    entries = []

    for page, row_index, label, _ in version_rows(
        text_pages, labeled_pages, version, next_version
    ):
        if label not in (RowLabel.SOLFA, RowLabel.LYRICS):
            continue

        baseline = baselines.get((page, row_index))

        if baseline is None:
            merged = merged_by_key.get((page, row_index))

            if merged is not None:
                baseline = merged.baseline

        entries.append((page, row_index, label, baseline))

    if not entries or all(entry[3] is None for entry in entries):
        return None

    braced = parse_braced_systems(
        entries, symbols, merged_by_key, underlines_by_page
    )

    if braced is not None:
        return braced

    return parse_by_voice_count(entries, merged_by_key, underlines_by_page)


def system_rows(groups):
    return [row for group in groups for row in group]


def assign_time_markers(system_rows_list, markers: List[Marker]):
    assignments = [[] for _ in system_rows_list]

    for marker in markers:
        if marker.kind != "time":
            continue

        best = None

        for index, rows in enumerate(system_rows_list):
            if not rows or rows[0].page != marker.page:
                continue

            distance = min(abs(marker.y - row.baseline) for row in rows)

            if best is None or distance < best[0]:
                best = (distance, index)

        if best is not None:
            assignments[best[1]].append(marker)

    return assignments


def prepare_groups(groups, bars: List[float], measure_count: int):
    total_rows = sum(len(group) for group in groups)
    voice_names = VOICE_SETS.get(total_rows)

    if voice_names is None:
        return None

    parsed_groups = []
    voice_index = 0
    pickup_count = 0

    for group in groups:
        voice_lines = []

        for row in group:
            if voice_index >= len(voice_names):
                return None

            voice = voice_names[voice_index]
            voice_index += 1
            pickup, measures = split_row_measures(row, bars)

            if len(measures) != measure_count:
                return None

            pickup_count = max(pickup_count, len(pickup))
            voice_lines.append((voice, pickup, measures))

        parsed_groups.append(voice_lines)

    for group in parsed_groups:
        for index, (voice, pickup, measures) in enumerate(group):
            missing = pickup_count - len(pickup)

            if missing > 0:
                pickup = [Pulse(":")] * missing + pickup

            group[index] = (voice, pickup, measures)

    return parsed_groups, pickup_count


def measure_size(parsed_groups, measure_index: int) -> int:
    return max(
        (
            len(measures[measure_index])
            for group in parsed_groups
            for _, _, measures in group
            if measure_index < len(measures)
        ),
        default=0,
    )


def resolve_measure_times(
    parsed_groups,
    bars: List[float],
    measure_count: int,
    system_markers: List[Marker],
    current_top: int,
    current_bottom: int,
):
    local_changes = {}

    for marker in system_markers:
        local_index = local_bar_index(bars, marker.x, measure_count)
        changed_top, changed_bottom = (
            int(part) for part in marker.value.split(",")
        )
        local_changes[local_index] = (changed_top, changed_bottom)

    raw_counts = [
        measure_size(parsed_groups, index)
        for index in range(measure_count)
    ]

    if not local_changes and measure_count >= 2:
        nonempty = [count for count in raw_counts if count > 0]

        if (
            nonempty
            and len(set(nonempty)) == 1
            and 2 <= nonempty[0] <= 12
            and nonempty[0] != current_top
        ):
            local_changes[0] = (nonempty[0], current_bottom)

    measure_times = {}
    top, bottom = current_top, current_bottom

    for measure_index in range(measure_count):
        if measure_index in local_changes:
            top, bottom = local_changes[measure_index]

        measure_times[measure_index] = (top, bottom)

    return measure_times


def format_measure(
    parsed_groups,
    measure_index: int,
    top: int,
    pickup_count: int,
):
    target = measure_size(parsed_groups, measure_index)
    section_groups = []
    section_pulses = None
    pulse_positions = None
    shared_positions = None

    for group in parsed_groups:
        lines = []

        for voice, pickup, measures in group:
            raw_pulses = (
                measures[measure_index]
                if measure_index < len(measures)
                else []
            )
            pulses = fill_measure(raw_pulses, top, target)

            if measure_index == 0 and pickup_count:
                pulses = pickup + pulses

            indices = section_column_indices(pulses)
            shared_positions = (
                indices
                if shared_positions is None
                else shared_positions & indices
            )

            if section_pulses is None:
                section_pulses = pulses
                pulse_positions = [pulse.x for pulse in pulses if pulse.x > 0]

            lines.append((voice, format_pulses(pulses)))

        section_groups.append(lines)

    return (
        section_groups,
        section_pulses or [],
        pulse_positions or [],
        shared_positions or set(),
    )


def build_sections(
    systems,
    time_signature: Optional[TimeSignature],
    markers: List[Marker],
) -> Optional[SectionData]:
    current_top = time_signature.top if time_signature else 4
    current_bottom = time_signature.bottom if time_signature else 4
    previous_top = current_top
    previous_bottom = current_bottom
    sections = []
    contexts = []
    pulse_positions = []
    note_positions = []
    column_positions = []
    shared_positions = []
    section_lengths = []
    time_changes = {}
    double_barlines = {}

    normalize_systems(systems, current_top)
    system_rows_list = [system_rows(groups) for groups in systems]
    markers_by_system = assign_time_markers(system_rows_list, markers)

    for groups, rows, time_markers in zip(
        systems, system_rows_list, markers_by_system
    ):
        bars, boundary_doubles, mid_doubles = resolve_bars(rows, current_top)
        measure_count = max(len(bars) - 1, 0) if len(bars) >= 2 else 1
        start_section = len(sections)

        contexts.append(
            SystemContext(
                rows[0].page if rows else 0,
                [row.baseline for row in rows],
                bars,
                start_section,
                measure_count,
            )
        )

        prepared = prepare_groups(groups, bars, measure_count)

        if prepared is None:
            return None

        parsed_groups, pickup_count = prepared

        for double_x in boundary_doubles:
            bar_index = min(
                range(len(bars)),
                key=lambda index: abs(bars[index] - double_x),
            )

            if 0 <= bar_index < measure_count:
                section_index = start_section + bar_index
                double_barlines.setdefault(section_index, []).append(0.0)

        measure_times = resolve_measure_times(
            parsed_groups,
            bars,
            measure_count,
            time_markers,
            current_top,
            current_bottom,
        )
        mid_doubles_by_measure = {}

        for double_x in mid_doubles:
            local_index = local_bar_index(bars, double_x, measure_count)
            mid_doubles_by_measure.setdefault(local_index, []).append(double_x)

        for measure_index in range(measure_count):
            top, bottom = measure_times[measure_index]
            (
                section_groups,
                section_pulses,
                section_positions,
                shared,
            ) = format_measure(parsed_groups, measure_index, top, pickup_count)
            section_index = len(sections)

            if (top, bottom) != (previous_top, previous_bottom):
                time_changes[section_index] = (top, bottom)

            for double_x in mid_doubles_by_measure.get(measure_index, []):
                barline_index = double_bar_index(section_pulses, double_x)
                double_barlines.setdefault(section_index, []).append(
                    barline_index
                )

            notes, columns, length = section_pulse_positions(section_pulses)
            previous_top, previous_bottom = top, bottom
            sections.append(section_groups)
            pulse_positions.append(section_positions)
            note_positions.append(notes)
            column_positions.append(columns)
            shared_positions.append(shared)
            section_lengths.append(length)

        current_top, current_bottom = previous_top, previous_bottom

    return SectionData(
        sections=sections,
        contexts=contexts,
        pulse_positions=pulse_positions,
        note_positions=note_positions,
        column_positions=column_positions,
        shared_positions=shared_positions,
        section_lengths=section_lengths,
        time_changes=time_changes,
        double_barlines=double_barlines,
    )


def normalize_accents(sections, params_by_section, default_top: int):
    groups = [(default_top, {})]
    token_sections = []

    for section_index, section_groups in enumerate(sections):
        params = params_by_section.get(section_index, SectionParams())

        if params.time:
            groups.append((params.time[0], {}))

        tracks = groups[-1][1]
        token_section = []

        for lines in section_groups:
            token_lines = []

            for voice, pulses in lines:
                tokens = pulses.split()
                tracks.setdefault(voice, []).append(tokens)
                token_lines.append((voice, tokens))

            token_section.append(token_lines)

        token_sections.append(token_section)

    for top, tracks in groups:
        for lines in tracks.values():
            accents = [
                token
                for tokens in lines
                for token in tokens
                if token in "|!:"
            ]
            start = accents.index("|") if "|" in accents else 0
            index = 0

            for tokens in lines:
                for position, token in enumerate(tokens):
                    if token in "|!:":
                        tokens[position] = pulse_accent(top, index - start)
                        index += 1

    return [
        [
            [(voice, " ".join(tokens)) for voice, tokens in lines]
            for lines in section_groups
        ]
        for section_groups in token_sections
    ]


def format_body(
    sections,
    params_by_section,
    voices: Optional[List[str]] = None,
    default_top: int = 4,
) -> str:
    blocks = []
    sections = normalize_accents(sections, params_by_section, default_top)
    header_voices = voices or BASE_VOICES
    current_selection = list(range(1, len(header_voices) + 1))

    for section_index, section_groups in enumerate(sections):
        params = params_by_section.get(section_index, SectionParams())

        section_voices = [
            voice for group in section_groups for voice, _ in group
        ]

        selection = [header_voices.index(voice) + 1 for voice in section_voices]

        if selection != current_selection:
            params.voices = selection
            current_selection = selection
        else:
            params.voices = None

        group_blocks = []

        for group_index, lines in enumerate(section_groups):
            text = "\n".join(
                f"[{voice}] {pulses} ||" for voice, pulses in lines
            )

            if group_index == 0:
                group_params = params
            else:
                group_params = SectionParams(dynamics=list(params.dynamics))

            param_text = format_section_params(group_params)

            if param_text:
                text = f"[$] {param_text}\n\n" + text

            group_blocks.append(text)

        blocks.append("\n\n++\n\n".join(group_blocks))

    return "\n\n--\n\n".join(blocks) + "\n"


def build_version(
    version: Version,
    next_version: Optional[Version],
    pages,
    text_pages: List[TextPage],
    labeled_pages: List[LabeledPage],
    merged_rows: List[MergedRow],
    symbols: List[SVGPath],
    time_signature: Optional[TimeSignature],
    file_name: str,
    key: Optional[str] = None,
) -> Optional[VersionBody]:
    systems = parse_version_rows(
        text_pages,
        labeled_pages,
        version,
        next_version,
        merged_rows,
        symbols,
        pages,
    )

    if systems is None:
        logger.warning(
            f"Skipping {file_name} version {version.number}: invalid solfa row count"
        )
        return None

    markers = collect_markers(
        pages, text_pages, labeled_pages, version, next_version
    )
    markers.extend(collect_touch_markers(symbols))
    markers.extend(collect_hairpin_markers(symbols))
    repeat_bar_markers = collect_repeat_bar_markers(symbols)

    data = build_sections(systems, time_signature, markers)

    if data is None:
        logger.warning(
            f"Skipping {file_name} version {version.number}: misaligned voice measures"
        )
        return None

    if not data.sections:
        logger.warning(
            f"Skipping {file_name} version {version.number}: no solfa rows found"
        )
        return None

    params_by_section = bind_markers(
        markers,
        data.contexts,
        data.pulse_positions,
        initial_key=key,
        note_positions=data.note_positions,
        column_positions=data.column_positions,
        section_lengths=data.section_lengths,
    )
    bind_repeat_bar_markers(
        repeat_bar_markers,
        data.contexts,
        data.column_positions,
        data.shared_positions,
        params_by_section,
    )

    for section_index, change in data.time_changes.items():
        params_by_section.setdefault(section_index, SectionParams()).time = change

    for section_index, barlines in data.double_barlines.items():
        params_by_section.setdefault(
            section_index, SectionParams()
        ).double_barlines = barlines

    voices = collect_voices(data.sections)
    default_top = time_signature.top if time_signature else 4
    text = format_body(data.sections, params_by_section, voices, default_top)

    return VersionBody(text, voices)


def build_version_body(
    version: Version,
    next_version: Optional[Version],
    pages,
    text_pages: List[TextPage],
    labeled_pages: List[LabeledPage],
    merged_rows: List[MergedRow],
    symbols: List[SVGPath],
    time_signature: Optional[TimeSignature],
    file_name: str,
    key: Optional[str] = None,
) -> Optional[str]:
    result = build_version(
        version,
        next_version,
        pages,
        text_pages,
        labeled_pages,
        merged_rows,
        symbols,
        time_signature,
        file_name,
        key,
    )

    return result.text if result is not None else None
