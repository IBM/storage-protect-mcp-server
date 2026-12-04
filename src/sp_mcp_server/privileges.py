"""
Shared Storage Protect privilege / session-security parsing (C-3).

One implementation used by both the startup ACC-2 discovery (``mcp_factory``) and
dynamic authentication (``commands/system/auth``).  Nothing here depends on the
position of a column in ``-COMMAdelimited`` output: values are read from labelled
``Key: value`` lines, from a ``SELECT`` on the ``ADMINS`` table, or from the
documented ``Included with system privilege`` marker.  Anything unrecognisable
fails closed to ``{"any"}``.

Open item (docs/analysis/code-recommendations.md O-1 / O-2): the ``ADMINS`` columns
``storage_priv`` / ``operator_priv`` and the CSV layout of ``QUERY ADMIN
FORMAT=DETAILED`` need confirmation against a live server.  If the SELECT fails,
discovery falls through to the labelled ``QUERY ADMIN`` output.
"""

from __future__ import annotations

import logging
import re
from typing import Callable, FrozenSet, Optional, Tuple

from .config import PRIVILEGE_TIERS

logger = logging.getLogger(__name__)

_ANY: FrozenSet[str] = frozenset({"any"})
_ALL: FrozenSet[str] = frozenset(PRIVILEGE_TIERS)

_LABELS = {
    "SYSTEM PRIVILEGE": "system",
    "POLICY PRIVILEGE": "policy",
    "STORAGE PRIVILEGE": "storage",
    "OPERATOR PRIVILEGE": "operator",
}
_INCLUDED_MARKER = "INCLUDED WITH SYSTEM"

# Admin IDs interpolated into a WHERE clause must be plain identifiers.
_SAFE_ADMIN_ID = re.compile(r"^[A-Za-z0-9_.+&][A-Za-z0-9_.+&\-]{0,63}$")


def _is_grant(value: str) -> bool:
    cleaned = value.replace("*", "").strip().upper()
    return cleaned == "YES" or cleaned.startswith(_INCLUDED_MARKER)


def _data_lines(stdout: str):
    for line in (stdout or "").splitlines():
        if line.strip() and not line.startswith("ANS"):
            yield line


def _with_implied(held: set) -> FrozenSet[str]:
    """System implies every class; 'any' is always held."""
    held = set(held) | {"any"}
    if "system" in held:
        return _ALL
    return frozenset(held)


def parse_sp_privileges(stdout: str) -> FrozenSet[str]:
    """
    Return the set of privilege classes held according to ``QUERY ADMIN ... FORMAT=DETAILED``.

    Strategy (no positional column assumptions):
      1. labelled lines ``System Privilege: Yes`` ... ``Operator Privilege: Yes``;
      2. otherwise, the documented ``Included with system privilege`` marker anywhere in
         the output (printed for Policy/Storage/Operator only when System is granted);
      3. otherwise ``{"any"}`` and one WARNING.  Never defaults upward.
    """
    held: set = set()
    labelled = False
    marker = False
    for line in _data_lines(stdout):
        if _INCLUDED_MARKER in line.upper():
            marker = True
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        tier = _LABELS.get(key.strip().upper())
        if tier is None:
            continue
        labelled = True
        if _is_grant(value):
            held.add(tier)

    if marker and "system" not in held:
        # Only valid when a System grant exists; the marker is printed solely in that case.
        held.add("system")

    if held or labelled:
        return _with_implied(held)

    if (stdout or "").strip():
        logger.warning(
            "ACC-2: Could not recognise privilege classes in QUERY ADMIN output; "
            "defaulting to 'any' (fail closed)."
        )
    return _ANY


def parse_admins_select(stdout: str, admin_id: str) -> Optional[FrozenSet[str]]:
    """
    Parse the result of::

        SELECT admin_name, system_priv, policy_priv, storage_priv, operator_priv
          FROM admins WHERE upper(admin_name)=upper('<ID>')

    Returns None when the output does not contain exactly that row shape, so the
    caller can fall back to labelled ``QUERY ADMIN`` parsing.
    """
    for line in _data_lines(stdout):
        tokens = [t.strip().strip('"') for t in line.split(",")]
        if len(tokens) != 5 or tokens[0].upper() != admin_id.upper():
            continue
        flags = [t.upper() for t in tokens[1:]]
        if not all(f in ("YES", "NO") for f in flags):
            continue
        held = {tier for tier, f in zip(("system", "policy", "storage", "operator"), flags) if f == "YES"}
        return _with_implied(held)
    return None


def _select_command(admin_id: str) -> str:
    # The wrapper tokenises with shlex.split, so the WHERE clause is passed as ONE
    # double-quoted argument; otherwise the single quotes would be stripped.
    return (
        "SELECT admin_name, system_priv, policy_priv, storage_priv, operator_priv "
        f"FROM admins WHERE \"upper(admin_name)=upper('{admin_id}')\""
    )


def discover_privileges(run: Callable[[str], Tuple[str, str, int]], admin_id: str) -> Optional[FrozenSet[str]]:
    """
    Determine the privilege classes of *admin_id*.

    *run* executes one dsmadmc command and returns ``(stdout, stderr, code)``.
    Returns None when neither query could be executed (caller decides how to fail).
    """
    if _SAFE_ADMIN_ID.match(admin_id or ""):
        out, _, code = run(_select_command(admin_id))
        if code == 0:
            parsed = parse_admins_select(out, admin_id)
            if parsed is not None:
                return parsed

    out, _, code = run(f"QUERY ADMIN {admin_id} FORMAT=DETAILED")
    if code != 0:
        return None
    return parse_sp_privileges(out)


def parse_session_security(stdout: str) -> Tuple[str, str]:
    """
    Return ``(session_security, transport_method)`` from ``QUERY ADMIN ... FORMAT=DETAILED``.

    Labelled lines first; otherwise only value-based recognition (a ``TLS...`` token for
    the transport method, ``Strict`` / ``Transitional`` for session security).  No
    column positions are used.
    """
    fields = {}
    data_lines = list(_data_lines(stdout))
    for line in data_lines:
        if ":" in line:
            key, _, val = line.partition(":")
            fields[key.strip()] = val.strip().rstrip(",")

    session_security = fields.get("Session Security", "")
    transport_method = fields.get("Transport Method", "")
    if session_security and transport_method:
        return session_security, transport_method

    tokens = [t.strip() for line in data_lines[-1:] for t in line.split(",")]
    if not transport_method:
        transport_method = next((t for t in tokens if t.upper().startswith("TLS")), "")
    if not session_security:
        session_security = next((t for t in tokens if t.lower() in ("strict", "transitional")), "")
    return session_security, transport_method
