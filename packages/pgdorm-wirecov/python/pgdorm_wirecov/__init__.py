from pgdorm_wirecov._pgdorm_wirecov import engine_version
lazy from pgdorm_wirecov._proxy import ProxyStats, SqlCoverageProxy

__version__: str = engine_version()

__all__ = [
    "ProxyStats",
    "SqlCoverageProxy",
]
