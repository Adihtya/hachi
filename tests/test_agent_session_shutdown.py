"""AgentSession.shutdown() must shut down the per-session tool thread pool.

Regression coverage: ``AgentSession.shutdown()`` closes the session store,
LLM clients, browser controller, memory vault, integrations, and MCP manager,
but it never called ``self.loop.shutdown()``, which is what actually shuts
down ``ExecutionLoop._tool_pool`` (a ``ThreadPoolExecutor`` with 4 worker
threads created per session). Every session ended this way leaked its tool
thread pool for the lifetime of the process.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from hachi.gateway.orchestrator import AgentSession


def _minimal_agent_session() -> AgentSession:
    """Build a minimal AgentSession instance touching only what shutdown() reads.

    Mirrors the ``_agent_with()`` pattern in tests/test_mcp_lifecycle.py:
    ``AgentSession.__new__`` + manual attribute wiring, avoiding a full
    ``boot_agent`` bootstrap (LLM client, vault, DB, etc.) for a pure
    lifecycle/plumbing test.
    """
    agent = AgentSession.__new__(AgentSession)
    agent.loop = MagicMock()
    agent.loop.llm_client = None
    agent.memory = MagicMock()
    agent.memory.history = []
    agent.memory.vault = None
    agent.vault = None
    agent.integrations = MagicMock()
    agent.mcp_manager = MagicMock()
    agent.mcp_manager.server_count = 0
    agent._schedule_runner = None
    agent._resident_worker = None
    agent._job_worker = None
    agent._session_id = None
    agent._session_store = None
    agent._sub_agent_client = None
    agent._browser_controller = None
    agent._event_emitter = lambda *_a, **_kw: None
    return agent


class TestAgentSessionShutdown:
    def test_shutdown_shuts_down_tool_pool(self) -> None:
        agent = _minimal_agent_session()

        agent.shutdown()

        agent.loop.shutdown.assert_called_once()


class TestUnstartedScheduleRunner:
    """BB-119: every session owns a ScheduleRunner but only the first is started."""

    def test_runner_stop_on_unstarted_runner_does_not_raise(self) -> None:
        from hachi.jobs.scheduler import Scheduler, ScheduleRunner

        sched = Scheduler.__new__(Scheduler)
        runner = ScheduleRunner(sched, fire=lambda _s: None, tick_interval_seconds=60)

        runner.stop(timeout=0.1)  # never started: must not raise

        assert runner._stop.is_set()

    def test_runner_stop_still_stops_a_started_runner(self) -> None:
        from hachi.jobs.scheduler import Scheduler, ScheduleRunner

        sched = Scheduler.__new__(Scheduler)
        runner = ScheduleRunner(sched, fire=lambda _s: None, tick_interval_seconds=60)
        runner.start()
        runner.stop(timeout=3.0)

        assert not runner._thread.is_alive()

    def test_shutdown_with_unstarted_runner_still_reaches_later_cleanup(self) -> None:
        from hachi.jobs.scheduler import Scheduler, ScheduleRunner

        agent = _minimal_agent_session()
        sched = Scheduler.__new__(Scheduler)
        agent._schedule_runner = ScheduleRunner(
            sched, fire=lambda _s: None, tick_interval_seconds=60
        )

        agent.shutdown()

        agent.loop.shutdown.assert_called_once()
