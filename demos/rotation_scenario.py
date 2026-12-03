"""Check each VPS backend from the demo's P4Runtime environment."""

import asyncio
from email.parser import Parser
from functools import partial
import json
from itertools import cycle
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4

from gateway.bmv2 import AsyncBmv2CoordinatorAdapter, Bmv2P4RuntimeGateway
from demos.gateway_packets import ProbeReceipt, observe_probe
from manta import log as console, report, report_policy

from controller.handoff import HandoffControl, HandoffSession, acknowledge, read_update
from controller.rotation_api import INTERVAL_PATH, RotationInterval, serve_rotation_api
from controller.rotator import (
    IdentityPool, JsonStateStore, MappingGeneration, PublicIdentity,
    RotationConfig, RotationCoordinator, RotationRequest, RotationState,
)
from policy.policy import PolicyManager, TelemetryCollector
from policy.telemetry_emulator import TelemetrySimulator, WINDOW_SECONDS


log = logging.getLogger("demos.mininet_rotation")

FAILURE_REASONS = {
    "stage_failed": "the gateway could not prepare the new route",
    "verify_failed": "the gateway could not confirm the new route was ready",
    "handoff_failed": "the client did not confirm it was ready to switch",
    "activation_failed": "the gateway could not switch traffic to the new VPS",
    "retirement_failed": "the gateway could not remove the old route",
    "rollback_failed": "the gateway could not restore the previous route",
    "journal_write_failed": "the rotator could not save its progress",
    "TimeoutError": "a rotation step took too long",
}


class HandoffProgress(logging.Handler):
    """Show each coordinator phase once, even when it journals several updates."""

    messages = {
        RotationState.STAGING: "Preparing the new gateway route",
        RotationState.NOTIFYING: "Route verified | notifying the client",
        RotationState.ACTIVATING: "Client acknowledged | activating the new route",
        RotationState.RETIRING: "New route active | retiring the old route after the overlap",
        RotationState.ROLLBACK: "Rolling back the handoff",
    }

    def __init__(self):
        super().__init__()
        self.last_phase = None

    def emit(self, record):
        state = getattr(record, "rotation_state", None)
        if state in self.messages:
            phase = (record.request_id, state)
            if phase != self.last_phase:
                self.last_phase = phase
                report(f"Handoff: {self.messages[state]}")


class MininetClient:
    """Prepare a route through the site's router and probe from the client namespace."""

    def __init__(self, pid, interface, gateway_ip, service_id, key_path):
        self.namespace = ["nsenter", "--target", str(pid), "--net", "--"]
        self.interface = interface
        self.gateway_ip = gateway_ip
        self.service_id = service_id
        self.key_path = key_path

    async def exchange(self, update):
        process = await asyncio.create_subprocess_exec(
            *self.namespace, sys.executable, "-m", "demos.rotation_scenario", "--client-handoff",
            self.service_id, self.interface, self.gateway_ip, str(self.key_path),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        )
        try:
            reply, _ = await process.communicate(json.dumps(update).encode())
        finally:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
        if process.returncode:
            raise OSError("The Mininet client could not return a handoff acknowledgment")
        return json.loads(reply)

    def probe(self, identity, backend, origin_marker, *, retired=False):
        address = f"{identity.public_ip}:{identity.public_port}"
        url = f"http://{address}/probe.txt"
        args = ["curl", "--disable", "--noproxy", "*", "--include", "--silent", "--show-error",
                "--fail", "--max-time", "3"]
        if not retired:
            args.extend(["--retry", "2", "--retry-connrefused", "--write-out", "\n%{local_port} %{http_code}"])
        result = subprocess.run(
            self.namespace + args + [url], capture_output=True, text=True, timeout=15,
        )
        if retired:
            if result.returncode == 0:
                raise RuntimeError(f"The old address {address} still answered after the switch.")
            if result.returncode != 28:
                raise RuntimeError(f"The client could not confirm that {address} timed out. "
                                   f"curl reported {result.stderr.strip()}")
            log.info("The old address %s timed out as expected.", address)
        else:
            name = backend["name"]
            if result.returncode:
                raise RuntimeError(f"The client could not reach {name} at {address}. "
                                   f"curl reported {result.stderr.strip()}")
            response, _, transfer = result.stdout.rpartition("\n")
            headers, _, body = response.partition("\n\n")
            fields = Parser().parsestr(headers.partition("\n")[2])
            if fields.get("X-Manta-VPS") != backend["marker"] or body != origin_marker:
                raise RuntimeError(f"{address} did not return the origin's probe through {name}.")
            log.info("Confirmed. The origin answered through %s at %s.", name, address)
            local_port, status = transfer.split()
            return ProbeReceipt(int(local_port), status, body)


def client_handoff(service_id, interface, gateway_ip, key_path):
    """Handle one private pipe exchange inside the client's network namespace."""
    key = Path(key_path).read_bytes()
    update = json.load(sys.stdin)
    payload = read_update(update, key, service_id, "client")
    identity = PublicIdentity(**payload["next_identity"])
    command = ["ip", "route", "replace", f"{identity.public_ip}/32", "via", gateway_ip,
               "dev", interface]
    prepared = subprocess.run(command, timeout=1, check=False).returncode == 0
    if prepared:
        log.info("The gateway has checked the new route. The client is ready to use %s:%s.",
                 identity.public_ip, identity.public_port)
    json.dump(acknowledge(update, key, ready=prepared), sys.stdout)


async def wait_for_rotation_interval(interval, probe):
    """Keep sending client requests while waiting for the current rotation interval."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    while (remaining := interval.seconds - (loop.time() - started)) > 0:
        await asyncio.gather(asyncio.to_thread(probe), asyncio.sleep(min(remaining, 1)))


async def run(run_dir, client_pid, interface, gateway_ip, public_ip, *, debug=False, continuous=False):
    run_dir = Path(run_dir)
    backends = json.loads((run_dir / "backends.json").read_text(encoding="ascii"))
    ports = json.loads((run_dir / "gateway-ports.json").read_text(encoding="ascii")) if continuous else None
    origin_marker = (run_dir / "origin" / "probe.txt").read_text(encoding="ascii")
    endpoints = [PublicIdentity(host["ip"], 80) for host in backends]
    initial = MappingGeneration("manta-http", 1, PublicIdentity(public_ip, 8080),
                                endpoints[0])
    gateway = Bmv2P4RuntimeGateway()
    adapter = AsyncBmv2CoordinatorAdapter(gateway)
    store = JsonStateStore(run_dir / "journal.json", [initial])
    key = os.urandom(32)
    with tempfile.NamedTemporaryFile(dir=run_dir, delete=False) as key_file:
        key_file.write(key)
    key_path = Path(key_file.name)
    client = MininetClient(client_pid, interface, gateway_ip, initial.service_id, key_path)
    config = RotationConfig(handoff_attempts=2, handoff_ack_timeout_ms=2000)
    session = HandoffSession(initial.service_id, "client", key, client.exchange)
    handoff = HandoffControl([session], config)
    coordinator = RotationCoordinator(IdentityPool(), adapter, handoff, store, config,
                                      service_backends={initial.service_id: endpoints})
    try:
        serving = backends[0]["name"]
        report(f"Starting {initial.service_id} on {serving}")
        if not await adapter.stage_mapping(initial):
            raise RuntimeError(f"The gateway could not prepare the first route to {serving}.")
        if not await adapter.verify_staged(initial):
            raise RuntimeError(f"The gateway could not verify the first route to {serving}.")
        if not await adapter.activate_mapping(initial, None):
            raise RuntimeError(f"The gateway could not enable the first route to {serving}.")
        await coordinator.recover()
        interval = RotationInterval()

        def check_probe(generation, identity, backend, marker, *, retired=False):
            if ports:
                return observe_probe(ports, client.probe, generation, identity, backend, marker, retired=retired)
            return client.probe(identity, backend, marker, retired=retired)

        async def check_rotations():
            current = initial
            await asyncio.to_thread(check_probe, current.generation_id, current.identity, backends[0], origin_marker)
            report(f"Ready: {backends[0]['name']} | {public_ip}:{current.identity.public_port} | "
                   f"P4 W00001-W{gateway.write_count:05d}")
            destinations = backends[1:] + backends[:1]
            source = backends[0]
            for expected in cycle(destinations) if continuous else destinations:
                previous = current
                serving = source["name"]
                name = expected["name"]
                log.info("Waiting to switch to %s (current interval: %d seconds).", name, interval.seconds)
                probe = partial(client.probe, current.identity, source, origin_marker)
                await wait_for_rotation_interval(interval, probe)
                report(f"Rotation: {serving} -> {name}", section=True)
                first_write = gateway.write_count + 1
                request = RotationRequest(uuid4().hex, initial.service_id, policy_id="interval",
                                          reason="configured_interval_elapsed")
                result = await coordinator.rotate(request)
                writes = (f"P4 W{first_write:05d}-W{gateway.write_count:05d}"
                          if gateway.write_count >= first_write else "no P4 writes")
                if result.state != RotationState.COMPLETE:
                    reason = FAILURE_REASONS.get(result.error, result.error or result.state.value)
                    raise RuntimeError(f"Rotation: {reason} ({writes})")
                report(f"Rotation: checking the new and retired addresses | {writes}")
                current = store.load().active[initial.service_id]
                if current.internal_endpoint.public_ip != expected["ip"]:
                    raise RuntimeError(f"The rotator selected {current.internal_endpoint.public_ip}. "
                                       f"This switch should have selected {name} at {expected['ip']}.")
                await asyncio.to_thread(check_probe, current.generation_id, current.identity, expected, origin_marker)
                await asyncio.to_thread(check_probe, current.generation_id, previous.identity, None, None, retired=True)
                report(f"Rotation complete: {name} serving {current.identity.public_ip}:"
                       f"{current.identity.public_port} | {previous.identity.public_ip} retired")
                source = expected

        if not continuous:
            await check_rotations()
            report(f"PASS: {len(backends)} handoffs verified | back on {serving}")
            return

        with serve_rotation_api(interval.adjust) as server:
            log.info("Rotation API listening at http://127.0.0.1:%d%s", server.server_port, INTERVAL_PATH)
            collector = TelemetryCollector(TelemetrySimulator(repeat=True))
            policy = PolicyManager(coordinator, collector, interval.seconds, api_port=server.server_port)
            rotations = asyncio.create_task(check_rotations())
            try:
                while not rotations.done():
                    before = interval.seconds
                    feedback = await policy.tick(initial.service_id, WINDOW_SECONDS, collector)
                    if feedback["triggered"] and not feedback["result"]:
                        raise RuntimeError("The controller did not accept the policy interval update.")
                    report_policy(initial.service_id, feedback, before, interval.seconds)
                    await asyncio.wait({rotations}, timeout=WINDOW_SECONDS)
                await rotations
            finally:
                rotations.cancel()
                await asyncio.gather(rotations, return_exceptions=True)
    finally:
        try:
            await coordinator.close()
        finally:
            key_path.unlink(missing_ok=True)
            gateway.close()


if __name__ == "__main__":
    debug = os.environ.get("MANTA_ROTATION_DEBUG") == "1"
    diagnostics = logging.StreamHandler()
    diagnostics.setLevel(logging.INFO if debug else logging.ERROR)
    logging.basicConfig(level=logging.INFO, handlers=[diagnostics],
                        format="%(asctime)s %(name)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    log.setLevel(logging.INFO if debug else logging.WARNING)
    console.setLevel(logging.INFO)
    console.propagate = False
    console.addHandler(logging.StreamHandler(sys.stdout))
    try:
        if sys.argv[1:2] == ["--client-handoff"]:
            client_handoff(*sys.argv[2:])
        else:
            logging.getLogger("controller.rotator").addHandler(HandoffProgress())
            continuous = sys.argv[1:2] == ["--runtime"]
            arguments = sys.argv[2:] if continuous else sys.argv[1:]
            asyncio.run(run(*arguments, debug=debug, continuous=continuous))
    except KeyboardInterrupt:
        sys.exit(130)
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
        log.error("FAIL. %s", error, exc_info=debug)
        if sys.argv[1:2] != ["--client-handoff"]:
            report(f"FAIL: {error}")
        sys.exit(1)
