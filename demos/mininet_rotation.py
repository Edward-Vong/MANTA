"""Launch the rotation demo from the repository root inside the Linux VM."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4


def run_rotation_demo(net, p4runtime_python, *, debug=False, continuous=False):
    """Serve the probe at the origin and verify the forwarding VPS after each handoff."""
    from network.bmv2_topology import (
        CLIENT_ROUTER_IP, INTERNAL_GATEWAY_INTF, ORIGIN_SERVICE_IP, PUBLIC_GATEWAY_INTF,
        PUBLIC_IDENTITY_IP, VPS_HOSTS,
    )

    client = net["client"]
    with tempfile.TemporaryDirectory() as run_dir, ExitStack() as services:
        origin = net["server"]
        web_root = Path(run_dir, "origin")
        web_root.mkdir()
        (web_root / "probe.txt").write_text(uuid4().hex, encoding="ascii")
        origin_service = origin.popen(
            [sys.executable, "-m", "http.server", "80", "--bind", origin.IP(),
             "--directory", str(web_root)], stdout=subprocess.DEVNULL, stderr=None if debug else subprocess.DEVNULL,
        )
        services.callback(origin_service.wait)
        services.callback(origin_service.terminate)
        backends = []
        for name, _, _ in VPS_HOSTS:
            host = net[name]
            marker = uuid4().hex
            service = host.popen(
                [sys.executable, "-m", "demos.vps_proxy", host.IP(), ORIGIN_SERVICE_IP, marker],
                cwd=str(Path(__file__).resolve().parents[1]), stdout=subprocess.DEVNULL,
                stderr=None if debug else subprocess.DEVNULL,
            )
            services.callback(service.wait)
            services.callback(service.terminate)
            backends.append(dict(name=name, ip=host.IP(), marker=marker))
        Path(run_dir, "backends.json").write_text(json.dumps(backends), encoding="ascii")
        command = [p4runtime_python, "-u", "-m", "demos.rotation_scenario"]
        if continuous:
            command.append("--runtime")
            ports = {"public": PUBLIC_GATEWAY_INTF, "private": INTERNAL_GATEWAY_INTF, "client_ip": client.IP()}
            Path(run_dir, "gateway-ports.json").write_text(json.dumps(ports), encoding="ascii")
        result = subprocess.run(
            [*command, run_dir, str(client.pid), client.defaultIntf().name, CLIENT_ROUTER_IP, PUBLIC_IDENTITY_IP],
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, "PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION": "python",
                 "MANTA_ROTATION_DEBUG": "1" if debug else "0"},
            timeout=None if continuous else 120,
        )
        if result.returncode:
            raise SystemExit(result.returncode if result.returncode > 0 else 128 - result.returncode)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--p4runtime-python", metavar="PYTHON", help="P4Runtime environment's Python")
    mode.add_argument("--runtime", metavar="PYTHON", help="run continuously using this P4Runtime Python")
    mode.add_argument("--interactive", action="store_true", help="open the Mininet CLI")
    parser.add_argument("--debug", action="store_true", help="show coordinator and P4Runtime details")
    args = parser.parse_args()
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        parser.exit(1, "Run this command with sudo inside the Linux VM.\n")

    from mininet.log import setLogLevel
    from network.bmv2_topology import run_network, running_network

    setLogLevel("info")
    if args.runtime:
        with running_network(switch_console=True) as net:
            run_rotation_demo(net, args.runtime, debug=True, continuous=True)
    else:
        run_network(args.p4runtime_python, debug=args.debug)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
