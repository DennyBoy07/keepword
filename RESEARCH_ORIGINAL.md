# RESEARCH_ORIGINAL.md — Bond (bondapp.io)

Reverse-engineering research on the ORIGINAL product, Bond, for a clean-room
free clone. This file records only verifiable evidence with sources and dates.
Nothing in it is copied from Bond's code, text, logos, or assets: the findings
below are paraphrased observations of public pages and of static inspection
of the publicly downloadable Mac app bundle (never run, never signed in).

- **Original studied:** Bond — "The AI to-do list that updates itself" /
  "The AI manager for your work" (bondapp.io, askbond.ai)
- **Company:** Bond App, Inc. (US; Dover, Delaware; Y Combinator Spring 2025;
  roles in San Francisco and Ghent, Belgium). CEO Chloe Samaha.
- **Research date:** 16 December 2026
- **Clone name (chosen after this research):** Keepword — see BLUEPRINT.md
  for the name check. This file is about the original only.

## 1. What the original is

Bond is an AI manager / chief of staff. It reads a user's email, Slack,
calendar and meeting notes and keeps one prioritized to-do list that adds
items and checks them off on its own as work happens. Its own positioning
(Bond FAQ, bondapp.io): "Claude and ChatGPT do the work. Bond tells them
what to work on." Bond drafts, organizes and tracks; it does not complete
most tasks itself.

Taglines seen on public pages:
- "The AI to-do list that updates itself" (current homepage, Dec 2026)
- "The AI to-do list that does itself" (June 2026 Product Hunt launch)
- "The AI manager for your work" (Dec 2026 Product Hunt launch)

## 2. Launches (verified)

Two Product Hunt launches, both #1 Product of the Day per the weight of
launch trackers (launchpact.io, huntmonitor.co, ustack, aiagents.org.uk):

| Launch | Date | Result |
|---|---|---|
| "Bond: The AI to-do list that does itself" | 11 June 2026 | #1 Product of the Day |
| "Bond: The AI manager for your work" | 10 Dec 2026 | #1 of the day — 567 upvotes / 46 comments (launchpact.io final count; other trackers logged 443–531 points and 41–44 comments at earlier snapshots). Hunted by Garry Tan. 5.0 rating from only 2 reviews. 2.5K followers. Peak 92 points/hour (huntmonitor.co). |

Note: some coverage says the Dec launch "finished second" — the weight of
trackers says #1 on 10 Dec 2026. Both are recorded here honestly.
December 2026 context: Bond's Dec 10 launch (567 upvotes) sat behind Buffy
by Freebuff, December's top launch overall (630 upvotes, #1 on 8 Dec,
"100% free unlimited personal AI assistant"), and ahead of Kilo Desktop
(#2 on 10 Dec, 460 upvotes) and hiCreator (#3, 559).

## 3. Pricing (bondapp.io/pricing, read 16 Dec 2026)

- 14-day free trial, no limits, **card required up front**; continues into
  a paid plan unless cancelled; cancel from the app in a click.
- **$49/mo for 20,000 credits**, shared by the whole team (no per-seat price).
- Higher tiers: **$99/mo (40,000 credits)**, **$199/mo (80,000 credits)**.
- Enterprise: custom (leader view across teams, SOC 2 Type II, setup help).
- **Auto-upgrade is ON by default** — use up credits and Bond moves you to
  the next tier; can be turned off in settings, in which case Bond pauses
  until credits renew.
- Credits count work: questions, routines (morning brief), meeting prep all
  use credits; an in-app usage page shows where they go. How many credits a
  given action uses is **not published in advance**.
- On cancel, data deleted within 30 days. **No permanent free plan.**

## 4. Platforms (bondapp.io, read 16 Dec 2026)

- Mac app (**Apple Silicon M1 or later only**; Intel Macs pointed to the
  browser), web app on any computer, Slack app, iMessage.
- **No Windows app, no native mobile app, no self-hosted or open-source
  version.** Setup claimed ~3 minutes.

## 5. Mac app — artifact verified (downloaded and statically inspected)

Download URL (found via the pricing page's "Download for Mac" outlink):
`https://downloads.app.bondapp.io/download/mac`
(The downloads host root and guessed paths — Bond.dmg, Bond.zip, bond.dmg,
bond.zip, download, latest, Bond-latest.dmg, mac/Bond.dmg, app/Bond.dmg —
all return 403; the host is S3 behind CloudFront, us-west-1. A browser
text-fetch of the download URL returned HTTP 200 with no readable text
(binary), which is how the real path was identified; that fetch must not
be repeated.)

| Field | Value |
|---|---|
| File downloaded | `/tmp/bond-mac.bin` (ephemeral; re-download from the URL above if needed and re-verify the hash — it may change with new releases) |
| Download date | 16 Dec 2026 (~14:30 UTC) |
| Size | 166,384,816 bytes |
| Content-Type | `application/x-apple-diskimage` |
| SHA-256 | `904265697e8aabaa4b0824231b18ef36b4dd41dac6e592a5cdc14441f071df7f` |
| Format | UDZO-compressed DMG (zlib). koly trailer verified; 450 chunks (433 UDZO/zlib, 13 raw, 3 ignore/zero, 1 terminator); HFS+ partition 913,568 sectors = 467.7 MB uncompressed. Unpacked with a pure-Python DMG parser written for this task (koly trailer → plist → mish chunk table → zlib decompress → stream scan). No `7z`/`dmg2img`/`hdiutil` on this Linux VM; an `apt-get install p7zip-full dmg2img` attempt was abandoned once the pure-Python parse worked. |

### 5.1 Main bundle — Info.plist (verbatim values, read from the DMG)

- Bundle display name / name / executable: **Bond**
- Bundle identifier: **`io.bondapp.desktop`**
- Version: **0.1.6** (CFBundleShortVersionString and CFBundleVersion both 0.1.6)
- URL scheme: **`bond`** (CFBundleURLTypes, role Editor)
- Category: `public.app-category.productivity`
- Minimum system version: **macOS 13.0**
- LSUIElement: false (app shows in the Dock despite its menu-bar/notch UI)
- Copyright: `Copyright © 2026 Bond App, Inc.`
- SDK: macosx15.5 (DTSDKBuild 24F74), Xcode 16F6 (DTXcodeBuild 16F6),
  clang compiler
- App transport security: `NSAllowsArbitraryLoads` true, plus insecure-HTTP
  exceptions for `localhost` and `127.0.0.1` (local dev server)
- Permission strings (verbatim, as shown to the user by macOS):
  - Microphone: "Bond uses the microphone for voice conversations with
    BondBot."
  - Screen capture: "Bond captures the screen region you select to share
    it with BondBot during a voice call."
  - Audio capture: "This app needs access to audio capture"
  - Camera: "This app needs access to the camera"
  - Bluetooth (always + peripheral): "This app needs access to Bluetooth"

### 5.2 App framework and helpers

- **Electron app.** Electron Framework 44.11.2 bundled; principal class
  `AtomApplication`; app code in `Resources/app.asar` with asar integrity
  hash (SHA-256 `476d39c6d74aa80d1e97338faa19a8da7f1631a5e7dcf3a139db37a041d85b76`).
- Helper apps: **"Bond Helper (Renderer)"**
  (`io.bondapp.desktop.helper.Renderer`) and **"Bond Helper (Plugin)"**
  (`io.bondapp.desktop.helper.Plugin`).
- 20 Mach-O binaries found in the decompressed image (Electron + helpers +
  native modules).
- **Voice agent is called "BondBot"** (microphone + screen-capture strings).
- **Native module `@bondapp/desktop-native-*`** (napi-style bindings) ships
  for many platforms: darwin-arm64, darwin-x64, linux (arm, arm64, x64,
  loong64, riscv64, ppc64, s390x; gnu and musl), win32 (x64, arm64, ia32;
  gnu and msvc), android (arm, arm64), freebsd, openharmony, wasm32-wasi.
  The native layer is cross-platform even though this DMG ships the Mac
  build only — evidence the desktop core is designed to run on Windows too
  (relevant to the clone: cross-platform is achievable in the same shape).

### 5.3 In-app behaviour visible in the bundled JavaScript (static strings)

The bundled JS (React/JSX, minified) was scanned as text only; the app was
never executed. Observed strings (paraphrased where long; short UI strings
quoted because they are the observable behaviour):

- **Notch UI**: a Mac menu-bar "notch" interface — components named
  notch-wordmark, notch-home-meta, notch-meeting-failed; wordmark logo
  rendered as SVG paths (BOND_O_PATH, BOND_WORDMARK_B_PATH,
  BOND_WORDMARK_ND_PATH).
- **Sign-in**: "Sign in to Bond"; email magic link — "Use your work email.
  I'll send you a link to sign in."; also a device-code path — "Copy the
  code from the browser page and paste it here. Only paste a code from the
  Bond sign-in [page]."
- **Update flow**: "Restart to update to Bond …", "Bond couldn't restart
  into the update. Try again.", "Bond didn't open?", "Restart Bond".
- **Permissions / onboarding**: "Your company may need to approve Bond.";
  "Turn on microphone access for desktop apps. Bond notices by itself.";
  "Needs Accessibility. Bond reads only the address, never the page.";
  "Switched it on? macOS may need a restart."; "You said no earlier.
  Turn Bond on in the Microphone list."
- **Meeting prep**: "Bond couldn't get the prep." (failure state for the
  meeting-prep routine).
- **Contextual suggestion**: "Bond can suggest tools for the site you're on".
- **Chat**: "Then ask Bond:", "Bond replied", captions "You" / "Bond";
  "Send to Bond" / "Send to ${to}".
- **Sample/demo content embedded in the bundle**: a sample assigned to-do
  (`SAMPLE_ASSIGNED_TODO`) and sample text: "Edwin asked for both in
  probo-bond so the auditors can read them in one place. He needs them by
  Thursday." and "Edwin asked in probo-bond how Bedrock, Deepgram and
  ElevenLabs are used and whether customer content reaches them for the
  security review." — this names Bond's AI provider stack: **AWS Bedrock
  (LLM), Deepgram (speech), ElevenLabs (voice)**. Treat as in-app text
  evidence, not as an independently confirmed architecture doc.
- **Audio**: "Bond's audio plays from blob: media elements."

## 6. Features (bondapp.io/features + homepage + reviews, read 16 Dec 2026)

- **Self-updating prioritized to-do list**: adds to-dos from email/chat/
  meetings, reorders as things change, checks off when work is done — with
  reasoning shown and an undo (per aiagentslist.io).
- **Priority bands P0 Critical / P1 High / P2 Medium / P3 Low**; tabs
  **Active / Monitoring / Snoozed / History**; counters "Surfaced 7 ·
  Done today 4 · Cleaned 21"; each to-do linked back to its source
  message/call and tagged by area (e.g. Sales, Ops, Strategy) with a
  source-app icon; due labels (Now / Today / This week / Later).
- **Promise/commitment tracking**: "Every 'I'll send it Friday' you say in
  a meeting or a thread is tracked until it's done"; also tracks what
  others owe you.
- **Morning brief / Daily Briefing** before the first meeting: what changed
  overnight, who's waiting on you, what's blocked, what to do first, list
  in order.
- **Meeting prep**: who you're meeting, what you discussed last time, what
  you promised them.
- **Follow-up drafts** after calls, written in your voice ("Sounds like
  you"); you send / change / skip.
- **Delegation**: Delegate button on any to-do; pick who, check Bond's
  hand-off note, choose Slack / email / private link, send after approval;
  tracked under Monitoring; nudge / take it back / let it go; the recipient
  does not need a Bond account.
- **Ask Bond** chat across email/Slack/meetings/tasks ("what to do next",
  "what am I forgetting", "where does a deal stand"), usable in Slack and
  iMessage, including add/check-off to-dos from there.
- **Urgent nudge** popup on Mac when something urgent comes in; everything
  else waits on the list.
- **End-of-day summary**: what got done, what didn't and why, where time
  went, plan for tomorrow.
- Reminders before anyone has to chase you.
- Team features: each person has their own list; leaders see what's
  slipping/stuck across teams.

## 7. Routines

Daily Briefing, Meeting Prep, 24h Follow-up Checker, Evening Shutdown,
Weekly Priorities & Goals, plus custom routines described in plain language
(examples shown on the site: "What you said you'd do", "Client Meeting
Prep", "Post-meeting debrief", "Balls Dropping", "Goal Chaser",
"People Slipping").

## 8. Approval gate (key behaviour)

Bond FAQ — "Will Bond email people for me? Not on its own. Bond drafts
follow-ups and hand-off messages for you, and nothing goes out until you
approve it." This is the central safety behaviour of the original: drafts
are prepared, sending/deleting/doing is gated on human approval.

## 9. Model choice

Model-agnostic: the user picks Auto, Claude, Gemini, or OpenAI model family
and can switch (bondapp.io). In-app text additionally names AWS Bedrock,
Deepgram and ElevenLabs as providers in its stack (see §5.3).

## 10. Integrations (bondapp.io/integrations, read 16 Dec 2026)

All included on every plan; the user chooses what Bond can see.

- Email/calendar: Gmail, Google Calendar, Outlook
- Chat: Slack, Microsoft Teams, iMessage, Discord (one review said Teams
  chat was "coming soon" in Bond's own product summary, so Teams-only orgs
  get limited coverage)
- Meeting notes: Granola, Fireflies, Fathom
- Docs/tasks: Notion, Linear, Jira, Asana, Todoist (two-way sync per Bond's
  Todoist-alternatives post), ClickUp, monday.com, Trello
- Sales: HubSpot, Attio
- One review also mentioned Google Drive, Dropbox and Google Chat.
- Each integration card describes what Bond reads there, with an example
  to-do. Guides exist: Bond for Slack, Bond for Gmail, Bond for Granola,
  Bond for iMessage, HubSpot setup guide.

## 11. Bond MCP (askbond.ai/mcp + bondapp.io blog, read 16 Dec 2026)

- **Real Bond MCP server URL: `https://app.askbond.ai/api/mcp`** — a remote
  MCP server (Streamable HTTP). You paste one URL and sign in with your
  Bond account (OAuth); **no API key to manage**. It works as you, with your
  account's permissions and plan limits; it only acts when asked. **Uses
  the same credits as the Bond app** (contact searches, email checks,
  company research, message drafts use credits; a contact lookup returning
  no result uses none).
- Clients: Claude (web, desktop, mobile — Customize → Connectors → Add
  custom connector; Free plan allows one custom connector; Team/Enterprise
  needs an Owner/admin to allow it first), ChatGPT (Plugins → Add custom
  MCP server, OAuth), Claude Code
  (`claude mcp add --transport http bond https://app.askbond.ai/api/mcp
  --scope user`, then `/mcp` to sign in; disconnect via
  `claude mcp logout bond` + `claude mcp remove bond`), Cursor
  (`~/.cursor/mcp.json` with
  `{"mcpServers": {"bond": {"url": "https://app.askbond.ai/api/mcp"}}}`),
  VS Code (`.vscode/mcp.json` with
  `{"servers": {"bond": {"type": "http", "url": "https://app.askbond.ai/api/mcp"}}}`),
  any tool supporting remote MCP servers.
- What it does: gives Claude/ChatGPT/Cursor Bond's context so they can
  draft documents/replies with background instead of starting from zero
  ("Bond keeps track; Claude or ChatGPT does the work"). The askbond.ai
  page also pitches a sales-outreach use: describe the clients you want
  and Bond finds matching companies, verified work emails and personalized
  first drafts, then hands them off to Instantly or HeyReach.
- **The exact tool list of the Bond MCP server is NOT published on the
  public page (behind sign-in)** — recorded as an honest limit; the clone
  must not invent Bond's tool names. The clone's MCP interface is designed
  from the observable behaviour (list/search to-dos, ask, drafts) and
  labelled as such in BLUEPRINT.md.
- **Disambiguation (important):** "Bond for Discord" (bondbot.gg, MCP
  endpoint `https://mcp.bondbot.gg/mcp`, Discord sign-in, registry id
  `io.github.Nirlep5252/bond-discord-mcp`) is a **different product** by
  different people. "Bond: Universal MCP Adapter for AI Desktop
  Automation" (mcpmarket.com) is also a different thing. Do not confuse
  them with Bond (bondapp.io / askbond.ai).

## 12. Security / privacy claims (bondapp.io)

SOC 2 Type II, monitored against ISO 27001 controls, GDPR/CCPA per
reviews; encrypted in transit and at rest; access restricted, logged,
audited; data never used to train AI (by Bond or its AI providers, "they
keep nothing"); user controls data (choose what Bond can see, disconnect
any app, delete everything anytime); data primarily hosted in the US.

## 13. Maturity caveat

Early-stage startup (version 0.1.6 at the time of this research); public
evidence is thin (5.0 from 2 Product Hunt reviews); independent reviews
(openaimaster.ai, innoviumtechnologies.com, aijourney.so, chatgate.ai,
aiagents.org.uk) are based on Bond's public pages, not hands-on use.
Treat feature claims as the company's own unless independently verified
— the Mac-app inspection (§5) independently confirms the Electron build,
the BondBot voice agent, the notch UI, the sign-in flows, the native
module's cross-platform scope, and the Bedrock/Deepgram/ElevenLabs stack
mentions, but it does not confirm the server-side to-do engine, credit
metering, or any feature's quality.

## 14. What was NOT recovered (honest limits)

- The exact Bond MCP tool list (behind sign-in; see §11).
- The web app's observable behaviour (behind sign-in; no account created,
  no payment details entered, per the task constraints).
- Server-side behaviour: the to-do engine's ranking algorithm, credit
  metering per action, and data-retention behaviour are claims, not
  observed.
- The app was never executed: no runtime behaviour, no network traffic,
  no account was created. All bundle findings are static inspection only.
- The DMG copy in /tmp is ephemeral; the authoritative artifact is the
  download URL + SHA-256 in §5. The hash may change with new releases.
- No Bond code, text, logos, or assets were copied into this project. The
  bundle ID, version, and permission strings are recorded here as
  identification evidence only, the same way Divewind records the
  original Skydive's bundle facts.

## 15. Source priority

1. The original's own public pages (bondapp.io, askbond.ai/mcp) and the
   publicly downloadable Mac app bundle — primary.
2. Launch trackers (launchpact.io, huntmonitor.co) for launch results.
3. Independent reviews — company claims only, never hands-on evidence.
4. Similarly-named products (Bond for Discord, Bond MCP Adapter) are NOT
   sources for this product; they are different products.

## 16. Reproduce

- Download: `curl -L -o bond-mac.dmg https://downloads.app.bondapp.io/download/mac`
- Verify: `sha256sum bond-mac.dmg` → expect
  `904265697e8aabaa4b0824231b18ef36b4dd41dac6e592a5cdc14441f071df7f`
  (for the 16 Dec 2026 build; re-check on re-download)
- Size: 166,384,816 bytes; `file` reports zlib compressed data
  (UDZO DMG).
- Inspect (pure Python, no macOS tools needed): parse the koly trailer at
  the last 512 bytes, read the plist at the recorded XML offset, parse the
  mish chunk table of the Apple_HFS blkx entry, zlib-decompress the UDZO
  chunks in sector order, scan the stream for `Info.plist` XML and
  printable strings. The parser used for this research was a one-off
  script, not shipped in the clone.
