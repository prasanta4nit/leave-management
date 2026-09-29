"""Deterministic natural-language date resolution, relative to the server's `today`.

Used by the rule-based brain to extract dates and by the Claude brain to validate what the model
returned. Concrete dates ("Oct 12 to 16", "Monday to Wednesday next week") resolve to a range;
vague references ("next week", "in November") resolve to a *window*, which leave requests treat
as ambiguous and holiday / calendar questions use as the range to look at.
"""

from __future__ import annotations

import calendar as _cal
import re
from dataclasses import dataclass
from datetime import date, timedelta

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4, "april": 4,
    "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9,
    "september": 9, "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
WEEKDAYS = {
    "mon": 0, "monday": 0, "tue": 1, "tues": 1, "tuesday": 1, "wed": 2, "weds": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3, "fri": 4, "friday": 4, "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}
_MONTH = r"(?:" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\.?"
_WD = r"(?:" + "|".join(sorted(WEEKDAYS, key=len, reverse=True)) + r")"
_DAY = r"(?:[12]\d|3[01]|0?[1-9])"
_YEAR = r"(?:20\d\d)"
_RANGE_SEP = r"\s*(?:-|to|till|until|through|thru|and)\s*"

# One date expression; groups are named so the matcher can tell the forms apart.
DATE_RE = re.compile(
    rf"(?P<iso>{_YEAR}-\d\d-\d\d)"
    rf"|(?P<md>(?P<md_m>{_MONTH})\s+(?P<md_d>{_DAY})(?!\d)(?:,?\s+(?P<md_y>{_YEAR}))?)"
    rf"|(?P<dm>(?P<dm_d>{_DAY})\s+(?:of\s+)?(?P<dm_m>{_MONTH})(?:,?\s+(?P<dm_y>{_YEAR}))?)"
    rf"|(?P<rel>day after tomorrow|tomorrow|today|yesterday)"
    rf"|(?P<wd>(?:(?P<wd_mod>next|this|coming)\s+)?(?P<wd_n>{_WD})\b(?:\s+(?P<wd_week>next week|this week))?)"
    rf"|(?P<nth>\bthe\s+(?P<nth_d>{_DAY})(?!\s*(?:days?|weeks?))\b)",
    re.I,
)
# "october 12 to 16", "oct 12-16"
MONTH_DAY_SPAN = re.compile(rf"(?P<m>{_MONTH})\s+(?P<d1>{_DAY}){_RANGE_SEP}(?P<d2>{_DAY})(?!\s*{_MONTH})(?!\d)(?:,?\s+(?P<y>{_YEAR}))?", re.I)
# "12-16 october", "12 to 16 oct"
DAY_SPAN_MONTH = re.compile(rf"(?<![\d-])(?P<d1>{_DAY}){_RANGE_SEP}(?P<d2>{_DAY})\s+(?:of\s+)?(?P<m>{_MONTH})(?:,?\s+(?P<y>{_YEAR}))?", re.I)
WINDOW_RE = re.compile(
    rf"(?P<nextweek>\b(?:next|coming|following)\s+week\b|\bweek after\b)"
    rf"|(?P<thisweek>\bthis week\b|\brest of the week\b)"
    rf"|(?P<nextmonth>\bnext month\b|\bcoming month\b)"
    rf"|(?P<thismonth>\bthis month\b)"
    rf"|(?P<ndays>\b(?:next|coming)\s+(?P<n>\d{{1,3}})\s+days\b)"
    rf"|(?P<year>\b(?:this|next) year\b|\bin\s+(?P<y>{_YEAR})\b)"
    rf"|(?P<month>\b(?:in|for|during|of)?\s*(?P<mname>{_MONTH})(?!\s*\d)\b)",
    re.I,
)
_SESSION_WORDS = re.compile(r"\b(?:first|second|1st|2nd)\s+half\b", re.I)
_ORDINAL = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b", re.I)


@dataclass
class DateSpec:
    start: date | None = None
    end: date | None = None
    kind: str = "none"  # range | single | window | none
    label: str | None = None

    @property
    def concrete(self) -> bool:
        return self.kind in ("range", "single")

    def as_dict(self) -> dict | None:
        if self.kind == "none":
            return None
        return {"start": self.start.isoformat(), "end": self.end.isoformat(), "kind": self.kind, "label": self.label}


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def month_bounds(year: int, month: int) -> tuple[date, date]:
    return date(year, month, 1), date(year, month, _cal.monthrange(year, month)[1])


def _safe(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _infer_year(m: int, d: int, today: date, prefer: str) -> date | None:
    this = _safe(today.year, m, d)
    if this is None:
        return _safe(today.year + 1, m, d)
    if prefer == "past":
        return this if this <= today + timedelta(days=30) else _safe(today.year - 1, m, d)
    # Leave planning looks forward: a date well in the past means next year.
    return this if this >= today - timedelta(days=60) else _safe(today.year + 1, m, d)


def _month_year(month: int, today: date, prefer: str) -> int:
    if prefer == "past":
        return today.year if month <= today.month else today.year - 1
    return today.year if month >= today.month - 1 else today.year + 1


def _weekday_date(wd: int, mod: str | None, week: str | None, today: date) -> date:
    if week == "next week" or mod == "next":
        return week_start(today) + timedelta(days=7 + wd)
    if week == "this week":
        return week_start(today) + timedelta(days=wd)
    # Bare / "this" / "coming": the next occurrence after today.
    return today + timedelta(days=(wd - today.weekday()) % 7 or 7)


def _one(m: re.Match, today: date, prefer: str) -> date | None:
    g = m.groupdict()
    if g["iso"]:
        try:
            return date.fromisoformat(g["iso"])
        except ValueError:
            return None
    if g["md"]:
        mo, d = MONTHS[g["md_m"].lower().rstrip(".")], int(g["md_d"])
        return _safe(int(g["md_y"]), mo, d) if g["md_y"] else _infer_year(mo, d, today, prefer)
    if g["dm"]:
        mo, d = MONTHS[g["dm_m"].lower().rstrip(".")], int(g["dm_d"])
        return _safe(int(g["dm_y"]), mo, d) if g["dm_y"] else _infer_year(mo, d, today, prefer)
    if g["rel"]:
        return {"today": today, "tomorrow": today + timedelta(days=1), "yesterday": today - timedelta(days=1),
                "day after tomorrow": today + timedelta(days=2)}[g["rel"].lower()]
    if g["wd"]:
        return _weekday_date(WEEKDAYS[g["wd_n"].lower()], (g["wd_mod"] or "").lower() or None, (g["wd_week"] or "").lower() or None, today)
    if g["nth"]:
        d = int(g["nth_d"])
        cand = _safe(today.year, today.month, d)
        if cand is None or cand < today:
            nm = today.month % 12 + 1
            cand = _safe(today.year + (today.month == 12), nm, d)
        return cand
    return None


def _clean(text: str) -> str:
    text = _SESSION_WORDS.sub(" ", text.replace("–", "-").replace("—", "-"))
    return _ORDINAL.sub(r"\1", text)


def parse_window(text: str, today: date, prefer: str = "future") -> DateSpec:
    for m in WINDOW_RE.finditer(_clean(text)):
        g = m.groupdict()
        if g["nextweek"]:
            s = week_start(today) + timedelta(days=7)
            return DateSpec(s, s + timedelta(days=6), "window", "next week")
        if g["thisweek"]:
            return DateSpec(today, week_start(today) + timedelta(days=6), "window", "this week")
        if g["nextmonth"]:
            y, mo = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
            return DateSpec(*month_bounds(y, mo), "window", "next month")
        if g["thismonth"]:
            return DateSpec(*month_bounds(today.year, today.month), "window", "this month")
        if g["ndays"]:
            n = int(g["n"])
            return DateSpec(today, today + timedelta(days=n), "window", f"next {n} days")
        if g["year"]:
            y = int(g["y"]) if g["y"] else today.year + ("next" in m.group(0).lower())
            return DateSpec(date(y, 1, 1), date(y, 12, 31), "window", str(y))
        if g["month"] and g["mname"]:
            word = g["mname"].lower().rstrip(".")
            if word == "may" and not re.search(r"\b(in|for|during|of)\s+may\b", m.group(0), re.I):
                continue  # "may" is usually the verb
            mo = MONTHS[word]
            y = _month_year(mo, today, prefer)
            return DateSpec(*month_bounds(y, mo), "window", _cal.month_name[mo])
    return DateSpec()


def parse_dates(text: str, today: date, window: tuple[date, date] | None = None, prefer: str = "future") -> DateSpec:
    """Extract a date range, a single date, or a vague window from free text.

    `window` resolves bare weekdays against an earlier vague reference, e.g. after asking
    "Which dates next week?" the reply "Monday to Wednesday" means Monday-Wednesday of that week.
    """
    t = _clean(text)

    span = MONTH_DAY_SPAN.search(t) or DAY_SPAN_MONTH.search(t)
    if span:
        mo = MONTHS[span["m"].lower().rstrip(".")]
        d1, d2 = int(span["d1"]), int(span["d2"])
        if span["y"]:
            s, e = _safe(int(span["y"]), mo, d1), _safe(int(span["y"]), mo, d2)
        else:
            s = _infer_year(mo, d1, today, prefer)
            e = _safe(s.year, mo, d2) if s else None
        if s and e and e >= s:
            return DateSpec(s, e, "range")

    matches = [m for m in DATE_RE.finditer(t)]
    resolved: list[tuple[re.Match, date]] = []
    for m in matches:
        g = m.groupdict()
        if g["wd"] and window and not g["wd_mod"] and not g["wd_week"]:
            d = week_start(window[0]) + timedelta(days=WEEKDAYS[g["wd_n"].lower()])
            if d < window[0]:
                d += timedelta(days=7)
        else:
            d = _one(m, today, prefer)
        if d is not None:
            resolved.append((m, d))

    if len(resolved) >= 2:
        (m1, d1), (m2, d2) = resolved[0], resolved[1]
        between = t[m1.end():m2.start()]
        if re.fullmatch(_RANGE_SEP, between, re.I) or re.fullmatch(r"\s*,?\s*", between):
            # "Friday to Monday": a weekday end before its start rolls to the following week.
            if d2 < d1 and m2.group("wd"):
                d2 += timedelta(days=7 * ((d1 - d2).days // 7 + 1))
            if d2 < d1 and (m2.group("md") or m2.group("dm")) and not (m2.group("md_y") or m2.group("dm_y")):
                d2 = _safe(d2.year + 1, d2.month, d2.day) or d2
            if d2 >= d1:
                return DateSpec(d1, d2, "range")
        # A weekday range attached to "next week" ("mon to wed next week") applies the suffix to both.
        if m1.group("wd") and m2.group("wd") and m2.group("wd_week") and not m1.group("wd_week"):
            s = _weekday_date(WEEKDAYS[m1.group("wd_n").lower()], None, m2.group("wd_week").lower(), today)
            if d2 >= s:
                return DateSpec(s, d2, "range")
    if resolved:
        m, d = resolved[0]
        # "Monday to Wednesday next week" - the suffix may follow only the second weekday.
        rest = t[m.end():]
        suffix = re.match(rf"{_RANGE_SEP}(?P<w>{_WD})\s+(?P<week>next week|this week)", rest, re.I)
        if m.group("wd") and suffix:
            s = _weekday_date(WEEKDAYS[m.group("wd_n").lower()], None, suffix["week"].lower(), today)
            e = _weekday_date(WEEKDAYS[suffix["w"].lower()], None, suffix["week"].lower(), today)
            if e >= s:
                return DateSpec(s, e, "range")
        return DateSpec(d, d, "single")

    return parse_window(t, today, prefer)


def describe_range(start: date, end: date) -> str:
    if start == end:
        return start.strftime("%a %d %b %Y")
    if start.year == end.year:
        return f"{start.strftime('%a %d %b')} – {end.strftime('%a %d %b %Y')}"
    return f"{start.strftime('%a %d %b %Y')} – {end.strftime('%a %d %b %Y')}"
