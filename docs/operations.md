# ChannelScout operator runbook

## Local setup

Run commands from the repository root in PowerShell. A Windows virtual environment is already present in the development workspace. For a fresh checkout, create one first.

```powershell
python -m venv .venv
$scoutPython = '.\.venv\Scripts\python.exe'
& $scoutPython -m pip install -e '.[test]'
```

Create the local `.env` from `.env.example` if needed. Set the PostgreSQL values for the local database, the restricted YouTube API key, the spreadsheet ID and a Groq key or local Ollama provider. Set `CHANNELSCOUT_OFFER` to the actual offer, audience, and call to action. With the sample keyword already on the Sheet, one discovery run exercises the first full integration.

```powershell
& $scoutPython -m channel_scout.cli migrate
& $scoutPython scripts\provision_database.py
& $scoutPython scripts\configure_sheets.py 'C:\path\to\downloaded-service-account-key.json'
& $scoutPython -m channel_scout.cli doctor
& $scoutPython -m channel_scout.cli setup-sheets
& $scoutPython -m channel_scout.cli discover
& $scoutPython -m channel_scout.cli sync-sheets
& $scoutPython -m channel_scout.cli draft
& $scoutPython -m channel_scout.cli sync-sheets
```

The database provisioning helper is one-time and limited to a local `channel_scout` database. User-level job commands use its restricted login. Keep migration and Gmail credentials available only to trusted operators. For a live deployment, inject credentials per process or deployment and give the sender its own process identity. Download the service-account key under the Google Cloud project and grant that account Editor on this specific spreadsheet. The helper installs the key without displaying it.

`setup-sheets` validates the existing header prefix and completes `Leads` and `Run Log`. Keep those two tabs as application-owned projections. Use filter views to sort and filter during processing. Structural changes or physical sorts during projection writes can race with Google Sheets row updates. The job verifies stable IDs and checks for duplicate IDs. Keep the original `Keywords` headers `Niche`, `Keyword`, `Enabled`. Optional `Search Mode` and `Target Format` fields are accepted. Channel search is the default.

The same command installs the optional country, city or town, subscriber range, and location policy fields and the lead priority colors. See [location targeting and outreach review](location-and-outreach.md). Use `draft --refresh` to recheck current pending drafts after updating messaging guidance.

Discovery requires at least one public upload in the last 90 days, including Shorts and long-form uploads. The Recent Activity column shows source publication dates. Content and upload formats remain `Unknown` when the available evidence does not support a label. `CHANNELSCOUT_CONTACT_DOMAINS` accepts a comma-separated list of verified creator-owned HTTPS hostnames for optional off-site contact enrichment. The YouTube description route runs without this list.

To enter reviewed format labels, run `label-format <channel-id> --content 'Podcast, Interview' --upload 'Live replay' --evidence 'Creator-provided format confirmation'` through the CLI. The next sync projects both labels separately.

## Scheduling

Discovery starts at :00, :20, and :40. Drafting follows 10 minutes later and Sheet sync follows 16 minutes later. Windows runs these tasks while the PC is available and the user is signed in. Read failures in Task Scheduler, `logs/`, or `channel-scout job-status`.

```powershell
.\scripts\register-jobs.ps1 -IncludeDiscoveryAndSync -IncludeDrafting
```

On the Leads tab, set **Lead action** to **Archive — No email**, **Archive — No reply**, or **Archive — Other**. The next Sheets sync reapplies the default filter to hide archived rows. The draft and Sheets sync jobs store the reason in PostgreSQL. Channel IDs, contact details, and outreach history remain available for deduplication. Drafting and delivery skip archived leads. To restore a lead, use the Lead action header filter to show archived choices, set the row to **Active**, then reapply the filter. A restored lead needs a fresh draft and approval before any eligible send. Use the dropdown to archive and keep the sheet rows intact.

Sheets sync uses a separate `CHANNELSCOUT_SHEET_BATCH_LIMIT` of 200 by default. It prioritizes send confirmations and manual contacts, then publishes missing qualifying leads ahead of routine refreshes. The Render job log distinguishes `new_leads_published` from `existing_leads_updated`.

The scheduled discovery command uses `discover --rolling`. It rotates through due keyword rows and requests one YouTube search page for most runs. At the first run of every other hour it can check two niches. Video searches prefer recent uploads. The schedule uses up to 84 search calls per day before retries within the 90-call application budget. Results depend on filters, quota and duplicates. A manual `discover` keeps its multi-page behavior.

Use `scripts/register-jobs.ps1 -IncludeSending` for the sender. It checks every five minutes from 1:00 to 1:55 a.m. Pakistan time. The application also enforces that window for live sending. Drafts require valid approval and there is a daily cap of up to 25. Eligible approved drafts above the cap wait for another night while approval remains valid. Add `-UpdateSchedule` when applying the schedule to existing tasks.

The sender processes one message at a time and defaults to at most five attempts per scheduled check. Use `OUTREACH_PER_RUN_CAP` to adjust that batch within the nightly cap. **Outreach Status** shows whether a draft is waiting for the next check or the nightly cap, or whether Gmail rejected the attempt. An explicit Gmail throttling response holds the queue until the next nightly window or a longer provider-specified delay. Each draft has at most three attempts across separate nights. Timeout and ambiguous responses go to **Needs Review** for reconciliation before any further attempt.

`setup-sheets` adds Settings as the first tab or refreshes the Search profiles note on an existing Settings tab. Edit the yellow value cells to change the sender sign-off, offer, call to action or job toggles. Individual search criteria remain on Keywords. Setting a job to No pauses that job at its next start. Existing drafts retain their review versions until a new draft is produced. Use `draft --refresh` to reconsider pending drafts when you change the outreach profile.

### Paste new leads and handle duplicates

From **Settings**, choose **Open next empty lead row**. Paste values into the existing Leads columns below the current list. Enter one channel per row and leave the managed Channel ID and Approval cells blank.

| Column | Example | What the operator provides |
| --- | --- | --- |
| **AC · Channel Name** | Trailside Studio | The channel's YouTube display name. A YouTube reference can identify the channel when the name is unknown. |
| **AK · Outreach email** | `hello@example.com` | One complete address. Required. |
| **AB · Niche** | Travel | Optional. ChannelScout uses a public YouTube topic when available. Otherwise the result can appear as **Uncategorized**. |
| **AD · Channel URL or @handle** | `@TrailsideStudio` | A channel link, handle, video link, or channel ID. Supply one if ChannelScout cannot confirm a name match. |
| **BA · Outreach Status** | `Pending Approval` | Leave blank. The hourly job writes the result. |

- **Pending Approval.** Find the purple **Added by Abdullah** label in Leads and Outreach after the hourly run. ChannelScout looks up the channel, public statistics and recent uploads, then prepares a personalized draft when evidence supports it.
- **Already in Leads or archived.** Open the original **Leads** row. Add or correct an address in **Outreach email (AK)**. The next hourly run checks the new address and prepares a new draft. When it shows **Pending Approval**, review the recipient and draft in Outreach, then select **Approved** on the original row. Repeating the same paste keeps the existing row and approval.
- **Archived lead.** Use the **Lead action** filter to show archived rows. Select **Active** on the original row if you want to contact that channel again. Review and approve its new draft before sending.
- **Input needs attention.** Correct an invalid address or add a YouTube reference if ChannelScout could not identify the channel. If YouTube is temporarily unavailable, the job retries during a later run.

To install the paste area on a supported workbook, apply migration 006 and run `python scripts/configure_manual_intake.py --main-table` with that workbook's configured Sheets credentials.

### Cloud deployment for the nightly schedule

Keep the existing Supabase database and Google Sheet. Deploy three jobs. The preparation job runs `python -m channel_scout.cli discover --rolling`, `python -m channel_scout.cli draft --prepare-cycle --scope public`, and `python -m channel_scout.cli sync-sheets --drain` in order. It checks for sheet edits during sync. Verified public contacts run ahead of the limited research batch. The job logs drafts created, leads published, rows updated, and work deferred by the cycle time budget. Attempt drafting and sync after a recoverable discovery error, and return a failure status if any command fails. The hourly drafting job runs at 10 minutes past the hour. It processes explicitly pasted leads and drafts for active leads using either a manually entered address or a verified public address. Later changes to keyword matches or discovery scores leave published Leads available for drafting and approval-based sending. The job shares database locks with preparation and sheet sync. Suspend channelscout-prepare to pause automatic discovery independently. Use Prepare outreach drafts = No in Settings to pause drafting across both jobs. The sender runs `python -m channel_scout.cli send-approved --scheduled`.

The hourly job runs `draft --prepare-cycle --scope existing --intake` followed by `sync-sheets --drain --existing-only --publish-intake`. The hourly import completes the same row Abdullah filled in. Both jobs share the Leads projection lock, and discovery appends below rows with partial manual input. Hourly sync can publish those explicitly pasted channels while automatic discovery is suspended. The Run Log shows whether it checked the paste area and whether entries were registered, deferred, or needed input.

- **Render.** Deploy [the Blueprint](../render.yaml) in the client-owned workspace. Use a separate workspace for personal projects. It defines three Singapore cron jobs using the smallest compute plan. Preparation runs every 20 minutes. Sending checks every five minutes during 1:00–2:00 a.m. Pakistan time. [Render Cron Jobs](https://render.com/docs/cronjobs)
- **Cloud Run.** Build one Python container and deploy it as two Cloud Run Jobs. Use Cloud Scheduler in `Asia/Karachi` with `*/20 * * * *` and `*/5 1 * * *`. Cloud Run Jobs bill for at least one minute per execution. Measure real runtimes against the free allowance. [Cloud Run pricing](https://cloud.google.com/run/pricing) · [Cloud Scheduler pricing](https://cloud.google.com/scheduler/pricing)
- **Railway.** Deploy two cron services from the same source with the UTC schedules `*/20 * * * *` and `*/5 20 * * *`. Built-in cron starts on Hobby. [Railway plans](https://docs.railway.com/pricing/free-plan)

Store the provider credentials and the Supabase session-pooler login as host secrets. Use `POSTGRES_SSLMODE=verify-full` and put the Supabase CA certificate at the path in `POSTGRES_SSLROOTCERT`. Test the cloud connection with `doctor` and the approval pipeline with `send-approved` in dry-run mode. Turn off the matching Windows tasks before enabling cloud schedules and live sending. Check the cloud job logs and the Sheet's Run Log.

### Render cutover

1. Supply each job's environment variables in Render. Keep migration credentials on the maintenance machine and Gmail OAuth credentials on the sender only. Add the verified Supabase CA as the `supabase-root.crt` secret file for both jobs.
2. Start with `CHANNELSCOUT_RENDER_ACTIVE=false` and `OUTREACH_DRY_RUN=true`. Trigger both jobs and confirm their preflight logs. Preflight checks the live workbook and database, plus Gmail OAuth on the sender.
3. Disable the ChannelScout Windows scheduled tasks before setting `CHANNELSCOUT_RENDER_ACTIVE=true` on Render. Verify preparation publishes results to Sheets. Change the sender's `OUTREACH_DRY_RUN` to `false` when ready for approved delivery. Test the sender with a recipient who requested the test, then verify the nightly schedule and recorded result.

### Install the approval dropdown for legacy workbooks

As the owner of the workbook, open Extensions > Apps Script. Add the contents of `scripts/prepare_approvals.gs` as a script file, save, then reload the Sheet. Use ChannelScout > Prepare approval rows and authorize access to the current spreadsheet on the first run. Run that menu item when you want to bring new pending drafts into the protected Approvals tab. It creates Pending rows and leaves existing decisions intact. Review the draft in Leads and enter eligibility evidence before selecting **Yes, approved**. **No** and **Revoke** block the draft. You can also enter the Draft ID, Review Token and evidence directly on the protected tab, then type **Yes, approved**.

## Owner approval and sending

In the Leads review layout, use **Approval** beside **Outreach email**. Abdullah reviews the address, subject, and body on that row and selects **Approved** only for a recipient who opted in or requested this outreach. **Not approved** removes it from the queue. A different draft version resets the dropdown. The protected control permits the configured workbook owner and the Sheets service account. For this workbook, the owner is the account in `GMAIL_SENDER_EMAIL`. **Email sent** is checked when the sender records Gmail acceptance and the sheet syncs.

For base workbooks using the separate legacy Approvals tab, follow these steps.

1. The Sheet owner configures an `Approvals` tab with columns `Draft ID`, `Review Token`, `Decision`, and `Eligibility Evidence`. Protect the **whole tab** with strict protection, only the designated owner as editor, and no unprotected ranges. Confirm the service account can read the tab and cannot edit it.
2. Review the exact contact email, subject, and body in `Leads`. Copy the displayed draft ID and review token into the protected tab. Enter `Approve` and the recipient's opt-in or request in `Eligibility Evidence`. To revoke, replace `Approve` with `Revoke` or clear the row. A revoked or expired version requires a new draft. A published email address is contact evidence. Gmail outreach also needs eligibility for the planned message. [Gmail program policies](https://support.google.com/mail/answer/16734397)
3. Run `send-approved` while dry-run is enabled. It imports approval state and reports eligible counts. Use your own mailbox for the first live test and set the required Gmail OAuth settings. A real send requires `OUTREACH_DRY_RUN=false`, the `--live` argument, and the database sender switch. Confirm all staging and reviewer checks before using `sender-enable`.
4. Run `sync-sheets` to publish statuses. `Sent` means Gmail accepted the submission. An uncertain outcome remains blocked from automatic resubmission.

For a reviewed edit, run `revise-draft <channel-id> <reviewed-json-file>`. Use JSON fields `status` set to `draft`, `subject`, `body`, and `evidence_ids` from the current evidence. The revision uses the currently verified contact and publishes a new approval token on the next sync.

To obtain Gmail OAuth credentials, download a **Desktop app** OAuth client JSON from your Google Cloud project. Then run the interactive helper and authorize the correct sending mailbox when Google opens. This only configures OAuth. The DB switch and dry-run remain in their current states.

```powershell
& $scoutPython -m pip install -e '.[gmail-setup]'
& $scoutPython scripts\configure_gmail.py 'C:\path\to\desktop-oauth-client.json' --sender 'you@example.com'
```

```powershell
& $scoutPython -m channel_scout.cli send-approved
& $scoutPython -m channel_scout.cli sender-pause
& $scoutPython -m channel_scout.cli send-status
```

Use `suppress address@example.com` to record an opt-out. Use `send-status` to find a pending attempt's RFC 5322 Message-ID. Check the sending mailbox and reconcile it with `resolve-send <draft-id> --gmail-id <provider-message-id>` or `resolve-send <draft-id> --confirmed-not-sent` only when there is affirmative evidence the previous attempt was never submitted. A missing search result is insufficient evidence. Pause before a database restore and reconcile mail submitted since the backup before resuming.

## Test and evaluate

```powershell
$env:CHANNELSCOUT_TEST_POSTGRES = '1'
& $scoutPython -m pytest -q
& $scoutPython scripts\evaluate.py
```

Tests run on disposable schemas. The evaluation script calls your configured model on synthetic facts and reports machine-checked schema, abstention, banned phrases, and latency. Add `--review-file logs\synthetic-review.json` after creating the ignored `logs` directory to save synthetic drafts for human review. Use `--target fallback` after configuring an Ollama fallback. Confirm factual grounding and suitability with a representative labeled holdout before live outreach. Model evaluation never calls Gmail.

### Personalized outreach

ChannelScout chooses Single Format when a reviewed format or three consistently classified recent uploads support it. Uploads longer than three minutes count as long-form for this purpose. A short duration alone cannot identify a Short. A short upload also needs a Shorts tag. The sample describes recent uploads only. Otherwise a median observed gap of at least 21 days selects Slow Uploads. At least three publication dates with all observed gaps of 14 days or less select Normal Uploads. Other channels use Default. Cadence uses distinct public upload dates within 90 days.

The writer receives the category example, the editing offer, recent public titles and description excerpts. It proposes an editing idea grounded in that text. The application adds Abdullah’s portfolio links, trial offer and signature. A title-based fallback is recorded separately when the model cannot produce a grounded paragraph. Draft versions retain their category in the fingerprint. Rewritten drafts require approval again.
