# Instructions for coding agents

Read `CONTRIBUTING.md` first. Summary of non-negotiables:

- Never write tokens, API keys, logs, HARs or personal data (personnummer,
  address, phone, invoices) into files, commits, issues or PRs.
- All HTTP goes to `AVY_API_BASE`; no other network destinations, no telemetry.
- Anything that creates or changes real data must be dry-run by default and
  require `--confirm`.
- Discover field UUIDs, form types and option trees at runtime. Do not
  hardcode landlord-specific identifiers; use synthetic fixtures in tests.
- Run `make check` before finishing. It runs the unit tests and a secret scan.

Useful files:

- `avy.py` — CLI, case payload construction and capability cache
- `avy_login.py` — BankID login and local QR page
- `avy_media.py` — metadata removal and compression for photo and video uploads
- `tests/test_avy.py` — synthetic schemas, including a non-Vitec integration
- `docs/api.md` — endpoint map and form field sources
- `docs/case-reporting.md` — case API map, hazards before filing, and how to
  record the app with `scripts/capture/capture.sh`
- `.local/INVESTIGATION.md` — local-only handoff notes (gitignored; not present
  in clones)

When improving cross-landlord support, add a fixture shaped like the new
integration rather than special-casing a UUID.

## Pending setup: Paseo worktrees (delete this section once verified)

- Configure `paseo.json` (`worktree.setup` / `teardown` and `scripts` for any dev/build/service commands) and `.worktreeinclude` (any gitignored local files such as `.env*` that new worktrees need). Reference: https://paseo.sh/docs/worktrees.md and https://paseo.sh/docs/worktrees/worktreeinclude.md.
- If this repo has no build/dev scripts or gitignored local files that a worktree needs, confirm that with Noor or skip creating empty config files.
- Verify the config parses cleanly (e.g., test worktree creation or `paseo script ls`), commit the setup, and delete this section from `AGENTS.md`.
