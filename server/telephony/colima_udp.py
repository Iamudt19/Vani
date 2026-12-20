"""Forward local SIP/RTP datagrams over Colima's existing SSH connection.

Colima forwards TCP ports, but its default VM does not expose UDP on the Mac.
This relay binds only the configured Mac interface. The VM side can send only
to Asterisk's fixed local SIP/RTP ports, with bounded flow count and buffers.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import os
from pathlib import Path
import signal
import struct
import sys
import time

PORTS = {5060, *range(10000, 10020)}
MAGIC = b"VANIUDP1"
HEADER = struct.Struct("!IHH")  # flow ID, destination port (0 for replies), size


def encode(flow: int, port: int, data: bytes) -> bytes:
    if len(data) > 65507 or port not in PORTS | {0}:
        raise ValueError("Invalid SIP/RTP relay frame")
    return HEADER.pack(flow, port, len(data)) + data


async def read_frame(reader):
    flow, port, size = HEADER.unpack(await reader.readexactly(HEADER.size))
    if size > 65507 or port not in PORTS | {0}:
        raise ValueError("Invalid SIP/RTP relay header")
    return flow, port, await reader.readexactly(size)


class Datagram(asyncio.DatagramProtocol):
    def __init__(self, receive):
        self.receive = receive

    def datagram_received(self, data, address):
        self.receive(data, address)


async def server():
    """Runs in the VM; stdin/stdout carry binary frames over SSH."""
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer)
    output = sys.stdout.buffer
    flows = {}

    def send(flow, data):
        output.write(encode(flow, 0, data))
        output.flush()

    output.write(MAGIC)
    output.flush()
    try:
        while True:
            flow, port, data = await read_frame(reader)
            if port == 0:
                raise ValueError("Client frames require a SIP/RTP destination")
            now = time.monotonic()
            for old, (transport, _, seen) in tuple(flows.items()):
                if now - seen > 120:
                    transport.close()
                    del flows[old]
            if flow not in flows:
                if len(flows) >= 128:
                    continue
                transport, _ = await loop.create_datagram_endpoint(
                    lambda key=flow: Datagram(lambda reply, _: send(key, reply)),
                    remote_addr=("127.0.0.1", port))
                flows[flow] = (transport, port, now)
            transport, original_port, _ = flows[flow]
            if original_port != port:
                raise ValueError("Relay flow cannot change destination")
            flows[flow] = (transport, port, now)
            transport.sendto(data)
    except asyncio.IncompleteReadError:
        pass
    finally:
        for transport, _, _ in flows.values():
            transport.close()


async def client(address: str, colima: str, profile: str, ready: Path):
    loop = asyncio.get_running_loop()
    # Send this small, credential-free module over SSH. No VM package install
    # or reliance on shared host paths (which can contain spaces) is needed.
    source = base64.b64encode(Path(__file__).read_bytes()).decode()
    remote = f'exec(__import__("base64").b64decode("{source}"))'
    process = await asyncio.create_subprocess_exec(
        colima, "--profile", profile, "ssh", "--", "python3", "-u", "-c", remote, "server",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    transports = []
    flows, routes = {}, {}
    stopped = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stopped.set)

    def forward(transport, port, data, peer):
        if len(data) > 65507 or process.stdin.transport.get_write_buffer_size() > 262144:
            return
        key = (port, peer)
        now = time.monotonic()
        for old, old_flow in tuple(flows.items()):
            if now - routes[old_flow][2] > 120:
                routes.pop(old_flow)
                flows.pop(old)
        if key not in flows:
            if len(flows) >= 128:
                return
            flow = next_id[0]
            next_id[0] += 1
            flows[key] = flow
        flow = flows[key]
        routes[flow] = (transport, peer, now)
        process.stdin.write(encode(flow, port, data))

    async def replies():
        while True:
            flow, port, data = await read_frame(process.stdout)
            if port != 0:
                raise ValueError("Server frames must be replies")
            if flow in routes:
                transport, peer, _ = routes[flow]
                transport.sendto(data, peer)

    next_id = [1]
    tasks = []
    try:
        magic = await asyncio.wait_for(process.stdout.readexactly(len(MAGIC)), timeout=20)
        if magic != MAGIC:
            raise ValueError("Colima SSH binary relay handshake failed")
        for port in sorted(PORTS):
            holder = []
            transport, _ = await loop.create_datagram_endpoint(
                lambda p=port, h=holder: Datagram(lambda data, peer: forward(h[0], p, data, peer)),
                local_addr=(address, port))
            holder.append(transport)
            transports.append(transport)
        ready.write_text(str(os.getpid()))
        ready.chmod(0o600)
        print("Colima SIP/RTP relay ready on " + address, flush=True)
        tasks = [asyncio.create_task(replies()), asyncio.create_task(stopped.wait())]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        ready.unlink(missing_ok=True)
        for transport in transports:
            transport.close()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        process.stdin.close()
        try:
            await process.stdin.wait_closed()
        except (ConnectionError, BrokenPipeError):
            pass
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=3)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("server", "client"))
    parser.add_argument("--address")
    parser.add_argument("--colima", default="colima")
    parser.add_argument("--profile", default="default")
    parser.add_argument("--ready", type=Path)
    args = parser.parse_args()
    if args.mode == "client" and (not args.address or not args.ready):
        parser.error("Client requires --address and --ready")
    try:
        asyncio.run(server() if args.mode == "server" else
                    client(args.address, args.colima, args.profile, args.ready))
    except (KeyboardInterrupt, asyncio.IncompleteReadError, BrokenPipeError):
        pass


if __name__ == "__main__":
    main()
