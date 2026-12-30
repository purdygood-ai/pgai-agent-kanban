"""
fixed_clock.py
==============
One instant that stands still, for code that asks what time it is.

    fixed_clock.now      an aware UTC datetime
    fixed_clock.epoch    the same instant in whole seconds
    fixed_clock.iso      the same instant as 2026-01-15T12:00:00Z

Reach for the first of these that fits the code under test:

1. It takes the time as an argument, an option or a variable (``now=``,
   ``--now``): pass one of the values above.
2. It is Python that reads the clock itself: ``fixed_clock.freeze(module)``
   for the rest of the test.
3. It is bash: put ``fixed_clock.env`` in the script's environment. In every
   bash the script starts, ``date`` and ``$EPOCHSECONDS`` then answer with
   the fixed instant, relative dates (``date -d '-7 days'``) included, and
   the time zone is UTC.

Not covered by ``env``: ``printf '%(...)T'``, a Python process the script
starts, and a script that starts another under ``env -i``.
"""

from __future__ import annotations

import datetime
import pathlib
import time
import types

import pytest

#: The instant every fixed clock stands at.
FIXED_NOW = datetime.datetime(2026, 1, 15, 12, 0, 0, tzinfo=datetime.UTC)

# Sourced by every non-interactive bash through BASH_ENV. A -d text that
# names no date is relative, so the fixed one is appended to it: with its time
# of day first, then without (the text holds a time itself). GNU date refuses
# a text with two dates, which leaves an absolute one as it is.
_BASH_CLOCK = """\
unset EPOCHSECONDS
EPOCHSECONDS={epoch}
date() {{
    local -a rest=()
    local when="" given="" base
    while (( $# )); do
        case "$1" in
            -r|-r?*|-f|-f?*|-s|-s?*|--ref*|--file*|--set*) command date "${{rest[@]}}" "$@"; return ;;
            -d|--date) when="${{2-}}"; given=1; shift ;;
            --date=*) when="${{1#--date=}}"; given=1 ;;
            -d?*) when="${{1#-d}}"; given=1 ;;
            *) rest+=("$1") ;;
        esac
        shift
    done
    if [[ -z "$given" ]]; then
        command date -d "@{epoch}" "${{rest[@]}}"
        return
    fi
    for base in '{day} {clock} +0000' '{day}'; do
        command date -d "$when $base" "${{rest[@]}}" 2>/dev/null && return
    done
    command date -d "$when" "${{rest[@]}}"
}}
"""


class _InstanceOfReal(type):
    """isinstance() against a frozen class answers as it does for the real one."""

    def __instancecheck__(cls, instance: object) -> bool:
        return isinstance(instance, cls.__mro__[1])


class FixedClock:
    """One fixed instant and the ways to hand it to code under test."""

    def __init__(self, directory: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = FIXED_NOW
        self.epoch = int(FIXED_NOW.timestamp())
        self.iso = FIXED_NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
        self._monkeypatch = monkeypatch
        bash_env = directory / "fixed-clock.bash"
        text = _BASH_CLOCK.format(epoch=self.epoch, day=f"{FIXED_NOW:%Y-%m-%d}", clock=f"{FIXED_NOW:%H:%M:%S}")
        bash_env.write_text(text, encoding="utf-8")
        #: The variables that fix the clock of a bash script (an ``extra_env``).
        self.env = {"BASH_ENV": str(bash_env), "TZ": "UTC"}

    def freeze(self, module: types.ModuleType) -> None:
        """Fix the clock *module* reads through its own ``datetime`` and ``time`` imports, until the test ends.

        Covers ``datetime.now()``, ``utcnow()``, ``today()`` and
        ``time.time()`` / ``time_ns()``, however the module imported the two.
        A default argument bound to a clock function is not reached: pass it.
        """
        now = self.now

        class FrozenDatetime(datetime.datetime, metaclass=_InstanceOfReal):
            @classmethod
            def now(cls, tz: datetime.tzinfo | None = None) -> datetime.datetime:
                return now.astimezone(tz) if tz else now.astimezone().replace(tzinfo=None)

            @classmethod
            def utcnow(cls) -> datetime.datetime:
                return now.replace(tzinfo=None)

            @classmethod
            def today(cls) -> datetime.datetime:
                return cls.now()

        class FrozenDate(datetime.date, metaclass=_InstanceOfReal):
            @classmethod
            def today(cls) -> datetime.date:
                return FrozenDatetime.now().date()

        frozen_datetime = types.SimpleNamespace(**vars(datetime) | {"datetime": FrozenDatetime, "date": FrozenDate})
        frozen_time = types.SimpleNamespace(
            **vars(time) | {"time": lambda: float(self.epoch), "time_ns": lambda: self.epoch * 10**9}
        )
        stand_ins = [
            (datetime, frozen_datetime),
            (datetime.datetime, FrozenDatetime),
            (datetime.date, FrozenDate),
            (time, frozen_time),
            (time.time, frozen_time.time),
        ]
        found = [(name, new) for name, value in vars(module).items() for real, new in stand_ins if value is real]
        assert found, f"{module.__name__} imports neither datetime nor time: nothing to freeze"
        for name, new in found:
            self._monkeypatch.setattr(module, name, new)


@pytest.fixture
def fixed_clock(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> FixedClock:
    """Pytest fixture: a clock that stands at FIXED_NOW."""
    return FixedClock(tmp_path, monkeypatch)
