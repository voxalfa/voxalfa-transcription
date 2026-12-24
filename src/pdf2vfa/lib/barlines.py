import bisect

from math import gcd
from typing import List

from .solfa import Pulse, SolfaRow, pulse_accent

BAR_TOLERANCE = 5.0


def union_bars(rows: List[SolfaRow]) -> List[float]:
    bars = sorted(bar for row in rows for bar in row.bars)
    result = []

    for x in bars:
        if not result or x - result[-1] > BAR_TOLERANCE:
            result.append(x)

    return result


def near_any(x: float, values: List[float]) -> bool:
    return any(abs(value - x) <= BAR_TOLERANCE for value in values)


def lcm_value(a: int, b: int) -> int:
    return a * b // gcd(a, b)


def pulse_layout(pulse: Pulse):
    columns = []
    beats = [[]]
    tokens = pulse.tokens

    if not tokens or tokens[0].kind == "divider":
        beats[-1].append(1)
        columns.append((pulse.accent_x or pulse.x, pulse.accent_x or pulse.x, "empty"))

    for index, token in enumerate(tokens):
        if token.kind == "divider":
            if not columns or index == len(tokens) - 1:
                beats[-1].append(1)
                columns.append((token.x1, token.x2, "empty"))
                break

            if token.text == ".":
                beats.append([])
            elif not beats[-1]:
                beats[-1].append(0)
        else:
            beats[-1].append(1)
            columns.append((token.x1, token.x2, token.kind))

    denominators = [len(beats) * len(sub) for sub in beats]
    factor = 1

    for denominator in denominators:
        if denominator:
            factor = lcm_value(factor, denominator)

    durations = []

    for index, sub in enumerate(beats):
        denominator = denominators[index]

        if not denominator:
            continue

        duration = factor // denominator

        for sub_beat in sub:
            if sub_beat != 0:
                durations.append(duration)
            elif durations:
                durations[-1] += duration

    starts = []
    offset = 0

    for duration in durations[: len(columns)]:
        starts.append(offset / factor)
        offset += duration

    total = sum(durations) / factor if durations else 1.0
    return columns, starts, total


def pulse_timing(pulse: Pulse):
    columns, starts, total = pulse_layout(pulse)
    return [
        (x1, x2, kind != "empty") for x1, x2, kind in columns
    ], starts, total


def section_pulse_positions(pulses: List[Pulse]):
    notes = []
    columns = []
    offset = 0.0

    for pulse in pulses:
        entries, starts, total = pulse_layout(pulse)

        for (x1, _, kind), start in zip(entries, starts):
            if kind == "empty":
                continue

            position = (x1, offset + start)
            columns.append(position)

            if kind == "note":
                notes.append(position)

        offset += total

    return notes, columns, offset


def section_column_indices(pulses: List[Pulse]):
    indices = set()
    offset = 0.0

    for pulse in pulses:
        entries, starts, total = pulse_layout(pulse)

        for start in starts[: len(entries)]:
            indices.add(round(offset + start, 4))

        offset += total

    return indices


def double_bar_index(pulses: List[Pulse], x: float) -> float:
    offset = 0.0

    for pulse in pulses:
        columns, starts, total = pulse_timing(pulse)

        if columns:
            first_x = min(pulse.accent_x, min(column[0] for column in columns))
            last_x = max(column[1] for column in columns)

            if first_x - 0.5 <= x <= last_x + 1.0:
                if abs(x - pulse.accent_x) <= 1.0:
                    return offset

                note_columns = [
                    index
                    for index, column in enumerate(columns)
                    if column[2]
                ]
                index = next(
                    (
                        index
                        for index in note_columns
                        if columns[index][0] >= x - 0.5
                    ),
                    note_columns[-1] if note_columns else None,
                )

                if index is not None and index < len(starts):
                    return offset + starts[index]

                return offset + total

        offset += total

    return offset


def inserted_pulse_accent(pulses: List[Pulse], index: int, top: int) -> str:
    for anchor in range(index, -1, -1):
        if pulses[anchor].accent == "|":
            return pulse_accent(top, index + 1 - anchor)

    for following in range(index + 1, len(pulses)):
        if pulses[following].accent == "|":
            return pulse_accent(top, index - following)

    return pulse_accent(top, index + 1)


def split_pulses_at(rows: List[SolfaRow], x: float, top: int):
    # End-of-line double barlines must not add a trailing empty pulse.
    has_later_tokens = any(
        token.x1 >= x - 1.0
        for row in rows
        for pulse in row.pulses
        for token in pulse.tokens
    )

    for row in rows:
        updated = []

        for index, pulse in enumerate(row.pulses):
            next_accent = (
                row.pulses[index + 1].accent_x
                if index + 1 < len(row.pulses)
                else float("inf")
            )

            if not (pulse.accent_x < x < next_accent):
                updated.append(pulse)
                continue

            before = [token for token in pulse.tokens if token.x1 < x - 1.0]
            after = [token for token in pulse.tokens if token.x1 >= x - 1.0]
            pulse.tokens = before

            if not before:
                pulse.x = pulse.accent_x

            updated.append(pulse)

            if has_later_tokens:
                accent = inserted_pulse_accent(row.pulses, index, top)
                pulse_x = after[0].x1 if after else x
                updated.append(Pulse(accent, pulse_x, after, x))

        row.pulses = updated


def promote_boundary_doubles(system_rows: List[List[SolfaRow]], top: int):
    grid = sorted(
        {
            bar
            for rows in system_rows
            for row in rows
            for bar in row.bars
        }
    )

    for rows in system_rows:
        row_bars = union_bars(rows)
        doubles = sorted({x for row in rows for x in row.double_bars})

        for double_x in doubles:
            aligns_grid = any(abs(bar - double_x) <= BAR_TOLERANCE for bar in grid)
            near_single = near_any(double_x, row_bars)
            after_last = bool(row_bars) and double_x > row_bars[-1] + BAR_TOLERANCE

            if aligns_grid and not near_single and not after_last:
                split_pulses_at(rows, double_x, top)

                for row in rows:
                    row.bars.append(double_x)


def dedupe_trailing_pulses(system_rows: List[List[SolfaRow]]):
    for prev_rows, next_rows in zip(system_rows, system_rows[1:]):
        next_first = {
            row.pulses[0].accent for row in next_rows if row.pulses
        }

        for row in prev_rows:
            if (
                row.pulses
                and not row.pulses[-1].tokens
                and row.pulses[-1].accent in next_first
            ):
                row.pulses.pop()


def shift_pulse(pulse: Pulse, shift: float):
    pulse.x += shift
    pulse.accent_x += shift

    for token in pulse.tokens:
        token.x1 += shift
        token.x2 += shift


def merge_leading_pulses(system_rows: List[List[SolfaRow]]):
    for prev_rows, next_rows in zip(system_rows, system_rows[1:]):
        if not prev_rows or not next_rows:
            continue

        prev_bars = union_bars(prev_rows)
        next_bars = union_bars(next_rows)

        if not prev_bars or not next_bars:
            continue

        has_tail = any(
            any(pulse.x > prev_bars[-1] + 1 for pulse in row.pulses)
            for row in prev_rows
        )
        has_lead = any(
            any(pulse.x < next_bars[0] - 1 for pulse in row.pulses)
            for row in next_rows
        )

        if not has_tail or not has_lead:
            continue

        max_prev_x = max(
            (pulse.x for row in prev_rows for pulse in row.pulses),
            default=prev_bars[-1],
        )
        shift = max_prev_x + 100 - next_bars[0]

        for prev_row, next_row in zip(prev_rows, next_rows):
            leading = [
                pulse
                for pulse in next_row.pulses
                if pulse.x < next_bars[0] - 1
            ]

            if not leading:
                continue

            next_row.pulses = [
                pulse
                for pulse in next_row.pulses
                if pulse.x >= next_bars[0] - 1
            ]

            for pulse in leading:
                shift_pulse(pulse, shift)
                prev_row.pulses.append(pulse)


def normalize_systems(systems, top: int):
    system_rows = [
        [row for group in groups for row in group] for groups in systems
    ]
    promote_boundary_doubles(system_rows, top)
    dedupe_trailing_pulses(system_rows)
    merge_leading_pulses(system_rows)


def count_pulses(rows: List[SolfaRow], left: float, right: float) -> int:
    return max(
        (
            sum(1 for pulse in row.pulses if left <= pulse.x < right)
            for row in rows
        ),
        default=0,
    )


def resolve_bars(rows: List[SolfaRow], top: int):
    bars = union_bars(rows)
    system_doubles = sorted({x for row in rows for x in row.double_bars})
    internal = [
        x
        for x in system_doubles
        if bars
        and bars[0] + BAR_TOLERANCE < x < bars[-1] - BAR_TOLERANCE
        and not near_any(x, bars)
    ]

    for double_x in internal:
        if len(bars) >= 2:
            index = bisect.bisect_right(bars, double_x) - 1
            index = min(max(index, 0), len(bars) - 2)
            left, right = bars[index], bars[index + 1]
        else:
            left, right = float("-inf"), float("inf")

        count = count_pulses(rows, left, right)

        if count % top == 0:
            continue

        split_pulses_at(rows, double_x, top)
        count_after = count_pulses(rows, left, right)
        count_before_x = count_pulses(rows, left, double_x)

        if (
            count_after > top
            and count_before_x > 0
            and count_before_x % top == 0
            and not near_any(double_x, bars)
        ):
            bars.append(double_x)
            bars.sort()

    max_pulse_x = max(
        (pulse.x for row in rows for pulse in row.pulses),
        default=0,
    )

    if bars and max_pulse_x > bars[-1] + BAR_TOLERANCE:
        bars.append(max_pulse_x + 100)

    boundary_doubles = [
        x for x in system_doubles if near_any(x, bars)
    ]
    mid_doubles = [
        x for x in internal if not near_any(x, bars)
    ]

    return bars, boundary_doubles, mid_doubles
