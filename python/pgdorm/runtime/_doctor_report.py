from dataclasses import dataclass

from pgdorm.enums import CheckStatus, PoolMode
from pgdorm.model import JsonObject


@dataclass(frozen=True, kw_only=True, slots=True)
class DoctorCheck:
    """Single compatibility probe result produced by `pgdorm.doctor(...)`."""

    name: str
    status: CheckStatus
    detail: str
    remediation: str | None = None

    def to_dict(self) -> JsonObject:
        return {
            "name": self.name,
            "status": str(self.status),
            "detail": self.detail,
            "remediation": self.remediation,
        }


@dataclass(frozen=True, kw_only=True, slots=True)
class DoctorReport:
    """Structured PostgreSQL 18+ cloud compatibility report."""

    server_version: str
    server_version_num: int
    pool_mode: PoolMode
    tls_active: bool
    channel_binding: bool
    checks: tuple[DoctorCheck, ...]
    recommended_connect_snippet: str

    @property
    def ok(self) -> bool:
        return all(c.status is not CheckStatus.FAIL for c in self.checks)

    def to_dict(self) -> JsonObject:
        return {
            "ok": self.ok,
            "server_version": self.server_version,
            "server_version_num": self.server_version_num,
            "pool_mode": str(self.pool_mode),
            "tls_active": self.tls_active,
            "channel_binding": self.channel_binding,
            "checks": [c.to_dict() for c in self.checks],
            "recommended_connect_snippet": self.recommended_connect_snippet,
        }

    def format_text(self) -> str:
        header = (
            f"pgdorm doctor — PostgreSQL {self.server_version} "
            f"(num={self.server_version_num}, pool_mode={self.pool_mode}, "
            f"tls={'on' if self.tls_active else 'off'}, "
            f"channel_binding={'on' if self.channel_binding else 'off'})"
        )
        lines = [header, ""]
        badges = {s: s.upper() for s in CheckStatus}
        for chk in self.checks:
            lines.append(f"  [{badges[chk.status]}] {chk.name:<28} {chk.detail}")
            if chk.remediation is not None:
                lines.append(f"         -> {chk.remediation}")
        lines.extend(
            ["", "Recommended Pool.connect(...) configuration:", self.recommended_connect_snippet]
        )
        return "\n".join(lines)
