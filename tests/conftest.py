"""Shared fixtures for the IEC-104 RTU simulator test suite."""
from __future__ import annotations

import pytest

from tests.harness import SimulatorProcess, display_available
from tests.master104 import MasterClient

SKIP_REASON = ('IEC-104 simulator GUI requires an X display: set DISPLAY '
               '(e.g. DISPLAY=:0) or run the suite under xvfb-run')


@pytest.fixture
def simulator():
    """Factory fixture: simulator(**cfg) -> started SimulatorProcess.

    Every simulator created through this fixture is stopped automatically
    at the end of the test.
    """
    created = []

    def _factory(**kwargs):
        if not display_available():
            pytest.skip(SKIP_REASON)
        sim = SimulatorProcess(**kwargs)
        sim.start()
        created.append(sim)
        return sim

    yield _factory
    for sim in created:
        sim.stop()


@pytest.fixture
def masters():
    """Factory fixture: masters(port) -> connected MasterClient (auto-closed)."""
    created = []

    def _factory(port, **kwargs):
        master = MasterClient(port, **kwargs)
        master.connect()
        created.append(master)
        return master

    yield _factory
    for master in created:
        master.close()