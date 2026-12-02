# Gateway

`gateway/` owns the control-plane boundary between the Rotation Coordinator and the BMv2/P4Runtime data plane.

## Main files

- `models.py`: `PublicIdentity`, `InternalEndpoint`, `MappingGeneration`, lifecycle states, and `GatewayResult`.
- `interface.py`: synchronous `GatewayRuleInterface`.
- `fake.py`: deterministic in-memory lifecycle double and failure injection.
- `bmv2.py`: `Bmv2P4RuntimeGateway` and `AsyncBmv2CoordinatorAdapter`.

## Interfaces

The synchronous contract is:

```text
stage_mapping(generation)
verify_staged(service_id, generation_id)
activate_mapping(service_id, new_generation_id, previous_generation_id)
retire_generation(service_id, generation_id)
rollback_to(service_id, generation_id)
```

`Bmv2P4RuntimeGateway` also exposes `apply_mapping()` for the standalone installer. It normalizes canonical gateway generations and the current coordinator generation shape at one boundary and currently rejects non-TCP mappings.

The coordinator uses `AsyncBmv2CoordinatorAdapter`, which runs synchronous gateway calls in worker threads and exposes generation-object operations for staging, verification, activation, retirement, rollback, and active-generation lookup.

## BMv2 behavior

The gateway connects to `127.0.0.1:9559`, performs master arbitration, loads the generated P4Info/JSON, discovers IDs dynamically, and writes generation-aware forward/reverse entries.

Activation updates `IngressImpl.active_generation_selector` for ingress ports 1 and 2. The gateway chooses MODIFY or INSERT by reading the exact selector key and updates local active state only after both writes succeed. BMv2 register operations are not used. Staging does not change selector state; verification reads back both mapping entries. Retirement removes mapping entries and refuses the active generation. Rollback is limited to safe pre-commit cleanup/restoration.

Each mapping generation also programs `IngressImpl.encapsulation_selector`. The gateway discovers its generation match field and `set_encapsulation` parameters from P4Info and selects the outer destination from the generation backend: `10.0.1.2`, `10.0.2.2`, `10.0.3.2`, or `10.0.4.2` for the demo VPSes. This is generation-aware demo routing, not a production cloud endpoint registry.

## Runtime

Build/start using [network/README.md](../network/README.md), then install generation 1:

```bash
export PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python
"$HOME/venvs/p4runtime/bin/python" network/install_static_mapping.py
```

The full HTTP rotation is documented in the root README and uses the real coordinator, handoff, policy, and BMv2 adapter.

## Limitations

- TCP-only and one protected service/selector state;
- no established-flow overlap preservation;
- no production data-plane authentication or encryption;
- no production MTU/PMTU handling or high-availability failover;
- IPv4-in-IPv4 selector programming is implemented for the Mininet/BMv2 demo; WireGuard, external cloud VPS deployment, production MTU/PMTU handling, and production security remain future work.
