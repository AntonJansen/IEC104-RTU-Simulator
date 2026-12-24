"""Controlling direction (command) conformance tests.

Covers C_SC_NA_1 (45), C_DC_NA_1 (46), C_RC_NA_1 (47) and the CP56Time2a
variant C_SC_TA_1 (58): activation confirmation (COT=7), activation
termination (COT=10), select-before-execute (SBO bit 7), CA filtering,
originator echo, the spontaneous status feedback frames produced by
cmdthread, and commands that must be refused or not executed.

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


@pytest.fixture(scope='module')
def sim():
    # shared to save start-up time: commands leave no state in the simulator,
    # and every test uses its own connection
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
    a CP56Time2a time tag (appended by senddata addtime=1). A command
    without its own CP56 payload closes the connection (see test_06)."""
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


# ---------------------------------------------------------------------------
# Commands that must be refused or must not be executed
# ---------------------------------------------------------------------------
NEG = p.COT_NEGATIVE
TEST = p.COT_TEST


def timed(type_id: int) -> bytes:
    return p.encode_cp56(_now()) if type_id >= p.C_SC_TA_1 else b''


def replies(master, type_id, ioa, qos, cot=p.COT_ACTIVATION):
    """Send one command; return the COT octets of all I-frames received.
    Also checks that every reply mirrors the command."""
    master.send_i(command(type_id, ioa, qos=qos, cot=cot,
                          payload=timed(type_id)))
    asdus = [f.asdu_obj for f in master.collect(timeout=3.0, quiet=0.8)
             if f.fmt == 'I']
    for asdu in asdus:
        if asdu.cot != p.COT_SPONT:
            assert (asdu.type_id, asdu.ioa) == (type_id, ioa)
            assert (asdu.ca, asdu.orig) == (RTUNO, ORIG)
            assert asdu.payload[0] == qos
            assert len(asdu.payload) == (8 if type_id >= p.C_SC_TA_1 else 1)
    return [asdu.cot for asdu in asdus]


def assert_still_working(master):
    """A valid command is still executed and gets its status feedback."""
    assert replies(master, p.C_DC_NA_1, 2002, 0x02) == [
        p.COT_ACTCON, p.COT_ACTTERM, p.COT_SPONT]


# all six command types with a matching object and a valid ON state;
# 58/45, 59/46 and 60/47 may address the same object
VALID = [
    (p.C_SC_NA_1, 2001, 0x01), (p.C_DC_NA_1, 2002, 0x02),
    (p.C_RC_NA_1, 2003, 0x02), (p.C_SC_TA_1, 2004, 0x01),
    (p.C_DC_TA_1, 2002, 0x02), (p.C_RC_TA_1, 2003, 0x02),
]


@pytest.mark.parametrize('type_id,ioa,qos', VALID)
def test_valid_command_is_executed(master, type_id, ioa, qos):
    assert replies(master, type_id, ioa, qos) == [
        p.COT_ACTCON, p.COT_ACTTERM, p.COT_SPONT]


@pytest.mark.parametrize('type_id,ioa,qos', VALID)
def test_deactivation_never_executes(master, type_id, ioa, qos):
    """COT 8 is answered with DEACTCON only, for execute and for select."""
    assert replies(master, type_id, ioa, qos, p.COT_DEACT) == [p.COT_DEACTCON]
    assert replies(master, type_id, ioa, qos | 0x80,
                   p.COT_DEACT) == [p.COT_DEACTCON]


@pytest.mark.parametrize('type_id,ioa,qos', VALID)
def test_test_command_is_confirmed_but_not_executed(master, type_id, ioa, qos):
    """The test bit is mirrored in all replies and no status changes."""
    act = p.COT_ACTIVATION | TEST
    assert replies(master, type_id, ioa, qos, act) == [
        p.COT_ACTCON | TEST, p.COT_ACTTERM | TEST]
    assert replies(master, type_id, ioa, qos | 0x80, act) == [
        p.COT_ACTCON | TEST]


@pytest.mark.parametrize('type_id,ioa,qos', VALID)
def test_unknown_object_is_refused(master, type_id, ioa, qos):
    """Unknown IOAs, execute and select: negative reply with COT 47."""
    for q in (qos, qos | 0x80):
        assert replies(master, type_id, 9999, q) == [p.COT_UNKNOWN_IOA | NEG]


@pytest.mark.parametrize('type_id,ioa', [
    (p.C_DC_NA_1, 2001), (p.C_SC_NA_1, 2002), (p.C_SC_TA_1, 2003),
    (p.C_RC_TA_1, 2002),
    (p.C_SC_NA_1, 3001),        # a status object is not a command object
])
def test_mismatched_command_type_is_refused(master, type_id, ioa):
    assert replies(master, type_id, ioa, 0x01) == [p.COT_UNKNOWN_IOA | NEG]


@pytest.mark.parametrize('type_id,ioa', [
    (p.C_DC_NA_1, 2002), (p.C_RC_NA_1, 2003),
    (p.C_DC_TA_1, 2002), (p.C_RC_TA_1, 2003),
])
def test_not_permitted_state_is_refused(master, type_id, ioa):
    """States 0 and 3 of double and regulating step commands."""
    for qos in (0x00, 0x03, 0x80, 0x83):
        assert replies(master, type_id, ioa, qos) == [p.COT_ACTCON | NEG]
    assert_still_working(master)


@pytest.mark.parametrize('cot', [0, p.COT_SPONT, p.COT_ACTCON, 13, 63])
def test_unknown_cause_is_refused(master, cot):
    assert replies(master, p.C_SC_NA_1, 2001, 0x01, cot) == [
        p.COT_UNKNOWN_COT | NEG]
    assert_still_working(master)


def test_negative_reply_keeps_test_bit(master):
    assert replies(master, p.C_SC_NA_1, 9999, 0x01,
                   p.COT_ACTIVATION | TEST) == [p.COT_UNKNOWN_IOA | NEG | TEST]


def test_sco_reserved_bit_is_ignored(master):
    """Bit 2 of the SCO is reserved: 0x03 is ON and 0x02 is OFF."""
    for qos, status in ((0x03, 0x01), (0x02, 0x00)):
        master.send_i(command(p.C_SC_NA_1, 2001, qos=qos))
        feedback = by_cot(master.collect(timeout=5.0), p.COT_SPONT)
        assert [f.payload[0] for f in feedback] == [status]
