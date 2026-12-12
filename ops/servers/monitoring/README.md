# Email-only monitoring without load balancers

The existing monitoring defaults are unchanged. To opt in to email for the
repository's managed server alerts, select both `grafana_only=true` and
`email_only=true` in the monitoring workflow. Start with `op=plan`. A separately
approved `op=apply` is required to make changes; the workflow checks out `main`.

The equivalent CLI preview is:

```sh
python3 ops/servers/monitoring/provision.py plan --grafana-only --email-only
```

This path requires only `GRAFANA_CLOUD_STACK_URL`, `GRAFANA_CLOUD_TOKEN` and
`ALERT_EMAIL`. It does not require an IRM account, `ALERT_ONCALL_URL`, a webhook,
Cloudflare credentials or load balancer pools. Plan performs GET requests only.
Neither command prints the email address or credential values in its change list.

The dedicated contact is `Tervory server alerts email`, UID
`tervory-servers-email-v1`. The managed rules select it directly through the
[Grafana v12.0.0 v1 provisioned-rule API](https://github.com/grafana/grafana/blob/v12.0.0/pkg/services/ngalert/api/tooling/definitions/provisioning_alert_rules.go)
`notification_settings` field. The provisioner requires a known Grafana version
12 or newer. It never reads or writes the notification policy tree, so the root
receiver, child routes and routing of unrelated rules stay as they are. Existing
contact points are never updated or deleted.

Before any writes, the provisioner checks reserved contact names/UIDs, folder and
dashboard ownership, and the exact managed rule group, definitions and routing.
An existing group can be adopted only when it matches the checked-in source and
has either no direct receiver or this exact email configuration. Foreign rules,
custom routing, an extra integration or a different email destination cause a
failure without writes. Resolve conflicts through a separately reviewed change;
do not delete existing policy/contact data to get past a failed preview. Avoid
concurrent edits during apply: the legacy API has no transaction spanning these
objects. A partial apply can be previewed again and retried when ownership checks
still pass.

The server rules are standalone alerts. They have no panel mapping; the old blanket
`__dashboardUid__` annotation was incomplete. Grafana requires both that annotation
and `__panelId__`, so the dangling dashboard link is removed without inventing panel
IDs. Local validation rejects incomplete pairs before provider calls. Comparison
accepts only Grafana's known omitted query defaults (`queryType=""`,
`intervalMs=1000`, `maxDataPoints=43200`); explicit differences and unknown query
fields still fail ownership checks.

If an earlier apply created the folder, dashboards and email contact before Grafana
rejected the rule group, retain those objects. After this fix is reviewed and merged,
run the email-only plan again. For that exact partial state it should propose only
the managed 14-rule group. A separately approved apply can finish it; a following
plan should report no changes. Any additional change or ownership error needs
inspection before applying. No policy reset or contact deletion is required.

This option changes notification delivery, not alert definitions or deployed
services. The existing 14 rules still include Server B and ZA database checks;
their presence is not evidence those services are deployed or healthy. A real
provider preview and email-delivery verification remain separate operational
checks. Local fake-provider tests cannot establish delivery or live API behavior.

For rollback, restore only the managed rules' prior direct receiver settings after
reviewing their current state. Keep existing contacts and the policy tree intact.
Do not run the legacy default apply as a rollback: that mode retains its original
behavior of replacing the notification root policy.
