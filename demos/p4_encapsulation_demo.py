"""Concise BMv2/P4 packet-processing and encapsulation demonstration."""

import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
PUBLIC_IDENTITY = "10.0.0.100"
PUBLIC_PORT = "8080"
SELECTED_VPS = "vps1"


class Reporter:
    def __init__(self, log_path):
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text("", encoding="utf-8")

    def write(self, message=""):
        print(message, flush=True)
        with self.log_path.open("a", encoding="utf-8") as stream:
            stream.write(message + "\n")
            stream.flush()

    def phase(self, number, title, passed, details=()):
        status = "PASS" if passed else "FAIL"
        self.write(f"[{number}/6] {title} | {status}")
        for detail in details:
            self.write(f"     {detail}")


def _default_p4runtime_python():
    configured = os.environ.get("P4RUNTIME_PYTHON")
    if configured:
        return configured
    candidates = [
        Path.home() / "venvs" / "p4runtime" / "bin" / "python",
        Path("/home/manta/venvs/p4runtime/bin/python"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def _run_node(node, args, timeout=10):
    process = node.popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        output, error = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.terminate()
        output, error = process.communicate()
        return 124, output.decode(errors="replace"), error.decode(errors="replace")
    return process.returncode, output.decode(errors="replace"), error.decode(errors="replace")


def _start_capture(node, path, capture_filter):
    handle = Path(path).open("w", encoding="utf-8")
    try:
        process = node.popen(
            [
                "tcpdump", "-n", "-vv", "-l", "-c", "1",
                "-i", node.defaultIntf().name, *capture_filter,
            ],
            stdout=handle,
            stderr=subprocess.STDOUT,
        )
    except Exception:
        handle.close()
        raise
    time.sleep(0.2)
    return process, handle


def _finish_capture(process, handle):
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.terminate()
        process.wait(timeout=3)
    finally:
        handle.close()


def _capture_summary(path):
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    outer_pattern = re.compile(
        r"(?:^|\s)(?:IP\s+)?(?P<outer_src>\d+(?:\.\d+){3}) > "
        r"(?P<outer_dst>\d+(?:\.\d+){3}):"
    )
    inner_pattern = re.compile(
        r"(?:^|\s)(?:IP\s+)?(?P<inner_src>\d+(?:\.\d+){3})\.(?P<src_port>\d+) >\s+"
        r"(?P<inner_dst>\d+(?:\.\d+){3})\.(?P<dst_port>\d+)"
    )
    ipip_pattern = re.compile(r"\bIPIP\s*\(4\)|\bproto\s+IPIP\b")

    outer = outer_pattern.search(text)
    if not outer or not ipip_pattern.search(text):
        return None
    inner = inner_pattern.search(text, outer.end())
    if not inner:
        return None

    result = {**outer.groupdict(), **inner.groupdict()}
    result["line"] = text[outer.start():].splitlines()[0]
    return result


def _curl(node, url):
    return _run_node(
        node,
        [
            "curl", "--disable", "--noproxy", "*", "--silent", "--show-error",
            "--connect-timeout", "3", "--max-time", "8",
            "-o", "/dev/null", "-w", "%{http_code}", url,
        ],
        timeout=12,
    )


def _install_generation(p4runtime_python, evidence_path):
    environment = {
        **os.environ,
        "PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION": "python",
    }
    result = subprocess.run(
        [p4runtime_python, "-u", "network/install_static_mapping.py"],
        cwd=REPOSITORY_ROOT,
        env=environment,
        capture_output=True,
        text=True,
    )
    Path(evidence_path).write_text(
        result.stdout + "\n" + result.stderr, encoding="utf-8"
    )
    if result.stdout:
        print(result.stdout, end="", flush=True)
    return result.returncode == 0


def run_p4_encapsulation_demo(
    net,
    p4runtime_python=None,
    *,
    log_path=None,
    outer_capture_path=None,
    return_capture_path=None,
    vps_log_path=None,
    pause=False,
):
    """Run the six-phase P4 presentation against an existing Mininet network."""

    p4runtime_python = p4runtime_python or _default_p4runtime_python()
    home = Path.home()
    reporter = Reporter(log_path or home / "manta-p4-demo.log")
    outer_capture_path = Path(outer_capture_path or home / "manta-p4-outer-capture.txt")
    return_capture_path = Path(return_capture_path or home / "manta-p4-return-capture.txt")
    vps_log_path = Path(vps_log_path or home / "manta-p4-vps.log")
    evidence_mapping = home / "manta-p4-mapping-install.txt"

    reporter.write("=" * 40)
    reporter.write("MANTA P4 DATA-PLANE DEMO")
    reporter.write("=" * 40)
    client = net["client"]
    vps = net[SELECTED_VPS]
    server = net["server"]
    services = []
    handles = []

    try:
        reporter.phase(
            1,
            "Original inner packet",
            client is not None and server is not None,
            ["Ethernet -> IPv4 -> TCP -> HTTP"],
        )

        mapping_ok = _install_generation(p4runtime_python, evidence_mapping)
        reporter.phase(
            2,
            "P4 mapping and rewriting",
            mapping_ok,
            [f"Identity: {PUBLIC_IDENTITY}:{PUBLIC_PORT}",
             f"Backend: {SELECTED_VPS} ({vps.IP()}:80)"],
        )
        if not mapping_ok:
            return False

        vps_log = vps_log_path.open("a", encoding="utf-8")
        handles.append(vps_log)
        origin = server.popen(
            [sys.executable, "-u", "-m", "http.server", "80", "--bind", server.IP()],
            stdout=vps_log, stderr=vps_log, cwd=str(REPOSITORY_ROOT),
        )
        proxy = vps.popen(
            [sys.executable, "-u", "-m", "demos.vps_proxy",
             vps.IP(), "192.0.2.80", "p4-demo-vps1"],
            stdout=vps_log, stderr=vps_log, cwd=str(REPOSITORY_ROOT),
        )
        services.extend([proxy, origin])
        time.sleep(0.5)

        capture_process, capture_handle = _start_capture(
            vps,
            outer_capture_path,
            ["src", "host", "172.31.0.2", "and", "dst", "host", "10.0.1.2",
             "and", "ip", "proto", "4"],
        )
        return_process, return_handle = _start_capture(
            vps,
            return_capture_path,
            ["src", "host", "10.0.1.2", "and", "dst", "host", "172.31.0.2",
             "and", "ip", "proto", "4"],
        )
        status, stdout, stderr = _curl(
            client, f"http://{PUBLIC_IDENTITY}:{PUBLIC_PORT}/"
        )
        _finish_capture(capture_process, capture_handle)
        _finish_capture(return_process, return_handle)
        outer = _capture_summary(outer_capture_path)
        encapsulation_ok = outer is not None
        outer_details = []
        if outer:
            outer_details = [
                "Outer protocol: 4",
                f"Outer: {outer['outer_src']} -> {outer['outer_dst']}",
                f"Inner: {outer['inner_src']} -> {outer['inner_dst']}",
                f"TCP: {outer['src_port']} -> {outer['dst_port']}",
            ]
        reporter.phase(3, "IPv4-in-IPv4 encapsulation", encapsulation_ok, outer_details)

        http_ok = status == 0 and stdout.strip() == "200" and proxy.poll() is None
        reporter.phase(
            4, "VPS decapsulation and proxy", http_ok,
            [f"HTTP response: {stdout.strip() or 'unavailable'}",
             "Linux removes the outer IPv4 header before proxy delivery"],
        )

        returned = _capture_summary(return_capture_path)
        return_ok = status == 0 and stdout.strip() == "200" and returned is not None
        return_details = []
        if returned:
            return_details = [
                f"Outer: {returned['outer_src']} -> {returned['outer_dst']}",
                f"Inner: {returned['inner_src']} -> {returned['inner_dst']}",
            ]
        reporter.phase(5, "Return path", return_ok, return_details)

        before = vps_log_path.read_text(encoding="utf-8", errors="replace")
        unmapped_status, unmapped_stdout, _ = _curl(
            client, "http://10.0.0.101:8080/"
        )
        time.sleep(0.2)
        after = vps_log_path.read_text(encoding="utf-8", errors="replace")
        before_requests = before.count('"GET ')
        after_requests = after.count('"GET ')
        unmapped_ok = unmapped_status == 28 and after_requests == before_requests
        client_result = "timeout" if unmapped_status == 28 else f"curl exit {unmapped_status}"
        reporter.phase(
            6, "Unmapped identity drop", unmapped_ok,
            ["Public lookup: active generation + destination IP + TCP port",
             "Default on miss: drop before IPIP encapsulation",
             f"Client: {client_result} | new HTTP log entries: {after_requests - before_requests}"],
        )
        complete = all([encapsulation_ok, http_ok, return_ok, unmapped_ok])
        reporter.write("=" * 40)
        reporter.write("P4 DEMO COMPLETE" if complete else "P4 DEMO FAILED")
        reporter.write("=" * 40)
        if pause:
            input("Press Enter to return to the shared demo...")
        return complete
    finally:
        for process in services:
            if process.poll() is None:
                process.terminate()
        for process in services:
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
        for handle in handles:
            handle.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--p4runtime-python", default=_default_p4runtime_python())
    parser.add_argument("--pause", action="store_true")
    parser.add_argument("--log", default=str(Path.home() / "manta-p4-demo.log"))
    args = parser.parse_args()
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        parser.exit(1, "Run this command with sudo inside the Linux VM.\n")

    from mininet.log import setLogLevel
    from network.bmv2_topology import build_network, start_network, stop_network

    setLogLevel("warning")
    net = build_network()
    bmv2_process = None
    try:
        bmv2_process = start_network(net)
        success = run_p4_encapsulation_demo(
            net, args.p4runtime_python, log_path=args.log, pause=args.pause
        )
        if not success:
            return 1
        return 0
    finally:
        stop_network(net, bmv2_process)


if __name__ == "__main__":
    raise SystemExit(main())
