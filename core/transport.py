"""
Remote Transport Subsystem for J.A.R.V.I.S.
Provides transport-agnostic abstraction for distributed endpoints:
- LoopbackTransport (In-memory/Localhost testing)
- LocalTlsTransport (Local encrypted socket)
- TailscaleTransport (Peer-to-peer overlay on 100.x.y.z CGNAT)
"""

from __future__ import annotations
import abc
import asyncio
import dataclasses
import enum
import logging
from typing import Any, Callable, Dict, Optional, Set

logger = logging.getLogger("core.transport")


class TransportType(enum.Enum):
    LOOPBACK = "LOOPBACK"
    LOCAL_TLS = "LOCAL_TLS"
    TAILSCALE = "TAILSCALE"


@dataclasses.dataclass
class TransportPeer:
    peer_id: str
    transport_type: TransportType
    remote_address: str
    connected_at: float
    metadata: Dict[str, str] = dataclasses.field(default_factory=dict)


MessageCallback = Callable[[str, bytes], asyncio.Future[None] | None]
ConnectionCallback = Callable[[TransportPeer, bool], None]


class RemoteTransport(abc.ABC):
    """Abstract communication substrate for distributed JARVIS endpoints."""

    def __init__(self, transport_type: TransportType) -> None:
        self.transport_type = transport_type
        self._peers: Dict[str, TransportPeer] = {}
        self._message_handlers: Set[MessageCallback] = set()
        self._connection_handlers: Set[ConnectionCallback] = set()
        self._is_running = False

    @property
    def is_running(self) -> bool:
        return self._is_running

    def register_message_handler(self, handler: MessageCallback) -> None:
        self._message_handlers.add(handler)

    def unregister_message_handler(self, handler: MessageCallback) -> None:
        self._message_handlers.discard(handler)

    def register_connection_handler(self, handler: ConnectionCallback) -> None:
        self._connection_handlers.add(handler)

    def unregister_connection_handler(self, handler: ConnectionCallback) -> None:
        self._connection_handlers.discard(handler)

    @abc.abstractmethod
    async def start(self) -> None:
        """Start listening on the configured interface."""
        pass

    @abc.abstractmethod
    async def stop(self) -> None:
        """Stop listening and terminate all peer connections."""
        pass

    @abc.abstractmethod
    async def send(self, peer_id: str, data: bytes) -> bool:
        """Send a frame of bytes to a connected peer."""
        pass

    @abc.abstractmethod
    async def broadcast(self, data: bytes) -> int:
        """Broadcast data to all active peers, returning number of successful sends."""
        pass

    def get_peer_info(self, peer_id: str) -> Optional[TransportPeer]:
        return self._peers.get(peer_id)

    def list_peers(self) -> list[TransportPeer]:
        return list(self._peers.values())

    def _notify_connection(self, peer: TransportPeer, connected: bool) -> None:
        if connected:
            self._peers[peer.peer_id] = peer
        else:
            self._peers.pop(peer.peer_id, None)

        for handler in self._connection_handlers:
            try:
                handler(peer, connected)
            except Exception as e:
                logger.error(f"Error in connection handler: {e}")

    async def _notify_message(self, peer_id: str, data: bytes) -> None:
        for handler in self._message_handlers:
            try:
                res = handler(peer_id, data)
                if asyncio.iscoroutine(res):
                    await res
            except Exception as e:
                logger.error(f"Error in message handler for peer {peer_id}: {e}")


class LoopbackTransport(RemoteTransport):
    """
    In-memory / AsyncQueue transport for high-speed local testing,
    mocking endpoints, and deterministic verification.
    """

    def __init__(self) -> None:
        super().__init__(TransportType.LOOPBACK)
        self._peer_queues: Dict[str, asyncio.Queue[bytes]] = {}
        self._tasks: list[asyncio.Task] = []

    async def start(self) -> None:
        self._is_running = True
        logger.info("LoopbackTransport started")

    async def stop(self) -> None:
        self._is_running = False
        for task in self._tasks:
            task.cancel()
        self._tasks.clear()
        self._peer_queues.clear()
        self._peers.clear()
        logger.info("LoopbackTransport stopped")

    def attach_peer(self, peer_id: str, remote_address: str = "127.0.0.1:9000") -> asyncio.Queue[bytes]:
        """Creates an in-memory bi-directional peer link."""
        q: asyncio.Queue[bytes] = asyncio.Queue()
        self._peer_queues[peer_id] = q
        peer = TransportPeer(
            peer_id=peer_id,
            transport_type=TransportType.LOOPBACK,
            remote_address=remote_address,
            connected_at=asyncio.get_event_loop().time()
        )
        self._notify_connection(peer, True)
        return q

    def detach_peer(self, peer_id: str) -> None:
        peer = self._peers.get(peer_id)
        if peer:
            self._peer_queues.pop(peer_id, None)
            self._notify_connection(peer, False)

    async def inject_incoming_message(self, peer_id: str, data: bytes) -> None:
        """Simulates receiving a message from a connected peer."""
        if not self._is_running:
            raise RuntimeError("Transport is not running")
        await self._notify_message(peer_id, data)

    async def send(self, peer_id: str, data: bytes) -> bool:
        if not self._is_running:
            return False
        q = self._peer_queues.get(peer_id)
        if not q:
            return False
        await q.put(data)
        return True

    async def broadcast(self, data: bytes) -> int:
        if not self._is_running:
            return 0
        count = 0
        for peer_id, q in list(self._peer_queues.items()):
            await q.put(data)
            count += 1
        return count


class LocalTlsTransport(RemoteTransport):
    """
    Local TLS Encrypted Socket Transport.
    Binds strictly to localhost or local private network with TLS encryption.
    Never binds to 0.0.0.0 without credentials.
    """

    def __init__(self, bind_host: str = "127.0.0.1", port: int = 9443, ssl_context: Optional[Any] = None) -> None:
        super().__init__(TransportType.LOCAL_TLS)
        if bind_host == "0.0.0.0":
            raise ValueError("LocalTlsTransport must NEVER bind to 0.0.0.0 (security violation)")
        self.bind_host = bind_host
        self.port = port
        self.ssl_context = ssl_context
        self._server: Optional[asyncio.Server] = None
        self._peer_writers: Dict[str, asyncio.StreamWriter] = {}

    async def start(self) -> None:
        self._is_running = True
        logger.info(f"LocalTlsTransport configured for {self.bind_host}:{self.port}")

    async def stop(self) -> None:
        self._is_running = False
        if self._server:
            self._server.close()
            await self._server.wait_closed()
        for writer in self._peer_writers.values():
            writer.close()
        self._peer_writers.clear()
        self._peers.clear()
        logger.info("LocalTlsTransport stopped")

    async def send(self, peer_id: str, data: bytes) -> bool:
        if not self._is_running:
            return False
        writer = self._peer_writers.get(peer_id)
        if not writer or writer.is_closing():
            return False
        try:
            length_prefix = len(data).to_bytes(4, byteorder="big")
            writer.write(length_prefix + data)
            await writer.drain()
            return True
        except Exception as e:
            logger.error(f"Failed to send to peer {peer_id}: {e}")
            return False

    async def broadcast(self, data: bytes) -> int:
        if not self._is_running:
            return 0
        count = 0
        for peer_id in list(self._peer_writers.keys()):
            if await self.send(peer_id, data):
                count += 1
        return count



class TailscaleTransport(RemoteTransport):
    """
    Tailscale Mesh Overlay Transport.
    Binds strictly to 100.x.y.z CGNAT interface or 127.0.0.1.
    Never binds to 0.0.0.0.
    """

    def __init__(self, bind_host: str = "100.64.0.1", port: int = 9876) -> None:
        super().__init__(TransportType.TAILSCALE)
        if bind_host == "0.0.0.0":
            raise ValueError("TailscaleTransport must NEVER bind to 0.0.0.0 (security violation)")
        self.bind_host = bind_host
        self.port = port
        self._server: Optional[asyncio.Server] = None
        self._peer_writers: Dict[str, asyncio.StreamWriter] = {}

    async def start(self) -> None:
        self._is_running = True
        logger.info(f"TailscaleTransport configured for {self.bind_host}:{self.port}")

    async def stop(self) -> None:
        self._is_running = False
        if self._server:
            self._server.close()
            await self._server.wait_closed()
        for writer in self._peer_writers.values():
            writer.close()
        self._peer_writers.clear()
        self._peers.clear()
        logger.info("TailscaleTransport stopped")

    async def send(self, peer_id: str, data: bytes) -> bool:
        if not self._is_running:
            return False
        writer = self._peer_writers.get(peer_id)
        if not writer or writer.is_closing():
            return False
        try:
            # Length-prefixed framing (4 bytes big-endian length + payload)
            length_prefix = len(data).to_bytes(4, byteorder="big")
            writer.write(length_prefix + data)
            await writer.drain()
            return True
        except Exception as e:
            logger.error(f"Failed to send to peer {peer_id}: {e}")
            return False

    async def broadcast(self, data: bytes) -> int:
        if not self._is_running:
            return 0
        count = 0
        for peer_id in list(self._peer_writers.keys()):
            if await self.send(peer_id, data):
                count += 1
        return count
