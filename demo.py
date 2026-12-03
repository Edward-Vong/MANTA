"""Walk through the MANTA demos in the configured Ubuntu VM."""

import asyncio
import sys

from demos.policy_telemetry_demo import run_policy_demo
from manta import configure_logging, log, prepare_network, run_logged


def stage(title):
    log.info("\n%s", title)
    if sys.stdin.isatty():
        input("Press Enter to run this demo. ")


def main():
    configure_logging()
    log.info("MANTA demo")
    stage("[1/3] Rotator and client handoff across the VPS hosts")
    launcher, runtime = prepare_network()
    options = ["--p4runtime-python", runtime]
    run_logged([*launcher, "demos.mininet_rotation", "--debug", *options], diagnostics=True)

    stage("[2/3] Telemetry and policy feedback")
    asyncio.run(run_policy_demo())

    stage("[3/3] P4-programmed gateway, encapsulation, and return traffic")
    run_logged([*launcher, "demos.p4_encapsulation_demo", *options])
    log.info("PASS. All three MANTA demos completed.")


if __name__ == "__main__":
    try:
        main()
    except OSError as error:
        sys.exit(str(error))
