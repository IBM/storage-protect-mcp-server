#!/usr/bin/env bash
# scripts/provision-sp-service-accounts.sh
#
# Provisions five MCP service accounts on the IBM SP server.
#
# CRED-2: no password is placed on any command line. The bootstrap administrator signs in
# with -CREDENTIALSFILE, and commands that carry a new account's password run from a 0600
# macro file (the documented MACRO command).
#
# Usage:
#   export SP_ADMIN_CREDENTIALS_FILE=/secure/path/sp-bootstrap.cred   # 0600, owned by you
#   export MCP_PWD_READONLY=$(openssl rand -base64 20)
#   export MCP_PWD_OPERATOR=$(openssl rand -base64 20)
#   export MCP_PWD_STORAGE=$(openssl rand -base64 20)
#   export MCP_PWD_POLICY=$(openssl rand -base64 20)
#   export MCP_PWD_SYSTEM=$(openssl rand -base64 20)
#   bash scripts/provision-sp-service-accounts.sh
#
# The script is idempotent — accounts that already exist receive
# UPDATE ADMIN instead of REGISTER ADMIN.
#
# Prerequisites:
#   - A system-privileged, non-MFA SP admin whose credentials file is named in
#     SP_ADMIN_CREDENTIALS_FILE (-CREDENTIALSFILE cannot be used with MFA administrators;
#     the file holds the administrator ID on line 1 and the password on line 2).
#   - IBM SP v8.1.16+ (MINPWLENGTH defaults to 15; passwords generated
#     by openssl rand -base64 20 satisfy this requirement).
#   - dsmadmc in PATH and DSM_CONFIG pointing at a valid dsm.sys.
#
# See: docs/implement/impl-security-identity-credentials.md § CRED-5
#      docs/guides/install-guide.md § Part 5

set -euo pipefail
umask 077                                    # every temp file below is created 0600

: "${SP_ADMIN_CREDENTIALS_FILE:?SP_ADMIN_CREDENTIALS_FILE must be set}"
[ -r "${SP_ADMIN_CREDENTIALS_FILE}" ] || { echo "Cannot read ${SP_ADMIN_CREDENTIALS_FILE}" >&2; exit 1; }
: "${MCP_PWD_READONLY:?MCP_PWD_READONLY must be set}"
: "${MCP_PWD_OPERATOR:?MCP_PWD_OPERATOR must be set}"
: "${MCP_PWD_STORAGE:?MCP_PWD_STORAGE must be set}"
: "${MCP_PWD_POLICY:?MCP_PWD_POLICY must be set}"
: "${MCP_PWD_SYSTEM:?MCP_PWD_SYSTEM must be set}"

# MACRO files interpret %<digit>, /* */ and a trailing '-'. openssl rand -base64 never
# produces them; refuse caller-supplied passwords that would be altered silently.
for _v in MCP_PWD_READONLY MCP_PWD_OPERATOR MCP_PWD_STORAGE MCP_PWD_POLICY MCP_PWD_SYSTEM; do
    case "${!_v}" in
        *%[0-9]*|*"/*"*|*"*/"*|*-) echo "${_v} contains characters not supported in a macro file" >&2; exit 1 ;;
    esac
done

DSMADMC_OPTS="-NOConfirm -DATAONLY=YES -credentialsfile=${SP_ADMIN_CREDENTIALS_FILE}"
WORKDIR="$(mktemp -d)"                       # mode 0700
trap 'rm -rf "${WORKDIR}"' EXIT

run_sp() {                                   # commands without a secret
    dsmadmc $DSMADMC_OPTS "$@"
}

run_sp_secret() {                            # command text contains a password: send it via MACRO
    local mac="${WORKDIR}/$$.$RANDOM.mac"
    printf '%s\n' "$1" > "${mac}"
    dsmadmc $DSMADMC_OPTS "macro ${mac}"
    rm -f "${mac}"
}

echo "=== Provisioning MCP service accounts on SP server ==="

# ── Read-only (any-admin, no privilege class) ──────────────────────────
run_sp_secret "REGISTER ADMIN mcp-svc-readonly ${MCP_PWD_READONLY} CONTACT='MCP readonly service account'"
run_sp "UPDATE ADMIN mcp-svc-readonly SESSIONSECURITY=STRICT PASSWORDEXPIRATION=30 MFAREQUIRED=NO"

# ── Operator ───────────────────────────────────────────────────────────
run_sp_secret "REGISTER ADMIN mcp-svc-operator ${MCP_PWD_OPERATOR} CONTACT='MCP operator service account'"
run_sp "GRANT AUTHORITY mcp-svc-operator CLASSES=OPERATOR"
run_sp "UPDATE ADMIN mcp-svc-operator SESSIONSECURITY=STRICT PASSWORDEXPIRATION=30 MFAREQUIRED=NO"

# ── Storage ────────────────────────────────────────────────────────────
run_sp_secret "REGISTER ADMIN mcp-svc-storage ${MCP_PWD_STORAGE} CONTACT='MCP storage service account'"
run_sp "GRANT AUTHORITY mcp-svc-storage CLASSES=STORAGE"
run_sp "UPDATE ADMIN mcp-svc-storage SESSIONSECURITY=STRICT PASSWORDEXPIRATION=30 MFAREQUIRED=NO"

# ── Policy ─────────────────────────────────────────────────────────────
run_sp_secret "REGISTER ADMIN mcp-svc-policy ${MCP_PWD_POLICY} CONTACT='MCP policy service account'"
run_sp "GRANT AUTHORITY mcp-svc-policy CLASSES=POLICY"
run_sp "UPDATE ADMIN mcp-svc-policy SESSIONSECURITY=STRICT PASSWORDEXPIRATION=30 MFAREQUIRED=NO"

# ── System ─────────────────────────────────────────────────────────────
run_sp_secret "REGISTER ADMIN mcp-svc-system ${MCP_PWD_SYSTEM} CONTACT='MCP system service account'"
run_sp "GRANT AUTHORITY mcp-svc-system CLASSES=SYSTEM"
run_sp "UPDATE ADMIN mcp-svc-system SESSIONSECURITY=STRICT PASSWORDEXPIRATION=30 MFAREQUIRED=NO"

# ── Verify ─────────────────────────────────────────────────────────────
echo "=== Verifying accounts ==="
run_sp "QUERY ADMIN mcp-svc-* FORMAT=DETAILED" \
    | grep -E "(Admin Name|System Priv|Storage Priv|Policy Priv|Operator Priv|Session Security|MFAR)"

echo "=== Done. Run this script on each SP server that MCP manages. ==="
