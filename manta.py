"""Run MANTA continuously in the configured Mininet VM."""

import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
from datetime import datetime
from threading import Thread
import shutil
import signal
import subprocess
import sys


ROOT = Path(__file__).resolve().parent
log = logging.getLogger("manta")


def configure_logging():
    """Keep one writer outside sudo for the terminal and the user's runtime log."""
    path = Path.home() / "manta.log"
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.INFO)
    console.addFilter(lambda record: record.name == "manta" or record.levelno >= logging.WARNING)
    logging.basicConfig(level=logging.DEBUG, format="%(message)s", force=True, handlers=[
        console, RotatingFileHandler(path, maxBytes=10 * 1024 * 1024, backupCount=3, encoding="utf-8"),
    ])
    log.info("MANTA log: %s", path)


def report(message, *, section=False):
    log.info("%s%s  %s", "\n" if section else "", datetime.now().strftime("%H:%M:%S"), message)


def report_policy(label, feedback, before, after):
    reasons = ", ".join(feedback.get("explanation", ()))
    interval = f"{before}s -> {after}s" if before != after else f"{after}s (unchanged)"
    message = f"Policy: {label} | {feedback['reason']} | interval: {interval}"
    report(f"{message}\n          {reasons}" if reasons else message, section=True)


def run_logged(command, *, diagnostics=False):
    """Mirror stdout. For rotations, keep the worker's diagnostic stderr in the home log."""
    stderr = subprocess.PIPE if diagnostics else subprocess.STDOUT
    with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=stderr,
                          text=True, encoding="utf-8", errors="replace") as child:
        def save_diagnostics():
            for line in child.stderr:
                log.debug("%s", line.rstrip("\r\n"))

        if diagnostics:
            reader = Thread(target=save_diagnostics)
            reader.start()
        # The foreground child receives Ctrl+C too. Keep draining while Mininet cleans up.
        while True:
            try:
                for line in child.stdout:
                    log.info("%s", line.rstrip("\r\n"))
                status = child.wait()
                if diagnostics:
                    reader.join()
                break
            except KeyboardInterrupt:
                log.info("Stopping MANTA...")
                child.send_signal(signal.SIGINT)
        if status:
            if status not in (-signal.SIGINT, 130):
                log.error("Command exited with status %s. Details in ~/manta.log.", status)
            raise SystemExit(status if status > 0 else 128 - status)


def prepare_network():
    """Build the pipeline as the VM user and resolve paths before invoking sudo."""
    switch = (os.environ.get("BMV2_SWITCH_BIN") or shutil.which("simple_switch_grpc")
              or str(Path.home() / "opt/p4/bin/simple_switch_grpc"))
    runtime = os.environ.get("P4RUNTIME_PYTHON") or str(Path.home() / "venvs/p4runtime/bin/python")
    switch_path = shutil.which(switch)
    runtime_path = shutil.which(runtime)
    if not switch_path or not runtime_path:
        log.error("Missing VM executable: %s", switch if not switch_path else runtime)
        raise SystemExit(1)
    run_logged(["bash", "network/build_p4.sh"])
    return ["sudo", f"BMV2_SWITCH_BIN={switch_path}", "python3", "-u", "-m"], runtime_path


def main():
    configure_logging()
    log.info("Starting the rotator, telemetry policy, and P4 gateway. Press Ctrl+C to stop.")
    launcher, runtime = prepare_network()
    run_logged([*launcher, "demos.mininet_rotation", "--runtime", runtime], diagnostics=True)


if __name__ == "__main__":
    try:
        main()
    except OSError as error:
        sys.exit(str(error))
