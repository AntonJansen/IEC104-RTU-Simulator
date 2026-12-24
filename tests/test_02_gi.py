"""General interrogation (C_IC_NA_1 / TypeID 100) conformance tests.

Verifies GI activation handling, the monitoring-frame content (type ids,
COTs, IOAs, value encodings, QDS, VSQ, CA/originator echo), frame ordering,
broadcast addressing and the flattening of time-tagged types 30/31/34/35/36
to their untagged equivalents on the wire.
"""
from __future__ import annotations

import struct

import pytest

from tests import proto104 as p
from tests.harness import SimulatorProcess

RTUNO = 32
ORIG = 0x2A

# GI-enabled database covering every type the simulator maps for GI:
# 1, 3, 9, 11, 13 untagged and 30, 31, 34, 35, 36 (flattened on the wire).
IODATA = [
    [1, 'Y', 1, 101, 1, 0, '', '', '', '', 'spi on'],
    [2, 'Y', 1, 102, 0, 0, '', '', '', '', 'spi off'],
    [3, 'Y', 3, 201, 2, 0, '', '', '', '', 'dpi on'],
    [4, 'Y', 3, 202, 1, 0, '', '', '', '', 'dpi off'],
    [5, 'Y', 9, 301, 0.5, 0, '', '', '', '', 'normalized half'],
    [6, 'Y', 9, 302, -1.0, 0, '', '', '', '', 'normalized full neg'],
    [7, 'Y', 11, 401, 1234, 0, '', '', '', '', 'scaled'],
    [8, 'Y', 13, 501, 11.23, 0, '', '', '', '', 'float'],
    [9, 'Y', 30, 601, 1, 0, '', '', '', '', 'spi timetag -> wire 1'],
    [10, 'Y', 31, 602, 2, 0, '', '', '', '', 'dpi timetag -> wire 3'],
    [11, 'Y', 34, 603, 0.25, 0, '', '', '', '', 'norm timetag -> wire 9'],
    [12, 'Y', 35, 604, 5678, 0, '', '', '', '', 'scaled timetag -> wire 11'],
    [13, 'Y', 36, 605, -2.5, 0, '', '', '', '', 'float timetag -> wire 13'],
]

# Expected monitoring frames on the wire: (type_id, ioa, value)
EXPECTED = [
    (p.M_SP_NA_1, 101, 1),
    (p.M_SP_NA_1, 102, 0),
    (p.M_DP_NA_1, 201, 2),
    (p.M_DP_NA_1, 202, 1),
    (p.M_ME_NA_1, 301, 16383),      # int(0.5 * 32767)
    (p.M_ME_NA_1, 302, -32767),     # int(-1.0 * 32767)
    (p.M_ME_NB_1, 401, 1234),
    (p.M_ME_NC_1, 501, 11.23),
    (p.M_SP_NA_1, 601, 1),
    (p.M_DP_NA_1, 602, 2),
    (p.M_ME_NA_1, 603, 8191),       # int(0.25 * 32767)
    (p.M_ME_NB_1, 604, 5678),
    (p.M_ME_NC_1, 605, -2.5),
]


@pytest.fixture
def sim():
    with SimulatorProcess(rtuno=RTUNO, k=100000, idletime=3600,
                         iodata_rows=IODATA) as s:
        yield s


@pytest.fixture
def master(sim, masters):
    return masters(sim.port)


def gi_activation(ca: int = RTUNO, cot: int = p.COT_ACTIVATION,
                  orig: int = ORIG) -> bytes:
    return p.build_asdu(p.C_IC_NA_1, cot, orig=orig, ca=ca, ioa=0)


def monitoring_frames(frames):
    return [f.asdu_obj for f in frames
            if f.fmt == 'I' and f.asdu_obj is not None
            and f.asdu_obj.type_id in (p.M_SP_NA_1, p.M_DP_NA_1,
                                       p.M_ME_NA_1, p.M_ME_NB_1,
                                       p.M_ME_NC_1)]


def value_of(asdu) -> object:
    """Extract the value field of a monitoring frame as a comparable object."""
    if asdu.type_id in (p.M_SP_NA_1, p.M_DP_NA_1):
        return asdu.payload[0]
    if asdu.type_id in (p.M_ME_NA_1, p.M_ME_NB_1):
        v = asdu.payload[0] | (asdu.payload[1] << 8)
        return v - 0x10000 if v >= 0x8000 else v
    if asdu.type_id == p.M_ME_NC_1:
        return struct.unpack('<f', asdu.payload[0:4])[0]
    raise AssertionError(f'unexpected type {asdu.type_id}')


def activate(master):
    """STARTDT handshake: sets dataactive on the RTU so that monitoring
    data is transmitted; consumes the con and init-marker frames."""
    master.send_u(p.U_STARTDT_ACT)
    master.collect(timeout=5.0)


def test_gi_returns_all_monitoring_points(sim, master):
    activate(master)
    master.send_i(gi_activation())
    frames = master.collect(timeout=8.0)
    got = monitoring_frames(frames)
    assert len(got) == len(EXPECTED)
    for (exp_type, exp_ioa, exp_value), asdu in zip(EXPECTED, got):
        assert asdu.type_id == exp_type
        assert asdu.ioa == exp_ioa
        if exp_type == p.M_ME_NC_1:
            # IEEE 754 single precision cannot represent every value exactly
            assert value_of(asdu) == pytest.approx(exp_value, rel=1e-5)
        else:
            assert value_of(asdu) == exp_value
        assert asdu.ca == RTUNO
        assert asdu.orig == ORIG          # originator echoed from the master
        assert asdu.cot == p.COT_GI
        assert asdu.vsq == 1              # FI=0, count=1 (objno=1)
        if asdu.type_id in (p.M_ME_NA_1, p.M_ME_NB_1, p.M_ME_NC_1):
            # QDS octet follows the value field; always 0 in the simulator
            assert p.parse_qds(asdu.payload[-1]) == {'iv': 0, 'nt': 0,
                                                     'sb': 0, 'bl': 0, 'ov': 0}


def test_gi_only_uses_untagged_type_ids_on_the_wire(sim, master):
    """Configured time-tagged types 30/31/34/35/36 are flattened to
    1/3/9/11/13 during GI (sendtelegramgi)."""
    activate(master)
    master.send_i(gi_activation())
    frames = master.collect(timeout=8.0)
    types_seen = {f.asdu_obj.type_id for f in frames
                  if f.fmt == 'I' and f.asdu_obj is not None}
    assert types_seen == {p.M_SP_NA_1, p.M_DP_NA_1, p.M_ME_NA_1,
                          p.M_ME_NB_1, p.M_ME_NC_1, p.C_IC_NA_1}


def test_gi_frame_order(sim, master):
    """Observed order: act-con-like frame (C_IC_NA_1, COT=7), then the
    monitoring frames in database order, then the end-of-GI frame (COT=10)."""
    activate(master)
    master.send_i(gi_activation())
    frames = master.collect(timeout=8.0)
    iframes = [f for f in frames if f.fmt == 'I']
    assert len(iframes) == len(EXPECTED) + 2

    actcon, end = iframes[0], iframes[-1]
    assert actcon.asdu_obj.type_id == p.C_IC_NA_1
    assert actcon.asdu_obj.cot == p.COT_ACTCON
    assert end.asdu_obj.type_id == p.C_IC_NA_1
    assert end.asdu_obj.cot == p.COT_ACTTERM

    middle = [f.asdu_obj for f in iframes[1:-1]]
    assert [(a.type_id, a.ioa) for a in middle] == \
           [(t, ioa) for (t, ioa, _v) in EXPECTED]


def test_gi_broadcast_ca_ffff_is_accepted(sim, master):
    activate(master)
    master.send_i(gi_activation(ca=0xFFFF))
    frames = master.collect(timeout=8.0)
    assert len(monitoring_frames(frames)) == len(EXPECTED)


def test_gi_wrong_ca_falls_back_to_s_ack(sim, master):
    master.send_i(gi_activation(ca=0))
    frames = master.collect(timeout=5.0)
    assert [f for f in frames if f.fmt == 'S'] != []
    assert monitoring_frames(frames) == []


def test_gi_cot_value_is_not_validated(sim, master):
    """The GI branch keys on TypeID and CA only; an activation with a
    'spontaneous' COT still triggers a full interrogation."""
    activate(master)
    master.send_i(gi_activation(cot=p.COT_SPONT))
    frames = master.collect(timeout=8.0)
    assert len(monitoring_frames(frames)) == len(EXPECTED)


def test_gi_without_startdt_suppresses_monitoring_data(sim, master):
    """Monitoring transmission is gated by dataactive (set by STARTDT);
    without it no monitoring frames leave the RTU. (The C_IC_NA_1 act-con
    marker frame itself still leaks through - see notimplemented.md.)"""
    master.send_i(gi_activation())
    frames = master.collect(timeout=5.0)
    assert monitoring_frames(frames) == []