"""Harness for launching the IEC-104 RTU simulator (iec104rs.py) under test.

The simulator is a tkinter GUI application driven by two CSV files:
  * an init file (-i): one row per RTU:
        id, sysname, rtuno, portno, hosts, k, idletime, iodata-file
    (column 6 "idletime" is the simulator's idle-disconnect timer; its
    internal attribute is named `tdisconnect` — see notimplemented.md B.2)
  * an IO database (data/<file>): rows of
        index, gi-flag, typeid, ioa, value, wait, filterrtu, filtertypid,
        filterioa, filtervalue, comment

The simulator resolves ./data/ and ./log/ relative to its working directory,
so each SimulatorProcess runs in its own isolated temporary CWD with generated
CSV files, a dynamically allocated port, and is torn down with SIGTERM.
"""
from __future__ import annotations

import atexit
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import List, Optional, Sequence

TESTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = TESTS_DIR.parent
SIMULATOR_SCRIPT = PROJECT_ROOT / 'iec104rs.py'
PYTHON = sys.executable

# Safety net: make sure no simulator process outlives the pytest session.
_LIVE: List['SimulatorProcess'] = []


def _cleanup_all() -> None:
    for sim in list(_LIVE):
        try:
            sim.stop()
        except Exception:
            pass


atexit.register(_cleanup_all)


class SimulatorUnavailable(RuntimeError):
    """Raised when the simulator cannot be started in this environment."""


def display_available() -> bool:
    """The simulator GUI needs an X display on Linux."""
    return not sys.platform.startswith('linux') or bool(os.environ.get('DISPLAY'))


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def wait_for_port(port: int, timeout: float = 60.0,
                  proc: Optional[subprocess.Popen] = None) -> None:
    """Block until 127.0.0.1:port accepts a TCP connection."""
    deadline = time.monotonic() + timeout
    last_err: Optional[Exception] = None
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            raise SimulatorUnavailable(
                f'simulator process exited early with code {proc.returncode}')
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=0.5):
                return
        except OSError as exc:
            last_err = exc
            time.sleep(0.1)
    raise SimulatorUnavailable(
        f'port {port} did not open within {timeout}s: {last_err!r}')


class SimulatorProcess:
    """Runs one instance of iec104rs.py simulating one or more RTUs.

    ``extra_rtus`` adds further RTU rows to the generated init file (each
    with its own dynamically allocated port; all rows share the single
    generated IO database). Ports are exposed via :attr:`port` (main RTU)
    and :attr:`extra_ports` (aligned with ``extra_rtus``).

    Note: wait_for_port() makes one probe TCP connection; the simulator
    accepts a single connection per RTU and closes its listener while a
    client is attached, so clients must retry connecting (MasterClient
    does this). After the probe connection is closed the simulator
    re-opens its listener within milliseconds.
    """

    def __init__(self, rtuno: int = 32, port: Optional[int] = None,
                 k: int = 12, idletime: int = 3600,
                 hosts: str = '127.0.0.0/24', sysname: str = 'TESTRTU',
                 iodata_rows: Sequence[Sequence] = (),
                 startup_timeout: float = 60.0,
                 extra_rtus: Sequence[int] = ()) -> None:
        self.rtuno = rtuno
        self.extra_rtus = list(extra_rtus)
        self.extra_ports: List[int] = []
        self.port = port
        self.k = k
        self.idletime = idletime
        self.hosts = hosts
        self.sysname = sysname
        self.iodata_rows: List[List] = [list(r) for r in iodata_rows]
        self.startup_timeout = startup_timeout
        self._tmp: Optional[Path] = None
        self._proc: Optional[subprocess.Popen] = None
        self._stderr = None

    # -- lifecycle -------------------------------------------------------
    def start(self) -> 'SimulatorProcess':
        if not display_available():
            raise SimulatorUnavailable(
                'DISPLAY is not set: the IEC-104 simulator GUI requires an X '
                'display (set DISPLAY or run the tests under xvfb-run)')
        if not SIMULATOR_SCRIPT.is_file():
            raise SimulatorUnavailable(f'simulator script not found: {SIMULATOR_SCRIPT}')

        self._tmp = Path(tempfile.mkdtemp(prefix='iec104rs_test_'))
        (self._tmp / 'data').mkdir()
        (self._tmp / 'log').mkdir()

        # IO database used by the simulated RTU
        with open(self._tmp / 'data' / 'iodata_test.csv', 'w') as fh:
            for row in self.iodata_rows:
                fh.write(','.join(str(c) for c in row) + '\n')

        # init file: one row per RTU (main + extra_rtus); every RTU gets a
        # unique port and all rows share the single generated IO database
        used_ports = set()
        if self.port is None:
            self.port = find_free_port()
        used_ports.add(self.port)
        self.extra_ports = []
        for rtuno in self.extra_rtus:
            extra_port = find_free_port()
            while extra_port in used_ports:
                extra_port = find_free_port()
            used_ports.add(extra_port)
            self.extra_ports.append(extra_port)
        with open(self._tmp / 'init_test.csv', 'w') as fh:
            fh.write(f'1,{self.sysname},{self.rtuno},{self.port},'
                     f'{self.hosts},{self.k},{self.idletime},iodata_test.csv\n')
            for i, (rtuno, extra_port) in enumerate(
                    zip(self.extra_rtus, self.extra_ports), start=2):
                fh.write(f'{i},{self.sysname}-{rtuno},{rtuno},{extra_port},'
                         f'{self.hosts},{self.k},{self.idletime},iodata_test.csv\n')

        self._stderr = open(self._tmp / 'stderr.txt', 'w')
        self._proc = subprocess.Popen(
            [PYTHON, str(SIMULATOR_SCRIPT), '-i', str(self._tmp / 'init_test.csv')],
            cwd=str(self._tmp), stdout=self._stderr, stderr=subprocess.STDOUT)
        _LIVE.append(self)
        try:
            wait_for_port(self.port, self.startup_timeout, self._proc)
            for extra_port in self.extra_ports:
                wait_for_port(extra_port, self.startup_timeout, self._proc)
        except Exception:
            self.stop()
            raise
        # Stabilisation: the simulator accepts one connection per listener
        # generation and closes its listener while a client is attached.
        # Give it a moment to consume the wait_for_port probe, observe the
        # EOF and re-open the listener, so that MasterClient.connect() never
        # races the probe for the single backlog slot (this race surfaced as
        # intermittent "connection reset / server silent" test failures).
        time.sleep(0.25)
        if self._proc.poll() is not None:
            self.stop()
            raise SimulatorUnavailable(
                f'simulator exited during startup with code {self._proc.returncode}')
        return self

    def stop(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()  # SIGTERM -> clean exit via atexit handler
            try:
                self._proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait(timeout=5)
        if os.environ.get('IE104RS_TEST_DEBUG'):
            # keep a copy of the simulator's output for post-mortem analysis
            try:
                rc = self._proc.poll() if self._proc is not None else None
                err = (self._tmp / 'stderr.txt').read_text(errors='replace') \
                    if self._tmp is not None else ''
                dbg = Path('/tmp') / f'iec104rs_debug_{os.getpid()}_{id(self)}.txt'
                dbg.write_text(f'rc={rc}\n{err}')
            except OSError:
                pass
        if self._stderr is not None and not self._stderr.closed:
            self._stderr.close()
        if self._tmp is not None:
            shutil.rmtree(self._tmp, ignore_errors=True)
        if self in _LIVE:
            _LIVE.remove(self)

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def stderr_text(self) -> str:
        try:
            if self._tmp is not None:
                return (self._tmp / 'stderr.txt').read_text(errors='replace')
        except OSError:
            pass
        return ''

    def __enter__(self) -> 'SimulatorProcess':
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()