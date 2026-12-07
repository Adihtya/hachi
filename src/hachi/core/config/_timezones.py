"""IANA timezone resolution: one resolver for the whole engine (BB-122).

Two consumers need to know "what is the user's timezone?":

* :mod:`hachi.integrations.google.calendar` must send a **named** IANA zone
  alongside every event time (Google resolves naive/offset-only datetimes in the
  event's ``timeZone``),
* :mod:`hachi.jobs.scheduler` evaluates ``timezone = "local"`` cron schedules.

Both use this resolver instead of guessing on their own. A local guess is
unreliable: ``datetime.now().astimezone().tzinfo`` is a fixed-offset
``datetime.timezone`` that never exposes ``.key``, so a ``hasattr(tz, "key")``
check never matches and the result falls back to ``"UTC"`` on every host, which
sends IST meetings 5h30m into the future (BB-122).

Resolution precedence (highest first):

1. ``HACHI_TIMEZONE`` environment variable
2. ``[locale] timezone`` in ``settings.toml``
3. the ``/etc/localtime`` symlink target (Linux and macOS)
4. the ``/etc/timezone`` file (Debian / Ubuntu)
5. an offset match against :func:`zoneinfo.available_timezones`
6. ``"UTC"`` as the last resort

``"local"`` (and an empty value) means "ask the host", so it falls through to
steps 3-6.  Every candidate is validated with :class:`zoneinfo.ZoneInfo` and
dropped on failure, so a typo in ``HACHI_TIMEZONE`` degrades to the host zone
instead of embedding a name no API will accept.
"""

from __future__ import annotations

import datetime
import logging
import os
import time
import zoneinfo
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)

#: Last-resort zone when the host cannot be determined.
DEFAULT_TIMEZONE = "UTC"

#: Environment variable that overrides the settings file (highest precedence).
TIMEZONE_ENV_VAR = "HACHI_TIMEZONE"

#: ``/etc/localtime`` is a symlink into the zoneinfo database on Linux and macOS
#: (macOS: ``/etc/localtime -> /var/db/timezone/zoneinfo/Asia/Kolkata``).
LOCALTIME_SYMLINK = Path("/etc/localtime")

#: Debian-family hosts store the zone name as plain text here.
ETC_TIMEZONE_FILE = Path("/etc/timezone")

#: Component that precedes the zone name in a zoneinfo database path.
_ZONEINFO_COMPONENT = "zoneinfo"

#: Values that mean "not configured; ask the host instead".
_UNSET_VALUES = frozenset({"", "local"})


def _valid(name: str | None) -> str | None:
    """Return *name* when it is a real IANA zone, otherwise ``None``.

    ``None``, an empty string and ``"local"`` all mean "nothing usable here",
    so they return ``None`` and the caller falls through to the next source.
    """
    if name is None:
        return None
    candidate = name.strip()
    if candidate.lower() in _UNSET_VALUES:
        return None
    if candidate.lower() in ("utc", "z"):
        return DEFAULT_TIMEZONE
    try:
        zoneinfo.ZoneInfo(candidate)
    except Exception:
        # Unknown / malformed / missing tzdata: fall through rather than emit a
        # name the Calendar API would reject with a 400.
        logger.debug("Ignoring invalid timezone %r", candidate)
        return None
    return candidate


def _name_from_zoneinfo_path(path: str) -> str | None:
    """Extract the IANA name from a zoneinfo database path.

    ``/var/db/timezone/zoneinfo/Asia/Kolkata`` and
    ``/usr/share/zoneinfo/Asia/Kolkata`` both yield ``Asia/Kolkata``; a path with
    no ``zoneinfo`` component (or one naming a zone that does not exist) yields
    ``None``.
    """
    marker = f"/{_ZONEINFO_COMPONENT}/"
    if marker in path:
        candidate = path.rsplit(marker, 1)[1]
    elif path.startswith(f"{_ZONEINFO_COMPONENT}/"):
        candidate = path[len(_ZONEINFO_COMPONENT) + 1 :]
    else:
        return None
    return _valid(candidate)


def _symlinked_localtime() -> str | None:
    """Resolve the zone from the ``/etc/localtime`` symlink (Linux, macOS)."""
    try:
        target = os.readlink(LOCALTIME_SYMLINK)
    except OSError:
        # Not a symlink (some distros copy the file) or not readable.
        return None
    return _name_from_zoneinfo_path(target)


def _etc_timezone() -> str | None:
    """Resolve the zone from ``/etc/timezone`` (Debian / Ubuntu)."""
    try:
        text = ETC_TIMEZONE_FILE.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return _valid(text)


def _settings_timezone() -> str | None:
    """Return ``[locale] timezone`` from the resolved config, if it is set.

    Imported lazily: ``_loader`` pulls in platformdirs/tomlkit, and this
    module is imported from the calendar tool path.
    """
    try:
        from hachi.core.config._loader import load_effective_config

        configured: object = load_effective_config().locale.timezone
        # ResolvedConfig is pydantic-typed, but load_effective_config is annotated
        # Any at this seam; narrow explicitly so mypy --strict checks the real type.
        return configured if isinstance(configured, str) else None
    except Exception:
        # A broken/unreadable config must never take down calendar or schedules.
        logger.debug("Could not read [locale] timezone from settings", exc_info=True)
        return None


def _env_timezone() -> str | None:
    """Return the raw ``HACHI_TIMEZONE`` value (validated by the caller)."""
    from hachi.core.config._loader import read_env

    return read_env(TIMEZONE_ENV_VAR)


def _offset_matched_timezone() -> str | None:
    """Find a canonical zone whose *current* offset matches the host's.

    Used when neither ``/etc/localtime`` nor ``/etc/timezone`` is available
    (containers, Windows).  Abbreviations are ambiguous (``IST`` is Ireland,
    Israel and India), so a candidate whose abbreviation matches
    :data:`time.tzname` wins; otherwise the first offset match in sorted order
    is used so the result is deterministic.
    """
    try:
        now = datetime.datetime.now()
        local_offset = now.astimezone().utcoffset()
        available = zoneinfo.available_timezones()
    except Exception:
        logger.debug("Offset matching unavailable", exc_info=True)
        return None
    if local_offset is None:
        return None

    abbreviations = {name for name in time.tzname if name}
    fallback: str | None = None
    for name in sorted(available):
        # posix/right are duplicates of the canonical zones (right/ adds a
        # leap-second table); never return them.
        if name.startswith(("posix/", "right/")):
            continue
        try:
            localised = now.astimezone(zoneinfo.ZoneInfo(name))
        except Exception:
            continue
        if localised.utcoffset() != local_offset:
            continue
        if fallback is None:
            fallback = name
        if localised.tzname() in abbreviations:
            return name
    return fallback


def resolve_timezone_name() -> str:
    """Return the user's IANA timezone name (never raises, never ``None``).

    Walks the precedence chain documented at module level and always returns a
    name that :class:`zoneinfo.ZoneInfo` accepts.
    """
    sources: tuple[Callable[[], str | None], ...] = (
        _env_timezone,
        _settings_timezone,
        _symlinked_localtime,
        _etc_timezone,
        _offset_matched_timezone,
    )
    for read in sources:
        resolved = _valid(read())
        if resolved is not None:
            return resolved
    return DEFAULT_TIMEZONE


def resolve_tzinfo(name: str | None = None) -> datetime.tzinfo:
    """Return a ``tzinfo`` for *name*, falling back to the host zone.

    ``None``, an empty string, ``"local"`` and invalid names all resolve to the
    host zone via :func:`resolve_timezone_name`; the returned object is always
    usable (``datetime.UTC`` in the pathological case where even ``"UTC"`` is
    unavailable).
    """
    validated = _valid(name)
    if validated is not None:
        return zoneinfo.ZoneInfo(validated)
    try:
        return zoneinfo.ZoneInfo(resolve_timezone_name())
    except Exception:  # pragma: no cover - only if the tz database vanished
        return datetime.UTC
