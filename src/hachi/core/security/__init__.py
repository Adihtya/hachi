"""Permissions, approvals, secrets, sandboxing, rate limits, and untrusted input."""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.security._approvals import (
        ActionApprover,
        HandlerApprover,
        PolicyApprover,
        RegistryApprover,
        get_approval_registry,
    )
    from hachi.core.security._archive_safety import ArchiveSecurityError, safe_extract
    from hachi.core.security._credential_vault import CredentialVault
    from hachi.core.security._memory_guard import scan
    from hachi.core.security._net_guard import ValidationResult, ip_is_public, validate_outbound_url
    from hachi.core.security._permissions import (
        InteractivePermissionGate,
        PermissionDecision,
        PermissionGate,
        PermissionRequest,
        generate_permissions_og,
        permissions_hint,
    )
    from hachi.core.security._rate_limit import OutboundRateLimiter, RateLimiter
    from hachi.core.security._sandbox import (
        SandboxBackend,
        container_backend_available,
        create_sandbox_backend,
        sandbox_audit_finding,
    )
    from hachi.core.security._secret_scanner import (
        ALLOWLIST_FILENAME,
        TreeScanError,
        load_allowlist,
        outbound_redaction_disabled,
        redact_outbound,
        redact_secrets,
        redact_structure,
        scan_tree,
        secret_fingerprint,
    )
    from hachi.core.security._secret_store import SecretStore, create_default_secret_store
    from hachi.core.security._untrusted_content import guard_untrusted

_EXPORTS = {
    "ActionApprover": "_approvals",
    "HandlerApprover": "_approvals",
    "PolicyApprover": "_approvals",
    "RegistryApprover": "_approvals",
    "get_approval_registry": "_approvals",
    "ArchiveSecurityError": "_archive_safety",
    "safe_extract": "_archive_safety",
    "CredentialVault": "_credential_vault",
    "scan": "_memory_guard",
    "ValidationResult": "_net_guard",
    "ip_is_public": "_net_guard",
    "validate_outbound_url": "_net_guard",
    "InteractivePermissionGate": "_permissions",
    "PermissionDecision": "_permissions",
    "PermissionGate": "_permissions",
    "PermissionRequest": "_permissions",
    "generate_permissions_og": "_permissions",
    "permissions_hint": "_permissions",
    "OutboundRateLimiter": "_rate_limit",
    "RateLimiter": "_rate_limit",
    "SandboxBackend": "_sandbox",
    "container_backend_available": "_sandbox",
    "create_sandbox_backend": "_sandbox",
    "sandbox_audit_finding": "_sandbox",
    "ALLOWLIST_FILENAME": "_secret_scanner",
    "TreeScanError": "_secret_scanner",
    "load_allowlist": "_secret_scanner",
    "outbound_redaction_disabled": "_secret_scanner",
    "redact_outbound": "_secret_scanner",
    "redact_secrets": "_secret_scanner",
    "redact_structure": "_secret_scanner",
    "scan_tree": "_secret_scanner",
    "secret_fingerprint": "_secret_scanner",
    "SecretStore": "_secret_store",
    "create_default_secret_store": "_secret_store",
    "guard_untrusted": "_untrusted_content",
}

__all__ = [
    "ALLOWLIST_FILENAME",
    "ActionApprover",
    "ArchiveSecurityError",
    "CredentialVault",
    "HandlerApprover",
    "InteractivePermissionGate",
    "OutboundRateLimiter",
    "PermissionDecision",
    "PermissionGate",
    "PermissionRequest",
    "PolicyApprover",
    "RateLimiter",
    "RegistryApprover",
    "SandboxBackend",
    "SecretStore",
    "TreeScanError",
    "ValidationResult",
    "container_backend_available",
    "create_default_secret_store",
    "create_sandbox_backend",
    "generate_permissions_og",
    "get_approval_registry",
    "guard_untrusted",
    "ip_is_public",
    "load_allowlist",
    "outbound_redaction_disabled",
    "permissions_hint",
    "redact_outbound",
    "redact_secrets",
    "redact_structure",
    "safe_extract",
    "sandbox_audit_finding",
    "scan",
    "scan_tree",
    "secret_fingerprint",
    "validate_outbound_url",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
