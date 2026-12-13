"""Request-local native OIDC provenance; populated only after existing verification.

No token, email, browser identity or remote product assertion is stored here.
"""
from contextvars import ContextVar
from dataclasses import dataclass
from math import isfinite
from uuid import UUID


@dataclass(frozen=True)
class VerifiedOIDCPrincipal:
    issuer: str
    subject: str
    organisation_id: str
    tenant_id: UUID
    upstream_audiences: tuple[str, ...]
    member: bool
    credential_expires_at: float

    @property
    def identity(self):
        # Expiry may change on credential renewal; identity must not.
        return (self.issuer, self.subject, self.organisation_id, self.tenant_id,
                self.upstream_audiences, self.member)


current: ContextVar[VerifiedOIDCPrincipal | None] = ContextVar('verified_native_oidc', default=None)


def from_verified_claims(claims, organisation_id, tenant_id, subject):
    """Internal middleware boundary. Never call with unverified decoded claims."""
    if not isinstance(organisation_id, str) or not organisation_id or subject != claims.get('sub'):
        return None
    audiences = claims['aud']
    # This private contract requires one unambiguous scalar audience. Normal
    # OIDC sign-in may accept arrays; do not infer private provenance from them.
    if not isinstance(audiences, str) or not audiences:return None
    audiences = [audiences]
    expiry = claims['exp']
    if (not isinstance(audiences, list) or not audiences
        or any(not isinstance(value, str) or not value for value in audiences)
        or type(expiry) not in (int, float) or not isfinite(expiry)):
        return None
    from identity_oidc import ROLES_CLAIM
    members = claims.get(ROLES_CLAIM, {}).get('member', {})
    return VerifiedOIDCPrincipal(claims['iss'], subject, organisation_id, tenant_id,
        tuple(sorted(set(audiences))), isinstance(members, dict) and organisation_id in members, float(expiry))


def verified_principal(tenant, viewer, now):
    principal = current.get()
    if (not isinstance(principal, VerifiedOIDCPrincipal) or not principal.member
        or principal.credential_expires_at <= now
        or (str(principal.tenant_id), principal.subject) != (str(tenant), viewer)):
        raise ValueError('Viewer access unavailable.')
    return principal
