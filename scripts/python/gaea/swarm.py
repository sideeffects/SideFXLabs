"""Runs builds through Gaea SwarmHost.

SwarmHost is a resident service that caches the graphs it has built. When that cache goes stale it
returns the input unchanged, with exit code 0 and a normal log, so build() compares the outputs
with the inputs and restarts the service once when they match.

Gaea's output is read on a background thread, so the main thread can keep polling for Escape
while Gaea is silent.
"""

import contextlib
import os
import queue
import re
import subprocess
import threading
import time
import typing

import numpy as np
import psutil

import hou

from gaea import errors

PROGRESS_PATTERN = re.compile(r"Built (\d+)/(\d+)")
READY_MESSAGE = "Primary instance running."
SERVICE_START_TIMEOUT = 20.0
BUILD_TIMEOUT = 60 * 60.0
POLL_INTERVAL = 0.1
# Relative to the input's largest magnitude, so a 0..1 mask and a 0..2000 heightfield are judged
# alike.
PASSTHROUGH_TOLERANCE = 1e-6


def _hidden_window():
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = subprocess.SW_HIDE
    return info


def working_directory(executable: str) -> str:
    """Gaea 3.0.0.2246 only finds its license when started from its install folder."""
    return os.path.dirname(os.path.normpath(executable))


def _drain(process: subprocess.Popen, lines: queue.Queue) -> None:
    """Moves the process's output into the queue, then None. A full queue drops lines."""
    try:
        for line in process.stdout:
            try:
                lines.put_nowait(line)
            except queue.Full:
                pass
    finally:
        try:
            lines.put_nowait(None)
        except queue.Full:
            pass


def _launch(command: typing.List[str], max_lines: int = 0):
    """Starts Gaea with its output going to a queue. max_lines=0 keeps every line."""
    process = subprocess.Popen(
        command,
        cwd=working_directory(command[0]),
        startupinfo=_hidden_window(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    lines = queue.Queue(maxsize=max_lines)
    threading.Thread(target=_drain, args=(process, lines), daemon=True).start()
    return process, lines


def telling_line(lines: typing.Sequence[str]) -> str:
    """The first error line, else the last line. A .NET crash names the exception first."""
    said = [line.strip() for line in lines if line and line.strip()]
    for line in said:
        if re.search(r"error|exception", line, re.IGNORECASE):
            return line
    return said[-1] if said else ""


def _remaining(lines: queue.Queue, timeout: float = 1.0) -> typing.List[str]:
    """The lines still on their way after the process has exited."""
    out = []
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            line = lines.get(timeout=POLL_INTERVAL)
        except queue.Empty:
            continue
        if line is None:
            break
        out.append(line)
    return out


def _service_processes(executable: str) -> typing.List[psutil.Process]:
    """The running SwarmHosts started from this executable. Gaea 2 and 3 both name theirs
    Gaea.SwarmHost.exe, so they are told apart by path."""
    wanted = os.path.normcase(os.path.normpath(executable))
    found = []
    for process in psutil.process_iter(["name"]):
        if (process.info["name"] or "").lower() != os.path.basename(wanted):
            continue
        with contextlib.suppress(psutil.Error):
            if os.path.normcase(process.exe()) == wanted:
                found.append(process)
    return found


def start_service(executable: str, timeout: float = SERVICE_START_TIMEOUT) -> None:
    if not os.path.isfile(executable):
        raise errors.GaeaInstallError.not_installed(f"{executable} does not exist.")

    # The service outlives this call and nobody reads its output afterwards, so the queue is
    # bounded and the reader drops what does not fit.
    process, lines = _launch([executable], max_lines=256)
    said = []
    output_ended = False
    deadline = time.time() + timeout
    while time.time() < deadline:
        if process.poll() is not None:
            if not output_ended:
                said.extend(_remaining(lines))
            raise errors.GaeaBuildError.service_died(process.returncode, telling_line(said))
        try:
            line = lines.get(timeout=POLL_INTERVAL)
        except queue.Empty:
            continue
        if line is None:
            output_ended = True
        elif READY_MESSAGE in line:
            return
        else:
            said.append(line)
    raise errors.GaeaBuildError.service_timeout(timeout)


def _restart_service(executable: str) -> None:
    """Stops this install's SwarmHost and starts it again. Another version's service is left
    running."""
    running = _service_processes(executable)
    for process in running:
        with contextlib.suppress(psutil.Error):
            process.kill()
    psutil.wait_procs(running, timeout=SERVICE_START_TIMEOUT)
    start_service(executable)


def run_build(
    executable: str,
    terrain_file: str,
    vars_path: str,
    cache_dir: str,
    resolution: int,
    log_path: str,
    timeout: float = BUILD_TIMEOUT,
) -> None:
    """Runs one build with a progress bar. Escape kills Gaea and raises hou.OperationInterrupted."""
    process, lines = _launch(
        [
            os.path.normpath(executable),
            "--filename", os.path.normpath(terrain_file),
            "--vars", os.path.normpath(vars_path),
            "--verbose",
            "--buildpath", os.path.normpath(cache_dir),
            "--resolution", str(resolution),
            "--silent",
        ]
    )
    said = []
    progress = -1.0
    deadline = time.time() + timeout
    try:
        with open(log_path, "w", encoding="utf-8") as log, hou.InterruptableOperation(
            "Running Gaea Swarm", open_interrupt_dialog=True
        ) as operation:
            while True:
                # Also how Houdini notices Escape, so it runs even while Gaea is silent.
                operation.updateProgress(percentage=progress)
                if time.time() > deadline:
                    raise errors.GaeaBuildError.timed_out(timeout, log_path)
                try:
                    line = lines.get(timeout=POLL_INTERVAL)
                except queue.Empty:
                    continue
                if line is None:
                    break
                log.write(line)
                said.append(line)
                match = PROGRESS_PATTERN.search(line)
                if match and int(match.group(2)) > 0:
                    progress = int(match.group(1)) / int(match.group(2))
        process.wait(timeout=timeout)
    except BaseException:
        process.kill()
        raise

    licensing = errors.GaeaLicenseError.from_exit_code(process.returncode)
    if licensing is not None:
        raise licensing
    if process.returncode != 0:
        raise errors.GaeaBuildError.from_exit_code(
            process.returncode, log_path, telling_line(said)
        )


def _same_data(source: str, result: str) -> bool:
    """Whether a result file holds the input's data. Not a byte comparison: a stale service has
    returned the input with only the lowest mantissa bits changed."""
    if os.path.getsize(source) != os.path.getsize(result):
        return False
    before = np.fromfile(source, dtype=np.float32)
    after = np.fromfile(result, dtype=np.float32)
    if not before.size:
        return False
    spread = float(np.max(np.abs(before))) or 1.0
    return float(np.max(np.abs(before - after))) <= PASSTHROUGH_TOLERANCE * spread


def detect_passthrough(
    input_paths: typing.Sequence[str], output_paths: typing.Sequence[str]
) -> bool:
    """Whether any output file holds the same data as any input file."""
    return any(
        os.path.isfile(source) and os.path.isfile(result) and _same_data(source, result)
        for source in input_paths
        for result in output_paths
    )


def build(
    executable: str,
    terrain_file: str,
    vars_path: str,
    cache_dir: str,
    resolution: int,
    log_path: str,
    input_paths: typing.Sequence[str],
    output_paths: typing.Sequence[str],
) -> bool:
    """Runs a build. Returns True if a stale SwarmHost had to be restarted and the build re-run.

    A graph can pass a layer through unchanged on purpose, so a second passthrough is accepted.
    """
    if not _service_processes(executable):
        start_service(executable)
    arguments = (executable, terrain_file, vars_path, cache_dir, resolution, log_path)
    run_build(*arguments)
    if not detect_passthrough(input_paths, output_paths):
        return False
    _restart_service(executable)
    run_build(*arguments)
    return True
