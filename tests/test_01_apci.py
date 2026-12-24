"""APCI / transport layer conformance tests.

Covers: TCP connectivity, STARTDT/STOPDT/TESTFR supervision (U-format),
the S-format fallback for unrecognised frames, I-format sequence numbering
and the absence of receive-sequence validation (documented deviations).
"""
from __future__ import annotations

import socket

import pytest

from tests import proto104 as p
from tests.harness import SimulatorProcess
from tests.master104 import MasterClient

RTUNO = 32

# IO database used across this module (all rows GI-enabled).
IODATA = [
    [1, 'Y', 1, 101, 1, 0, '', '', '', '', 'spi on'],
    [2, 'Y', 1, 102, 0, 0, '', '', '', '', 'spi off'],
    [3, 'Y', 9, 201, 0.5, 0, '', '', '', '', 'normalized'],
]

IODATA_SEQ = [[i, 'Y', 1, 1000 + i, 1, 0, '', '', '', '', f'spi {i}']
               for i in range(300)]


@pytest.fixture
def sim():
    with SimulatorProcess(rtuno=RTUNO, k=100000, idletime=3600,
                         iodata_rows=IODATA) as s:
        yield s


@pytest.fixture
def master(sim, masters):
    return masters(sim.port)


def gi_activation(ca: int = RTUNO, cot: int = p.COT_ACTIVATION,
                  orig: int = 0) -> bytes:
    """C_IC_NA_1 general interrogation activation frame."""
    return p.build_asdu(p.C_IC_NA_1, cot, orig=orig, ca=ca, ioa=0)


# ---------------------------------------------------------------------------
# TCP connectivity
# ---------------------------------------------------------------------------
def test_tcp_listener_accepts_connection(sim, masters):
    with MasterClient(sim.port) as m:
        assert m._sock is not None


def test_connection_refused_on_closed_port():
    from tests.harness import find_free_port
    port = find_free_port()
    with pytest.raises((ConnectionRefusedError, OSError)):
        with socket.create_connection(('127.0.0.1', port), timeout=2.0):
            pass


# ---------------------------------------------------------------------------
# U-format supervision
# ---------------------------------------------------------------------------
def test_startdt_act_con(sim, master):
    master.send_u(p.U_STARTDT_ACT)
    frames = master.collect(timeout=5.0)
    uframes = [f for f in frames if f.fmt == 'U']
    assert len(uframes) == 1
    assert uframes[0].ctrl[0] == p.U_STARTDT_CON
    assert uframes[0].ufunc_name == 'STARTDT con'


def test_first_startdt_emits_nonstandard_init_marker(sim, master):
    """Pins the observed 'end of initialization' frame: TypeID 0x46 (70) is
    not a standard IEC 60870-5-104 type, COT=4, and the ASDU carries one
    octet beyond the standard 9-octet overhead. Documented in
    notimplemented.md."""
    master.send_u(p.U_STARTDT_ACT)
    frames = master.collect(timeout=5.0)
    iframes = [f for f in frames if f.fmt == 'I']
    assert len(iframes) == 1
    asdu = p.parse_asdu(iframes[0].asdu)
    assert asdu.type_id == 0x46
    assert asdu.cot == p.COT_INIT
    assert asdu.ca == RTUNO
    assert len(iframes[0].asdu) == 10          # 9-octet overhead + 1 extra
    assert iframes[0].asdu[9] == 0x00         # the extra octet


def test_repeated_startdt_does_not_repeat_init_marker(sim, master):
    master.send_u(p.U_STARTDT_ACT)
    first = master.collect(timeout=5.0)
    assert len([f for f in first if f.fmt == 'U']) == 1

    master.send_u(p.U_STARTDT_ACT)
    second = master.collect(timeout=5.0)
    assert len([f for f in second if f.fmt == 'U']) == 1
    # dataactive is already 1 -> no new 0x46 marker frame
    assert len([f for f in second if f.fmt == 'I']) == 0


def test_testfr_act_con(sim, master):
    for _ in range(3):
        master.send_u(p.U_TESTFR_ACT)
    frames = master.collect(timeout=5.0)
    uframes = [f for f in frames if f.fmt == 'U']
    assert len(uframes) == 3
    assert all(f.ctrl[0] == p.U_TESTFR_CON for f in uframes)


def test_stopdt_act_con_and_suppresses_data_transmission(sim, master):
    """STOPDT act (0x13) is answered with STOPDT con (0x23) - the symmetric
    U-format bit layout - and afterwards the server suppresses process data:
    a GI activation yields no monitoring frames (until STARTDT resumes)."""
    master.send_u(p.U_STARTDT_ACT)
    master.collect(timeout=5.0)

    master.send_u(p.U_STOPDT_ACT)
    frames = master.collect(timeout=5.0)
    uframes = [f for f in frames if f.fmt == 'U']
    assert len(uframes) == 1
    assert uframes[0].ctrl[0] == p.U_STOPDT_CON

    # GI activation after STOPDT: no monitoring data must be transmitted
    master.send_i(gi_activation())
    frames = master.collect(timeout=3.0)
    monitoring = [f for f in frames
                  if f.fmt == 'I' and f.asdu_obj is not None
                  and f.asdu_obj.type_id in (p.M_SP_NA_1, p.M_DP_NA_1,
                                             p.M_ME_NA_1, p.M_ME_NB_1,
                                             p.M_ME_NC_1)
                  and f.asdu_obj.cot == p.COT_GI]
    assert monitoring == []

    # STARTDT resumes data transmission
    master.send_u(p.U_STARTDT_ACT)
    master.collect(timeout=5.0)
    master.send_i(gi_activation())
    frames = master.collect(timeout=5.0)
    monitoring = [f for f in frames
                  if f.fmt == 'I' and f.asdu_obj is not None
                  and f.asdu_obj.type_id in (p.M_SP_NA_1, p.M_DP_NA_1,
                                             p.M_ME_NA_1, p.M_ME_NB_1,
                                             p.M_ME_NC_1)
                  and f.asdu_obj.cot == p.COT_GI]
    assert len(monitoring) == len(IODATA)


# ---------------------------------------------------------------------------
# S-format fallback
# ---------------------------------------------------------------------------
def test_s_format_fallback_for_unknown_typeid(sim, master):
    master.send_i(p.build_asdu(200, p.COT_ACTIVATION, ca=RTUNO))
    frames = master.collect(timeout=5.0)
    sframes = [f for f in frames if f.fmt == 'S']
    assert len(sframes) == 1
    assert sframes[0].ctrl[0] == 0x01


def test_s_format_fallback_for_wrong_ca(sim, master):
    """A C_IC_NA_1 addressed to a different CA is not honoured; the frame
    falls through to the generic S-format acknowledgement."""
    master.send_i(gi_activation(ca=0))
    frames = master.collect(timeout=5.0)
    assert [f for f in frames if f.fmt == 'S'] != []
    monitoring = [f for f in frames
                  if f.fmt == 'I' and f.asdu_obj is not None
                  and f.asdu_obj.cot == p.COT_GI]
    assert monitoring == []


def test_master_s_frames_are_ignored_without_response(sim, master):
    """The server does not answer master S-frames (no supervision of the
    master's acknowledgements)."""
    master.send_s(nr=0)
    master.send_s(nr=1)
    frames = master.collect(timeout=2.0)
    assert frames == []


# ---------------------------------------------------------------------------
# I-format sequence numbering
# ---------------------------------------------------------------------------
def test_server_tx_sequence_numbers(simulator, masters):
    """300 GI points -> 302 server I-frames (actcon + 300 + end-of-GI).
    N(S) must run 0,1,2,... with the low octet wrapping at 128 and the high
    octet incrementing; N(R) reflects the count of master I-frames received
    (counted but never validated)."""
    with SimulatorProcess(rtuno=RTUNO, k=100000, idletime=3600,
                         iodata_rows=IODATA_SEQ) as sim:
        master = masters(sim.port)
        master.send_u(p.U_STARTDT_ACT)          # dataactive=1 -> GI data flows
        # 5 unrecognised-type I-frames (each increments the server RX counter)
        for _ in range(5):
            master.send_i(p.build_asdu(200, p.COT_ACTIVATION, ca=RTUNO))
        master.send_i(gi_activation())
        frames = master.collect(timeout=15.0)

    iframes = [f for f in frames if f.fmt == 'I']
    # init marker + actcon + 300 monitoring + end-of-GI
    assert len(iframes) == 303
    # N(S): 0..302 in order
    assert [f.ns for f in iframes] == list(range(303))
    # control octet 1 = N(S) low 7 bits << 1; octet 2 = high byte
    for idx, f in enumerate(iframes):
        assert f.ctrl[0] == ((idx % 128) * 2) & 0xFF
        assert f.ctrl[1] == idx // 128
    # N(R): 0 for the init marker (no master I-frame received yet), then it
    # counts the 6 master I-frames (5 unknown + GI activation) - counted but
    # never validated
    assert iframes[0].nr == 0
    assert all(f.nr == 6 for f in iframes[1:])


def test_duplicate_rx_sequence_numbers_not_rejected(sim, master):
    """The server performs no receive-sequence validation: ten I-frames all
    carrying N(S)=0 are all answered (with the S-format fallback)."""
    ctrl = bytes([0x00, 0x00, 0x00, 0x00])
    for _ in range(10):
        master.send_i(p.build_asdu(200, p.COT_ACTIVATION, ca=RTUNO),
                      ctrl=ctrl)
    frames = master.collect(timeout=5.0)
    assert len([f for f in frames if f.fmt == 'S']) == 10