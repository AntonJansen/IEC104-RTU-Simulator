"""Unimplemented / unsupported spec areas - documents the gaps.

Everything in this module pins observed behaviour for spec areas the
simulator does not implement (see notimplemented.md). If a gap is ever
closed, the corresponding test will fail and the documentation must be
updated.
"""
from __future__ import annotations

import pytest

from tests import proto104 as p
from tests.harness import SimulatorProcess

RTUNO = 32

# Control/monitoring TypeIDs that fall through to the generic S-format
# acknowledgement: counter read (101), read (102), time sync (105/107),
# step position (5), bitstring (7), single point with time tag (30) and
# an arbitrary unknown type (200).
UNIMPLEMENTED = [101, 102, 105, 107, 5, 7, 30, 200]

IODATA = [
    [1, 'Y', 1, 101, 1, 0, '', '', '', '', 'spi on'],
    [2, 'Y', 9, 301, 0.5, 0, '', '', '', '', 'normalized'],
]


@pytest.fixture
def sim():
    with SimulatorProcess(rtuno=RTUNO, k=100000, idletime=3600,
                         iodata_rows=IODATA) as s:
        yield s


@pytest.fixture
def master(sim, masters):
    # plain connection: tests that need dataactive=1 STARTDT themselves
    return masters(sim.port)


@pytest.mark.parametrize('type_id', UNIMPLEMENTED)
def test_unimplemented_typeid_gets_s_ack_only(sim, master, type_id):
    """Unrecognised/unimplemented TypeIDs are 'acknowledged' with an
    S-format frame and otherwise ignored - no functional response."""
    master.send_i(p.build_asdu(type_id, p.COT_ACTIVATION, ca=RTUNO, ioa=1))
    frames = master.collect(timeout=5.0)
    assert len([f for f in frames if f.fmt == 'S']) == 1
    assert [f for f in frames if f.fmt == 'I'] == []


def test_server_survives_unsupported_types_and_still_serves_gi(sim, master):
    master.send_u(p.U_STARTDT_ACT)
    master.collect(timeout=5.0)
    for type_id in UNIMPLEMENTED:
        master.send_i(p.build_asdu(type_id, p.COT_ACTIVATION, ca=RTUNO, ioa=1))
    master.collect(timeout=5.0)
    # GI still works afterwards
    master.send_i(p.build_asdu(p.C_IC_NA_1, p.COT_ACTIVATION, ca=RTUNO))
    frames = master.collect(timeout=5.0)
    monitoring = [f for f in frames
                  if f.fmt == 'I' and f.asdu_obj is not None
                  and f.asdu_obj.cot == p.COT_GI]
    assert len(monitoring) == len(IODATA)


def test_gi_marker_frames_carry_one_extra_octet(sim, master):
    """Anomaly pin: the C_IC_NA_1 act-con-like frame, the end-of-GI frame
    and the non-standard 0x46 'end of initialization' frame each carry one
    octet beyond the standard 9-octet ASDU overhead (C_IC_NA_1 has no data
    octets per the standard)."""
    master.send_u(p.U_STARTDT_ACT)
    frames = master.collect(timeout=5.0)
    init_markers = [f for f in frames if f.fmt == 'I' and f.asdu_obj
                    and f.asdu_obj.type_id == 0x46]
    assert len(init_markers) == 1
    assert len(init_markers[0].asdu) == 10
    assert init_markers[0].asdu[9] == 0x00

    master.send_i(p.build_asdu(p.C_IC_NA_1, p.COT_ACTIVATION, ca=RTUNO))
    frames = master.collect(timeout=5.0)
    ic_frames = [f for f in frames
                 if f.fmt == 'I' and f.asdu_obj is not None
                 and f.asdu_obj.type_id == p.C_IC_NA_1]
    assert len(ic_frames) == 2                # act-con + end-of-GI
    for f in ic_frames:
        assert len(f.asdu) == 10
        assert f.asdu[9] == 0x14              # the extra octet
    assert ic_frames[0].asdu_obj.cot == p.COT_ACTCON
    assert ic_frames[1].asdu_obj.cot == p.COT_ACTTERM


def test_quality_descriptors_are_always_zero(sim, master):
    """QDS octets of measured-value frames are hardcoded 0: no invalid /
    non-top-of-range / blocking / overflow quality indication exists."""
    master.send_u(p.U_STARTDT_ACT)
    master.collect(timeout=5.0)
    master.send_i(p.build_asdu(p.C_IC_NA_1, p.COT_ACTIVATION, ca=RTUNO))
    frames = master.collect(timeout=5.0)
    monitoring = [f.asdu_obj for f in frames
                  if f.fmt == 'I' and f.asdu_obj is not None
                  and f.asdu_obj.type_id in (p.M_ME_NA_1, p.M_ME_NB_1,
                                             p.M_ME_NC_1)]
    assert len(monitoring) == 1
    assert monitoring[0].payload[-1] == 0      # QDS octet

@pytest.mark.xfail(reason='robustness gap: C_*_TA_1 command types (58/59/60) '
                          'index into the received CP56 payload unconditionally '
                          'when logging; a frame without it raises ValueError '
                          'and kills the packet-processing thread (no input '
                          'validation anywhere) - see notimplemented.md',
                   strict=False)
def test_ta_command_without_time_tag_payload_kills_rx_thread(sim, master):
    """A C_SC_TA_1 command carrying only the QOS octet (no CP56Time2a)
    crashes the simulator's RX processing: no response at all afterwards."""
    master.send_i(p.build_asdu(p.C_SC_TA_1, p.COT_ACTIVATION, ca=RTUNO,
                                ioa=2004, payload=b'\x01'))
    frames = master.collect(timeout=5.0)
    assert [f for f in frames if f.fmt == 'I'] != []   # fails today -> xfail
