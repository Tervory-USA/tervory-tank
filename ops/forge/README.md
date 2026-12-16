# Forge move: Tervory's own git + CI (15 Dec 2026)

GitHub switched Actions off for the whole org on 14 Dec 2026 23:42 UTC. The founder wants no
dependency on GitHub. Plan and cost: Claude Doc "Move Tervory off GitHub: plan and cost"
(https://claude.ai/artifact/WV85pYMXjZRbwrN7exKbbt).

Target: Forgejo 15 LTS + Forgejo Runner 13 on a separate rented box (never Server A), at
git.tervory.com through a Cloudflare Tunnel, registry files in R2. GitHub stays as a read-only push
mirror until cutover is proven, but push mirrors are OFF by default (`DISABLE_NEW_PUSH = true` and
`--enable-push-mirrors`), and main, release/* and other production-trigger branches such as
`release/tngo.tv` are never mirrored. Nothing on GitHub is deleted.

| File | What it does |
| --- | --- |
| compose.yml | Forgejo, runner (max 4 jobs), private Docker for jobs, tunnel |
| app.ini.example | Forgejo settings: private, no sign-up, actions from our own forge, R2 storage |
| runner-config.yml | runner limits (4 jobs at once, 1 h per job) |
| repos.json | the 28 repos and their cutover wave (Tank last) |
| migrate_repos.py | import from GitHub (history, issues, PRs, releases), check tips, push mirror back (off by default, never production branches) |
| tidy_names.py | branch and path name cleanup on the forge copy; `restore` brings a dropped branch back from a bundle by exact SHA |
| pinned.json | handoff branches and commits with no open PR that tidy_names.py must keep (neutral names) |
| copy_images.py | copy pinned ghcr.io images to our registry with the same digests |
| audit_workflows.py | what each workflow needs changed (report: project files forge-move/) |

Order: box up -> import -> CI on our runner -> copy images -> updater accepts both registries ->
repos cut over in waves 1-4 -> lock moves to git.tervory.com -> Workers Builds, OPLI, collector,
Claude environments -> GitHub read-only mirror. Rollback at each step: GitHub stays current through
the push mirror and the ghcr.io images stay, so revert the step.

Nothing here runs until the founder approves the box. No production path changes in this folder.
