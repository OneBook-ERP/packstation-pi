"""When the current shift began, from the ERP's shift times."""

from datetime import datetime, time, timedelta


def shift_start(now: datetime, shifts: list) -> datetime:
    """The start of the shift covering the local time `now`; [from, to] pairs, midnight crossing
    included. Without a matching shift, the calendar day."""
    moment = now.time()
    for from_time, to_time in shifts:
        try:
            start, end = _time(from_time), _time(to_time)
        except ValueError:
            continue
        covers = start <= moment < end if start < end else moment >= start or moment < end
        if covers:
            day = now.date() if moment >= start else now.date() - timedelta(days=1)
            return datetime.combine(day, start).astimezone()
    return datetime.combine(now.date(), time.min).astimezone()


# The floor's two shifts, used until the ERP sends its own.
DEFAULT_SHIFTS = [["09:00", "20:00"], ["20:00", "09:00"]]


def shift_at(moment: datetime, shifts: list, names: list | None = None) -> dict:
    """The shift covering a local time: name, the date it began, and when it ends."""
    shifts = shifts or DEFAULT_SHIFTS
    start = shift_start(moment, shifts)
    erp_name = None
    for index, (from_time, to_time) in enumerate(shifts):
        try:
            begins, ends = _time(from_time), _time(to_time)
        except ValueError:
            continue
        if begins == start.time():
            day = start.date() + timedelta(days=1 if ends <= begins else 0)
            end = datetime.combine(day, ends).astimezone()
            erp_name = names[index] if names and index < len(names) else None
            break
    else:
        end = datetime.combine(start.date() + timedelta(days=1), time.min).astimezone()
    name = erp_name or ("Day" if 4 <= start.hour < 16 else "Night")
    return {"name": name, "date": start.date().isoformat(), "ends_at": end}


def _time(text: str) -> time:
    """ "9:00:00" or "09:00"."""
    hours, minutes, *_seconds = str(text).split(":")
    return time(int(hours), int(minutes))
