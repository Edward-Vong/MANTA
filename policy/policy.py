import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException

from controller.rotation_api import INTERVAL_PATH
from controller.rotator import RotationRequest

"""
This file contains both the Policy Manager and Telemetry Collector classes.

Telemetry functionality is confined in TelemetryCollector and TelemetryObservation.

------------------------------------------------------------------------------------------------

Flow:
1. Creation stage
- Make a Policy Manager and Rotation Coordinator, linked to each other
- Make a Telemetry Collector with a source that supplies network samples
  - The VM demo uses TelemetrySimulator and passes the controller's interval API port to PolicyManager
  - For testing purposes, just supply None as the service to use the built-in healthy sample

2. Run PolicyManager.tick() -> supply service ID, elapsed time for observation, and the TelemetryCollector
- The VM demo calls tick() once per ten-second telemetry window
- If the collector argument is omitted, tick() calls run_once() to track elapsed time for that service
  - When the interval expires, request_rotation() sends the scheduled request directly to the Rotation Coordinator

3. tick() calls run_with_telemetry()
- This calls TelemetryCollector.observe(), which reads one sample from the source
- TelemetryCollector.observe() calls TelemetryCollector.analyze_network(), which analyzes the telemetry
  data and returns a status and reasoning in one observation object

4. run_with_telemetry() then calls evaluate_observation() -> Automatically supplies observation from TelemetryCollector
- Checks that the observation is a TelemetryObservation
- "Good" or "Poor" requests an interval update. "No data" skips the update for that window

5. evaluate_observation() calls _trigger_rotation(), which builds a RotationRequest
- Passes:
    request_id,
    service_id,
    policy_id,
    reason
- Keeps the telemetry explanation in the local policy result

ROTATION COORDINATOR GETS INVOLVED HERE
6. _trigger_rotation() calls request_rotation(), which sends feedback to the controller's interval API
- Posts the reason as JSON to /rotation/interval on loopback
- Awaits the controller's response and stores the returned interval_seconds
  - "Good" shortens the interval by one second, down to a one-second minimum
  - "Poor" lengthens the interval by one second
  - If the update fails, PolicyManager keeps its last interval and the demo stops
- When the interval expires, the demo calls RotationCoordinator.rotate() to perform the handoff
  - The client probes the origin through the new VPS and checks that the retired address times out

"""

log = logging.getLogger(__name__)

# TELEMETRY DATA CLASS
@dataclass(frozen=True)
class TelemetryObservation:
  """Telemetry result already classified for policy evaluation.

  The collector supplies the decision and explanation. PolicyManager does not
  interpret metrics or invent thresholds in this prototype.
  """

  rotation_requested: bool
  reason: str
  elapsed: int
  explanation: list

  def __post_init__(self):
    if not isinstance(self.reason, str) or not self.reason.strip():
      log.error("Telemetry: Object error, telemetry decision (Good/Poor) is not a string")
      raise ValueError("Telemetry decision (Good/Poor) is not a string")
    elif not self.reason.strip():
      log.error("Telemetry: Object error, telemetry decision is empty")
      raise ValueError("Telemetry decision is empty")

# TELEMETRY COLLECTOR
class TelemetryCollector:
  """
  Source boundary for a telemetry collector.
  Defines analysis algorithms for interpreting network statistics and creating summaries.
  """

  # For test purposes, replace with any sample data record from /telemetry_data
  emulation_data = {
    "source": "synthetic",
    "collected_at": "2026-11-18T21:34:25.393484Z",
    "scenario": "healthy",
    "sample_id": 0,
    "service_id": "web",
    "window_start_seconds": 0,
    "window_seconds": 10,
    "rtt_ms": 3.08,
    "rtt_p95_ms": 3.83,
    "rtt_max_ms": 4.65,
    "packets_sent": 985,
    "packets_received": 983,
    "packets_lost": 2,
    "packet_loss_percent": 0.2,
    "max_loss_burst_packets": 1,
    "handoff_attempts": 1,
    "handoff_failures": 0,
    "handoff_failure_percent": 0.0
  }

  # Initialize new TelemetryCollector with connection to service with service_id
  def __init__(self, service):
      """Connect this telemetry collector to a service."""
      log.info("Telemetry collector using %s", type(service).__name__ if service else "built-in sample")
      self.service = service

  # Make an observation of the network for X seconds, then calls analysis function
  def observe(self, elapsed, service_id: str) -> TelemetryObservation:
      """Return one already-classified observation for a service."""

      stats = self.emulation_data if self.service is None else self.service.fetch_network_parameters()
      log.info("Telemetry service=%s sample=%s source=%s rtt_ms=%s loss_percent=%s handoff_failures=%s",
               service_id, stats.get("sample_id"), stats.get("source"), stats.get("rtt_ms"),
               stats.get("packet_loss_percent"), stats.get("handoff_failures"))
      return self.analyze_network(elapsed, stats)

  # Builds an observation object using network stats
  # Observation object contains both status and a list of reasons for explainability
  def analyze_network(self, elapsed, stats):
      issues_identified = []

      if not stats.get("packets_sent") and not stats.get("handoff_attempts"):
          return TelemetryObservation(False, "No data", elapsed, ["No observations in this window"])
      reason = "Good"

      latency_issue = False
      packet_issue = False
      handoff_issue = False

      for key, value in stats.items():
          if value is None:
              continue
          if key == "rtt_ms" and value > 80:
              issues_identified.append(f"Mean RTT: {value:g} ms (threshold: 80 ms)")
              latency_issue = True
          elif key == "rtt_p95_ms" and value > 60:
              issues_identified.append(f"95th percentile RTT: {value:g} ms (threshold: 60 ms)")
              latency_issue = True
          elif key == "rtt_max_ms" and value > 300:
              issues_identified.append(f"Max RTT: {value:g} ms (threshold: 300 ms)")
              latency_issue = True
          elif key == "packet_loss_percent" and value > 5.0:
              issues_identified.append(f"Packet loss: {value:g}% (threshold: 5%)")
              packet_issue = True
          elif key == "max_loss_burst_packets" and value > 5:
              issues_identified.append(f"Longest loss burst: {value:g} packets (threshold: 5 packets)")
              packet_issue = True
          elif key == "handoff_failure_percent" and value > 0.0:
              issues_identified.append(f"Failed handoffs: {value:g}% of attempts")
              handoff_issue = True

      if (latency_issue or packet_issue or handoff_issue):
          reason = "Poor"
      else:
          issues_identified.append("No alert threshold crossed")

      log.info(f"Telemetry: Analysis complete, conditions {reason}")

      if (reason == "Poor"):
         pretty_print_issues = ", ".join(issues_identified)
         log.info(f"Telemetry: Network issues are {pretty_print_issues}")
            
      return TelemetryObservation(True, reason, elapsed, issues_identified)

# POLICY MANAGER
class PolicyManager:
  """Defines rotation interval algorithms and telemetry feedback loop."""

  # Initialize new PolicyManager with connections and initial interval
  def __init__(self, rotation_coordinator, telemetry_collector, initial_interval, *, api_port=8080):
    """Initializes this policy manager with a rotation coordinator, telemetry collector, and initial interval."""
    
    self.rotation_coordinator = rotation_coordinator
    self.telemetry_collector = telemetry_collector
    self.interval = initial_interval
    self.api_port = api_port
    self._elapsed = {}
    self._in_flight = set()
    self._issued_request_ids = set()

  # Updates own rotation interval without notifying the Rotation Coordinator
  def request_interval_update(self, requested_interval):
    """Updates own policy timing without sending an interval to the coordinator."""

    log.info("Policy: Changed own rotation interval.")

    self.interval = requested_interval
    return "Interval changed"

  # Send direct command to Rotation Coordinator
  # If update successful, update own interval as well
  async def request_rotation(self, decision: RotationRequest | None):
    """Send telemetry feedback over HTTP or execute a scheduled rotation."""

    if decision is None:
      log.error("Policy: Rotation request received no RotationRequest object, no request initiated.")
      return None
    if decision.policy_id == "interval":
      log.info("Policy: Interval change request received, passing to Rotation Coordinator.")
      return await self.rotation_coordinator.rotate(decision)

    # API endpoint specified in rotation_api.py
    def post_feedback():
      connection = HTTPConnection("127.0.0.1", self.api_port, timeout=5)
      try:
        connection.request("POST", INTERVAL_PATH, json.dumps({"reason": decision.reason}),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        log.info("Policy: Posted telemetry feedback to Rotation Coordinator.")
        if response.status != 200:
          log.error("Policy: Received HTTP status error from Rotation Coordinator.")
          raise ValueError(f"Rotation API returned HTTP {response.status}")
        seconds = json.load(response)["interval_seconds"]
        if type(seconds) is not int or seconds < 1:
          log.error("Policy: Rotation Coordinator responsed with invalid interval.")
          raise ValueError("Rotation API returned an invalid interval")
        log.info(f"Policy: Received confirmation for new interval of {seconds}.")
        return seconds
      finally:
        connection.close()

    try:
      self.interval = await asyncio.to_thread(post_feedback)
      log.info("Policy: Successfully synchronized own rotation interval.")
      return True
    except (OSError, HTTPException, ValueError, KeyError, TypeError) as e:
      log.error("Rotation interval update failed: %s", e)
      return False

  # Check observation object from TelemetryCollector
  async def evaluate_observation(self, service_id, observation):
    """Turn one telemetry observation into a rotation decision."""

    if not isinstance(observation, TelemetryObservation):
      log.error("Policy: Attempted to evaluate a telemetry observation, but none was provided.")
      raise TypeError("Policy changes requires a TelemetryObservation")
    if not observation.rotation_requested:
      log.info("Policy: Skipping interval update for %s (%s)", service_id, observation.reason)
      return {
        "triggered": False,
        "service_id": service_id,
        "reason": observation.reason,
        "explanation": observation.explanation,
      }
    log.info("Policy: Received valid observation, requesting interval update.")
    return await self._trigger_rotation(service_id, observation.reason, "telemetry", observation.explanation)

  # Call TelemetryCollector to observe, analyze, and return status
  async def run_with_telemetry(self, service_id, elapsed, collector: TelemetryCollector):
    """Fetch and evaluate one observation from a TelemetryCollector."""

    observation = collector.observe(elapsed, service_id)
    log.info("Policy: Received observation object from Telemetry Collector.")
    return await self.evaluate_observation(service_id, observation)

  # Perform one full feedback loop, initiates telemetry collection, analysis, status fetch, and rotation request
  async def tick(self, service_id, elapsed, collector: TelemetryCollector | None = None):
    """Run one deterministic scheduler tick.

    With no collector, this is the interval scheduler and delegates to the
    existing ``run_once`` fallback. When a collector is supplied, its explicit
    observation is evaluated instead; no telemetry thresholds are applied by
    the scheduler.
    """

    if collector is not None:
      log.info("Policy: Initiating one feedback loop using Telemetry Collector.")
      return await self.run_with_telemetry(service_id, elapsed, collector)
    log.info("Policy: Initiating one feedback loop. No Telemetry Collector provided.")
    return await self.run_once(service_id, elapsed)

  # Reset scheduling for connected services
  def reset_schedule(self, service_id=None):
    """Reset accumulated interval state after all work for a service ends."""

    if service_id is None:
      if self._in_flight:
        log.error("Policy: WARNING, attempted full scheduling reset while rotations are active.")
        raise RuntimeError("cannot reset schedules while rotations are in flight")
      self._elapsed.clear()
      log.info("Policy: Reset scheduling.")
      return

    if service_id in self._in_flight:
      log.error(f"Policy: WARNING, attempted full scheduling reset while rotations are active for service {service_id}.")
      raise RuntimeError(f"cannot reset an in-flight schedule: {service_id}")
    log.info(f"Policy: Reset scheduling for service {service_id}.")
    self._elapsed.pop(service_id, None)

  # Unused in feedback loop, tests updates when no telemetry data is involved
  async def run_once(self, service_id, elapsed):
    """Run one testable policy tick for a service.

    ``elapsed`` is measured in the same units as the configured interval. No
    scheduler or background task is created; the caller invokes this method
    periodically. The coordinator remains responsible for creating the next
    MappingGeneration and executing its lifecycle.
    """

    if not isinstance(service_id, str) or not service_id.strip():
      log.error(f"Policy: Received empty or invalid service_id ({service_id})")
      raise ValueError("service_id must be a non-empty string")
    if elapsed < 0:
      log.error(f"Policy: Read negative elapsed time ({elapsed}), this is invalid.")
      raise ValueError("elapsed must not be negative")

    if service_id in self._in_flight:
      log.error("Policy: Rotation not updated, currently being used/rotated.")
      return {
        "triggered": False,
        "reason": "rotation_in_flight",
        "service_id": service_id,
      }

    accumulated = self._elapsed.get(service_id, 0) + elapsed
    if accumulated < self.interval:
      self._elapsed[service_id] = accumulated
      log.error("Policy: Rotation not updated, interval time has not passed.")
      return {
        "triggered": False,
        "reason": "interval_not_elapsed",
        "service_id": service_id,
        "elapsed": accumulated,
        "interval": self.interval,
      }

    self._elapsed[service_id] = 0
    log.info("Policy: Proceeding with rotation trigger, no Telemetry Collector involved.")
    return await self._trigger_rotation(service_id, "configured_interval_elapsed", "interval", ["No telemetry involved"])

  # Builds a new rotation request, hands to request_rotation function which does the actual sending
  async def _trigger_rotation(self, service_id, reason, policy_id, telemetry_explanation):
    if service_id in self._in_flight:
      log.error("Policy: Rotation trigger failed, rotation currently in progress.")
      return {"triggered": False, "service_id": service_id, "reason": "rotation_in_flight"}
    request_id = f"policy-{uuid.uuid4().hex}"
    while request_id in self._issued_request_ids:
      request_id = f"policy-{uuid.uuid4().hex}"
    self._issued_request_ids.add(request_id)
    request = RotationRequest(
      request_id=request_id,
      service_id=service_id,
      policy_id=policy_id,
      reason=reason,
    )

    self._in_flight.add(service_id)
    try:
      result = await self.request_rotation(request)
      log.info("Policy: Rotation trigger returned new rotation request as follows.")
      log.info(request)
      return {
        "triggered": True,
        "service_id": service_id,
        "request_id": request_id,
        "reason": reason,
        "explanation": telemetry_explanation,
        "result": result,
      }
    finally:
      self._in_flight.remove(service_id)
