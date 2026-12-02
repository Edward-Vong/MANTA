# Network

`network/` contains two separate paths:

- `topology.py`: the original three-host Mininet/OVS practice topology;
- `bmv2_topology.py`: the current routed BMv2/P4 demo topology.

The OVS path is not the MANTA data plane and remains unchanged.

## BMv2/P4 topology

`bmv2_topology.py` creates a public edge (`client`, `scanner`) and a private edge (`vps1`–`vps4`, `server`) connected through BMv2. The public BMv2 interface is `bmv2_public` on port 1; the private interface is `bmv2_internal` on port 2. P4Runtime listens on `127.0.0.1:9559`.

The topology configures namespace-local routes, firewall rules, and NAT for the HTTP prototype, then starts `simple_switch_grpc` after the Linux interfaces exist. It cleans up the process and Mininet namespaces on shutdown.

When the topology starts, it creates deterministic Linux IPIP endpoints for every VPS by default (`mipip_vps1` through `mipip_vps4`). Each endpoint uses its VPS service address as local address, `172.31.0.2` as the BMv2-facing peer, and routes the client subnet through the tunnel. `MANTA_IPIP_VPS` can restrict setup to one VPS for the legacy single-VPS case; `MANTA_IPIP_TUNNEL` preserves its legacy single-name override. `MANTA_IPIP_TUNNEL_PREFIX`, `MANTA_IPIP_REMOTE_IP`, or `MANTA_IPIP_INNER_ROUTE` configure the multi-VPS defaults. Cleanup removes every configured route and tunnel idempotently.

## Build and start

From the repository root in the Ubuntu VM:

```bash
bash network/build_p4.sh
sudo BMV2_SWITCH_BIN=/home/manta/opt/p4/bin/simple_switch_grpc \
  python3 network/bmv2_topology.py
```

The launcher expects regular files `network/build/manta_minimal.json` and `network/build/manta_minimal.p4info.txt`. `BMV2_SWITCH_BIN` is optional when the executable is on `PATH`.

For the complete rotation demo:

```bash
sudo BMV2_SWITCH_BIN=/home/manta/opt/p4/bin/simple_switch_grpc \
  python3 network/bmv2_topology.py \
  --rotation-demo "$HOME/venvs/p4runtime/bin/python"
```

For the focused packet-processing and encapsulation demo:

```bash
sudo BMV2_SWITCH_BIN=/home/manta/opt/p4/bin/simple_switch_grpc \
  python3 network/bmv2_topology.py \
  --p4-demo "$HOME/venvs/p4runtime/bin/python"
```

It writes the presentation log and packet evidence under `$HOME`, including `manta-p4-demo.log`, `manta-p4-outer-capture.txt`, and `manta-p4-return-capture.txt`. Follow the presentation log with `tail -n 0 -F "$HOME/manta-p4-demo.log"`.

## P4 artifacts and mapping installer

- `build_p4.sh` compiles `p4/manta_minimal.p4` for BMv2 v1model.
- `p4/manta_minimal.p4` parses Ethernet/IPv4/TCP, selects a generation, rewrites authorized IPv4/TCP/MAC mappings, updates TTL/checksums, supports IPv4-in-IPv4 encapsulation/return decapsulation, and drops unmatched traffic.
- `install_static_mapping.py` installs generation 1 through `Bmv2P4RuntimeGateway`.

After starting BMv2:

```bash
export PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python
"$HOME/venvs/p4runtime/bin/python" network/install_static_mapping.py
```

Restarting BMv2 clears runtime entries. Reinstall generation 1 after a fresh process.

Normal `Ctrl-C` cleanup removes BMv2, IPIP endpoints, routes, and Mininet namespaces. Use `sudo mn -c` only after abnormal termination leaves stale Mininet namespaces or interfaces.

## Encapsulation

The verified demo-level IPv4-in-IPv4 boundary is: P4 creates the outer protocol-4 header and preserves the inner IPv4/TCP packet; Linux IPIP endpoints on `vps1`–`vps4` terminate the tunnel; the VPS proxy receives ordinary inner TCP; return traffic travels back toward `172.31.0.2` and P4 removes the outer header. WireGuard, external cloud VPS deployment, production MTU handling, and production security are not implemented.
