# IEC 60870-5-104 — unimplemented and non-standard areas of `iec104rs.py`

This document lists the IEC 60870-5-104 server (RTU/slave) features that the
`iec104rs.py` simulator does **not** implement, implements non-standardly, or
implements only loosely. Every item was established **empirically** against a
live simulator instance by the pytest conformance suite in `tests/`
(run with `.venv/bin/python -m pytest`; the pinning test is cited for each
behaviour).

Two categories are separated:

* **A. True spec gaps** — required (or clearly implied) by IEC 60870-5-104
  but missing or broken.
* **B. Intentional design choices** — deviations that are deliberate trade-offs
  of this simulator (reactive-only supervision, single connection, etc.).

---

## A. True spec gaps

### A.1 No supervision timers t1 / t2 / t3

IEC 60870-5-104 defines three timeout timers; none is implemented:

| Timer | Purpose (per spec) | Simulator behaviour |
|-------|--------------------|--------------------|
| **t1** | timeout for send/confirm acknowledgement of outstanding I-frames | absent — the server tracks an unacknowledged-send counter (`k` window) but never times out; it simply stalls transmission until *any* inbound frame arrives (see B.4) |
| **t2** | timeout for acknowledging received I-frames (faming: send S-frame when outstanding) | absent — received I-frames increment an internal RX counter but no S-frame is ever emitted proactively; inbound S-frames from the master are silently ignored (`tests/test_01_apci.py::test_master_s_frames_are_ignored_without_response`) |
| **t3** | test-frame supervision of an idle TCP connection | absent — the server never sends TESTFR act on its own (`tests/test_05_flowcontrol.py::test_server_never_initiates_testfr`); an idle TCP connection is instead torn down by the non-standard `tdisconnect` timer (init-file column 6, `tests/test_05_flowcontrol.py::test_idle_disconnect`) |

The only code references to t1/t2/t3 are comments (`iec104rs.py` lines 1081,
1115, 1181) that conflate the idle-disconnect timer with t3; no timer object
or timeout logic exists.

### A.2 No receive-sequence-number validation

Per the spec the receiver must check the N(S) of every received I-format
APDU and react to errors. The simulator only extracts the first control octet
to decide "is this I-format" (`seqnotxlsb & 1`, `iec104rs.py` lines 375,
414-415) and increments its own RX counter (`incseqno(self, 'RX')`) — the
N(S) value of the received frame is **never compared** against anything.
Duplicate, missing, out-of-order or arbitrarily numbered I-frames are all
accepted (`tests/test_01_apci.py::test_duplicate_rx_sequence_numbers_not_rejected`).

### A.3 No quality descriptor (QDS) handling

Every monitoring frame the server transmits carries a hardcoded `qds = 0`
(`iec104rs.py` lines 635, 642, 650, 657 and the analogous `sendtelegramind`
branches). Consequences:

* no *invalid*, *blocked*, *overflow*, *top-of-range* or *local override*
  quality indication can ever be produced;
* QDS octets in received frames are ignored.

Pinned by `tests/test_06_unsupported.py::test_quality_descriptors_are_always_zero`.

### A.4 Unimplemented TypeIDs (generic S-ACK fallback)

Received ASDUs whose TypeID is not one of the handled set fall through to a
generic branch that answers with an S-format frame and logs
`"Acknowledged TypeID: X without further action"` (`iec104rs.py` lines
590-595). Verified non-processed TypeIDs
(`tests/test_06_unsupported.py::test_server_survives_unsupported_types_and_still_serves_gi`):

* **101, 102** — counter-read / read command directions,
* **105, 107** — time-related command directions,
* **5, 7, 30** — further monitoring/command TypeIDs of the standard table,
* **200** — arbitrary/unknown TypeID probe.

Handled TypeIDs (for contrast): monitoring 1/3/9/11/13 (per IO-database
configuration), commands 45/46/47 (C_SC/C_DC/C_RC_NA_1) and 58/59/60
(C_*_TA_1), control 100 (C_IC_NA_1 general interrogation) and 103 (C_CS_NA_1
clock sync), plus the U-format functions STARTDT/STOPDT/TESTFR.

### A.5 Non-standard "end of initialization" marker frame

On the **first** STARTDT act of a connection the server emits a bespoke frame
(`iec104rs.py` line 388):

```
68 0E 00 00 00 00 | 46 01 04 00 <RTU-no, 2 octets LE> 00 00 00 00
```

* TypeID **0x46** (= 70 decimal) has no standard meaning in this role —
  standard IEC 104 has no dedicated "end of initialization" ASDU type; GI
  completion is signalled by the COT sequence of the interrogation response.
* The ASDU is **10 octets — one beyond the standard 9-octet overhead** for a
  C_IC_NA_1-shaped frame (type, VSQ, COT(2), CA(2), IOA(3)): the trailing
  address/IOA region carries 4 octets instead of 3.
* The same +1-octet anomaly applies to the C_IC_NA_1 act-con / act-term echo
  frames the server emits for a general interrogation.

Pinned by `tests/test_01_apci.py::test_first_startdt_emits_nonstandard_init_marker`,
`tests/test_01_apci.py::test_repeated_startdt_does_not_repeat_init_marker`
(only the first STARTDT per connection triggers it) and
`tests/test_06_unsupported.py::test_gi_marker_frames_carry_one_extra_octet`.
A standard-compliant control station will see an unknown TypeID here.

### A.6 No COT / qualifier-of-command validation

The COT octet of received frames is never validated: GI activation, clock sync
and commands are processed (or rejected on CA grounds only) irrespective of the
COT value sent — arbitrary COTs are accepted
(`tests/test_02_gi.py::test_gi_cot_value_is_not_validated`,
`tests/test_03_clocksync.py::test_clocksync_cot_value_is_not_validated`,
`tests/test_04_commands.py::test_sco_cot_and_qualifier_bits_not_validated`).
Select-before-execute is likewise not enforced as a state machine: the select
bit only changes which confirmation frames are echoed
(`tests/test_04_commands.py::test_sco_select_before_execute`); the server
never refuses an execute without a preceding select.

### A.7 Clock-sync command ignores the received time

A C_CS_NA_1 (103) frame is answered with act-con/act-term frames carrying the
**server's own** CP56Time2a clock; the time value contained in the master's
frame is discarded — the RTU clock is never set from the command
(`tests/test_03_clocksync.py::test_clocksync_server_ignores_received_time`).
The simulator's time source is the host clock / optional NTP (`ntp_server`
init rows), not the control station.

### A.8 No input validation — malformed frames can kill the packet processor

Frame decoding is fixed-offset hex-string slicing with no length or bounds
checks. The most visible crash: the C_*_TA_1 branches (58/59/60) index into
the received CP56Time2a payload unconditionally when logging
(`iec104rs.py` lines 513-517 and the analogous 538+/564+ branches); a command
frame **without** the CP56 payload raises `ValueError: invalid literal for
int() with base 16: ''` and **kills the readpacketthread**, after which the
server stops responding on that connection entirely. Pinned as a documented
robustness gap by `tests/test_06_unsupported.py::test_ta_command_without_time_tag_payload_kills_rx_thread`
(xfail — fails by design today).

Related cosmetic bug in the same branches: the CP56 fields are read back from
the frame at inconsistent offsets (`iec104rs.py` line 517 reads the month
octet as "minutes", the year octet as "day", etc.), so the log lines for TA
commands show garbled timestamps. Log-only; the protocol responses are
unaffected.

### A.9 No process image — command feedback replays static configuration

Commands have no effect on any process image: RCO feedback replays the
**statically configured IO-database value** for the addressed IOA
(`tests/test_04_commands.py::test_rco_execute_feedback_replays_static_configured_value`),
and SPI/DPI feedback rows always yield qualifier value `0x03` regardless of the
command issued. There is no point-on-change emulation, no counting, no
regulating-step position tracking.

### A.10 Further monitoring/command directions absent

Beyond A.4: no bootstrapping/binary-load-transfer commands, no file transfer,
no parameter monitoring (P_ME/P_BC family), no interrogation variants beyond
the single C_IC_NA_1, no counter interrogation responses, no error-suppression
(EH1/EH2/EH3) processing, no time-barrier synchronisation beyond the reactive
clock-sync reply of A.7.

---

## B. Intentional design choices (deviations by design)

### B.1 TESTFR supervision is reactive-only

The server answers a received TESTFR act with TESTFR con (and logs the minimum
period), but never initiates TESTFR act itself
(`tests/test_05_flowcontrol.py::test_server_never_initiates_testfr`). Idle
connection supervision is delegated to the `tdisconnect` timer (B.2). A
standard-compliant control station that relies on server-initiated TESTFR for
link supervision will never see one.

### B.2 Idle disconnect timer instead of t3 supervision

After `tdisconnect` seconds (init-file column 6; the simulator's own comment
at line 1746 calls the column "idletime", its attribute name is `tdisconnect`)
without *any* received data, the server closes the TCP connection and
re-initialises state (`iec104rs.py` lines 1181-1183). The next connection
starts fresh (`tests/test_05_flowcontrol.py::test_idle_disconnect`). This is
a non-standard replacement for t3 test-frame supervision.

### B.3 Single control connection

Exactly one control connection is accepted per RTU; a second connection is
refused while the first is attached, and the listener re-opens after the
client disconnects (`tests/test_05_flowcontrol.py::test_single_connection_limit`).
IEC 104 does not mandate a connection count — this is a design limitation
(e.g. no redundancy pair possible).

### B.4 `k`-window flow control without acknowledgement accounting

The server stops sending I-frames after `k` unacknowledged ones (init-file
column 5) — standard flow-control *intent* — but the "acknowledgement"
accounting is loose: **any** received frame resets the outstanding counter
(including unsolicited S-frames, commands or U-frames), and there is no
per-frame acknowledgement tracking, no S-frame validation and no t2 faming
(see A.1). A GI burst therefore completes only while the master keeps sending
something (`tests/test_05_flowcontrol.py::test_k_stall_and_resume`).

### B.5 STARTDT gating of monitoring data (standard-conpliant, with one leak)

Monitoring transmission is gated by `dataactive`, set by STARTDT act —
standard-conpliant gating (`tests/test_02_gi.py::test_gi_without_startdt_suppresses_monitoring_data`).
**Leak:** command/GI confirmation I-frames (C_IC_NA_1 act-con/act-term echoes,
the 0x46 marker of A.5) are emitted even without a preceding STARTDT act,
which a strict gate interpretation would suppress.

### B.6 STOPDT act handling

STOPDT act (U-format `0x13`) is answered with the symmetric con (`0x23`) and
triggers a full state re-initialisation (`initiate()`, `iec104rs.py` lines
406-412); monitoring data is suppressed until a new STARTDT act
(`tests/test_01_apci.py::test_stopdt_act_con_and_suppresses_data_transmission`).
The U-format exchange itself is standard-conpliant.

### B.7 Broadcast CA 0xFFFF accepted for GI and clock sync

C_IC_NA_1 and C_CS_NA_1 addressed to CA 0xFFFF are honoured
(`tests/test_02_gi.py::test_gi_broadcast_ca_ffff_is_accepted`,
`tests/test_03_clocksync.py::test_clocksync_broadcast_ca_ffff_is_accepted`),
while command types require the exact CA. Reasonable design choice, noted for
completeness.

### B.8 Originator address echo

The server copies the OA octet of the last received I-format frame into
`self.org` (`iec104rs.py` line 416) and echoes it in subsequent responses —
it does not configure or validate originators.

---

## C. Verified conformant behaviour (for contrast)

The conformance suite verifies the following as working per spec: APCI
framing (start byte 0x68, length field, U/S/I formats), U-format function
codes (STARTDT act/con 0x07/0x0B, STOPDT act/con 0x13/0x23, TESTFR act/con
0x43/0x83), TX sequence numbering starting at N(S)=0 with ctrl octet 1 =
lsb*2 / octet 2 = msb (`tests/test_01_apci.py::test_server_tx_sequence_numbers`),
S-format fallback for unprocessed/unaddressed frames, CP56Time2a encoding
(7 octets; milliseconds-of-minute carried as a full 16-bit value 0-59999,
SU bit never set — `tests/test_03_clocksync.py::test_clocksync_cp56_layout_masks`,
`tests/test_07_encodings.py::test_cp56_field_masks`), general interrogation
(complete, ordered, untagged TypeIDs on the wire — `tests/test_02_gi.py`),
command handling (act-con/act-term echo sequences — `tests/test_04_commands.py`),
and the float32 (M_ME_NC_1) plus normalized/scaled (M_ME_NA_1/M_ME_NB_1)
measured-value encodings (`tests/test_07_encodings.py::test_float32_encoding`,
`tests/test_07_encodings.py::test_normalized_scaling_is_truncating`).

## D. Reproducing all of the above

```bash
.venv/bin/pip install -r requirements-dev.txt
DISPLAY=:0 .venv/bin/python -m pytest        # needs an X display for the GUI
```

Each item above cites its pinning test(s). Items marked *xfail* are expected
to fail until the simulator gains the corresponding validation; they document
known gaps rather than regressions.

### Test-suite layout

| Module | Area |
|--------|------|
| `tests/test_01_apci.py` | APCI: framing, U-format functions, S-fallback, sequence numbers |
| `tests/test_02_gi.py` | general interrogation (C_IC_NA_1) |
| `tests/test_03_clocksync.py` | clock sync (C_CS_NA_1) + CP56 masks |
| `tests/test_04_commands.py` | commands (C_SC/C_DC/C_RC incl. TA variants) |
| `tests/test_05_flowcontrol.py` | k-window stall, idle disconnect, single connection, TESTFR |
| `tests/test_06_unsupported.py` | unimplemented TypeIDs, QDS, 0x46 marker, robustness gap |
| `tests/test_07_encodings.py` | codec primitives (CP56, float32, scaling, N(S)/N(R)) |

Support infrastructure: `tests/proto104.py` (APCI/ASDU codec),
`tests/harness.py` (isolated simulator processes with generated CSVs),
`tests/master104.py` (control-station client), `tests/conftest.py` (fixtures).
