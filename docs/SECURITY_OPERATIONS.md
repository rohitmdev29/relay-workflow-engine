# Security operations

See [`OPERATIONS.md`](OPERATIONS.md) for the current security and deployment checklist and [`ARCHITECTURE.md`](ARCHITECTURE.md) for the detailed enforcement model. The FastAPI/SQLAlchemy release includes role-based authorization, Argon2 password hashing, action-specific one-time approvals, outbound SSRF protections, worker lease fencing, and downstream idempotency-key reuse.

Do not expose the development mock-world service publicly. Use private networking, TLS, narrow outbound allow-lists, secret management, log redaction, tested backups and staging crash-recovery drills.
