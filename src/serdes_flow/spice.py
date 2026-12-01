"""Testbench rendering, ngspice batch runs and waveform loading.

A run directory holds exactly what was simulated: tb.cir, any copied include
files, .spiceinit, simulator.log, the waveform output and execution.json.  Run
directories are created fresh and never overwritten.

Waveform output is either wrdata text (`waveforms.tsv`) or, after
`binary_output`, an ngspice binary raw file (`waveforms.raw`): full double
precision, about half the size, and it loads without text parsing.  `Waves`
reads both.  `skip_output_before` stops ngspice from storing the start-up
part of a transient; the circuit still evolves from t = 0.
"""
import gzip
import hashlib
import json
import os
import re
import resource
import shlex
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import project

_PLACEHOLDER = re.compile(r"@([A-Z0-9_]+)@")
_LOG_FAILURES = ("error", "aborted", "timestep too small", "singular matrix")
# The varactor model's cosh overflows during gmin stepping, and the operating point still converges; a run that does not finish fails on its output.
_LOG_BENIGN = ("out of range for cosh",)


def log_failures(log: str) -> list[str]:
    """Simulator log lines that mark a failed run.  ngspice echoes the deck title as "Circuit: <title>"; the title is
    the author's text (a "phase-error window" is not an error), so that line is skipped."""
    return [l for l in log.splitlines() if not l.lstrip().startswith("Circuit:")
            and any(k in l.lower() for k in _LOG_FAILURES) and not any(k in l.lower() for k in _LOG_BENIGN)]
_WRDATA = re.compile(r"^(\s*)wrdata\s+(\S+?)\.tsv\s+(.+)$", re.M)
_TRAN_ZERO_START = re.compile(r"^(\s*tran\s+\S+\s+\S+\s+)0(?=\s)", re.M)


def render(template: str | Path, **values) -> str:
    """Replace @KEY@ placeholders; every placeholder must be supplied."""
    text = Path(template).read_text() if isinstance(template, Path) else template
    missing = set(_PLACEHOLDER.findall(text)) - set(values)
    if missing:
        raise KeyError(f"unfilled placeholders: {sorted(missing)}")
    return _PLACEHOLDER.sub(lambda m: str(values[m[1]]) if m[1] in values else m[0], text)


def binary_output(deck: str) -> str:
    """Turn every `wrdata name.tsv vecs` into a binary raw `write name.raw vecs`."""
    out, n = _WRDATA.subn(lambda m: f"{m[1]}set filetype=binary\n{m[1]}write {m[2]}.raw {m[3]}", deck)
    if not n:
        raise ValueError("deck has no wrdata line to convert")
    return out


def skip_output_before(deck: str, tstart) -> str:
    """Set tstart of `tran tstep tstop 0 tmax`: no output points before tstart.

    The solver still runs from t = 0 with the same tmax, so later points are
    unaffected; only the stored history shrinks.  Analyses that window data
    (training, power averages) must start after tstart.
    """
    out, n = _TRAN_ZERO_START.subn(lambda m: f"{m[1]}{tstart}", deck)
    if n != 1:
        raise ValueError(f"expected one 'tran tstep tstop 0 ...' line, found {n}")
    return out


def corner_values(cond) -> dict:
    """Standard placeholder values for a PVT condition."""
    return dict(MODEL_LIBRARY=project.model_library(), CORNER=cond.process,
                SUPPLY=cond.supply, TEMP_C=cond.temp, PROJECT_ROOT=project.ROOT)


@dataclass
class Execution:
    run_dir: Path
    exit_code: int | None
    elapsed_s: float
    log_failures: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.log_failures


# Every ngspice gets an address-space cap, so a runaway job cannot swap out this 7.7 GB VM.
# SERDES_NGSPICE_MEM_GB overrides.  No priority change: throughput first.
MEM_LIMIT_GB = float(os.environ.get("SERDES_NGSPICE_MEM_GB", "3"))


def _limit_child():
    cap = int(MEM_LIMIT_GB * 2**30)
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))


def run(deck: str, run_dir: Path, *, files: dict[str, Path] | None = None,
        timeout_s: float = 3600, meta: dict | None = None) -> Execution:
    """Run one ngspice batch job in a new directory.

    `files` maps names inside the run directory to files copied in (stimuli,
    PWL tables).  `meta` is stored in execution.json alongside tool versions.
    """
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=False)
    # Single-threaded device evaluation: ngspice otherwise starts one OpenMP thread per core,
    # and four parallel jobs oversubscribe the 8 vCPUs (DC sweeps 30x slower, VM frozen).
    (run_dir / ".spiceinit").write_text("set ngbehavior=hsa\nset num_threads=1\n")
    for name, src in (files or {}).items():
        shutil.copy2(src, run_dir / name)
    (run_dir / "tb.cir").write_text(deck)
    start = time.time()
    try:
        proc = subprocess.run([project.ngspice(), "-b", "-o", "simulator.log", "tb.cir"], cwd=run_dir,
                              env={**os.environ, "OMP_NUM_THREADS": "1"},
                              stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, timeout=timeout_s,
                              preexec_fn=_limit_child)
        exit_code = proc.returncode
    except subprocess.TimeoutExpired:
        exit_code = None
    log = (run_dir / "simulator.log").read_text(errors="replace") if (run_dir / "simulator.log").exists() else ""
    failures = log_failures(log)
    ex = Execution(run_dir, exit_code, time.time() - start, failures)
    record = dict(
        exit_code=exit_code, elapsed_s=ex.elapsed_s, log_failures=failures, timed_out=exit_code is None,
        ngspice=project.ngspice(), model_library=str(project.model_library()),
        pdk_installation_id=project.pdk_installation_id(), git_revision=project.git_revision(),
        deck_sha256=hashlib.sha256(deck.encode()).hexdigest(),
        inputs_sha256={n: hashlib.sha256((run_dir / n).read_bytes()).hexdigest() for n in (files or {})},
        **(meta or {}),
    )
    # atomic: a crash leaves either the complete record or none (a truncated record was seen after
    # a reboot on 2026-11-02); waveforms are written by ngspice and checked on resume instead
    tmp = run_dir / "execution.json.tmp"
    tmp.write_text(json.dumps(record, indent=2, default=str))
    os.replace(tmp, run_dir / "execution.json")
    return ex


_SUFFIX = {"f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3, "k": 1e3, "meg": 1e6, "g": 1e9}
_TRAN = re.compile(r"^([ \t]*tran[ \t]+)(\S+)[ \t]+(\S+)((?:[ \t]+\S+)*)[ \t]*$", re.M)


def spice_number(text: str) -> float:
    """'72n' -> 7.2e-08, '4p' -> 4e-12, '1.5meg' -> 1.5e6."""
    m = re.fullmatch(r"([-+0-9.eE]+)(meg|[fpnumkg])?[a-z]*", text.strip().lower())
    if not m:
        raise ValueError(f"not a SPICE number: {text!r}")
    return float(m[1]) * _SUFFIX.get(m[2] or "", 1.0)


def smoke_deck(deck: str, after: float = 1e-9) -> str:
    """Shorten each transient to `after` past its own first stored point."""
    def shorten(m):
        rest = m[4].split()
        tstart = spice_number(rest[0]) if rest and rest[0].lower() != "uic" else 0.0
        stop = min(spice_number(m[3]), tstart + after)
        return f"{m[1]}{m[2]} {stop:.6e}{(' ' + ' '.join(rest)) if rest else ''}"

    out, n = _TRAN.subn(shorten, deck)
    if not n:
        raise ValueError("deck has no tran line")
    return out


def _smoke_outputs(deck: str) -> list[str]:
    """Find literal control output names; dynamic names cannot be verified reliably."""
    names = []
    for line in deck.splitlines():
        if not re.match(r"^\s*(?:write|wrdata)\s+", line, re.I):
            continue
        try:
            tokens = shlex.split(line, comments=True)
        except ValueError as exc:
            raise SmokeTestFailed(f"cannot parse smoke output command: {line.strip()}") from exc
        if len(tokens) < 2 or any(c in tokens[1] for c in "$`*?[]{}"):
            raise SmokeTestFailed(f"cannot verify dynamic smoke output: {line.strip()}")
        names.append(tokens[1])
    return names


class SmokeTestFailed(RuntimeError):
    pass


def run_many(jobs, *, workers: int = 4, smoke: bool = True):
    """Run (deck, run_dir, kwargs) jobs with at most `workers` concurrent ngspice.

    smoke: first run job 0 only to 1 ns past its first stored point (in a
    sibling `<run_dir>.smoke` directory, removed when it passes) and stop with
    SmokeTestFailed if ngspice reports errors or writes no waveform file.
    """
    jobs = list(jobs)
    if smoke and jobs:
        deck, run_dir, kw = jobs[0]
        sdir = Path(str(run_dir) + ".smoke")
        outputs = _smoke_outputs(deck)
        copied = set((kw.get("files") or {}).keys())
        if copied.intersection(outputs):
            raise SmokeTestFailed(f"smoke outputs overlap copied inputs: {sorted(copied.intersection(outputs))}")
        ex = run(smoke_deck(deck), sdir, **{k: v for k, v in kw.items() if k == "files"})
        missing = [name for name in outputs if not (sdir / name).is_file() or (sdir / name).stat().st_size == 0]
        if not outputs and not any(p.is_file() and p.stat().st_size for pattern in ("waveforms.*", "*.raw", "*.tsv") for p in sdir.glob(pattern)):
            missing = ["waveform output"]
        if not ex.ok or missing:
            raise SmokeTestFailed(f"{sdir}: exit {ex.exit_code}, missing or empty outputs: {missing}, "
                                  f"log: {ex.log_failures[:5]}")
        shutil.rmtree(sdir)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(run, deck, run_dir, **kw) for deck, run_dir, kw in jobs]
        return [f.result() for f in futures]


def read_raw(path: Path, *, allow_complex: bool = True):
    """First plot of an ngspice binary raw file (real or complex data): (names, array).

    Real plots return a ``float64`` array of shape ``(npts, nvar)``.
    Complex plots (e.g. ``.ac`` with ``Flags: complex``) return a ``complex128``
    array of shape ``(npts, nvar)`` decoded from interleaved ``<c16`` pairs,
    unless ``allow_complex=False``.
    """
    path = Path(path)
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as f:
        header, names = {}, []
        while True:
            line = f.readline()
            if not line:
                raise ValueError(f"{path}: no Binary: section")
            text = line.decode("latin-1").rstrip("\r\n")
            if text.startswith("Variables:"):
                for _ in range(int(header["No. Variables"])):
                    names.append(f.readline().decode("latin-1").split()[1])
            elif text.startswith("Binary:"):
                payload = f.read()
                break
            elif text.startswith("Values:"):
                raise ValueError(f"{path}: ASCII raw not supported; use filetype=binary")
            else:
                key, _, value = text.partition(":")
                header[key.strip()] = value.strip()
    is_complex = "complex" in header.get("Flags", "").lower()
    if is_complex and not allow_complex:
        raise ValueError(f"{path}: complex raw data not supported")
    nvar = len(names)
    if nvar == 0:
        raise ValueError(f"{path}: no variables in raw header")
    dtype = np.dtype("<c16") if is_complex else np.dtype("<f8")
    row_bytes = nvar * dtype.itemsize
    # A raw file streamed through a FIFO reports 0 points; use the payload length.
    npts_hdr = int(header.get("No. Points", 0))
    npts = npts_hdr or len(payload) // row_bytes
    needed = npts * row_bytes
    if len(payload) < needed:
        raise ValueError(f"{path}: truncated binary payload ({len(payload)} < {needed} bytes)")
    values = np.frombuffer(payload[:needed], dtype=dtype)
    return names, values.reshape(npts, nvar).copy()


def has_waves(run_dir, name="waveforms") -> bool:
    """A run directory holds waveform output (raw or wrdata text, optionally gzip-compressed)."""
    d = Path(run_dir)
    return any((d / f"{name}{ext}").exists() for ext in (".raw", ".raw.gz", ".tsv", ".tsv.gz"))


def _resolve(path: Path) -> Path:
    """The given path, its .gz, or the binary .raw (optionally .gz) next to it."""
    raw = path.with_suffix(".raw")
    for p in (path, Path(str(path) + ".gz"), raw, Path(str(raw) + ".gz")):
        if p.exists():
            return p
    raise FileNotFoundError(path)


def _rerun_index(d: Path, deck: str) -> int:
    return 1 if d.name == deck else int(d.name.rsplit(".r", 1)[1])


def case_output(campaign: Path, deck: str, name: str, t_end: float | None = None) -> Path | None:
    """A readable waveform `name` of a case in campaign/<deck> or a rerun campaign/<deck>.rN (newest first).

    Case-level resume: a deck that timed out or was killed keeps its finished cases; a truncated
    file (killed while writing) fails to load and counts as missing.  t_end: the case's tran stop
    time; a waveform that ends earlier counts as missing too (a transient aborted by "timestep too
    small" still lets the control block `write` the partial vectors; seen 2026-11-03).
    """
    campaign = Path(campaign)
    dirs = [d for d in campaign.glob(f"{deck}.r*") if d.name.rsplit(".r", 1)[1].isdigit()] + [campaign / deck]
    for d in sorted(dirs, key=lambda d: _rerun_index(d, deck), reverse=True):
        try:
            w = Waves(d / name)
        except (FileNotFoundError, ValueError):
            continue
        if t_end is not None and (len(w.t) == 0 or w.t[-1] < t_end * (1 - 1e-6)):
            continue
        return w.path
    return None


def next_run_dir(campaign: Path, deck: str) -> Path:
    """campaign/<deck>, or campaign/<deck>.rN (first free N >= 2) when earlier attempts exist."""
    d, n = Path(campaign) / deck, 2
    while d.exists():
        d, n = Path(campaign) / f"{deck}.r{n}", n + 1
    return d


class Waves:
    """Waveform output, single time scale: binary raw or wrdata text with vector names."""

    def __init__(self, path: Path):
        path = _resolve(Path(path))
        if ".raw" in path.suffixes:
            self.names, self.data = read_raw(path)
        else:
            opener = gzip.open if path.suffix == ".gz" else open
            with opener(path, "rt") as f:
                self.names = f.readline().split()
            self.data = np.loadtxt(path, skiprows=1)
        if self.data.ndim != 2 or self.data.shape[1] != len(self.names):
            raise ValueError(f"{path}: header has {len(self.names)} names, data {self.data.shape}")
        axis = self.data[:, 0].real if np.iscomplexobj(self.data) else self.data[:, 0]
        if not (np.all(np.isfinite(self.data)) and np.all(np.diff(axis) > 0)):
            raise ValueError(f"{path}: non-finite values or non-increasing time")
        self.path = path
        self._col = {n: i for i, n in enumerate(self.names)}

    @property
    def t(self) -> np.ndarray:
        return self.data[:, 0]

    def _column(self, name: str) -> int:
        # Binary `write` lower-cases names and labels a plain copy of a node
        # voltage (let x=v(n)) and @m...[param] vectors as v(x), and current-type
        # vectors (let x=@m[id]) as i(x); wrdata keeps x as written.  Accept any spelling.
        bare = name[2:-1] if name[:2] in ("v(", "i(") and name.endswith(")") else name
        for key in (name, f"v({bare})", f"i({bare})", bare):
            for k in (key, key.lower()):
                if k in self._col:
                    return self._col[k]
        raise KeyError(name)

    def __getitem__(self, name: str) -> np.ndarray:
        return self.data[:, self._column(name)]

    def __contains__(self, name: str) -> bool:
        try:
            self._column(name)
            return True
        except KeyError:
            return False
