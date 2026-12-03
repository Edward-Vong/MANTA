"""Replay the team's synthetic telemetry samples through the policy and interval API."""

import asyncio

from controller.rotation_api import RotationInterval, serve_rotation_api
from policy.policy import PolicyManager, TelemetryCollector
from manta import report_policy


telemetry_list = [
    {
      "test_id": 1,
      "source": "synthetic",
      "collected_at": "2026-11-18T21:34:25.394486Z",
      "scenario": "healthy",
      "sample_id": 2,
      "service_id": "manta-http",
      "window_start_seconds": 20,
      "window_seconds": 10,
      "rtt_ms": 3.05,
      "rtt_p95_ms": 3.88,
      "rtt_max_ms": 4.69,
      "packets_sent": 1087,
      "packets_received": 1086,
      "packets_lost": 1,
      "packet_loss_percent": 0.09,
      "max_loss_burst_packets": 1,
      "handoff_attempts": 0,
      "handoff_failures": 0,
      "handoff_failure_percent": 0.0
    },
    {
      "test_id": 2,
      "source": "synthetic",
      "collected_at": "2026-11-18T21:34:25.395484Z",
      "scenario": "latency",
      "sample_id": 3,
      "service_id": "manta-http",
      "window_start_seconds": 30,
      "window_seconds": 10,
      "rtt_ms": 83.68,
      "rtt_p95_ms": 96.5,
      "rtt_max_ms": 105.41,
      "packets_sent": 869,
      "packets_received": 867,
      "packets_lost": 2,
      "packet_loss_percent": 0.23,
      "max_loss_burst_packets": 1,
      "handoff_attempts": 1,
      "handoff_failures": 0,
      "handoff_failure_percent": 0.0
    },
    {
      "test_id": 3,
      "source": "synthetic",
      "collected_at": "2026-11-18T21:34:25.401990Z",
      "scenario": "handoff_failure",
      "sample_id": 15,
      "service_id": "manta-http",
      "window_start_seconds": 150,
      "window_seconds": 10,
      "rtt_ms": 3.04,
      "rtt_p95_ms": 3.96,
      "rtt_max_ms": 4.71,
      "packets_sent": 980,
      "packets_received": 979,
      "packets_lost": 1,
      "packet_loss_percent": 0.1,
      "max_loss_burst_packets": 1,
      "handoff_attempts": 1,
      "handoff_failures": 1,
      "handoff_failure_percent": 100.0
    },
    {
      "test_id": 4,
      "source": "synthetic",
      "collected_at": "2026-11-18T21:34:25.399986Z",
      "scenario": "burst_loss",
      "sample_id": 13,
      "service_id": "manta-http",
      "window_start_seconds": 130,
      "window_seconds": 10,
      "rtt_ms": 2.98,
      "rtt_p95_ms": 3.82,
      "rtt_max_ms": 4.72,
      "packets_sent": 1069,
      "packets_received": 980,
      "packets_lost": 89,
      "packet_loss_percent": 8.33,
      "max_loss_burst_packets": 12,
      "handoff_attempts": 0,
      "handoff_failures": 0,
      "handoff_failure_percent": 0.0
    },
    {
      "test_id": 5,
      "source": "synthetic",
      "collected_at": "2026-11-18T21:34:25.397484Z",
      "scenario": "latency_spike",
      "sample_id": 8,
      "service_id": "manta-http",
      "window_start_seconds": 80,
      "window_seconds": 10,
      "rtt_ms": 10.56,
      "rtt_p95_ms": 69.42,
      "rtt_max_ms": 289.82,
      "packets_sent": 1033,
      "packets_received": 1030,
      "packets_lost": 3,
      "packet_loss_percent": 0.29,
      "max_loss_burst_packets": 1,
      "handoff_attempts": 0,
      "handoff_failures": 0,
      "handoff_failure_percent": 0.0
    },
    {
      "test_id": 6,
      "source": "synthetic",
      "collected_at": "2026-11-18T21:34:25.398484Z",
      "scenario": "loss",
      "sample_id": 9,
      "service_id": "manta-http",
      "window_start_seconds": 90,
      "window_seconds": 10,
      "rtt_ms": 2.96,
      "rtt_p95_ms": 3.77,
      "rtt_max_ms": 4.68,
      "packets_sent": 1040,
      "packets_received": 962,
      "packets_lost": 78,
      "packet_loss_percent": 7.5,
      "max_loss_burst_packets": 2,
      "handoff_attempts": 1,
      "handoff_failures": 0,
      "handoff_failure_percent": 0.0
    },
]

async def run_policy_demo():
    interval = RotationInterval()
    collector = TelemetryCollector(None)
    with serve_rotation_api(interval.adjust, port=0) as api:
        policy = PolicyManager(None, collector, interval.seconds, api_port=api.server_port)
        for sample in telemetry_list:
            before = interval.seconds
            observation = collector.analyze_network(sample["window_seconds"], sample)
            feedback = await policy.evaluate_observation(sample["service_id"], observation)
            if feedback["triggered"] and not feedback["result"]:
                raise SystemExit("FAIL. The controller did not accept the policy update.")
            report_policy(feedback["service_id"], feedback, before, interval.seconds)


if __name__ == "__main__":
    from manta import configure_logging

    configure_logging()
    asyncio.run(run_policy_demo())
