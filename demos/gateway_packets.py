"""Observe one runtime probe at the public and private BMv2 ports."""

from contextlib import ExitStack
import logging
import socket
import struct
from typing import NamedTuple

from manta import report


log = logging.getLogger(__name__)
ETH_P_ALL = 0x0003
TCP_ACK = 0x10
IPV4 = struct.Struct("!B5xHBB2x4s4s")  # version/IHL, fragmentation, TTL, protocol, addresses
TCP = struct.Struct("!HHIIxB6x")         # ports, sequence, acknowledgment, flags


class ProbeReceipt(NamedTuple):
    local_port: int
    http_status: str
    body: str


class Segment(NamedTuple):
    src: tuple
    dst: tuple
    seq: int
    ack: int | None  # None for the opening SYN.
    ttl: int
    outer: bytes

    def belongs_to(self, syn):
        if self.ack is None:
            return self.src == syn.src and self.seq == syn.seq
        return self.dst == syn.src and self.ack == (syn.seq + 1) % 2**32

    def summary(self):
        route = f"{self.src[0]}:{self.src[1]} -> {self.dst[0]}:{self.dst[1]}"
        if self.outer:
            src = socket.inet_ntoa(self.outer[12:16])
            dst = socket.inet_ntoa(self.outer[16:20])
            return f"IPIP(4) {src} -> {dst} | inner TCP {route}  TTL {self.ttl}"
        if self.ack is None:
            return f"TCP SYN {route}  TTL {self.ttl}"
        return f"TCP SYN-ACK {route}"


def decode_syn(frame):
    """Read only the fixed IPv4 headers and TCP handshake fields used in the VM."""
    if frame[12:14] != b"\x08\x00":
        return None
    payload = frame[14:]
    outer = b""
    while len(payload) >= IPV4.size:
        version, fragments, ttl, protocol, src, dst = IPV4.unpack_from(payload)
        if version != 0x45 or fragments & 0x3fff:
            return None
        header, payload = payload[:IPV4.size], payload[IPV4.size:]
        if protocol == 4 and not outer:
            outer = header
            continue
        if protocol != 6 or len(payload) < TCP.size:
            return None
        sport, dport, seq, ack, flags = TCP.unpack_from(payload)
        if (flags & 0x07) == 0x02:  # SYN set, FIN and RST clear
            return Segment((socket.inet_ntoa(src), sport), (socket.inet_ntoa(dst), dport),
                           seq, ack if flags & TCP_ACK else None, ttl, outer)
        return None
    return None


def handshakes(port):
    for _ in range(256):
        try:
            packet = decode_syn(port.recv(128))
        except BlockingIOError:
            break
        if packet:
            yield packet


def describe(public, private, generation, identity, client_ip, backend, receipt):
    endpoint = (identity.public_ip, identity.public_port)
    public = [p for p in public if not p.outer]
    syn = next((p for p in public if p.ack is None and p.dst == endpoint and p.src[0] == client_ip
                and (receipt is None or p.src[1] == receipt.local_port)), None)
    tunnel = [p for p in private if syn and p.outer and p.belongs_to(syn)]
    lines = [f"Gateway: generation {generation}"]

    def show(label, packet, kind):
        detail = packet.summary() if packet else f"matching {kind} not captured"
        if packet and packet.outer:
            log.info("%s outer IPv4 header (hex): %s", label, packet.outer.hex(" "))
        lines.append(f"{label:<13}{detail}")

    show("Public in", syn, "SYN")
    if receipt is None:
        lines.append(f"P4 rule      public_identity_forward({generation}, {endpoint[0]}, {endpoint[1]})"
                     " | unmapped -> drop before encapsulation")
        if syn:
            observed = any(p.ack is None for p in tunnel)
            lines.append("Private out  unexpected matching IPIP SYN observed" if observed else
                         "Private out  no matching IPIP SYN observed")
        return lines + ["Client       retired-address probe timed out"]

    relay = (backend["ip"], 80)
    forward = next((p for p in tunnel if p.ack is None and p.dst == relay), None)
    returned = next((p for p in tunnel if p.ack is not None and p.src == relay), None)
    reply = next((p for p in public if syn and p.ack is not None and p.src == endpoint and p.belongs_to(syn)
                  and (not returned or p.seq == returned.seq)), None)
    show("Private out", forward, "IPIP packet")
    if forward:
        lines.append(f"Outer bytes  {forward.outer.hex(' ')}")
    show("Private in", returned, "IPIP packet")
    show("Public out", reply, "SYN-ACK")
    lines.append(f"Client       HTTP {receipt.http_status} via {backend['name']} | /probe.txt = {receipt.body}")
    return lines


def observe_probe(ports, probe, generation, identity, backend, origin_marker, *, retired=False):
    """Capture only during an existing client check. Keep forwarding checks independent of capture."""
    with ExitStack() as stack:
        sockets = []
        try:
            for interface in (ports["public"], ports["private"]):
                port = stack.enter_context(socket.socket(socket.AF_PACKET, socket.SOCK_RAW, 0))
                port.bind((interface, ETH_P_ALL))
                port.setblocking(False)
                sockets.append(port)
        except OSError as error:
            report(f"Gateway capture unavailable: {error}")
            return probe(identity, backend, origin_marker, retired=retired)

        receipt = probe(identity, backend, origin_marker, retired=retired)
        try:
            public, private = (list(handshakes(port)) for port in sockets)
        except OSError as error:
            report(f"Gateway capture unavailable: {error}")
            return receipt
        lines = describe(public, private, generation, identity, ports["client_ip"], backend, receipt)
        report("\n          ".join(lines), section=True)
        return receipt
