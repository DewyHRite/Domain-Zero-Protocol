"""cortex_ui.service -- the Cortex Browser UI's ASGI service layer
(governing Sec5.1), increment 4.

This subpackage is deliberately introduced now, ahead of the rest of
increment 4 (Phase 3), solely to host `errors.py` (task UI-04, Phase 1):
the stable error taxonomy governing Sec11.2 defines, so facade functions
can raise/return these typed errors from Phase 1 onward instead of Phase 3
having to retrofit ad hoc exceptions. `app.py` / `auth.py` / `authz.py` /
`http_security.py` / `jobs.py` / `events.py` / `api/` / `schemas/` are
NOT part of this task -- they land in their own Phase-3 tasks (plan Sec2,
UI-16..UI-24).
"""
from __future__ import annotations
