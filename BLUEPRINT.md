# BLUEPRINT.md — Keepword (free, clean-room Bond clone)

**Keepword** is a free, open-source, clean-room reverse-engineered clone of
Bond (bondapp.io). It is not affiliated with, endorsed by, or sponsored by
Bond App, Inc. The name "Bond" is used here only to identify the product
that was studied. No Bond code, text, logos, or assets are used anywhere in
this project.

## Name decision

The clone is called **Keepword** — "keep your word": the product's core is
tracking promises and commitments until they are kept. It is a coined
compound, pronounceable, and no exact-match product of the same kind was
found in the name checks below.

### Names checked and rejected (16 Dec 2026, web search each)

The December 2026 AI-agent naming space is saturated; every steward /
chief-of-staff / promise synonym checked was already a well-known project
of the same kind. All of these were rejected:

Steward, Chamberlain, Docket, Adjutant, Seneschal, Errand, Officium,
Liaison, Workstead, Taskmind, Majordome, Reeve, Daywarden, Taskwarden,
Debeo, Understudy, Heed, Tendly, Owekeeper, Neverdrop, Promitto,
Sponsio, Intendant, Duewarden, Pratijna.

Notes on the closest calls: Promitto is an iOS promise-tracking app
(promitto.app, "Make a few promises to yourself each day"); Sponsio is
SponsioLabs/Sponsio, an AI-agent safety layer (PyPI `sponsio`);
Intendant is intendant-dev/Intendant, an AI agent controller with
approvals and a macOS app; Duewarden is a live SaaS (duewarden.co.za);
Pratijna returned no exact product but is phonetically close to Prajna /
prajna.ai, an agentic AI platform in the same space. Keepword was chosen
as a coined compound with no exact-match collision found. A full trademark
search was not done; confirm the name before any public launch naming.

## Goal

Match Bond's level first (Denny's rule, level 1), then — only once at
that level — add or edit features per public/company demand (level 2).
Bond was chosen as a target precisely because it is software, not closed
model weights, so its level CAN be matched: the observable product is an
ingest → extract → prioritize → surface → approve loop over email, chat
and meeting notes, with a model layer that can be swapped.

## Research summary (see RESEARCH_ORIGINAL.md for evidence)

- Bond: AI manager / self-updating prioritized to-do list from email,
  Slack, calendar, meeting notes. P0–P3 bands; Active / Monitoring /
  Snoozed / History; promise tracking; morning brief; meeting prep;
  follow-up drafts in your voice; delegation with approval; Ask Bond chat;
  urgent nudge; end-of-day summary.
- Approval gate is the central safety behaviour: nothing is sent, done or
  deleted without human approval; Bond drafts, the human approves.
- Pricing $49/mo (20,000 credits), $99/$199 tiers, 14-day trial with card
  up front, auto-upgrade on by default, no free plan. The clone is free:
  no credits, no paywall, local-first.
- Mac app (v0.1.6, bundle `io.bondapp.desktop`, Electron 44.11.2, macOS
  13.0+, Apple Silicon) + web app + Slack + iMessage. No Windows app.
  The native module ships for Windows/Linux/macOS, so cross-platform is
  in the original's own shape. The clone is cross-platform from day one
  (Windows / Mac / Linux, Python).
- Bond MCP: remote server `https://app.askbond.ai/api/mcp` (Streamable
  HTTP, OAuth, no API key, same credits as the app). Exact tool list is
  NOT published (behind sign-in) — the clone's MCP tools are designed
  from observable behaviour and labelled as such; no tool names are
  invented as Bond's.
- In-app evidence names AWS Bedrock, Deepgram and ElevenLabs in Bond's
  stack; the user picks Auto / Claude / Gemini / OpenAI model family.
  The clone's model layer is provider-agnostic: mock (offline demo),
  Ollama (local), user-supplied API keys (never hardcoded).

## Level 1 parity checklist (20 capabilities)

Status: ✅ done in v1 · 🟡 partial in v1 · ⬜ not yet.

| # | Original capability (Bond) | v1 status | Notes |
|---|---|---|---|
| 1 | Ingest email (Gmail, read-only) | ✅ | IMAP read-only connector + Gmail API shape; sample loader for demo/tests; no credentials in repo |
| 2 | Ingest Slack messages | ✅ | Slack Web API client shape + sample loader; token from env only |
| 3 | Import meeting notes (Granola/Fireflies/Fathom equivalents) | ✅ | Markdown/JSON notes importer (any notes file); provider-specific parsers are later work |
| 4 | Extract to-dos from messages/notes | ✅ | Deterministic rule-based extractor (commitment/request patterns, due dates, owners); model provider can re-rank/extract when configured |
| 5 | Extract and track promises ("I'll send it Friday") incl. what others owe you | ✅ | Promise model with promisor/promisee/due/evidence; tracked until done |
| 6 | Prioritized list, P0 Critical / P1 High / P2 Medium / P3 Low | ✅ | Scoring from due urgency + source weight + promise flag + explicit priority words; bands + ordered list |
| 7 | Continuous update: re-order as things change, check off when done | ✅ | Re-ingest merges by source fingerprint; completion evidence auto-checks items; history kept |
| 8 | Views: Active / Monitoring / Snoozed / History + counters | ✅ | Store + CLI list with those views; counters (surfaced / done today / cleaned) |
| 9 | Each to-do linked back to its source message/call, tagged by area | ✅ | Every item keeps source ref, area tag, source-app tag |
| 10 | Due labels: Now / Today / This week / Later | ✅ | Due bucketing from parsed due dates |
| 11 | Morning brief (what changed overnight, who's waiting, what's blocked, what first) | ✅ | `brief` command; pure function over the store |
| 12 | Meeting prep (who, last discussion, what you promised them) | ✅ | `prep <person>` from stored promises + notes |
| 13 | Follow-up drafts in your voice; you send / change / skip | ✅ | Draft generator (template + model provider when configured); live senders behind the approval gate: Gmail SMTP + Slack `chat.postMessage`, mock transport by default (records only), live only with `--transport live` and env credentials; refused unless the draft is approved; every send audit-logged |
| 14 | Delegation (pick who, hand-off note, Slack/email/link, tracked under Monitoring) | ✅ | `create_delegation`: hand-off draft + to-do moved to Monitoring; sent after approval through the same live senders (mock by default); stays tracked under Monitoring after sending |
| 15 | Ask Bond chat across email/Slack/meetings/tasks | ✅ | `ask` command + MCP `ask` tool over the local store (mock provider offline; Ollama/API when configured) |
| 16 | Human approval before anything is sent / done / deleted | ✅ | ApprovalGate: drafts are pending until explicit approve(); every decision audit-logged; destructive actions blocked by default; `send_approved` refuses pending/denied drafts |
| 17 | Urgent nudge (popup when something urgent arrives) | ✅ | Urgency detection (P0 or overdue, active only) + pluggable notifiers: Windows toast (PowerShell + WinRT), macOS Notification Center (osascript), Linux notify-send, console fallback, mock recorder for tests; non-urgent items never fire |
| 18 | End-of-day summary (done, not done + why, where time went, tomorrow) | ✅ | `summary` command; pure function over the store + history |
| 19 | MCP server interface (parity with Bond MCP) | ✅ | Stdio JSON-RPC MCP server: initialize, tools/list, tools/call (`list_todos`, `get_todo`, `search_todos`, `ask`, `add_todo`, `create_draft`, `approve_draft`, `send_draft`, `get_brief`); resources `keepword://todos`, `keepword://brief`. Local-first, no account, no credits. Bond's exact tool list is unpublished, so these are Keepword's tools, designed from observable behaviour. |
| 20 | Model-agnostic layer (Auto / Claude / Gemini / OpenAI in Bond) | ✅ | Provider interface: Mock (offline, default), Ollama (local), user-supplied API key (OpenAI-compatible endpoint, key from env only, never hardcoded) |
| 21 | Calendar sync (Google Calendar + Outlook, read-only) | ✅ | ICS feeds (Google secret iCal / Outlook published link), Google Calendar API v3, Microsoft Graph calendarView — all read-only, tokens/URLs from env only; mock sample events for demo/tests; events feed meeting prep + morning brief and their descriptions extract to-dos like any source |
| 22 | Voice conversations (BondBot equivalent) | ✅ | Voice-in → Ask → voice-out wired through `voice` command and `ask --voice`; mock provider (scripted in, recorded out) by default; local provider = system TTS (macOS `say` / Linux espeak/spd-say / Windows System.Speech) + local STT from an audio file (whisper CLI or Vosk, no cloud, no key). **Live mic capture implemented (v0.4.0):** `listen` command captures the mic live in 100 ms chunks (16 kHz mono int16) via optional `sounddevice` (then PyAudio), stops on silence (1.5 s) or max length (30 s), transcribes locally, answers and speaks the reply; refuses cleanly with the exact missing piece (mic / capture library / STT engine) instead of pretending to listen. Honest remaining limit: a real mic + real STT engine are only verified on a real desktop, not on this VM — the live path is proven here by the mock pipeline (MockMicSource + MockSTT) and the refusal paths. |
| 23 | Routines that run on their own (Daily Briefing, Meeting Prep, 24h Follow-up Checker, Evening Shutdown, Weekly Priorities & Goals, Balls Dropping, Goal Chaser, People Slipping, Post-meeting debrief, What you said you'd do + custom routines in plain language) | ✅ (v0.5.0) | `routines.py`: local scheduler (daemon loop + `run_due_routines` cron entry point), state in `~/.keepword/routines.json` (no double-runs); `parse_routine` turns plain language into schedule + action; routines only brief/notify/draft, never send |
| 24 | Focus mode (holds non-urgent messages, interrupts only when needed) | ✅ (v0.5.0) | `focus.py` + `notify.py`: `focus start <minutes>` holds non-urgent notifications in the store queue, delivers them as one digest on end/expiry; P0/overdue still interrupt via the single `notify_focus_aware` choke point |
| 25 | Undo + reasoning shown when an item is checked off | ✅ (v0.5.0) | `store.py`: snapshot-based undo (last 50 ops, persisted) for check-off / snooze / delegate / priority change / delete; auto check-offs record the reason on the to-do (`done_reason`) and the history entry; `history` command shows it |
| 26 | "Company brain" — learns your work (who matters, what you're working on, what you promised) | ✅ (v0.5.0) | `brain.py`: pure local computation over the store — `person_profile`, `who_matters`, `slipping_people`, `area_summary`, `what_matters_now`; no network, no models |
| 27 | Outlook email, Teams / iMessage / Discord chat ingest | ✅ (v0.5.0) | `outlook_mail.py` (IMAP + Graph, read-only), `teams.py` (Graph chat read; Bond itself lists Teams as "coming soon", so this is ahead of the original), `imessage.py` (read-only sqlite of the macOS Messages DB), `discord_ingest.py` (REST via urllib, bot token from env) — all wired into `ingest.py` / `run` flags |
| 28 | Meeting-notes ingest — Granola / Fireflies / Fathom, native | ✅ (v0.5.0) | `notes_parsers.py`: native parsers for all three export formats + API connectors with credential slots (`KEEPWORD_GRANOLA_API_KEY` etc.); export-file parsing is free, no key |
| 29 | Docs / tasks two-way sync — Notion, Linear, Jira, Asana, Todoist, ClickUp, monday.com, Trello | ✅ (v0.5.0) | `tasks_sync.py`: one `SyncAdapter` interface + all 8 adapters (REST/GraphQL via urllib, tokens from env); full two-way pull/push, newest-wins conflicts, state in `~/.keepword/sync_state.json`; pull never deletes local to-dos |
| 30 | Sales — HubSpot, Attio | ✅ (v0.5.0) | `crm.py`: HubSpot + Attio clients (read + write-back) with credential slots; `person_context` links CRM contacts/deals to local to-dos/promises for meeting prep; unconfigured/failing CRM is a note, never a crash |
| 31 | Team / leader view — each person has their own list; leaders see what's slipping | ✅ (v0.5.0) | `team.py`: local aggregation over teammates' stores (`~/.keepword/team/<person>/store.json` or `KEEPWORD_TEAM_DIR`) — per-person roll-ups + everything slipping across the team; read-only, no server, no account |
| 32 | MCP server, remote (Streamable HTTP, one URL for any client) | ✅ (v0.5.0) | `mcp_http.py`: stdlib Streamable HTTP server sharing the stdio tool registry (one registry, both transports); bearer token auth (`KEEPWORD_MCP_TOKEN` / `~/.keepword/mcp_token` 0600); full OAuth2 with a public client is out of scope for a local free tool — documented, not faked |
| 33 | Model choice — Auto / Claude / Gemini / OpenAI | ✅ (v0.5.0) | `providers.py`: `auto` (Ollama → mock, free), named local models (`ollama:llama3.1`), endpoint aliases, `list_models` / `provider_status`; **bring-your-own-key** `AnthropicProvider` / `GeminiProvider` / `OpenAIProvider` (keys from env only, never stored; missing key raises plainly, never silently falls back) |
| 34 | Follow-up drafts "in your voice" | ✅ (v0.5.0) | `style.py` + `approval.py`: learns greeting/closing, sentence length, phrases, formality from the user's own sent mail (local `~/.keepword/style.json`, never sent anywhere); `draft_follow_up` / `draft_delegation` apply the learned style |
| 35 | Platforms — Mac app, web app, Slack app, iMessage | 🟡 partial (v0.5.0) | Web dashboard (`webapp.py`, localhost, approve/deny only — no send endpoint) and self-hosted Slack app (`slack_app.py`, Events API + slash commands, free tunnel) are done; the engine runs on Windows/Mac/Linux CLI + MCP. **Not done:** native Mac GUI app and iMessage app — they need an Apple Developer account (paid, identity-verified), which no key slot can provide |

**v0.5.0 tally: 34 done, 1 partial, 0 not yet** (of the 35; the v1 22 plus the 13 added in v0.5.0 — routines, focus, undo, company brain, Outlook/Teams/iMessage/Discord, native meeting-notes parsers, 8-way task sync, HubSpot/Attio, team view, MCP HTTP, BYOK model choice, drafts in your voice, web dashboard, Slack app).

Correction history: the first tally line said "15 done" while the table showed 17 done + 3 partial — a miscount, corrected to 17 done on 16 Dec 2026. Items 13, 14, 17 were completed the same day (live senders, delegation send, OS nudges). Calendar sync (21) and voice (22) were moved from Level 2 to Level 1 on 16 Dec 2026 on Denny's correction — they are original Bond features, so they belong in "match the original first", not in Level 2. Live mic capture (the remaining gap inside item 22) was implemented the same day (v0.4.0): `listen` command, optional sounddevice/PyAudio capture, mock pipeline + refusal-path tests; real mic + real STT still only verified on a real desktop. **v0.5.0 (16 Dec 2026 evening): the 16 Dec deep comparison found 31 original features — 16 done, 7 partial, 8 missing. Denny asked to finish them all, and corrected the "skip paid-only" rule: nothing is skipped — paid features are built as bring-your-own-key slots (free by default, your own key activates the paid path; we never buy keys, never store them). All 7 partial + 8 missing were built (rows 23–35 above); the only remaining partial is the native Mac GUI / iMessage app surface, which needs an Apple Developer account.**

## Level 2 additions (only after Level 1)

Level 2 is ONLY things beyond the parity bar — work that starts once
Level 1 matches the original. Most of what was listed here on 16 Dec
2026 (routines, team leader view, desktop / web / Slack apps, task
sync, HubSpot/Attio, Teams, Discord, iMessage bridge, Granola/Fireflies/
Fathom-native parsers) turned out to be original Bond features and was
moved to Level 1 in v0.5.0 the same day, on Denny's rule. What remains
in Level 2: the native Mac GUI app and iMessage app (need an Apple
Developer account), cloud sync, screen-context suggestions,
auto-update, and anything genuinely beyond the original.

Note: calendar sync and voice were first listed here by mistake and
moved to Level 1 on 16 Dec 2026 (Denny's correction) because they are
original Bond features — Level 1 is "match the original first".

## v1 vs later

| | v1 | v0.5.0 | Later |
|---|---|---|---|
| Sources | Gmail IMAP read-only, Slack API, notes files, samples, calendar (ICS/Google/Outlook, read-only) | + Outlook mail (IMAP + Graph), Teams, iMessage (macOS), Discord, Granola/Fireflies/Fathom native | — |
| Model | Mock (offline), Ollama, user API key | + auto picker, named local models, Claude / Gemini / OpenAI with your own key | — (same interface; more providers only) |
| Interface | CLI + MCP stdio server | + MCP over HTTP, web dashboard, Slack app, routines daemon, focus mode | Native Mac GUI app, iMessage app (need Apple Developer account) |
| Sending | Live senders (Gmail SMTP + Slack), approval-gated, mock transport by default | — (same gate; more channels only) | — |
| Nudges | OS notifications (Windows toast / macOS / notify-send), mock + console fallback | + focus mode holds non-urgent ones | — |
| Voice | Mock + local (system TTS + local STT from file) + live mic capture (`listen`: sounddevice/PyAudio, local STT, system TTS) | + drafts in your voice (style learned locally) | Real mic + real STT engine verified only on a real desktop, not on this VM |
| Storage | Local JSON store, human-readable | + undo stack, team stores, sync state, style profile | Optional sync; store stays local-first |
| Cost | Free, no credits, no account | Free by default; paid paths need YOUR OWN key (never bought, never stored) | Free |

## Architecture

```
sources ──► ingest ──► extract ──► prioritize ──► store ──► surface
  Gmail        IMAP/        rule-based +     P0–P3       JSON file    CLI list/
  Slack        API/         model provider   scoring +   + history    brief /
  notes        files        (mock/Ollama/   due buckets              prep /
                            user key)                                summary / ask
                                            ▲                        ▲
                                            │                        │
                                     approval gate ◄── drafts ───────┘
                                     (approve/deny, audit log)
                                            │
                                     MCP server (stdio JSON-RPC)
                                     exposes the same store/tools
```

Loop: ingest → extract → prioritize → store → surface. On every new
ingest the list is re-ranked; completion evidence checks items off; the
human approves anything that would send, do, or delete. Approved drafts
send through the live senders (mock transport by default); urgent items
fire an OS nudge; calendar events feed prep and the brief; voice turns
run listen → ask → speak. Nothing leaves the machine without approval.

Latency tricks (same class as the original's): the extractor is
deterministic and fast (no model call needed for the common patterns);
the model provider is consulted only for ambiguous text and for Ask;
the store is a single local JSON file so reads are instant.

## Platform mapping

| Original | Keepword v1 |
|---|---|
| Mac app (Electron, Apple Silicon) | Python CLI, runs on macOS (Intel + Apple Silicon) |
| Web app | Local web dashboard (`web` command, localhost) |
| Slack app | Self-hosted Slack app (`slack-app` command) + Slack Web API connector (token from env) |
| iMessage | iMessage ingest (read-only, macOS Messages DB); iMessage *app* needs an Apple Developer account |
| Windows app (none) | Windows supported from day one via CI |
| Bond MCP (remote, OAuth, credits) | Local MCP stdio server + MCP over HTTP (bearer token), no account, no credits |

## Module list (keepword/)

- `models.py` — Todo, Promise, SourceItem, DraftAction, ApprovalDecision,
  Priority, views; JSON (de)serialisation.
- `extract.py` — rule-based commitment/request extraction, due-date
  parsing, owner/area detection.
- `prioritize.py` — scoring → P0–P3 bands, due buckets, ordering,
  re-ranking, counters.
- `ingest.py` — Gmail (IMAP read-only), Slack (Web API), notes-file
  importer, sample-data loader. Connectors read-only; credentials only
  from environment, never stored.
- `store.py` — local JSON store, fingerprint dedupe, status transitions,
  history log, snapshot-based undo (last 50), focus state, done reasons.
- `approval.py` — ApprovalGate + audit log; destructive actions blocked;
  drafts in your voice (learned style applied to follow-ups/delegations).
- `brief.py` — morning brief, meeting prep, end-of-day summary.
- `providers.py` — ModelProvider interface; MockProvider, OllamaProvider,
  ApiKeyProvider (env key only), auto picker, named local models,
  AnthropicProvider (Claude), GeminiProvider, OpenAIProvider — the paid
  three need YOUR OWN key, never stored, never bought.
- `routines.py` — routine runner: 10 built-ins + plain-language custom
  routines, daemon loop, state in `~/.keepword/routines.json`.
- `focus.py` — focus mode: hold non-urgent notifications, digest on end.
- `brain.py` — company brain: per-person memory, who matters, slipping.
- `team.py` — team / leader view over teammates' local stores.
- `ingest.py` — Gmail (IMAP read-only), Slack (Web API), Outlook mail
  (IMAP + Graph), Teams, iMessage, Discord, Granola/Fireflies/Fathom
  native parsers, notes-file importer, sample-data loader. Connectors
  read-only; credentials only from environment, never stored.
- `tasks_sync.py` — two-way task sync: Todoist, Notion, Trello, Linear,
  Asana, ClickUp, monday.com, Jira (REST/GraphQL, tokens from env).
- `crm.py` — HubSpot + Attio clients (read + write-back), person context.
- `style.py` — writing-style learning from the user's own sent mail.
- `webapp.py` — local web dashboard (localhost, approve/deny only).
- `slack_app.py` — Slack receiver: slash commands + Events API.
- `mcp_http.py` — MCP over Streamable HTTP, shared tool registry.
- `outlook_mail.py`, `teams.py`, `imessage.py`, `discord_ingest.py`,
  `notes_parsers.py` — the ingest-breadth connectors/parsers.
- `send.py` — Transports: MockTransport (records only, default),
  GmailSender (SMTP), SlackPoster (chat.postMessage), LiveTransport
  (routes each channel to its sender); `get_transport("mock" | "live")`.
- `notify.py` — Notifiers: MockNotifier, ConsoleNotifier,
  WindowsToastNotifier, MacNotifier, LinuxNotifier; `find_urgent`
  (P0 or overdue, active only) and `nudge_urgent`.
- `calendar.py` — Calendar sync (read-only): ICS parser + feed
  connector, Google Calendar API v3, Microsoft Graph calendarView,
  mock sample events; `events_to_source_items`.
- `voice.py` — Voice: MockVoiceProvider, SystemTTS (macOS `say` /
  espeak / spd-say / Windows System.Speech), LocalSTT (whisper CLI or
  Vosk, file-based), LocalVoiceProvider; `voice_round_trip`. Live mic:
  MicSource (SoundDevice / PyAudio / mock / none), `listen_once`
  (chunked capture, silence + max-length stop), `LiveVoiceProvider`,
  `live_listen_loop`; `get_mic_source`.
- `mcp_server.py` — MCP over stdio (JSON-RPC 2.0) + the shared tool
  registry used by the HTTP transport too.
- `sample_data.py` — sample email/Slack/notes for the offline demo.
- `demo.py` — offline demo flow.
- `__main__.py` — CLI (`demo`, `doctor`, `run`, `list`, `brief`,
  `prep`, `summary`, `ask`, `mcp`, `mcp-http`, `approve`, `routines`,
  `focus`, `undo`, `history`, `brain`, `team`, `sync`, `crm`,
  `models`, `style`, `web`, `slack-app`).

## Safety & legal notes

- **Approval-gated sending.** Sending exists, but only after explicit
  approval: `send_approved` refuses pending/denied drafts, and the
  default transport is the mock recorder — nothing leaves the machine
  unless the user passes `--transport live` with real credentials
  configured. Every send, refusal, and failure is audit-logged.
- **Never-execute list:** no sending, no deleting, no external state
  changes without approval; no credential storage; no payment details
  anywhere. Calendar sync is read-only (never creates/moves/deletes
  events); voice never sends audio anywhere (local STT/TTS only).
- **Clean-room.** All code in this project was written for this project.
  Bond's bundle facts (bundle ID, version, strings) are recorded in
  RESEARCH_ORIGINAL.md as identification evidence only; no Bond code,
  text, logos, or assets are reproduced.
- **Privacy.** Local-first: the store lives on the user's machine. The
  mock provider sends nothing anywhere. Ollama runs locally. An API-key
  provider sends text only to the endpoint the user configured, only when
  the user configured it.
- **Honest limits.** Bond's exact MCP tool list is unpublished, so
  Keepword's MCP tools are Keepword's own design from observable
  behaviour. Bond's server-side ranking, credit metering, and feature
  quality were not observed (no account, no sign-in). v1 matches the
  observable behaviour, not the unobservable server.
