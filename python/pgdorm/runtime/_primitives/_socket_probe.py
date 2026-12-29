"""Zero-RTT idle socket liveness check for pooled PostgreSQL connections."""

import select
from typing import Protocol, runtime_checkable

_POLL_MASK = select.POLLIN | select.POLLERR | select.POLLHUP | select.POLLNVAL
_POLL_DEAD = select.POLLERR | select.POLLHUP | select.POLLNVAL


@runtime_checkable
class SocketPgConnProto(Protocol):
    @property
    def socket(self) -> int: ...
    @property
    def status(self) -> int: ...
    @property
    def transaction_status(self) -> int: ...
    def consume_input(self) -> None: ...


def make_socket_poller(pgconn: object) -> select.poll | None:
    """Create a pre-registered `select.poll` handle for `pgconn.socket`, or None if unavailable."""
    if not isinstance(pgconn, SocketPgConnProto):
        return None
    fd = pgconn.socket
    if fd < 0:
        return None
    poller = select.poll()
    poller.register(fd, _POLL_MASK)
    return poller


def poll_socket_alive(poller: select.poll | None, pgconn: object) -> bool:
    """Return False if a pooled idle socket is closed or broken, without any network RTT."""
    if poller is None:
        return True
    events = poller.poll(0)
    if not events:
        return True
    if events[0][1] & _POLL_DEAD or not isinstance(pgconn, SocketPgConnProto):
        return False
    from psycopg import pq  # noqa: PLC0415 — lazy driver import

    try:
        pgconn.consume_input()
    except Exception:  # noqa: BLE001 — broken socket on consume_input -> evict
        return False
    return pgconn.status == pq.ConnStatus.OK and pgconn.transaction_status == 0
