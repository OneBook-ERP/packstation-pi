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


def _time(text: str) -> time:
    """ "9:00:00" or "09:00"."""
    hours, minutes, *_seconds = str(text).split(":")
    return time(int(hours), int(minutes))
