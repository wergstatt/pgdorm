# Security Policy

## Supported Versions

During `0.x` pre-1.0 development, security fixes target the latest minor release on `main` (and any active `release/X.Y` maintenance branch once `1.0` ships).

| Requirement | Supported |
| :--- | :--- |
| PostgreSQL | 18+ (19+ capability-gated) |
| Python | 3.15+ (standard & free-threaded `3.15t`) |

## Reporting a Vulnerability

Please **do not** disclose security vulnerabilities in public issues or Merge Requests.

Instead, report vulnerabilities privately via one of:
1. Opening a **Confidential Issue** at `https://gitlab.com/wergstatt/pgdorm/-/issues/new` (check **Turn on confidentiality**).
2. Emailing `jan.wergula@posteo.de` with `[SECURITY] pgdorm:` in the subject line.

Please include:
- A minimal reproduction (schema, query, or wire-protocol input),
- Affected `pgdorm.__version__`, Python version, and PostgreSQL version,
- Potential impact (e.g. SQL injection, RLS bypass, wire framing corruption, DoS).

We aim to acknowledge reports within 72 hours and coordinate a fix and advisory before public disclosure.
