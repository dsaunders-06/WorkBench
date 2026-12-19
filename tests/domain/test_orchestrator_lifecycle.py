from __future__ import annotations

import pytest

from qat.domain.bus import EventBus
from qat.domain.orchestrator import Orchestrator


class RecordingEngine:
    name = "recording-engine"

    def __init__(self) -> None:
        self.started = False
        self.stopped = False

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True


@pytest.mark.asyncio
async def test_start_all_with_no_engines_is_a_noop():
    orchestrator = Orchestrator(EventBus())
    await orchestrator.start_all()
    assert orchestrator.is_running


@pytest.mark.asyncio
async def test_start_all_starts_registered_engines():
    orchestrator = Orchestrator(EventBus())
    engine = RecordingEngine()
    orchestrator.register(engine)

    await orchestrator.start_all()

    assert engine.started
    assert orchestrator.is_running


@pytest.mark.asyncio
async def test_stop_all_stops_registered_engines():
    orchestrator = Orchestrator(EventBus())
    engine = RecordingEngine()
    orchestrator.register(engine)

    await orchestrator.start_all()
    await orchestrator.stop_all()

    assert engine.stopped
    assert not orchestrator.is_running


@pytest.mark.asyncio
async def test_start_all_is_idempotent():
    orchestrator = Orchestrator(EventBus())
    engine = RecordingEngine()
    orchestrator.register(engine)

    await orchestrator.start_all()
    engine.started = False  # reset to detect a second start() call
    await orchestrator.start_all()

    assert not engine.started


@pytest.mark.asyncio
async def test_stop_all_before_start_is_a_noop():
    orchestrator = Orchestrator(EventBus())
    engine = RecordingEngine()
    orchestrator.register(engine)

    await orchestrator.stop_all()

    assert not engine.stopped


@pytest.mark.asyncio
async def test_starting_engine_name_is_available_during_and_after_failed_start():
    orchestrator = Orchestrator(EventBus())
    observed = []

    class FailingEngine(RecordingEngine):
        name = "failing-engine"

        async def start(self):
            observed.append(orchestrator.starting_engine)
            raise RuntimeError("start failed")

    orchestrator.register(FailingEngine())

    with pytest.raises(RuntimeError, match="start failed"):
        await orchestrator.start_all()

    assert observed == ["failing-engine"]
    assert orchestrator.starting_engine == "failing-engine"
    assert not orchestrator.is_running


@pytest.mark.asyncio
async def test_starting_engine_name_is_cleared_after_successful_starts():
    orchestrator = Orchestrator(EventBus())
    observed = []

    class NamedEngine(RecordingEngine):
        def __init__(self, name):
            super().__init__()
            self.name = name

        async def start(self):
            observed.append(orchestrator.starting_engine)
            await super().start()

    orchestrator.register(NamedEngine("first"))
    orchestrator.register(NamedEngine("second"))

    assert orchestrator.starting_engine is None
    await orchestrator.start_all()

    assert observed == ["first", "second"]
    assert orchestrator.starting_engine is None
    assert orchestrator.is_running
