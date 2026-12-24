"""Flow control / supervision conformance tests.

Covers: k-count stall behaviour and resumption by master activity, idle
timeout disconnection (tddisconnect), the single-connection-per-RTU limit
and its recovery, and the reactive-only TESTFR supervision (no t1/t2/t3
timers, no server-initiated TESTFR act - see notimplemented.md).
"""
from __future__ import annotations

import time

import pytest

from tests import proto104 as p
from tests.harness import SimulatorProcess
from tests.master104 import MasterClient

RTUNO = 32

IODATA_BIG = [[i, 'Y', 1, 1000 + i, 1, 0, '', '', '', '', f'spi {i}']
               for i in range(20)]


def gi_activation(ca: int = RTUNO) -> bytes:
    return p.build_asdu(p.C_IC_NA_1, p.COT_ACTIVATION, orig=0, ca=ca, ioa=0)


def test_k_stall_and_resume():
    """With k=2 the server stalls after k unacknowledged I-frames; master
    activity (any received frame resets sentnorec) releases the next k
    frames, so the full GI burst completes only while the master keeps
    poking. This is the only flow-control mechanism implemented."""
    with SimulatorProcess(rtuno=RTUNO, k=2, idletime=3600,
                         iodata_rows=IODATA_BIG) as sim:
        master = MasterClient(sim.port)
        master.connect()
        master.send_u(p.U_STARTDT_ACT)
        first_phase = master.collect(timeout=5.0)
        assert len([f for f in first_phase if f.fmt == 'I']) == 1  # init marker

        master.send_i(gi_activation())
        stalled = master.collect(timeout=2.5, quiet=0.8)
        iframes = [f for f in stalled if f.fmt == 'I']
        # stall after exactly k=2 server I-frames (act-con + 1 monitoring)
        assert len(iframes) == 2

        # confirmed stall: nothing more arrives without master activity
        more = master.collect(timeout=1.5, quiet=0.5)
        assert more == []

        # master activity resumes the burst (k frames per poke)
        deadline = time.monotonic() + 60
        total = len(iframes)
        while time.monotonic() < deadline and total < 22:
            master.send_u(p.U_TESTFR_ACT)
            frames = master.collect(timeout=1.0, quiet=0.3)
            total += len([f for f in frames if f.fmt == 'I'])
        assert total == 22          # act-con + 20 monitoring + end-of-GI

        master.close()


def test_idle_disconnect():
    """tddisconnect (init file column 6): after that many seconds without
    received data the server closes the connection; a new connection is
    accepted afterwards and the RTU state is re-initialised."""
    with SimulatorProcess(rtuno=RTUNO, k=100000, idletime=2,
                         iodata_rows=[]) as sim:
        master = MasterClient(sim.port, timeout=2.0)
        master.connect()
        master.send_u(p.U_STARTDT_ACT)
        # quiet=large: wait for the server-initiated EOF, not for a quiet gap
        frames = master.collect(timeout=15.0, quiet=100.0)
        assert master.eof                      # server closed the connection
        assert len([f for f in frames if f.fmt == 'U']) == 1

        # reconnect: the server re-opens its listener after the disconnect
        master2 = MasterClient(sim.port, timeout=2.0)
        master2.connect(timeout=15.0)
        master2.send_u(p.U_STARTDT_ACT)
        frames2 = master2.collect(timeout=5.0)
        assert [f for f in frames2 if f.fmt == 'U'
                and f.ctrl[0] == p.U_STARTDT_CON] != []
        master2.close()


def test_single_connection_limit():
    """The RTU accepts exactly one control connection; a second connection
    attempt is refused while the first is held, and succeeds again after
    the first client disconnects."""
    with SimulatorProcess(rtuno=RTUNO, k=100000, idletime=3600,
                         iodata_rows=[]) as sim:
        m1 = MasterClient(sim.port)
        m1.connect()
        m1.send_u(p.U_STARTDT_ACT)
        assert [f for f in m1.collect(timeout=10.0) if f.fmt == 'U'] != []
        # server has now accepted m1 and closed its listener
        time.sleep(0.2)
        m2 = MasterClient(sim.port)
        with pytest.raises((ConnectionRefusedError, OSError)):
            m2.connect(timeout=3.0)
        m1.close()
        # after m1 goes away the listener is re-opened
        m2.connect(timeout=15.0)
        m2.close()


def test_server_never_initiates_testfr():
    """TESTFR supervision is reactive only: the server answers TESTFR act
    but never sends TESTFR act on its own (no t3 timer implemented)."""
    with SimulatorProcess(rtuno=RTUNO, k=100000, idletime=3600,
                         iodata_rows=[]) as sim:
        master = MasterClient(sim.port)
        master.connect()
        master.send_u(p.U_STARTDT_ACT)
        frames = master.collect(timeout=4.0)
        assert not master.eof
        uframes = [f for f in frames if f.fmt == 'U']
        assert len(uframes) == 1
        assert uframes[0].ctrl[0] == p.U_STARTDT_CON
        assert not [f for f in uframes if f.ctrl[0] == p.U_TESTFR_ACT]
        master.close()