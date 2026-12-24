"""Clock synchronisation (C_CS_NA_1 / TypeID 103) conformance tests.

Verifies the clock-sync command handling, the CP56Time2a response time
tag layout, broadcast CA handling and two documented gaps: the server
never sets the SU (summer time) bit and it does not actually set its
clock from the received time (the response always carries the server's
own current time).
"""
from __future__ import annotations

from datetime import datetime

import pytest

from tests import proto104 as p
from tests.harness import SimulatorProcess

RTUNO = 32
ORIG = 0x2A


@pytest.fixture
def sim():
    with SimulatorProcess(rtuno=RTUNO, k=100000, idletime=3600,
                         iodata_rows=[]) as s:
        yield s


@pytest.fixture
def master(sim, masters):
    return masters(sim.port)


def clock_sync_command(ca: int = RTUNO, cot: int = p.COT_ACTIVATION,
                       orig: int = ORIG,
                       time_bytes: bytes = p.encode_cp56(
                           datetime(2024, 5, 6, 7, 8, 9))) -> bytes:
    return p.build_asdu(p.C_CS_NA_1, cot, orig=orig, ca=ca, ioa=0,
                        payload=time_bytes)


def test_clocksync_response_frame(sim, master):
    """The server answers C_CS_NA_1 with a TypeID-103 frame carrying COT=7
    (activation-confirmation role), the RTU CA, the echoed originator and a
    CP56Time2a time tag reflecting the server's current time."""
    before = datetime.now()
    master.send_i(clock_sync_command())
    frames = master.collect(timeout=5.0)
    after = datetime.now()

    asdus = [f.asdu_obj for f in frames if f.fmt == 'I' and f.asdu_obj]
    assert len(asdus) == 1
    asdu = asdus[0]
    assert asdu.type_id == p.C_CS_NA_1
    assert asdu.cot == p.COT_ACTCON
    assert asdu.ca == RTUNO
    assert asdu.orig == ORIG
    assert asdu.ioa == 0
    assert len(asdu.payload) == 7          # CP56Time2a

    ts = p.decode_cp56(asdu.payload)
    decoded = ts.as_datetime()
    # CP56Time2a has no seconds field; ms-of-minute carries seconds*1000
    assert abs((decoded - before).total_seconds()) <= 5.0
    assert abs((after - decoded).total_seconds()) <= 5.0
    assert ts.year == before.year
    assert ts.month == before.month
    assert ts.day_of_month == before.day
    assert ts.hour == before.hour or ts.hour == after.hour
    assert ts.day_of_week == before.weekday() + 1


def test_clocksync_cp56_layout_masks(sim, master):
    """Pin the CP56Time2a bit layout used by the simulator:
    octets 1-2 ms-of-minute (bits 0-14), octet 3 minutes (bits 0-5),
    octet 4 hours (bits 0-4), octet 5 day-of-week (bits 5-7) + day
    (bits 0-4), octet 6 month (bits 0-3), octet 7 year (bits 0-6)."""
    master.send_i(clock_sync_command())
    frames = master.collect(timeout=5.0)
    asdu = [f.asdu_obj for f in frames if f.fmt == 'I' and f.asdu_obj][0]
    raw = asdu.payload
    assert len(raw) == 7
    ts = p.decode_cp56(raw)
    now = datetime.now()
    assert ts.minute == now.minute or ts.minute == (now.minute + 1) % 60
    assert ts.su == 0                      # SU bit never set (documented gap)
    # reserved/unused high bits of each octet are zero
    assert ts.ms_of_minute == (raw[0] | (raw[1] << 8))
    assert 0 <= ts.ms_of_minute < 60000     # ms-of-minute range as sent
    assert raw[2] < 0x40                     # minutes fit in 6 bits
    assert raw[3] < 0x20                     # hours fit in 5 bits (SU=0)
    assert raw[5] < 0x10                     # month fits in 4 bits
    assert raw[6] < 0x80                     # year fits in 7 bits


def test_clocksync_server_ignores_received_time(sim, master):
    """The server does not set its clock: a command carrying a time from
    the year 2000 is answered with the server's current time."""
    ancient = p.encode_cp56(datetime(2000, 1, 1, 0, 0, 0))
    master.send_i(clock_sync_command(time_bytes=ancient))
    frames = master.collect(timeout=5.0)
    asdu = [f.asdu_obj for f in frames if f.fmt == 'I' and f.asdu_obj][0]
    ts = p.decode_cp56(asdu.payload)
    assert ts.year >= 2020                   # server time, not the command's
    assert ts.year != 2000


def test_clocksync_broadcast_ca_ffff_is_accepted(sim, master):
    master.send_i(clock_sync_command(ca=0xFFFF))
    frames = master.collect(timeout=5.0)
    asdus = [f.asdu_obj for f in frames if f.fmt == 'I' and f.asdu_obj]
    assert len(asdus) == 1
    assert asdus[0].type_id == p.C_CS_NA_1


def test_clocksync_wrong_ca_falls_back_to_s_ack(sim, master):
    master.send_i(clock_sync_command(ca=0))
    frames = master.collect(timeout=5.0)
    assert [f for f in frames if f.fmt == 'S'] != []
    assert [f for f in frames if f.fmt == 'I'] == []


def test_clocksync_cot_value_is_not_validated(sim, master):
    """The clock-sync branch keys on TypeID and CA only."""
    master.send_i(clock_sync_command(cot=p.COT_SPONT))
    frames = master.collect(timeout=5.0)
    asdus = [f.asdu_obj for f in frames if f.fmt == 'I' and f.asdu_obj]
    assert len(asdus) == 1
    assert asdus[0].type_id == p.C_CS_NA_1