# Keepword

**The free AI manager for your work** — a clean-room, open-source
reverse-engineered clone of Bond (bondapp.io). Not affiliated with,
endorsed by, or sponsored by Bond App, Inc.

Keepword reads your email, Slack and meeting notes and keeps one
prioritized to-do list that updates itself: it adds to-dos, tracks
promises ("I'll send it Friday"), re-orders as things change, and checks
items off when the work is done. **Nothing is ever sent, done, or
deleted without your approval** — Keepword drafts, you approve.

Free, local-first, no account, no credits, no paywall. Windows, Mac,
Linux.

## Quick start

```bash
python -m keepword demo        # offline demo — no accounts, no network
python -m keepword doctor      # setup check
python -m keepword run --samples   # ingest samples into your list
python -m keepword run --calendar-samples  # + sample calendar events
python -m keepword list       # your prioritized list (P0–P3)
python -m keepword brief      # morning brief (incl. today's meetings)
python -m keepword prep Ana   # meeting prep for a person
python -m keepword summary    # end-of-day summary
python -m keepword ask "what should I do first?"
python -m keepword ask "..." --voice   # ask, then speak the answer
python -m keepword voice --text "..."  # one voice turn: listen → ask → speak
python -m keepword listen      # live mic: speak, get the answer out loud (Ctrl+C to stop)
python -m keepword calendar   # upcoming meetings
python -m keepword draft <todo-id> --to Ana --via slack --address "#general"
python -m keepword approve <draft-id>  # approve a pending draft
python -m keepword send <draft-id>     # send it (mock transport records it)
python -m keepword delegate <todo-id> --to Karthik --via email --address k@example.com
python -m keepword nudge      # OS notification for each urgent item
python -m keepword mcp        # MCP server on stdio (for Claude / Cursor / ...)
python -m keepword mcp-http   # MCP server over HTTP (remote clients)
python -m keepword routines list   # routines that run on their own schedule
python -m keepword routines daemon # run the routine loop (Ctrl+C to stop)
python -m keepword focus start 25  # focus mode: hold non-urgent notifications
python -m keepword undo      # revert the last check-off / snooze / priority change
python -m keepword history   # what changed and why
python -m keepword brain who Ana  # per-person memory, who matters, who is slipping
python -m keepword team      # team / leader view across teammates' stores
python -m keepword sync todoist   # two-way task sync (todoist/notion/trello/linear/asana/clickup/monday/jira)
python -m keepword crm who Ana    # HubSpot / Attio context for a person
python -m keepword models    # usable models + provider status
python -m keepword web       # local dashboard at http://127.0.0.1:8765
python -m keepword slack-app # Slack receiver: /keepword brief, ask, prep
```

The store lives at `~/.keepword/store.json` (override with `--store PATH`).
It is a plain JSON file — human-readable, yours, deletable any time.

## Sources

| Source | How | Config |
|---|---|---|
| Gmail (read-only IMAP) | `python -m keepword run --gmail` | `KEEPWORD_GMAIL_USER`, `KEEPWORD_GMAIL_APP_PASSWORD` (an app password, never your main password) |
| Slack (read-only Web API) | `python -m keepword run --slack` | `KEEPWORD_SLACK_TOKEN`, `KEEPWORD_SLACK_CHANNELS` (comma-separated channel ids) |
| Outlook mail (read-only IMAP) | `python -m keepword run --outlook` | `KEEPWORD_OUTLOOK_USER`, `KEEPWORD_OUTLOOK_APP_PASSWORD` |
| Outlook mail (Graph) | `python -m keepword run --outlook-graph` | `KEEPWORD_OUTLOOK_MAIL_TOKEN` (Mail.Read) |
| Teams chats (Graph) | `python -m keepword run --teams` | `KEEPWORD_TEAMS_TOKEN` (Chat.Read) |
| iMessage (read-only, macOS) | `python -m keepword run --imessage` | none — reads the local Messages database |
| Discord (read-only) | `python -m keepword run --discord` | `KEEPWORD_DISCORD_TOKEN` (own bot), `KEEPWORD_DISCORD_CHANNELS` |
| Granola / Fireflies / Fathom | `python -m keepword run --granola --fireflies --fathom` | export files (no key) or API keys: `KEEPWORD_GRANOLA_API_KEY`, `KEEPWORD_FIREFLIES_API_KEY`, `KEEPWORD_FATHOM_API_KEY` |
| Calendar (read-only) | `python -m keepword run --calendar` | `.ics` feeds: `KEEPWORD_CALENDAR_ICS_URLS` · Google: `KEEPWORD_GOOGLE_CALENDAR_TOKEN` · Outlook: `KEEPWORD_OUTLOOK_CALENDAR_TOKEN` |
| Meeting notes | `python -m keepword run --notes ./notes` | Markdown (`.md`/`.txt`, `## Heading` sections) or JSON files |
| Samples (demo) | `python -m keepword run --samples` | built in, no config |

All connectors are read-only. Credentials come from environment variables
only and are never stored.

## Calendar

`run --calendar` syncs Google Calendar and Outlook (read-only): events
feed meeting prep ("Upcoming meetings with them") and the morning brief
("Today's meetings"), and commitments written in an event's description
are extracted as to-dos like any other source. Three ways in, pick what
you have:

- **.ics feeds** (easiest): Google Calendar's "Secret address in iCal
  format" and Outlook's "Publish calendar" link are plain `.ics` URLs —
  set `KEEPWORD_CALENDAR_ICS_URLS` to comma-separated URLs.
- **Google Calendar API**: an OAuth access token in
  `KEEPWORD_GOOGLE_CALENDAR_TOKEN`.
- **Outlook (Microsoft Graph)**: an access token in
  `KEEPWORD_OUTLOOK_CALENDAR_TOKEN`.

`run --calendar-samples` loads the built-in sample events (offline).
`python -m keepword calendar` lists upcoming meetings. Keepword never
creates, moves, or deletes events.

## Voice

> **Status (17 Dec 2026): voice is implemented but NOT yet tested on a real microphone.** The code, the mock pipeline and the refusal paths are tested (268 tests pass), but no live mic + real speech-to-text run has happened on real hardware yet. Treat `listen` as unproven until a real-mic test passes.

`python -m keepword voice --text "what should I do first?"` runs one
voice turn: listen → ask → speak the answer. `ask --voice` speaks any
answer out loud.

| Voice provider | How | Cost |
|---|---|---|
| `mock` (default) | scripted phrase in (`--script`), reply recorded | free, offline |
| `local` | system TTS out (macOS `say`, Linux espeak/spd-say, Windows System.Speech) + local STT in from an audio file (`--file`, whisper CLI or Vosk) | free, on your machine |
| `live` | real microphone in (see Live mic below) + local STT + system TTS | free, on your machine |

No paid speech APIs, no audio sent anywhere.

### Live mic

`python -m keepword listen` runs live voice turns: you speak, it
transcribes locally, answers from your list, and speaks the reply.
Stop with Ctrl+C. It listens in 100 ms chunks and ends a phrase after
1.5 s of silence (tune with `--max-seconds` / `--silence-seconds`).

Setup (one time, on the machine with the microphone):

```bash
pip install sounddevice        # mic capture (or: pip install pyaudio)
pip install openai-whisper     # local speech-to-text (or set KEEPWORD_VOSK_MODEL)
python -m keepword doctor      # check mic + STT + TTS status
python -m keepword listen
```

- **macOS**: allow microphone access for the terminal (System Settings
  → Privacy & Security → Microphone). System TTS is the built-in `say`.
- **Windows**: allow microphone access (Settings → Privacy →
  Microphone). System TTS is PowerShell `System.Speech`.
- **No mic / no capture library / no STT engine**: `listen` refuses
  cleanly (exit 1) and tells you exactly what is missing — it never
  pretends to have heard anything.
- **Offline check**: `python -m keepword listen --provider mock` runs
  the same mic → STT → Ask → TTS pipeline with scripted audio, no
  hardware needed (this is how CI tests it).

Honest limit: live mic capture and real STT engines are only verified
on a real desktop with a microphone — this project's Linux VM / CI has
no mic and no STT engine, so the live path is proven there by the mock
pipeline and the graceful-refusal paths only.

## Approval gate

Drafts (follow-ups, hand-offs) are created pending. List them with
`python -m keepword drafts`, approve one with
`python -m keepword approve <draft-id>`, then send it with
`python -m keepword send <draft-id>`.

## Sending

Sending only ever happens after explicit approval, and the default
transport is the **mock recorder** — it records what *would* have been
sent and nothing actually leaves the machine. To really send, pass
`--transport live` (or set `KEEPWORD_SEND_TRANSPORT=live`):

- **Email**: Gmail SMTP with the same app password as the read-only
  connector (`KEEPWORD_GMAIL_USER`, `KEEPWORD_GMAIL_APP_PASSWORD`).
- **Slack**: `chat.postMessage` with `KEEPWORD_SLACK_TOKEN`.

A draft needs a channel to send on: `--via email|slack` and `--address`
(email address or Slack channel) when drafting, or `--via`/`--address`
on `send`. Pending or denied drafts are refused, a failed send keeps
the draft approved so you can retry, and every send is audit-logged.

## Nudges

`python -m keepword nudge` pops a real OS notification for each urgent
item (P0 or overdue, active only) — Windows toast, macOS Notification
Center, or Linux `notify-send`, with a console fallback when no OS
notifier is available. Non-urgent items never fire. Use
`--notifier mock` to record instead of showing (tests/demo).

## Model providers

Extraction and prioritization are deterministic — no model needed. A
model is used only for ambiguous text and for Ask / drafts.

| Provider | How | Cost |
|---|---|---|
| `auto` | prefer local Ollama, fall back to mock | free |
| `mock` (default) | deterministic offline replies | free |
| `ollama[:model]` | local Ollama server, named model (e.g. `ollama:llama3.1`) | free |
| `api-key[:alias]` | OpenAI-compatible endpoint (aliases: `lmstudio`, `ollama-openai`, `openrouter`) | your key, your bill |
| `claude` | Claude via Anthropic API | your own `ANTHROPIC_API_KEY` |
| `gemini` | Gemini via Google API | your own `GOOGLE_API_KEY` |
| `openai` | OpenAI API | your own `OPENAI_API_KEY` |

```bash
python -m keepword ask "what am I forgetting?" --provider ollama
python -m keepword models   # what is usable right now, and what each needs
```

Set `KEEPWORD_OLLAMA_MODEL` / `KEEPWORD_OLLAMA_HOST` for Ollama, or
`KEEPWORD_API_KEY` (+ optional `KEEPWORD_API_BASE`, `KEEPWORD_API_MODEL`)
for the API provider. **Bring your own key:** paid providers only work
with a key you supply in your own environment — Keepword never buys
keys, never stores them in the repo, and a missing key is reported
plainly instead of silently falling back to the mock. Everything works
free out of the box with `auto` / `mock` / `ollama`.

## MCP

`send_draft` is also an MCP tool: it sends an approved draft via the
mock transport by default, live only when explicitly requested.

`python -m keepword mcp` serves MCP over stdio (JSON-RPC 2.0): tools
`list_todos`, `get_todo`, `search_todos`, `ask`, `add_todo`,
`create_draft`, `approve_draft`, `send_draft`, `get_brief`; resources
`keepword://todos` and `keepword://brief`. Point any MCP client at it,
e.g. Claude Code:

```bash
claude mcp add --transport stdio keepword -- python -m keepword mcp
```

`python -m keepword mcp-http` serves the same 9 tools + 2 resources
over Streamable HTTP (`POST /mcp`) for remote clients (Claude, ChatGPT,
Cursor, VS Code) — one tool registry shared with stdio, so a tool added
once appears on both transports. Auth is a bearer token from
`KEEPWORD_MCP_TOKEN` or `~/.keepword/mcp_token` (created 0600 on first
run); it binds localhost by default — expose it with a free tunnel
(`npx localtunnel --port 8765`) to hand the URL to a remote client.

## Routines

Bond's pitch is a chief of staff that works while you don't — Keepword
now has the same routines, running on their own schedule:

```bash
python -m keepword routines list     # Daily Briefing, Meeting Prep, 24h Follow-up Checker,
                                      # Evening Shutdown, Weekly Priorities & Goals, Balls Dropping,
                                      # Goal Chaser, People Slipping, Post-meeting debrief,
                                      # What you said you'd do
python -m keepword routines run      # run whatever is due right now
python -m keepword routines daemon   # keep running (Ctrl+C to stop)
python -m keepword routines add "every weekday at 9am brief me"   # custom routine, plain language
python -m keepword routines disable evening-shutdown
```

Routines only brief / notify / draft — they never send anything (same
approval gate as everything else). State lives in
`~/.keepword/routines.json`, so restarts never double-run a routine.

## Focus mode, undo, company brain, team view

```bash
python -m keepword focus start 25   # hold non-urgent notifications; P0 / overdue still interrupt
python -m keepword focus end        # deliver the held items as one digest
python -m keepword undo             # revert the last check-off / snooze / priority change (last 50 kept)
python -m keepword history          # what changed and why — incl. the reason for auto check-offs
python -m keepword brain who Ana    # per-person memory: promises, open items, areas, last seen
python -m keepword brain slipping   # whose thread has gone quiet
python -m keepword brain now        # what matters most right now
python -m keepword team             # leader view: each teammate's list + what is slipping
python -m keepword team slipping    # slipping items across the team
```

Team view reads teammates' stores read-only from
`~/.keepword/team/<person>/store.json` (or `KEEPWORD_TEAM_DIR`) — share
a store file per teammate, no server, no account.

## Task sync & CRM

Two-way sync with Todoist, Notion, Trello, Linear, Asana, ClickUp,
monday.com and Jira Cloud — pull creates/updates local to-dos, push
creates/updates remote tasks, conflicts resolve newest-wins with a
logged note. Sync state lives in `~/.keepword/sync_state.json`.

```bash
python -m keepword sync todoist              # pull + push (needs its token, see doctor)
python -m keepword sync notion --direction pull
python -m keepword crm who Ana               # HubSpot / Attio contact + deals for a person
```

Tokens come from env vars only (e.g. `KEEPWORD_TODOIST_TOKEN`,
`KEEPWORD_HUBSPOT_TOKEN`, `KEEPWORD_ATTIO_TOKEN`). Free tiers work out
of the box; paid-tier features activate automatically if your token
belongs to a paid account. Pull never deletes a local to-do, and
`delete_remote` is never called by sync — only by an explicit,
approval-gated action.

## Drafts in your voice

```bash
python -m keepword style learn --file sent-mail.txt   # learn from your own sent mail (local only)
python -m keepword style show                          # what it learned
```

Style is learned only from text you supply, stored in
`~/.keepword/style.json`, never sent anywhere — drafts then use your
usual greeting / sign-off instead of a generic template.

## Web dashboard & Slack app

```bash
python -m keepword web          # dashboard at http://127.0.0.1:8765 — views, brief, prep,
                                # promises, search, approve/deny drafts (no send endpoint)
python -m keepword slack-app    # receiver at http://127.0.0.1:8766 — /keepword brief, ask, prep
```

The dashboard binds localhost only by default. The Slack receiver
needs `KEEPWORD_SLACK_SIGNING_SECRET` (free, from your Slack app) and a
free tunnel (localtunnel / cloudflared) so Slack can reach it; answering
slash commands needs no token, proactive posts need
`KEEPWORD_SLACK_TOKEN`. Honest limit: a native Mac GUI app and an
iMessage app need an Apple Developer account, which no key slot can
provide — those two surfaces are not in v0.5.0.

## What v0.5.0 does (and doesn't)

Done: Gmail/Slack/Outlook/Teams/iMessage/Discord ingest, Granola /
Fireflies / Fathom native parsers, notes/calendar ingest, to-do +
promise extraction, P0–P3 prioritization with continuous re-ranking,
Active/Monitoring/Snoozed/History views, morning brief, meeting prep,
end-of-day summary, Ask, approval-gated drafts **with live sending
(Gmail SMTP + Slack, mock transport by default)**, delegation with live
hand-off, OS urgent nudges, calendar sync (read-only, Google +
Outlook), voice (mock + local STT/TTS + **live mic capture** via the
`listen` command), MCP server (stdio + HTTP), provider-agnostic model
layer (**auto / mock / Ollama / OpenAI-compatible / Claude / Gemini /
OpenAI with your own key**), **routines that run on their own**,
**focus mode**, **undo + shown reasoning**, **company brain**,
**team / leader view**, **two-way task sync** (Todoist, Notion,
Trello, Linear, Asana, ClickUp, monday.com, Jira), **HubSpot / Attio**,
**drafts in your voice**, **web dashboard**, **Slack app**.

Not yet: calendar write (by design — read-only), native Mac GUI app
and iMessage app (need an Apple Developer account), full OAuth2 for the
MCP server (bearer token instead), live mic + real STT verified only on
a real desktop (Denny's Mac test). See `BLUEPRINT.md` for the full
parity checklist and `keepword-vs-bond-comparison.md` (in the goal
folder) for the feature-by-feature comparison against the original Bond.

## Research

`RESEARCH_ORIGINAL.md` records the verifiable evidence about the original
Bond (public pages + static inspection of the public Mac app bundle,
v0.1.6, never run, never signed in). `BLUEPRINT.md` has the architecture
and parity checklist.

## License

MIT — see `LICENSE`.
