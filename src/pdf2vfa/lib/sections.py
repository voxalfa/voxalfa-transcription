import bisect

from typing import List, Optional, Tuple

from .barlines import (
    double_bar_index,
    normalize_systems,
    resolve_bars,
)
from .merge import MergedRow
from .params import (
    Marker,
    SectionParams,
    SystemContext,
    bind_markers,
    collect_markers,
    collect_touch_markers,
    format_section_params,
    local_bar_index,
)
from .solfa import Pulse, SolfaRow, format_pulses, parse_row
from .types import LabeledPage, RowLabel, SVGPath, SVGPathKind, TextPage, TimeSignature
from .utils import logger
from .versions import Version, version_rows

VOICE_NAMES = ["S", "A", "T", "B"]
VOICES_PER_SYSTEM = len(VOICE_NAMES)


def accent_pattern(top: int) -> List[str]:
    group_size = 3 if top % 3 == 0 else 2
    accents = []

    for position in range(top):
        if position == 0:
            accents.append("|")
        elif position % group_size == 0:
            accents.append("!")
        else:
            accents.append(":")

    return accents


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
            Pulse(accents[position]) for position in range(len(pulses), target)
        ]

    for position, pulse in enumerate(pulses):
        pulse.accent = accents[position % top]

    return pulses


def parse_version_rows(
    text_pages: List[TextPage],
    labeled_pages: List[LabeledPage],
    version: Version,
    next_version: Optional[Version],
    merged_rows: List[MergedRow],
    symbols: List[SVGPath],
):
    merged_by_key = {(row.page, row.row): row for row in merged_rows}
    underlines_by_page = {}

    for symbol in symbols:
        if symbol.kind == SVGPathKind.UNDERLINE:
            underlines_by_page.setdefault(symbol.page, []).append(symbol)

    systems = []
    groups = []
    group = []
    total = 0

    for page, row_index, label, _ in version_rows(
        text_pages, labeled_pages, version, next_version
    ):
        if label == RowLabel.SOLFA:
            merged = merged_by_key.get((page, row_index))

            if merged is not None:
                parsed = parse_row(merged, underlines_by_page.get(page, []))
                group.append(parsed)
                total += 1

            continue

        if label == RowLabel.LYRICS:
            if group:
                groups.append(group)
                group = []

            if total == VOICES_PER_SYSTEM:
                systems.append(groups)
                groups = []
                total = 0
            elif total > VOICES_PER_SYSTEM:
                return None

    if group:
        groups.append(group)

    if total > 0:
        if total == VOICES_PER_SYSTEM:
            systems.append(groups)
        else:
            return None

    return systems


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
    parsed_groups = []
    voice_index = 0
    pickup_count = 0

    for group in groups:
        voice_lines = []

        for row in group:
            if voice_index >= len(VOICE_NAMES):
                return None

            voice = VOICE_NAMES[voice_index]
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
    section_xs = None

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

            if section_pulses is None:
                section_pulses = pulses
                section_xs = [pulse.x for pulse in pulses if pulse.x > 0]

            lines.append((voice, format_pulses(pulses)))

        section_groups.append(lines)

    return section_groups, section_pulses or [], section_xs or []


def build_sections(
    systems,
    time_signature: Optional[TimeSignature],
    markers: List[Marker],
):
    current_top = time_signature.top if time_signature else 4
    current_bottom = time_signature.bottom if time_signature else 4
    previous_top = current_top
    previous_bottom = current_bottom
    sections = []
    contexts = []
    pulse_xs_list = []
    time_changes = {}
    barlines_by_section = {}

    normalize_systems(systems)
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
            return None, None, None, None, None

        parsed_groups, pickup_count = prepared

        for double_x in boundary_doubles:
            bar_index = min(
                range(len(bars)),
                key=lambda index: abs(bars[index] - double_x),
            )

            if 0 <= bar_index < measure_count:
                section_index = start_section + bar_index
                barlines_by_section.setdefault(section_index, []).append(0.0)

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
            section_groups, section_pulses, section_xs = format_measure(
                parsed_groups, measure_index, top, pickup_count
            )
            section_index = len(sections)

            if (top, bottom) != (previous_top, previous_bottom):
                time_changes[section_index] = (top, bottom)

            for double_x in mid_doubles_by_measure.get(measure_index, []):
                barline_index = double_bar_index(section_pulses, double_x)
                barlines_by_section.setdefault(section_index, []).append(
                    barline_index
                )

            previous_top, previous_bottom = top, bottom
            sections.append(section_groups)
            pulse_xs_list.append(section_xs)

        current_top, current_bottom = previous_top, previous_bottom

    return sections, contexts, pulse_xs_list, time_changes, barlines_by_section


def format_body(sections, params_by_section) -> str:
    blocks = []

    for section_index, section_groups in enumerate(sections):
        params = params_by_section.get(section_index, SectionParams())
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
) -> Optional[str]:
    systems = parse_version_rows(
        text_pages,
        labeled_pages,
        version,
        next_version,
        merged_rows,
        symbols,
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
    sections, contexts, pulse_xs_list, time_changes, barlines_by_section = (
        build_sections(systems, time_signature, markers)
    )

    if sections is None:
        logger.warning(
            f"Skipping {file_name} version {version.number}: misaligned voice measures"
        )
        return None

    if not sections:
        logger.warning(
            f"Skipping {file_name} version {version.number}: no solfa rows found"
        )
        return None

    params_by_section = bind_markers(markers, contexts, pulse_xs_list)

    for section_index, change in time_changes.items():
        params_by_section.setdefault(section_index, SectionParams()).time = change

    for section_index, barlines in barlines_by_section.items():
        params_by_section.setdefault(section_index, SectionParams()).barlines = barlines

    return format_body(sections, params_by_section)
