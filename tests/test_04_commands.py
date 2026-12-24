"""Controlling direction (command) conformance tests.

Covers C_SC_NA_1 (45), C_DC_NA_1 (46), C_RC_NA_1 (47) and the CP56Time2a
variant C_SC_TA_1 (58): activation confirmation (COT=7), activation
termination (COT=10), select-before-execute (SBO bit 7), CA filtering,
originator echo and the spontaneous status feedback frames produced by
cmdthread.

The command rows in the IO database pair a command IOA (row[3]) with the
IOA of the status row that should be fed back (row[4]); cmdthread requires
the status row to appear *after* the command row in the file.
"""
from __future__ import annotations

import time
from datetime import datetime

import pytest

from tests import proto104 as p
from tests.harness import SimulatorProcess

RTUNO = 32
ORIG = 0x2A


def _now() -> datetime:
    return datetime.now()

IODATA = [
    # command rows: row[3]=command IOA, row[4]=paired status IOA
    [10, 'N', 45, 2001, 3001, 0, '', '', '', '', 'SCO cmd -> SPI status'],
    [11, 'N', 46, 2002, 3002, 0, '', '', '', '', 'DCO cmd -> DPI status'],
    [12, 'N', 47, 2003, 3003, 0, '', '', '', '', 'RCO cmd -> NVA status'],
    [13, 'N', 58, 2004, 3004, 0, '', '', '', '', 'SCO-TA cmd -> SPI status'],
    # status/feedback rows (must follow their command rows in the file)
    [20, 'N', 1, 3001, 1, 0, '', '', '', '', 'SPI feedback'],
    [21, 'N', 3, 3002, 2, 0, '', '', '', '', 'DPI feedback'],
    [22, 'N', 9, 3003, 0.5, 0, '', '', '', '', 'NVA feedback'],
    [23, 'N', 1, 3004, 1, 0, '', '', '', '', 'SPI feedback TA'],
]


@pytest.fixture
def sim():
    with SimulatorProcess(rtuno=RTUNO, k=100000, idletime=3600,
                         iodata_rows=IODATA) as s:
        yield s


@pytest.fixture
def master(sim, masters):
    m = masters(sim.port)
    m.send_u(p.U_STARTDT_ACT)
    m.collect(timeout=5.0)          # dataactive=1; consume con+init marker
    return m


def command(type_id: int, ioa: int, qos: int = 0, cot: int = p.COT_ACTIVATION,
            ca: int = RTUNO, orig: int = ORIG,
            payload: bytes = b'') -> bytes:
    return p.build_asdu(type_id, cot, orig=orig, ca=ca, ioa=ioa,
                        payload=bytes([qos]) + payload)


def by_cot(frames, cot):
    return [f.asdu_obj for f in frames
            if f.fmt == 'I' and f.asdu_obj is not None
            and f.asdu_obj.cot == cot]


# ---------------------------------------------------------------------------
# C_SC_NA_1 (45) - single command
# ---------------------------------------------------------------------------
def test_sco_execute_response_sequence(master):
    """Execute (no SBO): act-con (COT=7), act-term (COT=10) and a
    spontaneous status feedback frame (COT=3) for the paired status IOA."""
    master.send_i(command(p.C_SC_NA_1, 2001, qos=0x01))
    frames = master.collect(timeout=5.0)

    actcons = by_cot(frames, p.COT_ACTCON)
    actterms = by_cot(frames, p.COT_ACTTERM)
    sponts = by_cot(frames, p.COT_SPONT)
    assert len(actcons) == 1
    assert len(actterms) == 1
    assert len(sponts) == 1

    for asdu in (actcons[0], actterms[0]):
        assert asdu.type_id == p.C_SC_NA_1      # TypeID echoed
        assert asdu.ioa == 2001                 # IOA echoed
        assert asdu.ca == RTUNO
        assert asdu.orig == ORIG                 # originator echoed
        assert asdu.payload[0] == 0x01          # QOS echoed

    fb = sponts[0]
    assert fb.type_id == p.M_SP_NA_1
    assert fb.ioa == 3001                        # paired status IOA
    assert fb.ca == RTUNO
    assert fb.orig == ORIG
    # SPI feedback qualifier: bit 0 = SCS value, reserved bits stay clear
    assert fb.payload[0] == 0x01


def test_sco_select_before_execute(master):
    """SBO bit (QOS bit 7) set: only the activation confirmation is sent -
    no activation termination and no spontaneous feedback."""
    master.send_i(command(p.C_SC_NA_1, 2001, qos=0x81))
    frames = master.collect(timeout=5.0)
    assert len(by_cot(frames, p.COT_ACTCON)) == 1
    assert by_cot(frames, p.COT_ACTTERM) == []
    assert by_cot(frames, p.COT_SPONT) == []


def test_sco_wrong_ca_falls_back_to_s_ack(master):
    """Command dispatch requires an exact CA match (no broadcast support
    for controlling directions)."""
    master.send_i(command(p.C_SC_NA_1, 2001, qos=0x01, ca=0))
    frames = master.collect(timeout=5.0)
    assert [f for f in frames if f.fmt == 'S'] != []
    assert by_cot(frames, p.COT_ACTCON) == []


def test_sco_cot_and_qualifier_bits_not_validated(master):
    """The command branches key on TypeID and CA only; COT value (including
    the P/N and test bits) does not influence dispatch."""
    master.send_i(command(p.C_SC_NA_1, 2001, qos=0x01, cot=0x83))
    frames = master.collect(timeout=5.0)
    assert len(by_cot(frames, p.COT_ACTCON)) == 1

# ---------------------------------------------------------------------------
# C_DC_NA_1 (46) / C_RC_NA_1 (47)
# ---------------------------------------------------------------------------
def test_dco_execute_feedback(master):
    master.send_i(command(p.C_DC_NA_1, 2002, qos=0x02))
    frames = master.collect(timeout=5.0)
    assert len(by_cot(frames, p.COT_ACTCON)) == 1
    assert len(by_cot(frames, p.COT_ACTTERM)) == 1
    sponts = by_cot(frames, p.COT_SPONT)
    assert len(sponts) == 1
    fb = sponts[0]
    assert fb.type_id == p.M_DP_NA_1
    assert fb.ioa == 3002
    # DPI feedback qualifier: raw 2-bit DIQ value (01=OFF, 10=ON)
    assert fb.payload[0] == 0x02


def test_sco_feedback_qualifier_off_on_mapping(master):
    """SPI feedback carries the commanded value in bit 0 only: OFF -> 0x00,
    ON -> 0x01 (reserved bits stay clear)."""
    master.send_i(command(p.C_SC_NA_1, 2001, qos=0x00))
    frames = master.collect(timeout=5.0)
    spont = by_cot(frames, p.COT_SPONT)
    assert len(spont) == 1
    assert spont[0].payload[0] == 0x00              # OFF
    master.send_i(command(p.C_SC_NA_1, 2001, qos=0x01))
    frames = master.collect(timeout=5.0)
    spont = by_cot(frames, p.COT_SPONT)
    assert len(spont) == 1
    assert spont[0].payload[0] == 0x01              # ON


def test_dco_feedback_qualifier_off_on_mapping(master):
    """DPI feedback carries the raw 2-bit DIQ value of the command:
    OFF -> 0x01, ON -> 0x02 (not intermediate/indeterminate)."""
    master.send_i(command(p.C_DC_NA_1, 2002, qos=0x01))
    frames = master.collect(timeout=5.0)
    spont = by_cot(frames, p.COT_SPONT)
    assert len(spont) == 1
    assert spont[0].payload[0] == 0x01              # OFF (DIQ 01)
    master.send_i(command(p.C_DC_NA_1, 2002, qos=0x02))
    frames = master.collect(timeout=5.0)
    spont = by_cot(frames, p.COT_SPONT)
    assert len(spont) == 1
    assert spont[0].payload[0] == 0x02              # ON (DIQ 10)


def test_rco_execute_feedback_replays_static_configured_value(master):
    """RCO feedback for a measured-value status row replays the statically
    configured database value - the simulator keeps no process image."""
    master.send_i(command(p.C_RC_NA_1, 2003, qos=0x02))
    frames = master.collect(timeout=5.0)
    assert len(by_cot(frames, p.COT_ACTCON)) == 1
    assert len(by_cot(frames, p.COT_ACTTERM)) == 1
    sponts = by_cot(frames, p.COT_SPONT)
    assert len(sponts) == 1
    fb = sponts[0]
    assert fb.type_id == p.M_ME_NA_1
    assert fb.ioa == 3003
    v = fb.payload[0] | (fb.payload[1] << 8)
    if v >= 0x8000:
        v -= 0x10000
    assert v == 16383                     # int(0.5 * 32767), static
    assert fb.payload[2] == 0              # QDS always 0


# ---------------------------------------------------------------------------
# CP56Time2a command variants (58/59/60)
# ---------------------------------------------------------------------------
def test_sco_time_tag_response(master):
    """C_SC_TA_1 commands are answered with act-con/act-term frames carrying
    a CP56Time2a time tag (appended by senddata addtime=1). The command
    frame itself must carry a CP56 payload: the server's log decoder for
    the 58/59/60 branches indexes into it unconditionally (see the xfail
    robustness test in test_06)."""
    master.send_i(command(p.C_SC_TA_1, 2004, qos=0x01,
                          payload=p.encode_cp56(_now())))
    frames = master.collect(timeout=5.0)
    actcons = by_cot(frames, p.COT_ACTCON)
    actterms = by_cot(frames, p.COT_ACTTERM)
    assert len(actcons) == 1
    assert len(actterms) == 1
    asdu = actcons[0]
    assert asdu.type_id == p.C_SC_TA_1
    assert len(asdu.payload) == 8           # QOS octet + 7-octet CP56
    ts = p.decode_cp56(asdu.payload[1:8])
    assert ts.su == 0
    assert 0 <= ts.ms_of_minute < 60000
    assert ts.year >= 2020


def test_commands_do_not_disturb_each_other(master):
    """Rapid succession of commands to different IOAs: every command is
    answered (no inter-command state machine blocking)."""
    for ioa, tid in ((2001, p.C_SC_NA_1), (2002, p.C_DC_NA_1),
                     (2003, p.C_RC_NA_1)):
        master.send_i(command(tid, ioa, qos=0x01))
        time.sleep(0.05)   # let the server's 5 ms command mailbox settle
    frames = master.collect(timeout=8.0)
    assert len(by_cot(frames, p.COT_ACTCON)) == 3
    assert len(by_cot(frames, p.COT_ACTTERM)) == 3
    assert len(by_cot(frames, p.COT_SPONT)) == 3
