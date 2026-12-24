"""Pure unit tests for the protocol codec helpers (no simulator needed).

These pin the encoding conventions used by the simulator: CP56Time2a bit
layout, IEEE 754 / normalized value encodings, the sequence-number
convention, APDU framing and the U-format function codes.
"""
from __future__ import annotations

import struct
from datetime import datetime

import pytest

from tests import proto104 as p


# ---------------------------------------------------------------------------
# U-format constants (cross-checked against the live server in test_01)
# ---------------------------------------------------------------------------
def test_u_format_function_codes():
    assert (p.U_STARTDT_ACT, p.U_STARTDT_CON) == (0x07, 0x0B)
    assert (p.U_STOPDT_ACT, p.U_STOPDT_CON) == (0x13, 0x23)
    assert (p.U_TESTFR_ACT, p.U_TESTFR_CON) == (0x43, 0x83)
    assert p.UFUNC_NAMES[p.U_STOPDT_ACT] == 'STOPDT act'


# ---------------------------------------------------------------------------
# CP56Time2a
# ---------------------------------------------------------------------------
def test_cp56_roundtrip():
    for dt in (datetime(2026, 12, 24, 18, 47, 14, 541000),
               datetime(2021, 2, 28, 0, 0, 0, 0),
               datetime(2031, 6, 1, 23, 59, 59, 999000),
               datetime(2000, 1, 1, 12, 30, 45, 123000)):
        ts = p.decode_cp56(p.encode_cp56(dt))
        assert ts.year == dt.year
        assert ts.month == dt.month
        assert ts.day_of_month == dt.day
        assert ts.hour == dt.hour
        assert ts.minute == dt.minute
        assert ts.ms_of_minute == dt.second * 1000 + dt.microsecond // 1000
        assert ts.day_of_week == dt.weekday() + 1
        assert ts.su == 0                      # never set by the encoder


def test_cp56_field_masks():
    # ms-of-minute = 45123 -> octets1-2 LE; minute=7; hour=9;
    # day-of-week=3 (weekday()+1 convention), day=15; month=11; year=26
    raw = bytes([45123 & 0xFF, (45123 >> 8) & 0xFF,
                 7 | 0x80,          # high bits ignored by the masks
                 9 | 0x40,
                 (3 << 5) | 15,
                 11 | 0xF0,
                 26 | 0x80])
    ts = p.decode_cp56(raw)
    assert ts.ms_of_minute == 45123
    assert ts.minute == 7
    assert ts.hour == 9
    assert ts.day_of_week == 3
    assert ts.day_of_month == 15
    assert ts.month == 11
    assert ts.year == 2026
    assert ts.su == 0                          # bit 7 of hour octet masked


def test_cp56_as_datetime():
    ts = p.Cp56(ms_of_minute=14541, minute=47, hour=18, su=0,
                day_of_week=4, day_of_month=24, month=12, year=2026)
    assert ts.as_datetime() == datetime(2026, 12, 24, 18, 47, 14, 541000)


# ---------------------------------------------------------------------------
# Value encodings
# ---------------------------------------------------------------------------
def test_normalized_scaling_is_truncating():
    assert p.normalized_to_int(0.5) == 16383        # int(0.5*32767)
    assert p.normalized_to_int(1.0) == 32767
    assert p.normalized_to_int(-1.0) == -32767
    assert p.normalized_to_int(0.0) == 0
    # int() truncates towards zero (no rounding)
    assert p.normalized_to_int(0.999999) == 32766


def test_float32_encoding():
    assert p.int_to_float32_bits(-2.5) == 0xC0200000
    assert p.bits_to_float32(0xC0200000) == -2.5
    assert p.int_to_float32_bits(11.23) == \
        struct.unpack('<I', struct.pack('<f', 11.23))[0]
    assert p.bits_to_float32(p.int_to_float32_bits(11.23)) == \
        pytest.approx(11.23, rel=1e-5)

# ---------------------------------------------------------------------------
# Sequence numbers
# ---------------------------------------------------------------------------
def test_seq_ns_nr_extraction():
    ctrl = bytes([0x06, 0x02, 0x04, 0x01])
    assert p.seq_ns(ctrl) == 0x02 * 128 + 3      # 259
    assert p.seq_nr(ctrl) == 0x01 * 128 + 2      # 130


def test_seq_counter_wrap():
    c = p.SeqCounter()
    assert c.value() == 0
    for i in range(1, 301):
        assert c.increment() == i
    assert c.lsb == 300 % 128
    assert c.msb == 300 // 128
    # control field convention: octet1 = lsb*2, octet2 = msb
    assert c.control_field()[:2] == bytes([c.lsb * 2, c.msb])
    # full 15-bit sequence space wraps
    for _ in range(32768 - 300):
        c.increment()
    assert c.value() == 0
    assert c.lsb == 0 and c.msb == 0


# ---------------------------------------------------------------------------
# APDU framing
# ---------------------------------------------------------------------------
def test_apdu_reader_complete_and_split_frames():
    reader = p.ApduReader()
    f1 = p.build_apdu_u(p.U_STARTDT_ACT)
    f2 = p.build_apdu_i(p.build_asdu(p.C_IC_NA_1, p.COT_ACTIVATION, ca=32))
    stream = f1 + f2
    assert len(reader.feed(stream[:3])) == 0          # partial
    frames = reader.feed(stream[3:])
    assert len(frames) == 2
    assert frames[0].fmt == 'U' and frames[0].ctrl[0] == p.U_STARTDT_ACT
    assert frames[1].fmt == 'I'
    assert frames[1].asdu_obj.type_id == p.C_IC_NA_1
    assert reader.pending == 0


def test_apdu_reader_resynchronises_on_garbage():
    reader = p.ApduReader()
    good = p.build_apdu_u(p.U_TESTFR_ACT)
    frames = reader.feed(b'\x00\x01\xff' + good)
    assert len(frames) == 1
    assert frames[0].ctrl[0] == p.U_TESTFR_ACT
    assert reader.dropped == 3


def test_apdu_reader_s_format_classification():
    reader = p.ApduReader()
    frames = reader.feed(p.build_apdu_s(nr=5))
    assert len(frames) == 1
    assert frames[0].fmt == 'S'
    assert frames[0].nr == 5


# ---------------------------------------------------------------------------
# ASDU helpers
# ---------------------------------------------------------------------------
def test_build_parse_asdu_roundtrip():
    raw = p.build_asdu(p.C_SC_NA_1, p.COT_ACTIVATION, orig=0x2A, ca=32,
                       ioa=2001, payload=b'\x01\x02')
    asdu = p.parse_asdu(raw)
    assert asdu.type_id == p.C_SC_NA_1
    assert asdu.vsq == 0
    assert asdu.cot == p.COT_ACTIVATION
    assert asdu.orig == 0x2A
    assert asdu.ca == 32
    assert asdu.ioa == 2001
    assert asdu.payload == b'\x01\x02'


def test_parse_qds():
    assert p.parse_qds(0) == {'iv': 0, 'nt': 0, 'sb': 0, 'bl': 0, 'ov': 0}
    assert p.parse_qds(0x11)['iv'] == 1
    assert p.parse_qds(0x11)['ov'] == 1
