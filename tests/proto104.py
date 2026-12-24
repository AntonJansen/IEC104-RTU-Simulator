"""IEC 60870-5-104 APCI/ASDU codec for the RTU simulator test suite.

Standard library only (matching the project's no-runtime-dependency
convention). The wire conventions implemented here are those observed from
the simulator under test and pinned by this suite; see notimplemented.md
for the spec-deviation analysis.

APDU layout
    0x68 start byte | length octet (number of octets following the length
    octet) | 4 control octets (APCI) | ASDU (I-format only)

Control field (4 octets) - convention observed from the simulator:
    I-format: control octet 1 bit 0 = 0 (format marker). The sequence
        counters are 15-bit values spanning control octets 1-2 (N(S),
        send sequence) and octets 3-4 (N(R), receive sequence):
        octet1 = N(S) low 7 bits << 1, octet2 = N(S) high 8 bits, etc.
    S-format: control octet 1 = 0x01 (bit 0 = 1, bit 1 = 0).
    U-format: control octet 1 bits 0-1 = 11; one dedicated bit per
        function (symmetric act/con bit pairs):
        0x07 STARTDT act | 0x0B STARTDT con | 0x13 STOPDT act |
        0x23 STOPDT con | 0x43 TESTFR act | 0x83 TESTFR con

ASDU layout (I-format), per IEC 60870-5-104:
    type identification (1) | frame qualifier VSQ (1) | cause of
    transmission COT octet (bits 0-5 COT, bit 6 test, bit 7 P/N) (1) |
    originator address (1) | common address of secondary stations CA
    (2, little endian) | information object address IOA (3, little
    endian) | type-specific data.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional

# ----------------------------------------------------------------------------
# U-format function codes (control octet 1)
# ----------------------------------------------------------------------------
U_STARTDT_ACT = 0x07
U_STARTDT_CON = 0x0B
U_STOPDT_ACT = 0x13
U_STOPDT_CON = 0x23
U_TESTFR_ACT = 0x43
U_TESTFR_CON = 0x83

UFUNC_NAMES = {
    U_STARTDT_ACT: 'STARTDT act',
    U_STARTDT_CON: 'STARTDT con',
    U_STOPDT_ACT: 'STOPDT act',
    U_STOPDT_CON: 'STOPDT con',
    U_TESTFR_ACT: 'TESTFR act',
    U_TESTFR_CON: 'TESTFR con',
}

# ----------------------------------------------------------------------------
# Type identification (as used/observed; numeric values per IEC 60870-5-104)
# ----------------------------------------------------------------------------
M_SP_NA_1 = 1        # single point information
M_DP_NA_1 = 3        # double point information
M_ST_NA_1 = 5        # step position information
M_BOE_NA_1 = 7       # bitstring of 32 bits
M_ME_NA_1 = 9        # measured value, normalized
M_ME_NB_1 = 11       # measured value, scaled
M_ME_NC_1 = 13       # measured value, short float
M_SP_TB_1 = 30       # single point information with CP56Time2a
M_DP_TB_1 = 31       # double point information with CP56Time2a
M_ME_34 = 34         # measured value (normalized) with CP56Time2a
M_ME_35 = 35         # measured value (scaled) with CP56Time2a
M_ME_36 = 36         # measured value (short float) with CP56Time2a
C_SC_NA_1 = 45       # single command
C_DC_NA_1 = 46       # double command
C_RC_NA_1 = 47       # regulating step command
C_SC_TA_1 = 58        # single command with CP56Time2a
C_DC_TA_1 = 59        # double command with CP56Time2a
C_RC_TA_1 = 60        # regulating step command with CP56Time2a
C_IC_NA_1 = 100      # general interrogation command
C_CI_NA_1 = 101      # counter interrogation command
C_RD_NA_1 = 102      # read command
C_CS_NA_1 = 103      # clock sync command
C_TS_NA_1 = 105      # time sync command
C_TS_TA_1 = 107      # time sync command with CP56Time2a

# ----------------------------------------------------------------------------
# Cause of transmission (values observed from the simulator)
# ----------------------------------------------------------------------------
COT_SPONT = 3         # spontaneous
COT_INIT = 4          # used by the simulator for its "end of initialization"
                       # marker frame (Type ID 0x46, non-standard)
COT_ACTCON = 7        # activation confirmation (observed role)
COT_ACTTERM = 10      # activation termination (observed role)
COT_ACTIVATION = 6    # activation (master -> slave commands / GI activation)
COT_DEACT = 8         # deactivation
COT_DEACTCON = 9      # deactivation confirmation
COT_UNKNOWN_COT = 45  # unknown cause of transmission
COT_UNKNOWN_IOA = 47  # unknown information object address
COT_NEGATIVE = 0x40   # P/N bit: negative confirmation
COT_TEST = 0x80       # test bit
COT_GI = 20           # general interrogation response data (observed role)


# ----------------------------------------------------------------------------
# Sequence numbers
# ----------------------------------------------------------------------------
def seq_ns(ctrl: bytes) -> int:
    """Send sequence number N(S) from a 4-octet control field."""
    return ctrl[1] * 128 + (ctrl[0] >> 1)


def seq_nr(ctrl: bytes) -> int:
    """Receive sequence number N(R) from a 4-octet control field."""
    return ctrl[3] * 128 + (ctrl[2] >> 1)


class SeqCounter:
    """Mirror of the simulator's incseqno() convention (lsb wraps at 128,
    msb wraps at 256 -> 15-bit sequence space)."""

    def __init__(self) -> None:
        self.lsb = 0
        self.msb = 0

    def value(self) -> int:
        return self.msb * 128 + self.lsb

    def increment(self) -> int:
        self.lsb += 1
        if self.lsb == 128:
            self.lsb = 0
            self.msb += 1
            if self.msb == 256:
                self.msb = 0
        return self.value()

    def control_field(self) -> bytes:
        return bytes([(self.lsb * 2) & 0xFF, self.msb & 0xFF, 0, 0])



# ----------------------------------------------------------------------------
# ASDU
# ----------------------------------------------------------------------------
@dataclass
class Asdu:
    type_id: int
    vsq: int
    cot: int
    orig: int
    ca: int
    ioa: int
    payload: bytes


def build_asdu(type_id: int, cot: int, orig: int = 0, ca: int = 0, ioa: int = 0,
               payload: bytes = b'', vsq: int = 0) -> bytes:
    """Build ASDU overhead + payload (little endian CA/IOA)."""
    return (bytes([type_id & 0xFF, vsq & 0xFF, cot & 0xFF, orig & 0xFF])
            + (ca & 0xFFFF).to_bytes(2, 'little')
            + (ioa & 0xFFFFFF).to_bytes(3, 'little')
            + bytes(payload))


def parse_asdu(data: bytes) -> Asdu:
    if len(data) < 9:
        raise ValueError(f'ASDU too short: {len(data)} octets')
    return Asdu(
        type_id=data[0],
        vsq=data[1],
        cot=data[2],
        orig=data[3],
        ca=data[4] | (data[5] << 8),
        ioa=data[6] | (data[7] << 8) | (data[8] << 16),
        payload=data[9:],
    )


# ----------------------------------------------------------------------------
# APDU framing
# ----------------------------------------------------------------------------
@dataclass
class Frame:
    raw: bytes          # complete APDU including 0x68 start and length octet
    fmt: str            # 'I', 'S' or 'U'
    ctrl: bytes         # 4 control octets
    asdu: bytes         # ASDU octets ('' for S/U formats)

    @property
    def ufunc(self) -> Optional[int]:
        """U-format function code (control octet 1), else None."""
        return self.ctrl[0] if self.fmt == 'U' else None

    @property
    def ufunc_name(self) -> Optional[str]:
        return UFUNC_NAMES.get(self.ctrl[0]) if self.fmt == 'U' else None

    @property
    def ns(self) -> Optional[int]:
        return seq_ns(self.ctrl) if self.fmt == 'I' else None

    @property
    def nr(self) -> Optional[int]:
        return seq_nr(self.ctrl) if self.fmt in ('I', 'S') else None

    @property
    def asdu_obj(self) -> Optional[Asdu]:
        return parse_asdu(self.asdu) if self.fmt == 'I' and self.asdu else None


def build_apdu_u(ctrl1: int, ctrl2: int = 0, ctrl3: int = 0, ctrl4: int = 0) -> bytes:
    return b'\x68\x04' + bytes([ctrl1 & 0xFF, ctrl2 & 0xFF, ctrl3 & 0xFF, ctrl4 & 0xFF])


def build_apdu_i(asdu: bytes, ctrl: bytes = b'\x00\x00\x00\x00') -> bytes:
    length = 4 + len(asdu)
    if length > 255:
        raise ValueError('APDU length exceeds 255 octets')
    return b'\x68' + bytes([length]) + bytes(ctrl) + bytes(asdu)


def build_apdu_s(nr: int = 0) -> bytes:
    """S-format frame; N(R) encoded with the observed convention."""
    lsb = nr % 128
    msb = (nr // 128) % 256
    return b'\x68\x04' + bytes([0x01, 0x00, (lsb * 2) & 0xFF, msb & 0xFF])


class ApduReader:
    """Incremental APDU framer for a TCP byte stream.

    Resynchronises on the 0x68 start byte, dropping stray octets.
    """

    def __init__(self) -> None:
        self._buf = bytearray()
        self.dropped = 0

    def feed(self, data: bytes) -> List[Frame]:
        self._buf.extend(data)
        frames: List[Frame] = []
        while True:
            i = self._buf.find(0x68)
            if i < 0:
                self.dropped += len(self._buf)
                self._buf.clear()
                break
            if i > 0:
                self.dropped += i
                del self._buf[:i]
            if len(self._buf) < 2:
                break
            length = self._buf[1]
            if len(self._buf) < 2 + length:
                break  # wait for more data
            apdu = bytes(self._buf[:2 + length])
            del self._buf[:2 + length]
            frames.append(parse_apdu(apdu))
        return frames

    @property
    def pending(self) -> int:
        return len(self._buf)


# ----------------------------------------------------------------------------
# CP56Time2a (7 octets) - layout as produced by the simulator
# ----------------------------------------------------------------------------
@dataclass
class Cp56:
    ms_of_minute: int   # octets 1-2 (full 16-bit field; 0-59999 as sent)
    minute: int          # octet 3, bits 0-5
    hour: int            # octet 4, bits 0-4
    su: int              # summer time flag (bit 7 of the hour octet)
    day_of_week: int     # octet 5, bits 5-7 (1=Monday .. 7=Sunday as sent)
    day_of_month: int    # octet 5, bits 0-4
    month: int           # octet 6, bits 0-3
    year: int            # octet 7, bits 0-6 (years since 2000)

    def as_datetime(self) -> datetime:
        return datetime(self.year, self.month, self.day_of_month,
                        self.hour, self.minute,
                        self.ms_of_minute // 1000,
                        (self.ms_of_minute % 1000) * 1000)


def encode_cp56(dt: datetime) -> bytes:
    """Encode a datetime as 7-octet CP56Time2a using the observed layout."""
    ml = dt.second * 1000 + dt.microsecond // 1000
    dow = dt.weekday() + 1  # 1=Monday .. 7=Sunday (as sent by the simulator)
    day = (dow << 5) | dt.day
    return (ml.to_bytes(2, 'little')
            + bytes([dt.minute & 0x3F,
                     dt.hour & 0x1F,
                     day & 0xFF,
                     dt.month & 0x0F,
                     (dt.year % 100) & 0x7F]))


def decode_cp56(data: bytes) -> Cp56:
    if len(data) < 7:
        raise ValueError('CP56Time2a requires 7 octets')
    ms = data[0] | (data[1] << 8)
    return Cp56(
        ms_of_minute=ms,
        minute=data[2] & 0x3F,
        hour=data[3] & 0x1F,
        su=(data[3] >> 7) & 1,
        day_of_week=(data[4] >> 5) & 0x07,
        day_of_month=data[4] & 0x1F,
        month=data[5] & 0x0F,
        year=2000 + (data[6] & 0x7F),
    )


# ----------------------------------------------------------------------------
# Value encodings used by the simulator
# ----------------------------------------------------------------------------
def normalized_to_int(value: float) -> int:
    """M_ME_NA_1 style normalized value: int(value * 32767), signed 16 bit."""
    return int(float(value) * 32767)


def int_to_float32_bits(value: float) -> int:
    """M_ME_NC_1 style short float: IEEE 754 32-bit little endian as uint32."""
    return struct.unpack('<I', struct.pack('<f', float(value)))[0]


def bits_to_float32(bits: int) -> float:
    return struct.unpack('<f', struct.pack('<I', bits & 0xFFFFFFFF))[0]


def parse_qds(qds: int) -> dict:
    """Quality descriptor bits for measured values (as defined; the
    simulator always sends 0 - see notimplemented.md)."""
    return {
        'iv': (qds >> 0) & 1,
        'nt': (qds >> 1) & 1,
        'sb': (qds >> 2) & 1,
        'bl': (qds >> 3) & 1,
        'ov': (qds >> 4) & 1,
    }


def parse_apdu(apdu: bytes) -> Frame:
    length = apdu[1]
    ctrl = apdu[2:6]
    c0 = ctrl[0]
    if c0 & 1 == 0:
        fmt = 'I'
        asdu = apdu[6:2 + length]
    elif c0 & 3 == 1:
        fmt = 'S'
        asdu = b''
    else:
        fmt = 'U'
        asdu = b''
    return Frame(raw=apdu, fmt=fmt, ctrl=bytes(ctrl), asdu=asdu)