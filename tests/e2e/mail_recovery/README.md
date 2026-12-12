# Mail recovery E2E — GreenMail → n8n → FastAPI(local) → Postgres

Disposable, fully isolated Compose E2E for the email-intake outage/recovery
path. It is **not** collected by normal pytest (the runner is named
`run_mail_recovery.py`, not `test_*.py`), it never touches the dev stack
(`docker-compose.yml`, repo `.env`, shared n8n/GreenMail containers, their
volumes or their fixed ports), and it refuses to reuse an existing project.

```powershell
.\.venv\Scripts\python.exe tests\e2e\mail_recovery\run_mail_recovery.py
```

Each run generates: a unique Compose project name, ephemeral API/encryption/
database/mail secrets (in a temp env file outside the repo, deleted after the
run), a fresh `*_test` database, pinned image references resolved from the
locally available images at run start (n8n version printed by `--version`),
loopback-only ephemeral host ports, a private `internal: true` network and
run-owned volumes. Paid providers are disabled (`AI_PROVIDER=local`, no
Gemini/ERP keys anywhere), external alert webhooks are disabled
(`OPS_ALERT_WEBHOOK_URL=""`, and the test intake workflow drops the alert
nodes entirely), and n8n diagnostics/personalization/templates/version
notifications are turned off.

## What it proves at runtime

1. API is stopped (outage). Two different invoices sharing the **same subject
   and same attachment filename** arrive as two independent mails; GreenMail
   receives both during the outage and each produces an actual **failed** n8n
   execution (IMAP trigger has already marked the mail read, so nothing is
   silently re-fetched later).
2. n8n is restarted. The retained attachment bytes are found by SHA-256 in
   n8n's filesystem binary-data storage (run-owned volume), and the failed
   executions are still listed.
3. API comes back. Each mail is recovered preferably with n8n's proper
   **execution retry** (`POST /rest/executions/{id}/retry`) from retained
   bytes. If that is unavailable, the harness falls back — per mail, labelled
   in the report — to an operator IMAP **mark-unseen of the original
   GreenMail message** (same UID). It never re-sends SMTP mail and never
   replays a host fixture as if it were the mail.
4. Replaying mail A again (operator mark-unseen of its original message)
   must not create a new extraction or invoice (SHA-256 dedup).
5. A real generated XML+PDF rendition pair for the same invoice must leave
   exactly one liability for that business identity. The report states the
   exact mechanism/limit observed with the local extractor.
6. A supplementary, clearly-labelled **direct-API** alternate-rendition
   probe (not mail) exercises the business-identity unique index when a
   rendition *is* successfully extracted.
7. Cleanup removes only this run's project-scoped containers, volumes and
   network, verifies no leftovers, and verifies pre-existing shared
   containers kept their IDs.

Evidence per run lands in `runs/<run-id>/report.json` + `summary.md`
(git-ignored): execution ids/statuses and recovery mode per mail, IMAP UIDs,
attachment/file SHA-256 hashes, per-phase DB counts/snapshots, traceability
of shared subject/filename mails, limits, blockers and cleanup results. No
secret values are ever written there.
