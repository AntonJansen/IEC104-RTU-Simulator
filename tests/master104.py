"""TCP master-station client for driving the IEC-104 RTU simulator.

The simulator accepts exactly one control connection per RTU and closes its
listener while a client is attached (re-opening it after the client goes
away), so connect() retries on connection refusal for a short while.
"""
from __future__ import annotations

import socket
import time
from typing import List, Optional

from tests.proto104 import (ApduReader, Frame, SeqCounter, build_apdu_i,
                            build_apdu_s, build_apdu_u)


class MasterClient:
    """Minimal IEC 60870-5-104 master station (client side)."""

    def __init__(self, port: int, timeout: float = 5.0,
                 host: str = '127.0.0.1') -> None:
        self.port = port
        self.host = host
        self.timeout = timeout
        self._sock: Optional[socket.socket] = None
        self._reader = ApduReader()
        self._ns = SeqCounter()
        self.eof = False

    # -- connection ------------------------------------------------------
    def connect(self, timeout: float = 15.0) -> 'MasterClient':
        """Connect with retries (the simulator re-opens its listener only
        after the previous client disconnects)."""
        deadline = time.monotonic() + timeout
        last: Optional[OSError] = None
        while time.monotonic() < deadline:
            try:
                self._sock = socket.create_connection(
                    (self.host, self.port), timeout=min(2.0, max(0.1, deadline - time.monotonic())))
                self._sock.settimeout(self.timeout)
                self._reader = ApduReader()
                self._ns = SeqCounter()
                self.eof = False
                return self
            except OSError as exc:
                last = exc
                time.sleep(0.05)
        raise ConnectionError(
            f'could not connect to {self.host}:{self.port}: {last!r}')

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def __enter__(self) -> 'MasterClient':
        return self.connect()

    def __exit__(self, *exc) -> None:
        self.close()

    # -- sending -----------------------------------------------------------
    def _check(self) -> socket.socket:
        if self._sock is None:
            raise ConnectionError('not connected')
        return self._sock

    def send_raw(self, data: bytes) -> None:
        self._check().sendall(data)

    def send_u(self, ctrl1: int) -> None:
        self.send_raw(build_apdu_u(ctrl1))

    def send_i(self, asdu: bytes, ctrl: Optional[bytes] = None) -> None:
        """Send an I-format frame; by default the master's own N(S) counter
        is used (the simulator does not validate it)."""
        if ctrl is None:
            ctrl = self._ns.control_field()
        self.send_raw(build_apdu_i(asdu, ctrl))

    def send_s(self, nr: int = 0) -> None:
        self.send_raw(build_apdu_s(nr))

    # -- receiving -----------------------------------------------------------
    def recv_frames(self, timeout: Optional[float] = None) -> List[Frame]:
        """Blocking receive of whatever arrives within timeout (returns []
        on socket timeout; marks EOF when the peer closes)."""
        sock = self._check()
        sock.settimeout(timeout if timeout is not None else self.timeout)
        try:
            data = sock.recv(65536)
        except socket.timeout:
            return []
        except OSError:
            self.eof = True
            return []
        if not data:
            self.eof = True
            return []
        return self._reader.feed(data)

    def collect(self, timeout: float = 5.0, quiet: float = 0.4) -> List[Frame]:
        """Collect frames until the stream goes quiet for `quiet` seconds,
        the peer closes the connection (EOF), or timeout elapses."""
        frames: List[Frame] = []
        deadline = time.monotonic() + timeout
        last: Optional[float] = None
        while True:
            now = time.monotonic()
            remaining = deadline - now
            if remaining <= 0:
                break
            if frames and last is not None and now - last >= quiet:
                break
            self._check()
            try:
                self._sock.settimeout(min(remaining, 0.25))
                data = self._sock.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                self.eof = True
                break
            if not data:
                self.eof = True
                break
            last = time.monotonic()
            frames.extend(self._reader.feed(data))
        return frames