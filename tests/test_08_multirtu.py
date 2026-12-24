"""Cross-RTU command feedback conformance tests.

The simulator delivers command events through a single set of process-global
variables (cmdtime/cmdrtuno/cmdvalue/cmdtype/ioacmdv, iec104rs.py lines
129-132) shared by every RTU thread. Each RTU's cmdthread polls that mailbox
and must *skip* events addressed to a different RTU number while keeping the
thread alive. A ``break`` there used to end the thread permanently, so the
first command to one RTU killed the command feedback of every RTU with a
different number - the shipped iec104rs.csv defines ~150 such RTUs, which
triggered this in normal use.

These tests run two RTUs (different numbers, different TCP ports) sharing one
IO database and verify that:
  * command feedback works on both connections, alternating (regression test
    for the thread-killing ``break``),
  * feedback is never cross-routed to the other RTU's connection.
"""
from __future__ import annotations

import pytest

from tests import proto104 as p
from tests.harness import SimulatorProcess

RTU_A = 32
RTU_B = 33
ORIG = 0x2A

IODATA = [
    # command rows: row[3]=command IOA, row[4]=paired status IOA
    [10, 'N', 45, 2001, 3001, 0, '', '', '', '', 'SCO cmd -> SPI status'],
    [11, 'N', 46, 2002, 3002, 0, '', '', '', '', 'DCO cmd -> DPI status'],
    # status/feedback rows (must follow their command rows in the file)
    [20, 'N', 1, 3001, 1, 0, '', '', '', '', 'SPI feedback'],
    [21, 'N', 3, 3002, 2, 0, '', '', '', '', 'DPI feedback'],
]


@pytest.fixture
def sim(simulator):
    return simulator(rtuno=RTU_A, extra_rtus=[RTU_B], k=100000,
                     idletime=3600, iodata_rows=IODATA)


@pytest.fixture
def ab(sim, masters):
    """Two connected masters, one per RTU, both STARTDT-activated."""
    a = masters(sim.port)
    b = masters(sim.extra_ports[0])
    a.send_u(p.U_STARTDT_ACT)
    b.send_u(p.U_STARTDT_ACT)
    a.collect(timeout=3.0)          # consume con + init marker on each RTU
    b.collect(timeout=3.0)
    return a, b


def command(type_id: int, ioa: int, qos: int, ca: int) -> bytes:
    return p.build_asdu(type_id, p.COT_ACTIVATION, orig=ORIG, ca=ca,
                         ioa=ioa, payload=bytes([qos]))


def sponts(master, ca: int):
    """Spontaneous (COT=3) I-format frames addressed to `ca` on this link."""
    return [f.asdu_obj for f in master.collect(timeout=3.0)
            if f.fmt == 'I' and f.asdu_obj is not None
            and f.asdu_obj.cot == p.COT_SPONT and f.asdu_obj.ca == ca]


def test_command_feedback_survives_across_rtus(ab):
    """The first command to one RTU must not end the command thread of the
    other: alternating commands keep producing spontaneous feedback on each
    connection (with the correct value encoding)."""
    a, b = ab
    for _ in range(3):
        a.send_i(command(p.C_SC_NA_1, 2001, qos=0x01, ca=RTU_A))
        fb = sponts(a, RTU_A)
        assert len(fb) == 1
        assert fb[0].type_id == p.M_SP_NA_1
        assert fb[0].ioa == 3001
        assert fb[0].payload[0] == 0x01        # SPI: bit 0 = ON

        b.send_i(command(p.C_DC_NA_1, 2002, qos=0x02, ca=RTU_B))
        fb = sponts(b, RTU_B)
        assert len(fb) == 1
        assert fb[0].type_id == p.M_DP_NA_1
        assert fb[0].ioa == 3002
        assert fb[0].payload[0] == 0x02        # DPI: DIQ 10 = ON


def test_feedback_is_not_cross_routed(ab):
    """A command addressed to one RTU produces spontaneous feedback only on
    that RTU's connection; the other RTU skips the global event without
    emitting anything - and stays alive for its own commands."""
    a, b = ab
    a.send_i(command(p.C_SC_NA_1, 2001, qos=0x01, ca=RTU_A))
    assert len(sponts(a, RTU_A)) == 1
    assert sponts(b, RTU_B) == []          # B silent for A's command

    b.send_i(command(p.C_SC_NA_1, 2001, qos=0x01, ca=RTU_B))
    assert len(sponts(b, RTU_B)) == 1
    assert sponts(a, RTU_A) == []          # A silent for B's command
