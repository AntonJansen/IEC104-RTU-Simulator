# IEC 60870-5-104 — unimplemented and non-standard areas of `iec104rs.py`

This document lists the IEC 60870-5-104 server (RTU/controlled station)
features that the `iec104rs.py` simulator does **not** implement, or implements
in a way that is inconsistent with the standard.

Basis of the findings:

* Items that cite a test are covered by the pytest conformance suite in
  `tests/`, which runs against a live simulator instance (see section E).
* Items without a citation come from code review. Those marked **[checked]**
  were also reproduced by feeding crafted frames to the simulator's functions
  in memory.
* The full text of the standard was **not** available. The expected behaviour
  was checked against public sources, and every deviation has a grade:

| Grade | Basis |
|-------|-------|
| **[S]** | published extracts of the standard or its conformance test specification (sources 1-2) |
| **[I]** | independent public documentation or implementations agree; clause text not seen (sources 3-9) |
| **[U]** | plausible, but no source confirms it; verify against the standard |

Section F lists the sources and the clauses to check.

Sections:

* **A. Deviations** — behaviour that contradicts IEC 60870-5-104 or the
  IEC 60870-5-101 / 60870-5-5 rules it builds on.
* **B. Missing features, options and open points** — absent functionality,
  optional behaviour, and points that could not be confirmed as deviations.
* **C. Conformant behaviour**
* **D. Related bug** — not a protocol rule, but visible to the control station.
* **E. Tests**
* **F. Sources**

---

## A. Deviations

### Connection layer (APCI)

#### A.1 No t1 supervision; idle connections are dropped untested

**[S]** for t1 (source 1); **[I]** for t3 (sources 3, 5).

| Timer | Purpose | Simulator behaviour |
|-------|---------|---------------------|
| **t1** | close the connection when a sent I-frame or TESTFR act is not acknowledged in time | absent — when the `k` window is full, transmission stalls until any frame arrives (see A.2) |
| **t2** | latest time to acknowledge received I-frames | absent, with little practical effect: every handled I-frame is answered at once with an I-frame (carrying N(R)) or an S-frame |
| **t3** | send TESTFR act on an idle connection | absent — the server never sends TESTFR act (`tests/test_05_flowcontrol.py::test_server_never_initiates_testfr`) |

Instead of t3 supervision, the server closes the connection after
`tdisconnect` seconds without traffic (`iec104rs.py` lines 1181-1187, init-file
column "idletime", default 60;
`tests/test_05_flowcontrol.py::test_idle_disconnect`). Both received and sent
frames restart this timer (lines 272 and 320).

The missing t1 is the clear deviation: when t1 expires, the station must close
the connection. For t3 the sources say that both stations *may* send test
frames, so never sending TESTFR act is not necessarily a violation. Closing an
idle connection without testing it first does not appear in the state diagram.

The readme documents the missing TESTFR act and the idle disconnect as
intentional: the simulator is used to measure the master's test-frame period.
The server does answer a received TESTFR act correctly.

#### A.2 N(R) is ignored; any frame releases the `k` window [checked]

**[I]** (sources 5, 7)

The server stops sending after `k` unacknowledged I-frames, but every received
frame resets the counter to 0 (`iec104rs.py` lines 269-271), including TESTFR
and frames whose N(R) acknowledges nothing. Only N(R) in I- and S-frames should
release the window. An invalid N(R) is not detected either. Stall and resume
are shown by `tests/test_05_flowcontrol.py::test_k_stall_and_resume`.

S-frames from the master get no reply, which is correct
(`tests/test_01_apci.py::test_master_s_frames_are_ignored_without_response`),
but they do reset the counter like any other frame.

#### A.3 N(S) is not validated [checked]

**[I]** (source 7)

The server only increments its own receive counter (`iec104rs.py` lines
413-415) and never compares it with the received N(S). Duplicate, missing and
out-of-order I-frames are accepted
(`tests/test_01_apci.py::test_duplicate_rx_sequence_numbers_not_rejected`).
A sequence error should close the connection.

#### A.4 I-frames are processed before STARTDT [checked]

**[S]** (source 1)

Monitoring data is correctly held back until STARTDT act
(`tests/test_02_gi.py::test_gi_without_startdt_suppresses_monitoring_data`),
but received I-frames are still processed and answered while the connection is
stopped. GI and clock sync get an ACTCON, and commands get ACTCON/ACTTERM. For
GI, no data or ACTTERM follows. In the stopped state only U-frames are allowed;
an I-frame or an S-frame must close the connection. The server closes it for
neither.

#### A.5 STOPDT is confirmed too early

**[S]** (source 1)

STOPDT act is answered immediately (`iec104rs.py` lines 406-412;
`tests/test_01_apci.py::test_stopdt_act_con_and_suppresses_data_transmission`):

* it does not wait until its outstanding I-frames are acknowledged (the
  "pending unconfirmed stopped" state is missing);
* `dataactive` is cleared only after the con is sent, so the GI, index and
  command threads can still send an I-frame after STOPDT con.

#### A.6 TCP segmentation breaks framing [checked]

**[I]** — follows from TCP being a byte stream rather than from a specific IEC 104
rule.

`readdata()` (`iec104rs.py` lines 253-279) assumes that each `recv()` returns
exactly the requested octets. TCP does not guarantee that:

* a split APDU body is parsed truncated, and its remainder is read as the next
  header;
* a header that arrives without its body closes the connection;
* a lone `0x68`, or a stream misaligned by one octet, raises an uncaught
  exception (`IndexError` / `TypeError`) that ends the RTU's connection thread.

#### A.7 Malformed frames end the receive thread [checked]

**[S]** for the maximum length of 253 (source 2). Ending the thread is a
robustness defect; the prescribed reaction to a malformed frame was not found.

APDU length (4-253) and ASDU length are not validated. The following raise
`ValueError` in `readpacket()` and end the RTU's `readpacketthread`:

* an APDU with length 0;
* an I-frame without an ASDU;
* a time-tagged command (58/59/60) without its CP56Time2a field
  (`tests/test_06_unsupported.py::test_ta_command_without_time_tag_payload_kills_rx_thread`,
  marked xfail).

The thread is not recreated on reconnect or by the GUI "Restart" button. The
RTU still accepts connections but no longer answers, until the whole program
is restarted.

#### A.8 Old frames can affect a new connection

**[S]** (source 2: N(S) and N(R) start at 0 on every new connection)

The receive buffer is not cleared on disconnect. I-frames still queued from the
previous connection are processed afterwards and can increment the receive
counter after its reset, so N(R) on the new connection may not start at 0.

### ASDU handling

#### A.9 Unsupported requests get no negative reply [checked]

**[I]** (sources 3, 5, 7). Source 2 confirms that COT 44-47 exist and are sent only
by the controlled station.

ASDUs with an unsupported TypeID or a non-matching common address get only an
S-frame, and the log line `Acknowledged TypeID: X without further action`
(`iec104rs.py` lines 590-595;
`tests/test_06_unsupported.py::test_server_survives_unsupported_types_and_still_serves_gi`).
Not supporting a type is allowed, but the request should be returned with
P/N = 1 and one of these causes:

| COT | Meaning |
|-----|---------|
| 44 | unknown type identification |
| 45 | unknown cause of transmission |
| 46 | unknown common address |
| 47 | unknown information object address |

The server never sends any of them.

#### A.10 Cause of transmission is not validated [checked]

**[I]** (sources 3, 7, 8)

The COT of received frames is never checked
(`tests/test_02_gi.py::test_gi_cot_value_is_not_validated`,
`tests/test_03_clocksync.py::test_clocksync_cot_value_is_not_validated`,
`tests/test_04_commands.py::test_sco_cot_and_qualifier_bits_not_validated`).
Consequences:

* **A deactivation (COT 8) with the execute bit set executes the command** and
  is answered with ACTCON/ACTTERM. Supporting deactivation is optional, but it
  must never execute: the reply should be DEACTCON (COT 9), or a negative reply
  if it is not supported.
* The test bit (`0x80` in the COT octet) is ignored. It marks ASDUs that are not
  meant to control the process, but the simulator executes them, and the bit is
  missing from the reply.

#### A.11 Originator address leaks into other traffic [checked]

**[I]** for GI responses (source 3); **[U]** for the value 0 in spontaneous data.

The originator address of the last received I-frame is stored per RTU
(`iec104rs.py` line 416) and used in everything sent afterwards. Echoing it in
the reply to that request is correct. However:

* spontaneous data carries the last requester's address, although that
  controlling station did not request it (0 would be expected);
* a request that arrives during a GI changes the address in the remaining GI
  responses.

### Interrogation, clock and values

#### A.12 GI qualifier is ignored [checked]

**[I]** (sources 3, 6)

A group interrogation (QOI 21-36) is confirmed with QOI 20 and answered as a
full station interrogation with COT 20, instead of the requested group with
COT 21-36. Supporting groups is optional, but an unsupported group should not be
confirmed positively as a different request.

#### A.13 GI does not report the current state

**[I]** (sources 4, 5: an interrogation returns the actual values)

There is no process image. GI always sends the values from the CSV file, so
after a command it contradicts the status that was just reported. Index sends
replay the CSV values too. RCO feedback on a measured value is also the static
CSV value
(`tests/test_04_commands.py::test_rco_execute_feedback_replays_static_configured_value`).

#### A.14 Clock sync is confirmed but not applied [checked]

**[I]** (sources 6, 7)

C_CS_NA_1 (103) is answered with one positive ACTCON that carries the server's
own clock. The received time is only logged
(`tests/test_03_clocksync.py::test_clocksync_server_ignores_received_time`).
The time source is the host clock, optionally set through NTP. The station has
to update its clock before it confirms; the reference implementation sends a
negative ACTCON when it does not. Supporting clock sync is optional.

Which time the ACTCON should contain (the received time, or the station's own
time) is **[U]**.

#### A.15 Normalized values use the wrong scale [checked]

**[I]** (sources 7, 9)

M_ME_NA_1 / M_ME_TD_1 values are calculated as `int(value * 32767)`. The
scale factor should be 32768: 0.5 gives 16383 instead of 16384, and -1 gives
-32767 instead of -32768.

### Commands

#### A.16 Invalid commands are confirmed positively [checked]

**[I]** (sources 5, 7): unknown IOAs and mismatched command types are refused with
COT 47, and DCO states 0 and 3 are rejected.

* The IOA is not looked up before confirming: an unknown IOA gets positive
  ACTCON/ACTTERM.
* The command type is not compared with the type configured for that IOA.
* The invalid states 0 and 3 are accepted for DCO, and RCO follows the same
  unchecked path. State 0 also raises `OverflowError` and ends the RTU's
  command thread when the status point has type 1, 3 or 30 (the end for
  types 1 and 3 is gone since A.17 was fixed — the wire octet is no longer
  derived from the scaled log offset; the unchecked acceptance remains).

#### A.17 Command feedback has wrong values for types 1 and 3 [checked] — FIXED

**[I]** (source 9: double-point 1 = off, 2 = on, 0 = intermediate,
3 = indeterminate)

**Fixed.** For status points without a time tag the wire qualifier was the
log-text offset (`v` was scaled by 3 for type 1 and `(v-1)*3` for type 3)
instead of the value itself (`iec104rs.py` lines 747-757). The feedback now
carries the commanded value, matching the time-tagged variants: SPI bit 0
(`0x00` off / `0x01` on), DPI raw 2-bit DIQ (`01` off / `10` on). Covered by
`tests/test_04_commands.py::test_sco_feedback_qualifier_off_on_mapping`,
`tests/test_04_commands.py::test_dco_feedback_qualifier_off_on_mapping` and
`tests/test_08_multirtu.py::test_command_feedback_survives_across_rtus`.

Old behaviour, kept for reference:

| Status type | OFF sent as | ON sent as | Result |
|-------------|-------------|------------|--------|
| 1 (SPI) | `0x00` | `0x03` | ON sets a reserved bit |
| 3 (DPI) | `0x00` | `0x03` | OFF reads as intermediate and ON as indeterminate; should be `0x01` / `0x02` |
| 30 (SPI, time tag) | `0x00` | `0x01` | correct |
| 31 (DPI, time tag) | `0x01` | `0x02` | correct |

#### A.18 Time-tagged commands are not mirrored [checked]

**[I]** for mirroring commands in general (sources 3, 8); **[U]** for the time tag
specifically.

ACTCON/ACTTERM for types 58/59/60 carry the server's current time instead of
the time tag received in the command. Replies are described as copies of the
command in which only the cause and the P/N bit change.

---

## B. Missing features, options and open points

### B.1 Unsupported types and functions

Supported TypeIDs:

* monitoring: 1, 3, 9, 11, 13 and, with CP56Time2a, 30, 31, 34, 35, 36;
* end of initialization: 70;
* commands: 45, 46, 47 and, with CP56Time2a, 58, 59, 60;
* system commands: 100 (general interrogation), 103 (clock sync).

Not supported, among others:

* 101 counter interrogation, 102 read, 105 reset process, 107 test command;
* set-point (48-50, 61-63) and bitstring (51, 64) commands;
* step position, bitstring and integrated total monitoring types;
* parameter commands (110-113) and file transfer (120-127);
* cyclic / background transmission.

A.9 covers the missing negative reply to unsupported requests.

### B.2 Fixed quality for measured values

Measured values are always sent with `qds = 0`
(`tests/test_06_unsupported.py::test_quality_descriptors_are_always_zero`), so
*invalid*, *not topical*, *substituted*, *blocked* and *overflow* cannot be
simulated for them.

For SPI/DPI, quality is part of the value octet, which index sends and GI take
from the CSV file unchanged. For example, value 129 (`0x81`) sends ON with the
invalid bit set [checked].

### B.3 Select-before-operate is not enforced

Direct commands and select-before-operate are both standard procedures, chosen
per object, so accepting a direct execute is not a deviation in itself. The
simulator cannot simulate a point that requires a select, however. A select is
confirmed but not remembered
(`tests/test_04_commands.py::test_sco_select_before_execute`). An execute
without a preceding select is always accepted, and there is no select timeout.

### B.4 Single connection per RTU

One connection is accepted per RTU; the listening socket is closed while a
client is connected
(`tests/test_05_flowcontrol.py::test_single_connection_limit`). Redundancy
groups are therefore not possible.

### B.5 Port number

Port 2404 is the port defined for IEC 104. The simulator lets every RTU listen
on its own port so that several RTUs can share one host.

### B.6 Command feedback: cause and order

After a command the status is sent with COT 3 (spontaneous) and after ACTTERM
[checked]. This is **not** counted as a deviation:

* COT 11 (return information caused by a remote command) is defined for this
  purpose, but real devices also use COT 3 (sources 3, 8);
* the status may arrive before or after ACTTERM, and ACTTERM itself is described
  as optional (sources 4, 8).

The simulator cannot simulate a station that uses COT 11 or omits ACTTERM.

### B.7 Summer time bit is never set

Time tags use the host's local time with SU = 0, also during daylight saving
time. Using the SU bit is an option in the interoperability list (source 4), so
this is not a deviation as long as the control station knows that the bit is
unused.

### B.8 End of initialization is sent on every start [checked]

After STARTDT con the server sends `M_EI_NA_1` (type 70 = `0x46`, COT 4 =
initialized; `iec104rs.py` lines 386-391):

```
68 0E 00 00 00 00 | 46 01 04 00 <CA, 2 octets LE> 00 00 00 00
```

The frame itself is valid: the last four octets are the IOA (3) and the cause
of initialization, COI (1). A repeated STARTDT act while active does not repeat
it
(`tests/test_01_apci.py::test_repeated_startdt_does_not_repeat_init_marker`),
but every STARTDT after a STOPDT or a reconnect does, with COI 0 (local power
on), although the station was not re-initialized.

Whether this is a deviation is **[U]**: some servers send the frame once per
connection, others only after a real initialization. Sending it again after
STOPDT/STARTDT on the same connection is the most doubtful case.

---

## C. Conformant behaviour

* U-frame codes: STARTDT act/con `0x07`/`0x0B`, STOPDT act/con `0x13`/`0x23`,
  TESTFR act/con `0x43`/`0x83` (for STOPDT timing see A.5).
* Encoding of the send sequence number, starting at 0
  (`tests/test_01_apci.py::test_server_tx_sequence_numbers`).
* Basic GI sequence: ACTCON, data with COT 20 and types without a time tag,
  ACTTERM (`tests/test_02_gi.py`; exceptions in A.12 and A.13).
* Broadcast common address 0xFFFF is accepted for GI and clock sync
  (`tests/test_02_gi.py::test_gi_broadcast_ca_ffff_is_accepted`,
  `tests/test_03_clocksync.py::test_clocksync_broadcast_ca_ffff_is_accepted`)
  but not for commands 45-47 and 58-60. Replies use the RTU's own address.
* CP56Time2a field layout
  (`tests/test_03_clocksync.py::test_clocksync_cp56_layout_masks`,
  `tests/test_07_encodings.py::test_cp56_field_masks`; summer time bit: B.7).
* Short floating point encoding
  (`tests/test_07_encodings.py::test_float32_encoding`) and scaled value
  encoding.

---

## D. Related bug

**One command disables command feedback on other RTUs [checked] — FIXED.**
After a command, every RTU whose RTU number differs from the addressed one
left its command thread through `break` (`iec104rs.py` lines 950-951), so it
kept confirming later commands but never sent the resulting status, until the
program was restarted. The shipped `iec104rs.csv` configures several RTU
numbers, so it was affected. **Fixed:** a mismatching RTU now skips the event
(`continue`) and keeps polling. The mailbox is still a single global slot:
two commands to *different* RTUs within one ~5 ms poll window can overwrite
each other and lose one feedback. Covered by `tests/test_08_multirtu.py`.

---

## E. Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
DISPLAY=:0 .venv/bin/python -m pytest        # needs an X display for the GUI
```

Tests run in parallel by default (pytest-xdist, `-n auto` in `pytest.ini`):
roughly 25-50 s on a 16-core host instead of ~3:40 serial. Override with
`-n0` (serial) or `-n 4` (fixed worker count). Every test spawns its own
simulator process, so a high worker count briefly puts many tkinter windows
on the X display.

Tests marked *xfail* document known gaps rather than regressions.

### Tests to review

Judging by their names and the earlier version of this document, these tests
assert something that conflicts with the findings above. Their code was not
reviewed.

| Test | Conflict |
|------|----------|
| `tests/test_01_apci.py::test_first_startdt_emits_nonstandard_init_marker` | the frame is the standard `M_EI_NA_1` (B.8) |
| `tests/test_06_unsupported.py::test_gi_marker_frames_carry_one_extra_octet` | the "extra" octet is the qualifier of interrogation (QOI), a required part of the ASDU |
| `tests/test_07_encodings.py::test_normalized_scaling_is_truncating` | may lock in the wrong scale factor (A.15) |

### Test-suite layout

| Module | Area |
|--------|------|
| `tests/test_01_apci.py` | APCI: framing, U-format functions, S-fallback, sequence numbers |
| `tests/test_02_gi.py` | general interrogation (C_IC_NA_1) |
| `tests/test_03_clocksync.py` | clock sync (C_CS_NA_1) and CP56 masks |
| `tests/test_04_commands.py` | commands (C_SC/C_DC/C_RC incl. TA variants) |
| `tests/test_05_flowcontrol.py` | k-window stall, idle disconnect, single connection, TESTFR |
| `tests/test_06_unsupported.py` | unimplemented TypeIDs, QDS, end-of-initialization frame, robustness gap |
| `tests/test_07_encodings.py` | codec primitives (CP56, float32, scaling, N(S)/N(R)) |
| `tests/test_08_multirtu.py` | cross-RTU command feedback (global command mailbox) |

Support infrastructure: `tests/proto104.py` (APCI/ASDU codec),
`tests/harness.py` (isolated simulator processes with generated CSVs),
`tests/master104.py` (control-station client), `tests/conftest.py` (fixtures).

---

## F. Sources

Extracts of the standard and its conformance specification:

1. IEC 60870-5-104, Figure 17 "State transition diagram for Start/Stop procedure
   (controlled station)", reproduced in P. Kerkers, *Assessing the Security of
   IEC 60870-5-104 Implementations*, University of Twente, section 2.4.2:
   <https://essay.utwente.nl/72277/1/Kerkers_MA_EEMCS.pdf>
2. IEC TS 60870-5-604:2016, conformance test cases, public sample:
   <https://cdn.standards.iteh.ai/samples/22911/6866bf75c89b458aad0dcc431cfefdf4/IEC-TS-60870-5-604-2016.pdf>

Independent documentation and implementations:

3. P. Matoušek, *Description and analysis of IEC 104 Protocol*, Brno University
   of Technology, 2017:
   <https://www.fit.vut.cz/research/publication-file/11570/TR-IEC104.pdf>
4. ABB REC 523, IEC 60870-5-101 technical description, including the
   interoperability list:
   <https://library.e.abb.com/public/f466922a02ab837bc2256fc600361bc8/rec523_IECprotENe.pdf>
5. ABB RER620, IEC 60870-5-101/104 communication protocol manual:
   <https://library.e.abb.com/public/68021e6c8f654aca98c5b10d1a02134e/1MAC306892-MB%20C%20IEC%20104%20Comm%20Protocol.pdf>
6. lib60870 user guide:
   <https://github.com/mz-automation/lib60870/blob/master/user_guide.adoc>
7. lib60870-C source, `cs104_slave.c` and `cs101_information_objects.c`:
   <https://github.com/mz-automation/lib60870>
8. EpiSensor, *IEC 104 commands: select, execute and confirm*:
   <https://episensor.com/knowledge-base/iec-60870-command-confirmation>
9. EpiSensor, *ASDU in IEC 101/104: type IDs, causes and addresses*:
   <https://episensor.com/knowledge-base/iec-60870-asdu-cause-addressing>

Clauses to check in a licensed copy of IEC 60870-5-104 (clause numbers from its
published table of contents):

| Clause | Subject | Items |
|--------|---------|-------|
| 5.1 | loss and duplication of messages | A.2, A.3 |
| 5.2 | test procedures | A.1 |
| 5.3 | start/stop | A.4, A.5 |
| 7.1 | station initialization | B.8 |
| 7.5 | general interrogation | A.12, A.13 |
| 7.6 | clock synchronization | A.14 |
| 7.7 | command transmission | A.10, A.16, B.6 |
| 8 | commands with time tag | A.18 |

IEC 60870-5-101 and 60870-5-5 are needed for the remaining ASDU rules (A.9-A.11,
A.15, A.17).
