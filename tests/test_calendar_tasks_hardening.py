"""Hardening tests for the Calendar and Tasks tools.

All HTTP is replaced by a FakeGoogleClient, so no real OAuth or network is required.
Approval gating is exercised via a fake require_approval on the client.
"""

from __future__ import annotations

import zoneinfo
from typing import Any

import pytest

from hachi.integrations.google.calendar import CalendarService
from hachi.integrations.google.tasks import TasksService

# ---------------------------------------------------------------------------
# Fake HTTP client
# ---------------------------------------------------------------------------


class FakeGoogleClient:
    """Injectable stand-in for GoogleHTTPClient."""

    def __init__(self, approval_result: tuple[bool, str] = (True, "approved")) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self._responses: dict[str, Any] = {}
        self._approval_result = approval_result

    def add_response(self, method: str, endpoint: str, data: Any = None) -> None:
        self._responses[f"{method.upper()}:{endpoint}"] = data or {}

    def _record(self, method: str, endpoint: str, **kwargs: Any) -> Any:
        self.calls.append((method.upper(), endpoint, kwargs))
        key = f"{method.upper()}:{endpoint}"
        if key in self._responses:
            return self._responses[key]
        for k, v in self._responses.items():
            m, ep = k.split(":", 1)
            if m == method.upper() and endpoint.startswith(ep):
                return v
        return {}

    def get(self, endpoint: str, params: dict | None = None) -> dict:
        return self._record("GET", endpoint, params=params)

    def post(
        self,
        endpoint: str,
        json_data: dict | None = None,
        params: dict | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> dict:
        # idempotency_key accepted (the real client dedups on it) but not recorded, so
        # existing .calls assertions stay stable.
        return self._record("POST", endpoint, json_data=json_data, params=params)

    def patch(
        self, endpoint: str, json_data: dict | None = None, params: dict | None = None
    ) -> dict:
        return self._record("PATCH", endpoint, json_data=json_data, params=params)

    def delete(self, endpoint: str, params: dict | None = None) -> None:
        self._record("DELETE", endpoint, params=params)

    def require_approval(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        return self._approval_result


def _cal(client: FakeGoogleClient | None = None) -> CalendarService:
    return CalendarService(client=client or FakeGoogleClient())  # type: ignore[arg-type]


def _tasks(client: FakeGoogleClient | None = None) -> TasksService:
    return TasksService(client=client or FakeGoogleClient())  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# delete_event requires approval
# ---------------------------------------------------------------------------


def test_delete_event_denied_makes_no_api_call() -> None:
    """When approval is denied, the Google API must NOT be called."""
    client = FakeGoogleClient(approval_result=(False, "User declined"))
    result = _cal(client).delete_event("evt-abc")
    assert "not approved" in result.lower() or "⛔" in result
    deletes = [c for c in client.calls if c[0] == "DELETE"]
    assert not deletes, "DELETE was called despite approval being denied"


def test_delete_event_approved_calls_api() -> None:
    """When approval is granted, the Google API should be called."""
    client = FakeGoogleClient(approval_result=(True, "approved"))
    result = _cal(client).delete_event("evt-xyz")
    assert "deleted" in result.lower()
    deletes = [c for c in client.calls if c[0] == "DELETE"]
    assert deletes and "evt-xyz" in deletes[0][1]


# ---------------------------------------------------------------------------
# delete_task requires approval
# ---------------------------------------------------------------------------


def test_delete_task_denied_makes_no_api_call() -> None:
    """When approval is denied, the Google Tasks API must NOT be called."""
    client = FakeGoogleClient(approval_result=(False, "Denied by policy"))
    result = _tasks(client).delete_task("task-123")
    assert "not approved" in result.lower() or "⛔" in result
    deletes = [c for c in client.calls if c[0] == "DELETE"]
    assert not deletes, "DELETE was called despite approval being denied"


def test_delete_task_approved_calls_api() -> None:
    """When approval is granted, the task should be deleted."""
    client = FakeGoogleClient(approval_result=(True, "approved"))
    result = _tasks(client).delete_task("task-456")
    assert "deleted" in result.lower()
    deletes = [c for c in client.calls if c[0] == "DELETE"]
    assert deletes and "task-456" in deletes[0][1]


# ---------------------------------------------------------------------------
# Invalid datetime and end-before-start rejected
# ---------------------------------------------------------------------------


def test_create_event_invalid_start_datetime_rejected() -> None:
    client = FakeGoogleClient()
    result = _cal(client).create_calendar_event(
        title="Bad Date",
        start_time_iso="2026-13-01T10:00:00Z",  # month 13 is invalid
        end_time_iso="2026-12-01T11:00:00Z",
    )
    assert "❌" in result or "invalid" in result.lower()
    assert not client.calls  # no API call should have been made


def test_create_event_not_a_date_rejected() -> None:
    client = FakeGoogleClient()
    result = _cal(client).create_calendar_event(
        title="Junk",
        start_time_iso="not-a-date",
        end_time_iso="2026-06-15T11:00:00Z",
    )
    assert "❌" in result or "invalid" in result.lower()
    assert not client.calls


def test_create_event_end_before_start_rejected() -> None:
    client = FakeGoogleClient()
    result = _cal(client).create_calendar_event(
        title="Backward",
        start_time_iso="2026-06-15T12:00:00Z",
        end_time_iso="2026-06-15T10:00:00Z",  # end before start
    )
    assert "❌" in result or "after" in result.lower()
    assert not client.calls


def test_update_event_end_before_start_rejected() -> None:
    client = FakeGoogleClient()
    result = _cal(client).update_event(
        "evt1",
        start_time_iso="2026-06-15T18:00:00Z",
        end_time_iso="2026-06-15T09:00:00Z",  # end before start
    )
    assert "❌" in result or "after" in result.lower()
    assert not client.calls


# ---------------------------------------------------------------------------
# Invalid RRULE rejected
# ---------------------------------------------------------------------------


def test_create_recurring_event_invalid_rrule_rejected() -> None:
    client = FakeGoogleClient()
    result = _cal(client).create_recurring_event(
        title="Bad Rule",
        start_time_iso="2026-06-15T10:00:00Z",
        end_time_iso="2026-06-15T11:00:00Z",
        recurrence_rule="RRULE:FREQ=NONSENSE",  # invalid FREQ value
    )
    assert "❌" in result or "invalid" in result.lower()
    assert not client.calls


def test_create_recurring_event_missing_freq_rejected() -> None:
    client = FakeGoogleClient()
    result = _cal(client).create_recurring_event(
        title="No Freq",
        start_time_iso="2026-06-15T10:00:00Z",
        end_time_iso="2026-06-15T11:00:00Z",
        recurrence_rule="RRULE:INTERVAL=2",  # missing FREQ
    )
    assert "❌" in result or "invalid" in result.lower()
    assert not client.calls


def test_create_recurring_event_valid_rrule_accepted() -> None:
    client = FakeGoogleClient()
    client.add_response(
        "POST",
        "/calendar/v3/calendars/primary/events",
        {"htmlLink": "https://cal.example.com/e/1"},
    )
    result = _cal(client).create_recurring_event(
        title="Weekly Sync",
        start_time_iso="2026-06-15T10:00:00+05:30",
        end_time_iso="2026-06-15T10:30:00+05:30",
        recurrence_rule="RRULE:FREQ=WEEKLY;BYDAY=MO",
    )
    assert "Recurring event created" in result
    assert client.calls  # API was called


# ---------------------------------------------------------------------------
# Invalid due date rejected
# ---------------------------------------------------------------------------


def test_create_task_invalid_due_date_rejected() -> None:
    client = FakeGoogleClient()
    result = _tasks(client).create_task("Write specs", due_date_iso="2026-06-32")
    assert "❌" in result or "invalid" in result.lower()
    assert not client.calls


def test_create_task_valid_due_date_accepted() -> None:
    client = FakeGoogleClient()
    client.add_response("POST", "/tasks/v1/lists/@default/tasks", {"id": "tid1"})
    result = _tasks(client).create_task("Ship it", due_date_iso="2026-06-30")
    assert "tid1" in result
    _, _, kwargs = client.calls[0]
    assert kwargs["json_data"]["due"] == "2026-06-30T00:00:00Z"


def test_update_task_invalid_due_date_rejected() -> None:
    client = FakeGoogleClient()
    result = _tasks(client).update_task("t1", due_date_iso="not-a-date")
    assert "❌" in result or "invalid" in result.lower()
    assert not client.calls


# ---------------------------------------------------------------------------
# Non-UTC timezone honored in create payload
# ---------------------------------------------------------------------------


def test_create_event_timezone_honored_in_payload() -> None:
    """The explicit timezone should appear in start/end timeZone fields."""
    client = FakeGoogleClient()
    client.add_response("POST", "/calendar/v3/calendars/primary/events", {"htmlLink": ""})
    _cal(client).create_calendar_event(
        title="IST Meeting",
        start_time_iso="2026-06-15T10:00:00+05:30",
        end_time_iso="2026-06-15T11:00:00+05:30",
        timezone="Asia/Kolkata",
    )
    post = [c for c in client.calls if c[0] == "POST"][0]
    event_body = post[2].get("json_data", {})
    assert event_body["start"]["timeZone"] == "Asia/Kolkata"
    assert event_body["end"]["timeZone"] == "Asia/Kolkata"


def test_create_recurring_event_timezone_honored() -> None:
    """The explicit timezone should appear in start/end of a recurring event."""
    client = FakeGoogleClient()
    client.add_response("POST", "/calendar/v3/calendars/primary/events", {"htmlLink": ""})
    _cal(client).create_recurring_event(
        title="Daily Standup",
        start_time_iso="2026-06-15T09:00:00-05:00",
        end_time_iso="2026-06-15T09:15:00-05:00",
        recurrence_rule="RRULE:FREQ=DAILY",
        timezone="America/Chicago",
    )
    post = [c for c in client.calls if c[0] == "POST"][0]
    event_body = post[2].get("json_data", {})
    assert event_body["start"]["timeZone"] == "America/Chicago"
    assert event_body["end"]["timeZone"] == "America/Chicago"


def test_create_event_invalid_attendee_email_rejected() -> None:
    """Invalid attendee emails should be caught before the API call."""
    client = FakeGoogleClient()
    result = _cal(client).create_calendar_event(
        title="Bad Attendee",
        start_time_iso="2026-06-15T10:00:00Z",
        end_time_iso="2026-06-15T11:00:00Z",
        attendees=["alice@example.com", "not-an-email"],
    )
    assert "❌" in result or "invalid" in result.lower()
    assert not client.calls


# ---------------------------------------------------------------------------
# Pagination token surfaced
# ---------------------------------------------------------------------------


def test_list_tasks_next_page_token_surfaced() -> None:
    """When the API returns a nextPageToken, it should appear in the output."""
    client = FakeGoogleClient()
    client.add_response(
        "GET",
        "/tasks/v1/lists/@default/tasks",
        {
            "items": [{"id": "t1", "title": "First task", "status": "needsAction"}],
            "nextPageToken": "TOKEN_XYZ",
        },
    )
    result = _tasks(client).list_tasks()
    assert "TOKEN_XYZ" in result
    assert "more" in result.lower() or "next" in result.lower() or "page" in result.lower()


def test_list_tasks_page_token_sent_to_api() -> None:
    """Providing a page_token should forward it to the API params."""
    client = FakeGoogleClient()
    client.add_response(
        "GET",
        "/tasks/v1/lists/@default/tasks",
        {"items": [{"id": "t2", "title": "Second page", "status": "needsAction"}]},
    )
    _tasks(client).list_tasks(page_token="TOKEN_XYZ")
    _, _, kwargs = client.calls[0]
    assert kwargs["params"].get("pageToken") == "TOKEN_XYZ"


def test_list_tasks_no_next_token_when_last_page() -> None:
    """When there is no nextPageToken, the result should not mention pagination."""
    client = FakeGoogleClient()
    client.add_response(
        "GET",
        "/tasks/v1/lists/@default/tasks",
        {"items": [{"id": "t3", "title": "Only task", "status": "needsAction"}]},
    )
    result = _tasks(client).list_tasks()
    assert "TOKEN" not in result
    assert "page_token" not in result


# ---------------------------------------------------------------------------
# BB-122: the DEFAULT timezone path (HACHI_TIMEZONE / settings / host)
#
# Pre-fix, ``_local_timezone()`` read ``datetime.now().astimezone().tzinfo``, a
# fixed-offset ``datetime.timezone``, which NEVER has ``.key``. So the ``hasattr``
# branch was unreachable and the helper always returned ``"UTC"``.  Every
# default-path event therefore POSTed ``timeZone: "UTC"``, and a naive datetime
# was resolved by Google in UTC (5h30m late on the reporting IST host).
# ---------------------------------------------------------------------------

IST = "Asia/Kolkata"


def _post_body(client: FakeGoogleClient) -> dict[str, Any]:
    posts = [c for c in client.calls if c[0] == "POST"]
    assert posts, "no POST was made"
    return posts[0][2]["json_data"]


def _stub_host_zone(monkeypatch: pytest.MonkeyPatch, zone: str | None = IST) -> None:
    """Pin host-zone discovery so no test depends on the machine's /etc files."""
    from hachi.core.config import _timezones as timezones

    monkeypatch.delenv("HACHI_TIMEZONE", raising=False)
    monkeypatch.setattr(timezones, "_settings_timezone", lambda: None)
    monkeypatch.setattr(timezones, "_symlinked_localtime", lambda: None)
    monkeypatch.setattr(timezones, "_etc_timezone", lambda: None)
    monkeypatch.setattr(timezones, "_offset_matched_timezone", lambda: zone)


def test_resolver_default_path_uses_host_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The resolver must reach the host-zone step and return its IANA name."""
    from hachi.core.config import _timezones as timezones

    _stub_host_zone(monkeypatch)
    assert timezones.resolve_timezone_name() == IST


def test_resolver_detects_zone_from_localtime_symlink_target() -> None:
    """``/etc/localtime`` targets name the zone after the ``zoneinfo`` component."""
    from hachi.core.config import _timezones as timezones

    # Both real host layouts (macOS /var/db/timezone, Linux /usr/share/zoneinfo)
    # and a relative target, as seen on the reporting host.
    assert timezones._name_from_zoneinfo_path("/var/db/timezone/zoneinfo/Asia/Kolkata") == IST
    assert timezones._name_from_zoneinfo_path("/usr/share/zoneinfo/Asia/Kolkata") == IST
    assert timezones._name_from_zoneinfo_path("../usr/share/zoneinfo/Europe/Berlin") == (
        "Europe/Berlin"
    )
    # Not a zoneinfo path, and a path naming a zone that does not exist.
    assert timezones._name_from_zoneinfo_path("/etc/machine-info") is None
    assert timezones._name_from_zoneinfo_path("/usr/share/zoneinfo/Not_A_Zone") is None


def test_resolver_reads_etc_timezone_file(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Debian-family hosts name the zone in ``/etc/timezone`` (trailing newline)."""
    from hachi.core.config import _timezones as timezones

    target = tmp_path / "timezone"
    target.write_text(f"{IST}\n", encoding="utf-8")
    monkeypatch.setattr(timezones, "ETC_TIMEZONE_FILE", target)
    assert timezones._etc_timezone() == IST


def test_resolver_env_beats_host_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    """``HACHI_TIMEZONE`` is precedence 1, above the host's zone."""
    from hachi.core.config import _timezones as timezones

    _stub_host_zone(monkeypatch, zone="America/New_York")
    monkeypatch.setenv("HACHI_TIMEZONE", IST)
    assert timezones.resolve_timezone_name() == IST


def test_resolver_invalid_value_falls_through_to_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bogus ``HACHI_TIMEZONE`` must not be emitted verbatim; it falls through."""
    from hachi.core.config import _timezones as timezones

    _stub_host_zone(monkeypatch)
    monkeypatch.setenv("HACHI_TIMEZONE", "Mars/Olympus_Mons")
    assert timezones.resolve_timezone_name() == IST


def test_resolver_falls_back_to_utc_when_nothing_resolves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Last resort stays UTC (and is still a valid IANA name)."""
    from hachi.core.config import _timezones as timezones

    _stub_host_zone(monkeypatch, zone=None)
    assert timezones.resolve_timezone_name() == "UTC"


def test_resolver_honours_settings_timezone(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """``[locale] timezone`` in settings.toml is used when the env var is unset."""
    from hachi.core.config import HachiPaths
    from hachi.core.config import _loader as config_loader
    from hachi.core.config import _timezones as timezones

    (tmp_path / "settings.toml").write_text(f'[locale]\ntimezone = "{IST}"\n', encoding="utf-8")
    paths = HachiPaths(
        config_dir=tmp_path, data_dir=tmp_path, cache_dir=tmp_path, state_dir=tmp_path
    )
    monkeypatch.setattr(config_loader, "get_hachi_paths", lambda: paths)
    monkeypatch.delenv("HACHI_TIMEZONE", raising=False)
    monkeypatch.setattr(timezones, "_symlinked_localtime", lambda: None)
    monkeypatch.setattr(timezones, "_etc_timezone", lambda: None)
    monkeypatch.setattr(timezones, "_offset_matched_timezone", lambda: "America/New_York")

    assert config_loader.load_effective_config().locale.timezone == IST
    assert timezones.resolve_timezone_name() == IST


def test_local_timezone_helper_is_not_utc_when_host_is_not_utc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The calendar helper delegates to the shared resolver (no hard-coded UTC)."""
    from hachi.integrations.google import calendar as calendar_module

    _stub_host_zone(monkeypatch)
    assert calendar_module._local_timezone() == IST


def test_scheduler_local_uses_the_shared_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    """``jobs.scheduler._resolve_tz("local")`` uses the same resolver as calendar."""
    from hachi.jobs import scheduler

    _stub_host_zone(monkeypatch)
    assert scheduler._resolve_tz("local") == zoneinfo.ZoneInfo(IST)


def test_create_event_default_path_honours_hachi_timezone_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No ``timezone=`` arg + HACHI_TIMEZONE set → the payload must carry it.

    Fails pre-BB-122 with ``timeZone == "UTC"``.
    """
    monkeypatch.setenv("HACHI_TIMEZONE", IST)
    client = FakeGoogleClient()
    client.add_response("POST", "/calendar/v3/calendars/primary/events", {"htmlLink": "L"})
    _cal(client).create_calendar_event(
        title="Standup",
        start_time_iso="2026-03-02T10:00:00+05:30",
        end_time_iso="2026-03-02T10:30:00+05:30",
    )
    body = _post_body(client)
    assert body["start"]["timeZone"] == IST
    assert body["end"]["timeZone"] == IST


def test_create_event_default_path_uses_resolved_host_timezone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no env/settings override the resolved host zone is embedded."""
    _stub_host_zone(monkeypatch)
    client = FakeGoogleClient()
    client.add_response("POST", "/calendar/v3/calendars/primary/events", {"htmlLink": "L"})
    _cal(client).create_calendar_event(
        title="Standup",
        start_time_iso="2026-03-02T10:00:00+05:30",
        end_time_iso="2026-03-02T10:30:00+05:30",
    )
    body = _post_body(client)
    assert body["start"]["timeZone"] == IST
    assert body["end"]["timeZone"] == IST


def test_create_event_naive_datetime_normalised_into_resolved_zone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A naive datetime must be interpreted in the resolved zone, not UTC."""
    _stub_host_zone(monkeypatch)
    client = FakeGoogleClient()
    client.add_response("POST", "/calendar/v3/calendars/primary/events", {"htmlLink": "L"})
    _cal(client).create_calendar_event(
        title="Standup",
        start_time_iso="2026-03-02T10:00:00",
        end_time_iso="2026-03-02T10:30:00",
    )
    body = _post_body(client)
    assert body["start"]["dateTime"] == "2026-03-02T10:00:00+05:30"
    assert body["end"]["dateTime"] == "2026-03-02T10:30:00+05:30"
    assert body["start"]["timeZone"] == IST


def test_create_event_aware_datetime_keeps_instant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An explicit offset is preserved; only the IANA ``timeZone`` is added."""
    _stub_host_zone(monkeypatch)
    client = FakeGoogleClient()
    client.add_response("POST", "/calendar/v3/calendars/primary/events", {"htmlLink": "L"})
    _cal(client).create_calendar_event(
        title="Standup",
        start_time_iso="2026-03-02T10:00:00Z",
        end_time_iso="2026-03-02T10:30:00Z",
    )
    body = _post_body(client)
    assert body["start"]["dateTime"] == "2026-03-02T10:00:00+00:00"
    assert body["start"]["timeZone"] == IST


def test_update_event_naive_datetime_normalised_into_resolved_zone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``update_event`` shares the same normalization as create."""
    _stub_host_zone(monkeypatch)
    client = FakeGoogleClient()
    client.add_response("GET", "/calendar/v3/calendars/primary/events/evt-1", {"id": "evt-1"})
    _cal(client).update_event(
        "evt-1",
        start_time_iso="2026-03-02T10:00:00",
        end_time_iso="2026-03-02T10:30:00",
    )
    patches = [c for c in client.calls if c[0] == "PATCH"]
    assert patches, "no PATCH was made"
    body = patches[0][2]["json_data"]
    assert body["start"] == {"dateTime": "2026-03-02T10:00:00+05:30", "timeZone": IST}
    assert body["end"] == {"dateTime": "2026-03-02T10:30:00+05:30", "timeZone": IST}


def test_find_free_time_uses_resolved_host_timezone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """freeBusy must ask for the resolved zone, not UTC."""
    _stub_host_zone(monkeypatch)
    client = FakeGoogleClient()
    client.add_response("POST", "/calendar/v3/freeBusy", {"calendars": {"primary": {"busy": []}}})
    result = _cal(client).find_free_time(duration_minutes=30, days_ahead=2)
    body = _post_body(client)
    assert body["timeZone"] == IST
    assert body["timeMin"].endswith("+05:30"), body["timeMin"]
    assert IST in result


class _RecordingRegistry:
    """Minimal stand-in for ToolRegistry; only ``register`` is needed."""

    def __init__(self) -> None:
        self.schemas: list[dict[str, Any]] = []

    def register(self, schema: dict[str, Any], fn: Any) -> None:
        self.schemas.append(schema)


def test_tool_schema_does_not_claim_a_false_timezone_default() -> None:
    """The schema said 'Defaults to system local timezone' while it sent UTC."""
    registry = _RecordingRegistry()
    _cal().register_tools(registry)  # type: ignore[arg-type]
    by_name = {s["name"]: s for s in registry.schemas}
    for tool in (
        "google_create_event",
        "google_create_recurring_event",
        "google_find_free_time",
        "google_update_event",
    ):
        description = by_name[tool]["input_schema"]["properties"]["timezone"]["description"]
        assert "system local timezone" not in description.lower(), tool
        assert "configured" in description.lower(), tool
