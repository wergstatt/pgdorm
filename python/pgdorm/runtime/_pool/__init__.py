"""Top runtime layer: Pool, ReadPool, ScopedPool, ScopedReadPool, DualPool, Listener, doctor."""

from pgdorm.runtime._pool._dual import DualPool as DualPool
from pgdorm.runtime._pool._listener import Listener as Listener
from pgdorm.runtime._pool._pool import Pool as Pool
from pgdorm.runtime._pool._read_pool import ReadPool as ReadPool
from pgdorm.runtime._pool._scoped import ScopedPool as ScopedPool
from pgdorm.runtime._pool._scoped import ScopedReadPool as ScopedReadPool
from pgdorm.runtime._primitives import DoctorReport


async def doctor(pool: ReadPool | DualPool, *, write_probe: bool = False) -> DoctorReport:
    """Run non-destructive live PostgreSQL health, TLS, pipeline, and privilege checks."""
    from pgdorm.runtime._pool._doctor import doctor as _doctor  # noqa: PLC0415

    return await _doctor(pool, write_probe=write_probe)
