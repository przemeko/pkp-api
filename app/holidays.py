from datetime import date, timedelta

# Fixed Polish public holidays (month, day).
_FIXED = (
    (1, 1),
    (1, 6),
    (5, 1),
    (5, 3),
    (8, 15),
    (11, 1),
    (11, 11),
    (12, 25),
    (12, 26),
)


def easter_sunday(year: int) -> date:
    """Anonymous Gregorian computus. Easter 2026-04-05, 2027-03-28."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def is_polish_holiday(day: date) -> bool:
    if (day.month, day.day) in _FIXED:
        return True
    easter = easter_sunday(day.year)
    return day in {
        easter,
        easter + timedelta(days=1),
        easter + timedelta(days=49),
        easter + timedelta(days=60),
    }


def is_special_day(day: date) -> bool:
    """Holidays, eves, the day after a holiday, plus 24 and 31 December."""
    if (day.month, day.day) in {(12, 24), (12, 31)}:
        return True
    if is_polish_holiday(day):
        return True
    if is_polish_holiday(day + timedelta(days=1)):
        return True
    if is_polish_holiday(day - timedelta(days=1)):
        return True
    return False
