<p align="center">
  <img src="assets/branding/channel-scout-mascot.png" width="200" alt="ChannelScout mascot, a purple robot detective with a magnifying glass">
</p>

<h1 align="center">ChannelScout Agent</h1>

<p align="center">
  YouTube lead discovery and approval-based email outreach for video editors.
</p>

<p align="center">
  <img alt="Python 3.12+" src="https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&amp;logoColor=white">
  <img alt="LangGraph" src="https://img.shields.io/badge/LangGraph-1C3C3C">
  <img alt="PostgreSQL" src="https://img.shields.io/badge/PostgreSQL-4169E1?logo=postgresql&amp;logoColor=white">
  <img alt="Google Sheets" src="https://img.shields.io/badge/Google%20Sheets-34A853?logo=googlesheets&amp;logoColor=white">
</p>

<p align="center">
  <a href="#scout-workbook">Workbook guide</a> ·
  <a href="#scout-workflow">Workflow</a> ·
  <a href="#scout-quick-start">Quick start</a> ·
  <a href="#scout-deployment">Deployment</a> ·
  <a href="#scout-project-docs">Project docs</a>
</p>

ChannelScout finds YouTube leads through keyword searches and accepts channels pasted into Google Sheets. It prioritizes leads with public business emails and drafts personalized outreach from channel evidence. PostgreSQL stores channel IDs, draft versions, approvals, and send history.

<a name="scout-workbook"></a>
<h2 align="center">Workbook guide</h2>

| Tab | What to do |
| --- | --- |
| `Settings` | Open **Open next empty lead row** and find input examples. Edit the sender profile and use the **Yes / No** controls to pause discovery or drafting. |
| `Keywords` | Enter a niche and one or more search phrases on the same row. Adjust geography, subscriber bounds, search mode, and other filters per row. |
| `Leads` | Paste a new channel on the next empty lead row. On an existing row, enter a missing or corrected address in **Outreach email (AK)**. |
| `Outreach` | Read personalized drafts, see delivery status, and find manually imported channels using the purple **Added by Abdullah** label. |
| **Approval** in `Leads` | Review the address, subject, and body. Choose **Approved** beside **Outreach email** when the recipient requested or opted in to the outreach. Choose **Not approved** to withdraw approval. |
| `Run Log` | Check raw search hits, unique channels, new leads, contacts found, and job outcomes. |

**Lead priority.** Green highlights a verified public contact or a manual contact with a draft awaiting approval. Blue marks a standard lead. Amber indicates review, such as uncertain location or unavailable subscriber counts. Light red marks an excluded lead when it appears in the workbook. Check **Selection Status**, **Selection Reason**, and **Contact Status** for the underlying decisions.

**Email source.** In the **Outreach email** cell, green marks an address found by ChannelScout and yellow marks a manually entered address. A valid manually entered address is read on the next drafting run. ChannelScout uses channel evidence to personalize the message when available and can use a short template for manual contacts when a grounded draft is unavailable.

**Archive a lead.** In **Lead action**, choose **Archive — No email**, **Archive — No reply**, or **Archive — Other**. The next Sheets sync hides it from the default Leads view and saves the reason in PostgreSQL. The channel ID and outreach history are retained to prevent the same channel from returning as a new lead. Archived leads are skipped for drafting and sending. To restore one, show archive values using the column filter, select **Active**, then hide the archive values again. Any future send needs a fresh draft and approval. Use **Lead action** to archive and keep the sheet row intact.

### Paste a lead

In **Settings**, use **Open next empty lead row**. Paste values into the existing Leads columns below the current list, one channel per row. Leave the managed Channel ID and Approval cells blank.

| AB · Niche | AC · Channel Name | AD · Channel URL or @handle | AK · Outreach email | BA · Outreach Status |
| --- | --- | --- | --- | --- |
| Travel | Trailside Studio | `@TrailsideStudio` | `hello@example.com` | Leave blank. ChannelScout fills this in. |

An address and a channel name or YouTube reference are required. The niche is optional. A link or handle is the fastest way to confirm the channel. The hourly job checks the Leads table at **:10 Pakistan time**, looks up recent public uploads, and prepares a draft for review. Imported channels have a purple **Added by Abdullah** label in Leads and Outreach.

If **Outreach Status** shows **Already in Leads or archived**, use the original lead row. Add or correct the address in **Outreach email (AK)**. A changed address needs a new draft and a fresh approval. To work an archived lead again, show it using the **Lead action** filter and choose **Active**. [Operator instructions](docs/operations.md#paste-new-leads-and-handle-duplicates)

### Keyword fields

| Field | Accepted values and behavior |
| --- | --- |
| **Niche** and **Keyword** | Use one niche such as `Gaming` and separate phrases with commas or line breaks, for example `indie game reviews, speedrunning commentary`. Each phrase gets its own search and shares the row's filters. |
| **Enabled** | `TRUE` or `Yes` runs the row. `FALSE`, `No`, or blank skips it. |
| **Search Mode** | **Channel** searches for channels directly and is the default. **Video** searches videos and collects their creator channels. |
| **Target Format** | Optional preference such as `Podcast`, `Interview`, or `Tutorial`. It is recorded for review. |
| **Country** and **City / Town** | Enter country names or codes, such as `USA, UK, Poland, Australia`. Use commas or line breaks. Each phrase is searched separately for each country. A city applies to all countries on the row. Use separate rows for different cities or filters. Leave both fields blank for no target area. |
| **Location Policy** | **Review uncertain** is the default and sends ambiguous matches to review. **Confirmed only** excludes them. |
| **Min Subscribers** and **Max Subscribers** | Blank uses 1,000 through 1,000,000 inclusive. Enter whole numbers to override either bound. |
| **Excluded Countries** | Blank uses `BD, IN, PK` with an exception for the explicitly targeted country. Enter a comma-separated custom list or `None` to clear the default exclusions. |

See the location guide for examples and how the job evaluates the creator’s stated location. [Location and outreach guide](docs/location-and-outreach.md)

<a name="scout-workflow"></a>
<h2 align="center">How the workflow runs</h2>

```mermaid
flowchart LR
    K["Sheets: Settings and Keywords"] --> D["LangGraph: discovery"]
    Y["YouTube Data API"] --> D
    T["Sheets: Paste new leads"] --> I["Hourly channel lookup"]
    Y --> I
    I --> P
    D --> P[("PostgreSQL")]
    P --> W["LangGraph: contact lookup and drafting"]
    W <--> M["Groq or local Ollama"]
    W --> P
    P --> L["Sheets sync: Leads, Outreach, and Run Log"]
    L --> R["Human review in Sheets"]
    R --> A["Protected Approval dropdown in Leads"]
    A --> S["Scheduled sender"]
    P <--> S
    S --> G["Gmail API"]
    L -->|Manual email and archive inputs| W
```

1. **Collect leads.** Automatic discovery applies keyword, subscriber, geography, and activity filters. It requires at least one public upload in the previous 90 days and counts Shorts and long-form uploads. The hourly job looks up explicitly pasted channels independently of discovery. Both paths use one database record per YouTube channel ID.
2. **Find contact evidence.** ChannelScout checks public channel descriptions. For qualifying channels it can also look for a consistent business address across recent video descriptions, or check configured creator-owned contact sites. It keeps the source URL and leaves ambiguous or missing addresses for review.
3. **Draft and validate.** The model gets a system prompt, the editing offer, and short channel-specific evidence. It writes the subject and body or abstains. Python validates the structured output and references. Search, qualification, and sending use application rules.
4. **Review and send.** The owner reviews the recipient, subject, and body, then selects **Approved** beside **Outreach email** in the Leads review layout. The approval is tied to that draft version. A changed recipient or draft version needs fresh approval. With live sending enabled, eligible drafts can send during the **1:00–2:00 a.m. Pakistan time** window. A publicly listed address provides contact evidence. Sending additionally requires eligibility for the planned outreach.
5. **Record the outcome.** The sender uses PostgreSQL to prevent duplicate first-touch submissions by channel or recipient. **Sent** means Gmail accepted the message. The next sync displays the recorded send time when available. Uncertain submissions go to **Needs Review** for reconciliation.

The sender defaults to paused and dry-run. The operator runbook covers protected approvals, Gmail OAuth, caps, suppression, and recovery. [Approval and sending instructions](docs/operations.md#owner-approval-and-sending)

<a name="scout-quick-start"></a>
<h2 align="center">Quick start</h2>

| Dependency | Purpose |
| --- | --- |
| Python 3.12+ and PostgreSQL | Run the CLI jobs and store persistent lead, draft, and delivery state. PostgreSQL can run locally or on Supabase. |
| YouTube Data API v3 | Discover public channels and videos using an API key. |
| Google Sheets API | Read inputs and sync results using a service account with Editor access to the workbook. |
| Groq or Ollama | Generate drafts. The template uses Groq with `openai/gpt-oss-20b`. Ollama can run on the job host as the primary model or an optional fallback for Groq. |
| Gmail API | Required for live sending. Authorize the sending mailbox separately using send-only OAuth. |

Run from the repo root in PowerShell.

```powershell
python -m venv .venv
$scoutPython = '.\.venv\Scripts\python.exe'
& $scoutPython -m pip install -e '.[test]'
if (-not (Test-Path -LiteralPath '.env')) { Copy-Item '.env.example' '.env' }
```

Use the [environment template](.env.example) to fill in your local `.env`. Keep credentials in the ignored `.env` or your deployment’s secret settings. Apply the migrations with a maintenance login and use a restricted PostgreSQL login for job execution. Share the workbook with the Sheets service account and follow the setup steps in the runbook. [Operator runbook](docs/operations.md#local-setup)

Once the database and credentials are configured, run this discovery-to-draft check.

```powershell
& $scoutPython -m channel_scout.cli doctor
& $scoutPython -m channel_scout.cli setup-sheets
& $scoutPython -m channel_scout.cli discover
& $scoutPython -m channel_scout.cli sync-sheets
& $scoutPython -m channel_scout.cli draft
& $scoutPython -m channel_scout.cli sync-sheets
```

`setup-sheets` prepares the base headers, Settings, and priority colors. For an existing review workbook, the inline workflow uses the **Outreach email** and **Lead action** columns on `Leads`. The inline layout uses a protected **Approval** dropdown. Base workbooks can use the protected legacy Approvals tab. [Approval dropdown setup](docs/operations.md#install-the-approval-dropdown-for-legacy-workbooks)

<a name="scout-deployment"></a>
<h2 align="center">Scheduling and deployment</h2>

- **Preparation runs every 20 minutes when enabled.** The sequence is `discover --rolling`, `draft --prepare-cycle --scope public`, then `sync-sheets --drain`. The number of new leads depends on quota, keyword matches, filters, and already-known channels.
- **Hourly drafting runs at :10 Pakistan time.** The job checks pasted leads and prepares drafts for existing leads with manual or verified public addresses. It can run while preparation is suspended.
- **Sender checks run during the nightly window.** `send-approved --scheduled` checks every five minutes from **1:00 to 1:55 a.m. Pakistan time** in the documented schedule, within the 1:00–2:00 a.m. window enforced in code. Approval queues an eligible draft for that window.
- **The Render Blueprint defines three cron jobs.** Preparation, hourly drafting, and sending share PostgreSQL on Supabase and use Google Sheets as the operator interface. The jobs run the Python CLI. [Deployment and job schedules](docs/operations.md#cloud-deployment-for-the-nightly-schedule)

<h2 align="center">Project layout and verification</h2>

The application code lives in `src/channel_scout`. The package entry points still support `channel-scout`, `python -m channel_scout.cli`, and the imports used by the operational scripts.

| Source area | Where to start |
| --- | --- |
| [`cli/`](src/channel_scout/cli/) | `arguments.py` defines flags, `entrypoint.py` dispatches commands, and `scheduled.py` coordinates jobs and their runtime budgets. |
| [`workflows/`](src/channel_scout/workflows/) | `discovery.py` and `drafting.py` define the LangGraph graphs. The cycle modules select work, and the drafting modules handle contacts, evidence, and copy. |
| [`manual_intake/`](src/channel_scout/manual_intake/) | `importer.py` checks pasted Leads rows. `youtube.py` resolves a channel reference and reads its public uploads. |
| [`sheets_sync/`](src/channel_scout/sheets_sync/) | `sync.py` reconciles Sheets and PostgreSQL. `operator_inputs.py` reads human edits, `bindings.py` sets protected approval bindings, and `projection.py` updates drafts and their bindings together. |
| [`operator_settings/`](src/channel_scout/operator_settings/) | Reads the operator controls and defines the default Settings tab instructions and formatting. |
| [`outreach/`](src/channel_scout/outreach/) | `approvals.py` checks the exact reviewed recipient and draft. `sender.py` handles the nightly send window, delivery claims, and retry outcomes. |
| [`db/`](src/channel_scout/db/) | `connection.py` manages the PostgreSQL session and locks. `leads.py`, `drafts.py`, and `delivery.py` group the corresponding queries behind the `Database` interface. |
| [`integrations/`](src/channel_scout/integrations/) | Provider clients for YouTube, Sheets, Gmail, and drafting models, with shared HTTP retry and error handling. |
| [`domain/`](src/channel_scout/domain/) | Common keyword, location, lead selection, contact, and draft validation rules. |
| [`config.py`](src/channel_scout/config.py) and [`pitches.py`](src/channel_scout/pitches.py) | Runtime configuration and Abdullah’s outreach examples and pitch selection rules. |

| Supporting files | What’s there |
| --- | --- |
| [`migrations/`](migrations/) | PostgreSQL schema and versioned updates, including archiving and pasted-lead tracking |
| [`scripts/`](scripts/) | Workbook setup, Render and Windows jobs, approval menu, and model evaluation |
| [`tests/`](tests/) and [`evals/`](evals/) | Regression tests and synthetic drafting cases |
| [`assets/branding/`](assets/branding/) | ChannelScout mascot artwork |
| [`docs/`](docs/) | Operations, location rules, and architecture |

Run `python -m pytest -q` in the virtual environment. Set `CHANNELSCOUT_TEST_POSTGRES=1` with a disposable test database login to include PostgreSQL integration tests. The model evaluation script calls the configured model using synthetic channel facts and measures output validation, abstention, and latency. [Test and evaluation instructions](docs/operations.md#test-and-evaluate)

<a name="scout-project-docs"></a>
<h2 align="center">Project docs</h2>

- [Operator runbook](docs/operations.md) for setup, credentials, scheduling, approval, and recovery.
- [Location targeting and outreach review](docs/location-and-outreach.md) for filter behavior, location evidence, and the optional Excel-compatible CSV export.
- [Production architecture plan](docs/production-architecture.md) for design rationale, guardrails, and release gates.
- [Implementation plan](docs/implementation-plan.md) for the original project and database design.
