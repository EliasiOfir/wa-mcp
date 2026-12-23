"""Shabbat and Yom Tov check for scheduled messages.

A Hebrew day D that is Shabbat or Yom Tov is blocked from candle lighting
(sunset of the civil day before D minus `candle_lighting_minutes`) until
nightfall (sunset of D plus `havdalah_minutes`). Two-day Yom Tov follows
`israel` (False = diaspora). Times are computed for the configured location.
"""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from astral import LocationInfo
from astral.sun import sunset
from pyluach import dates

from .config import ScheduleConfig


class HolyTimeChecker:
    def __init__(self, cfg: ScheduleConfig):
        self.cfg = cfg
        self.tz = ZoneInfo(cfg.timezone)
        self.loc = LocationInfo("here", "", cfg.timezone, cfg.latitude, cfg.longitude)

    def _sunset(self, day: dt.date) -> dt.datetime | None:
        try:
            return sunset(self.loc.observer, date=day, tzinfo=self.tz)
        except ValueError:  # far north or south, on days when the sun doesn't set or rise
            return None

    def holy_name(self, day: dt.date) -> str | None:
        fest = dates.GregorianDate.from_pydate(day).festival(israel=self.cfg.israel, include_working_days=False)
        if fest:
            return fest
        if day.weekday() == 5:
            return "Shabbat"
        return None

    def window(self, day: dt.date) -> tuple[dt.datetime, dt.datetime]:
        before, after = self._sunset(day - dt.timedelta(days=1)), self._sunset(day)
        # Without a sunset, block generously: from noon the day before until 03:00 the day after.
        start = before - dt.timedelta(minutes=self.cfg.candle_lighting_minutes) if before else (
            dt.datetime.combine(day - dt.timedelta(days=1), dt.time(12), self.tz))
        end = after + dt.timedelta(minutes=self.cfg.havdalah_minutes) if after else (
            dt.datetime.combine(day + dt.timedelta(days=1), dt.time(3), self.tz))
        return start, end

    def __call__(self, when: dt.datetime) -> str | None:
        """Return a reason string if `when` falls on Shabbat or Yom Tov, else None."""
        if not self.cfg.block_shabbat_and_holidays:
            return None
        local = when.astimezone(self.tz)
        for day in (local.date() - dt.timedelta(days=1), local.date(), local.date() + dt.timedelta(days=1)):
            name = self.holy_name(day)
            if not name:
                continue
            start, end = self.window(day)
            if start <= local <= end:
                return (
                    f"{local:%a %d/%m %H:%M} falls on {name} "
                    f"({start:%a %d/%m %H:%M} to {end:%a %d/%m %H:%M}); pick another time"
                )
        return None
