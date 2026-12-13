# C8 private capture caller source review

Base: 2fdcf3e61c73065e3b30bea8dfb0670d7e5db773.
Source: ae146c2816a6779d8c22a8858f0988fe871f9537 (intake/schema/route),
d268fc4f8f067cb536099dbb503a04d2b9cf8229 (consumer binding),
237868146f7c1118fcf74fee6552c57c9c61c804 (existing Forge admission),
5a38289ed3af6b769eaa359610aa3f46a3732ffc (measurements and GET readiness).
Indispensable identity provenance: b502f2e9e17e80b9a7bac1691a14d519f07d57ca,
with scalar-audience narrowing from 36fb926566aa8327a86b3b08e6995aa435e82db1.

Verified OIDC provenance is retained after existing middleware verification and
reset per request. The exact verified_principal helper is moved from the private
publication policy module into verified_oidc_context; no publication/sharing or
Zin.Zan module is included, and no authentication policy or role is broadened.
The route still requires the existing signed org:admin, membership, loopback,
entitlement, explicit engine binding and exact current tenant/principal approval.
No default binding, new credential, setting or model-provider client is added.
Schema additions are additive and tenant-bound inside the Rig section.

Merge Rig first, then this Tank change, then Workspace. Rig must supply the matching
capture_brain/capture_consumer/forge.capture_binding contracts; do not edit the Tank
mirror. Source tests that require Rig use explicit RIG_CAPTURE_SOURCE and skip if
absent. No browser harness or fixture data is included. Default-off behavior and
no binding remain unchanged at startup. Disable binding before rollback, roll back
Workspace then Tank then Rig, and retain capture tables/handoffs. No live activation.
Only diff, syntax and secret scanning were performed for this rebase; runtime and
native reconstruction acceptance are not claimed.
