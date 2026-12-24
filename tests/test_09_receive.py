"""Receive path regression tests.

TCP is a byte stream: APDUs may arrive split or merged. Invalid data must cost
at most the current connection, never the RTU, and nothing from a closed
connection may reach the next one.
"""
from __future__ import annotations

import time

import pytest

from tests import proto104 as p
from tests.harness import SimulatorProcess

RTUNO = 32
IODATA = [[i, 'Y', 1, 1000 + i, 1, 0, '', '', '', '', f'spi {i}']
          for i in range(20)]
# command without a status row, so it produces no feedback
IODATA.append([100, 'N', 45, 5000, 9999, 0, '', '', '', '', 'SCO cmd'])

STARTDT = p.build_apdu_u(p.U_STARTDT_ACT)
TESTFR = p.build_apdu_u(p.U_TESTFR_ACT)


def gi() -> bytes:
    return p.build_asdu(p.C_IC_NA_1, p.COT_ACTIVATION, ca=RTUNO, payload=b'\x14')


def sco() -> bytes:
    return p.build_asdu(p.C_SC_NA_1, p.COT_ACTIVATION, ca=RTUNO, ioa=5000,
                        payload=b'\x01')


@pytest.fixture
def sim():
    with SimulatorProcess(rtuno=RTUNO, k=100000, idletime=3600,
                          iodata_rows=IODATA) as s:
        yield s


def ufuncs(frames):
    return [f.ctrl[0] for f in frames if f.fmt == 'U']


def assert_clean_start(master):
    """STARTDT on a new connection yields exactly STARTDT con and the end of
    initialization frame, with both sequence numbers at 0."""
    master.send_raw(STARTDT)
    frames = master.collect(timeout=5.0, quiet=1.0)
    assert [f.fmt for f in frames] == ['U', 'I']
    assert frames[0].ctrl[0] == p.U_STARTDT_CON
    assert frames[1].asdu_obj.type_id == 70
    assert p.seq_ns(frames[1].ctrl) == 0
    assert p.seq_nr(frames[1].ctrl) == 0


def test_frames_split_into_single_octets(sim, masters):
    master = masters(sim.port)
    for octet in STARTDT + p.build_apdu_i(sco()):
        master.send_raw(bytes([octet]))
        time.sleep(0.02)
    frames = master.collect(timeout=5.0, quiet=1.0)
    assert not master.eof
    assert ufuncs(frames) == [p.U_STARTDT_CON]
    cots = [f.asdu_obj.cot for f in frames
            if f.fmt == 'I' and f.asdu_obj.type_id == p.C_SC_NA_1]
    assert cots == [p.COT_ACTCON, p.COT_ACTTERM]


def test_frames_merged_into_one_segment(sim, masters):
    master = masters(sim.port)
    # the last frame is incomplete until the second send
    master.send_raw(STARTDT + TESTFR * 5 + p.build_apdu_i(sco()) + TESTFR[:3])
    time.sleep(0.3)
    master.send_raw(TESTFR[3:])
    frames = master.collect(timeout=5.0, quiet=1.0)
    assert not master.eof
    assert ufuncs(frames) == [p.U_STARTDT_CON] + [p.U_TESTFR_CON] * 6
    assert len([f for f in frames if f.fmt == 'I'
                and f.asdu_obj.type_id == p.C_SC_NA_1]) == 2


@pytest.mark.parametrize('data', [
    pytest.param(b'\x00' + TESTFR, id='misaligned'),
    pytest.param(b'\x68\x00', id='length-0'),
    pytest.param(b'\x68\x03\x43\x00\x00', id='length-3'),
    pytest.param(b'\x68\xfe' + bytes(254), id='length-254'),
    pytest.param(b'\x68\x04\x00\x00\x00\x00', id='no-asdu'),
    pytest.param(p.build_apdu_i(sco()[:5]), id='partial-asdu-header'),
    pytest.param(p.build_apdu_i(sco()[:9]), id='command-without-value'),
    pytest.param(p.build_apdu_i(p.build_asdu(
        p.C_CS_NA_1, p.COT_ACTIVATION, ca=RTUNO)), id='clock-sync-without-time'),
])
def test_invalid_data_closes_connection_only(sim, masters, data):
    master = masters(sim.port)
    master.send_raw(STARTDT)
    master.collect(timeout=5.0)
    master.send_raw(data)
    assert master.collect(timeout=5.0, quiet=100.0) == []
    assert master.eof
    master.close()
    assert_clean_start(masters(sim.port))


def test_queued_frames_do_not_reach_next_connection(sim, masters):
    master = masters(sim.port)
    master.send_raw(STARTDT + p.build_apdu_i(sco()) * 60)
    # The first reply shows that the server accepted this connection. Without
    # it, the next connect may queue on the listener that is about to close.
    assert master.recv_frames(timeout=5.0) != []
    master.close()
    assert_clean_start(masters(sim.port))


def test_stalled_transmission_does_not_reach_next_connection(masters):
    """A GI waiting for the k window is abandoned when the master leaves."""
    with SimulatorProcess(rtuno=RTUNO, k=2, idletime=3600,
                          iodata_rows=IODATA) as sim:
        master = masters(sim.port)
        master.send_raw(STARTDT)
        master.collect(timeout=5.0)
        master.send_i(gi())
        master.collect(timeout=3.0, quiet=0.8)
        master.close()
        assert_clean_start(masters(sim.port))


def test_stalled_command_reply_does_not_reach_next_connection(masters):
    """With k=1 the ACTTERM of a command waits for the k window; it must not
    be sent on the next connection."""
    with SimulatorProcess(rtuno=RTUNO, k=1, idletime=3600,
                          iodata_rows=IODATA) as sim:
        master = masters(sim.port)
        master.send_raw(STARTDT)
        master.collect(timeout=5.0)
        master.send_i(sco())
        frames = master.collect(timeout=3.0, quiet=0.8)
        assert [f.asdu_obj.cot for f in frames if f.fmt == 'I'] == [p.COT_ACTCON]
        master.close()
        assert_clean_start(masters(sim.port))
