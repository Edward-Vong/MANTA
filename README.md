# MANTA

MANTA (Moving-target Architecture for Network Threat Avoidance) rotates the public address of a protected HTTP service. In the Mininet prototype, a P4 gateway forwards traffic through one of four VPS relays to a separate origin server.

## Run in the Ubuntu VM

From the repository root, choose one command. Both launchers build the P4 pipeline and use `sudo` for the network.

| Command | What it runs |
| --- | --- |
| `python3 manta.py` | Continuous rotation with telemetry, policy, and gateway packet traces. Press Ctrl+C to stop. |
| `python3 demo.py` | Guided demo. Press Enter for each stage: fixed-interval handoffs, telemetry and policy, then the P4 gateway. |

The VM needs Mininet, `p4c`, `simple_switch_grpc`, and Python 3.10+ with the P4Runtime and gRPC bindings in `~/venvs/p4runtime`. Set `BMV2_SWITCH_BIN` or `P4RUNTIME_PYTHON` if your executables are elsewhere. The [VM setup script](network/setup-vm.sh) installs the Mininet/Ryu environment. The P4 toolchain requires separate setup.

## How a rotation works

1. **Policy** reads synthetic telemetry every ten seconds. Good conditions shorten the rotation interval by one second, down to a one-second minimum. Poor conditions extend it by one second.
2. **The rotator** stages and verifies the next mapping. Each registered client prepares the new address and acknowledges the update using its shared key. If a required acknowledgment fails, the coordinator rolls back.
3. **The gateway** activates the mapping, rewrites the destination, and encapsulates the packet in IPv4-in-IPv4 for the selected relay. Unmapped public addresses are dropped. The client verifies the origin's response through the new relay and checks that the retired address times out.

The prototype supports one TCP service. Preserving established connections across rotations, encrypting the tunnel, and deploying external VPS relays are future work.

## Inspect a run

- **Terminal:** At startup and after each runtime handoff, the gateway view shows the public and tunneled handshake, outer header bytes, return path, and client HTTP response.
- **Diagnostics:** Run `tail -F ~/manta.log` for telemetry, controller events, and BMv2 traces. The log rotates at 10 MiB and keeps three backups.
- **P4 writes:** Open the printed `~/manta-p4-writes-*.log` file in `less`. Search for a reference such as `/W00006` to see the full request and any RPC error.

## Tests and component guides

If the local `tests/` directory is present, run `python3 -m unittest discover -s tests -v`. Git excludes this directory. Live site-isolation tests require Mininet.

[Network setup and standalone demos](network/README.md) | [Gateway and P4Runtime](gateway/README.md) | [Policy and telemetry](policy/README.md)
