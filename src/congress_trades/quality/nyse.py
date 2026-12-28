"""NYSE trading days from the exchange's holiday rules, so prices are never checked against a
calendar taken from the prices themselves (a day missing from every symbol would be invisible).
"""

from __future__ import annotations

from datetime import date, timedelta

# Unscheduled full-day closures. Add new ones by hand, from the exchange's announcement.
SPECIAL_CLOSURES = frozenset({date(2025, 1, 9)})  # day of mourning for President Carter


def _nth(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta((weekday - first.weekday()) % 7 + 7 * (n - 1))


def _easter(year: int) -> date:
    """Gregorian Easter (Meeus/Jones/Butcher)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    j = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * j) // 451
    month, day = divmod(h + j - 7 * m + 114, 31)
    return date(year, month, day + 1)


def holidays(year: int) -> set[date]:
    last_monday_may = date(year, 5, 31) - timedelta(date(year, 5, 31).weekday())
    out = {_nth(year, 1, 0, 3), _nth(year, 2, 0, 3), _easter(year) - timedelta(2),
           last_monday_may, _nth(year, 9, 0, 1), _nth(year, 11, 3, 4)}
    fixed = [date(year, 1, 1), date(year, 7, 4), date(year, 12, 25)]
    if year >= 2022:
        fixed.append(date(year, 6, 19))
    for d in fixed:
        if d.weekday() == 6:
            out.add(d + timedelta(1))
        elif d.weekday() == 5:
            # A Saturday New Year's Day is not moved into the old year.
            if d.month != 1:
                out.add(d - timedelta(1))
        else:
            out.add(d)
    return out | {d for d in SPECIAL_CLOSURES if d.year == year}


def trading_days(start: date, end: date) -> list[date]:
    closed = set().union(*(holidays(y) for y in range(start.year, end.year + 1)))
    days = (start + timedelta(i) for i in range((end - start).days + 1))
    return [d for d in days if d.weekday() < 5 and d not in closed]
