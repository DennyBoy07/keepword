"""Keepword CLI.

    python -m keepword demo      offline demo (samples, mock provider)
    python -m keepword doctor    setup check
    python -m keepword run       ingest configured sources, update the list
    python -m keepword list      show the list (active/monitoring/snoozed/history/all)
    python -m keepword brief     morning brief
    python -m keepword prep NAME meeting prep for a person
    python -m keepword summary   end-of-day summary
    python -m keepword ask "..." ask about your work
    python -m keepword ask "..." --voice   ask, then speak the answer out loud
    python -m keepword voice [--text "..." | --file audio.wav] [--provider mock|local]
        one voice turn: listen → ask → speak the answer
    python -m keepword listen [--provider live|mock] [--mic auto|sounddevice|pyaudio]
        live mic: speak → transcript → answer → spoken reply (Ctrl+C to stop)
    python -m keepword calendar [--days 7]   upcoming meetings
    python -m keepword mcp       start the MCP server on stdio
    python -m keepword approve DRAFT_ID   approve a pending draft
    python -m keepword drafts    list drafts pending approval
    python -m keepword send DRAFT_ID [--transport mock|live] [--via email|slack] [--address ...]
        send an APPROVED draft (refuses unless approved; mock records only)
    python -m keepword delegate TODO_ID --to NAME [--via email|slack] [--address ...]
        delegate a to-do: draft the hand-off + move it to Monitoring
    python -m keepword nudge [--notifier mock|console|auto]
        pop an OS notification for each urgent (P0 / overdue) item
    python -m keepword routines [list|run|daemon|add "text"|enable ID|disable ID]
        routines: Daily Briefing, 24h Follow-up Checker, Evening Shutdown,
        Weekly Priorities, ... run on their own schedule (daemon), or now (run)
    python -m keepword focus [start MINUTES|end|status]
        focus mode: hold non-urgent notifications, urgent still interrupts
    python -m keepword undo    revert the last check-off / snooze / priority change
    python -m keepword done TODO_ID [--reason "..."]   mark a to-do done (undoable)
    python -m keepword snooze TODO_ID [--until 2026-12-20]  snooze a to-do (undoable)
    python -m keepword history show what changed and why (incl. auto check-offs)
    python -m keepword brain [who NAME|matters|slipping|areas|now]
        company brain: per-person memory, who matters, who is slipping
    python -m keepword sync ADAPTER [--direction pull|push|both]
        two-way task sync: todoist, notion, trello, linear, asana, clickup, monday, jira
    python -m keepword crm [status|who NAME]
        HubSpot / Attio context for a person (tokens from env, optional)
    python -m keepword mcp-http [--port 8765]   MCP server over HTTP (remote clients)
    python -m keepword models   list usable models + provider status
    python -m keepword style [learn --file FILE|show]
        learn your writing style from your own sent mail (local only)
    python -m keepword web [--port 8765]   local dashboard in the browser
    python -m keepword slack-app [--port 8766]   Slack receiver (slash commands + events)
    python -m keepword team [overview|slipping]   team / leader view across teammates' stores

Models are free by default (mock / local Ollama / OpenAI-compatible
endpoint). Paid providers (Claude, Gemini, OpenAI) work with YOUR OWN
key in your own env (ANTHROPIC_API_KEY, GOOGLE_API_KEY, OPENAI_API_KEY)
— we never buy keys and never store them in the repo. Use
--provider auto|mock|ollama[:model]|api-key[:alias]|claude|gemini|openai
where a model provider is accepted.

Sending only ever happens after explicit approval, and the default
transport is the mock recorder — nothing actually leaves the machine
unless you pass --transport live with real credentials configured.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from pathlib import Path

from . import __version__
from .approval import ApprovalGate, create_delegation, draft_follow_up
from .brief import evening_summary, meeting_prep, morning_brief
from .demo import run_demo
from .extract import extract_from_item
from .ingest import ingest_all
from .mcp_server import run_stdio
from .models import TodoStatus
from .notify import get_notifier, nudge_urgent
from .providers import get_provider, list_models, provider_status
from .send import get_transport
from .store import Store
from .voice import MockVoiceProvider

DEFAULT_STORE = Path.home() / ".keepword" / "store.json"


def _store(path: str | None) -> Store:
    return Store(Path(path) if path else DEFAULT_STORE)


def _today() -> date:
    return date.today()


def cmd_demo(args) -> int:
    run_demo(args.store)
    return 0


def cmd_doctor(args) -> int:
    print(f"Keepword {__version__} — setup check")
    print(f"  Python: {sys.version.split()[0]}")
    print(f"  Store: {args.store or DEFAULT_STORE}")
    from .providers import OllamaProvider
    ollama = OllamaProvider()
    print(f"  Ollama ({ollama.host}): "
          f"{'reachable' if ollama.reachable() else 'not reachable (mock provider still works offline)'}")
    print(f"  Gmail: {'configured' if os.environ.get('KEEPWORD_GMAIL_USER') else 'not configured (set KEEPWORD_GMAIL_USER + KEEPWORD_GMAIL_APP_PASSWORD)'}")
    print(f"  Slack: {'configured' if os.environ.get('KEEPWORD_SLACK_TOKEN') else 'not configured (set KEEPWORD_SLACK_TOKEN + KEEPWORD_SLACK_CHANNELS)'}")
    print(f"  API key provider: {'configured' if os.environ.get('KEEPWORD_API_KEY') else 'not configured (optional; set KEEPWORD_API_KEY)'}")
    from .send import GmailSender, SlackPoster
    print(f"  Sending (live transport): Gmail {'ready' if GmailSender().configured() else 'not configured'} · "
          f"Slack {'ready' if SlackPoster().configured() else 'not configured'} · "
          f"default transport is mock (records only)")
    notifier = get_notifier("auto")
    print(f"  Nudges: {notifier.name} (auto-detected; use --notifier mock|console|auto)")
    from .calendar import (GoogleCalendarApiConnector, ICSCalendarConnector,
                           OutlookCalendarApiConnector)
    print(f"  Calendar: ICS feeds {'set' if ICSCalendarConnector().configured() else 'not set (KEEPWORD_CALENDAR_ICS_URLS)'} · "
          f"Google {'ready' if GoogleCalendarApiConnector().configured() else 'not set (KEEPWORD_GOOGLE_CALENDAR_TOKEN)'} · "
          f"Outlook {'ready' if OutlookCalendarApiConnector().configured() else 'not set (KEEPWORD_OUTLOOK_CALENDAR_TOKEN)'}")
    from .voice import LocalSTT, SystemTTS, get_mic_source
    mic = get_mic_source()
    mic_status = (f"{mic.name} ready" if mic.available()
                  else f"not available ({mic.reason()})")
    print(f"  Voice: system TTS {'available' if SystemTTS().available() else 'not found on this machine'} · "
          f"local STT {'available' if LocalSTT().available() else 'not found (install whisper CLI or set KEEPWORD_VOSK_MODEL)'} · "
          f"mic: {mic_status}")
    print("  Live mic: python -m keepword listen  (needs a mic + whisper CLI or Vosk model)")
    print("  Demo works offline with the mock provider: python -m keepword demo")
    print("  Models (free by default; paid need YOUR OWN key):")
    for name, st in provider_status().items():
        print(f"    {name}: {'available' if st['available'] else 'not available'} — {st['reason']}")
    from .routines import list_routines
    print(f"  Routines: {len(list_routines())} configured (python -m keepword routines list)")
    from .crm import crm_status
    cs = crm_status()
    print(f"  CRM: HubSpot {'ready' if cs['hubspot'] else 'not set'} · Attio {'ready' if cs['attio'] else 'not set'} (tokens from env, optional)")
    from .tasks_sync import ADAPTERS
    print(f"  Task sync adapters: {', '.join(sorted(ADAPTERS))} (tokens from env, optional)")
    return 0


def cmd_run(args) -> int:
    store = _store(args.store)
    items = ingest_all(
        use_samples=args.samples,
        notes_dir=args.notes,
        gmail=args.gmail,
        slack=args.slack,
        outlook=args.outlook,
        outlook_graph=args.outlook_graph,
        teams=args.teams,
        imessage=args.imessage,
        discord=args.discord,
        granola=args.granola,
        fireflies=args.fireflies,
        fathom=args.fathom,
    )
    today = _today()
    # Calendar (read-only): sample events, or every configured source.
    cal_notes: list[str] = []
    if args.calendar_samples:
        from .calendar import events_to_source_items, sample_events
        cal_events = sample_events()
        merged_ev = store.merge_events(cal_events)
        items.extend(events_to_source_items(cal_events))
        print(f"Calendar (samples): {merged_ev['added']} events added, "
              f"{merged_ev['updated']} updated.")
    elif args.calendar:
        from .calendar import events_to_source_items, fetch_calendar_all
        cal_events, cal_notes = fetch_calendar_all(today)
        if cal_events:
            merged_ev = store.merge_events(cal_events)
            items.extend(events_to_source_items(cal_events))
            print(f"Calendar: {merged_ev['added']} events added, "
                  f"{merged_ev['updated']} updated.")
        for note in cal_notes:
            print(f"Calendar note: {note}")
    if not items:
        print("Nothing ingested — no sources configured. Try --samples for the offline demo,")
        print("or set up Gmail/Slack (see README) or point --notes at a notes folder.")
        return 0
    all_todos, all_promises = [], []
    for item in items:
        todos, promises = extract_from_item(item, today)
        all_todos.extend(todos)
        all_promises.extend(promises)
    merged = store.merge_todos(all_todos, today)
    merged_promises = store.merge_promises(all_promises)
    done = store.check_completion_evidence([i.body for i in items])
    store.save()
    print(f"Ingested {len(items)} items: {merged['added']} to-dos surfaced, "
          f"{merged['updated']} updated, {merged_promises['added']} promises tracked, "
          f"{len(done)} checked off from completion evidence.")
    return 0


def cmd_calendar(args) -> int:
    store = _store(args.store)
    events = store.upcoming_events(_today(), days=args.days)
    if not events:
        print("No meetings in the next "
              f"{args.days} day(s). Sync with: python -m keepword run --calendar")
        return 0
    from .calendar import event_date, event_time_label
    for ev in events:
        d = event_date(ev)
        when = f"{d.isoformat()} {event_time_label(ev)}".strip() if d else ev.start
        who = f" — {', '.join(ev.attendees)}" if ev.attendees else ""
        print(f"{when}  {ev.title}{who}"
              f"{' @ ' + ev.location if ev.location else ''}")
    return 0


def cmd_voice(args) -> int:
    """One voice turn: listen → ask → speak the answer out loud."""
    from .mcp_server import MCPServer
    from .voice import get_voice_provider, voice_round_trip
    store = _store(args.store)
    voice = get_voice_provider(args.provider)
    if isinstance(voice, MockVoiceProvider) and args.script:
        voice.scripted = [args.script]
    server = MCPServer(store, args.model_provider)
    result = voice_round_trip(server._ask, voice,
                              question=args.text or None,
                              audio_file=args.file or None)
    if not result["heard"]:
        print("Nothing heard. Pass --text \"...\", --file recording.wav, "
              "or (mock provider) --script \"...\".")
        return 1
    print(f"Heard: {result['heard']}")
    print(f"Answer: {result['answer']}")
    speak = result["speak"]
    if speak.get("ok"):
        print(f"Spoken ({speak.get('voice')}): {speak.get('detail')}")
    else:
        print(f"Could not speak out loud: {speak.get('detail')}")
        print("(The answer is printed above, so nothing is lost.)")
    return 0


def cmd_listen(args) -> int:
    """Live mic loop: speak → transcript → answer → spoken reply.

    Refuses cleanly (exit 1, clear message) when there is no mic, no
    capture library, or no STT engine — it never pretends to listen.
    Ctrl+C stops the loop. --provider mock runs the same pipeline
    offline with scripted mic frames (one turn unless --turns says so)."""
    from .mcp_server import MCPServer
    from .voice import (MockMicSource, MockSTT, get_mic_source,
                        live_listen_loop)
    store = _store(args.store)
    server = MCPServer(store, args.model_provider)
    if args.provider == "mock":
        mic = MockMicSource()
        stt = MockSTT(args.script or "what should I do first?")
        tts = MockVoiceProvider()
        turns = args.turns if args.turns > 0 else 1
        print("Listening (mock mic — scripted phrase, offline)...")
    else:
        mic = get_mic_source(args.mic)
        if not mic.available():
            print(f"Microphone not available: {mic.reason()}")
            print("Nothing was listened to. Fix the mic, then run:")
            print("  python -m keepword listen")
            return 1
        from .voice import LocalSTT, SystemTTS
        stt = LocalSTT()
        if not stt.available():
            print("No local speech-to-text engine found — the mic works, "
                  "but nothing can transcribe what it hears.")
            print("Install the whisper CLI: pip install openai-whisper")
            print("or set KEEPWORD_VOSK_MODEL to a local Vosk model, then run:")
            print("  python -m keepword listen")
            return 1
        tts = SystemTTS()
        turns = args.turns
        print("Listening — speak, then pause. (Ctrl+C to stop)")

    def _show(heard: str, answer: str, speak: dict) -> None:
        print(f"Heard: {heard}")
        print(f"Answer: {answer}")
        if speak.get("ok"):
            print(f"Spoken ({speak.get('voice')}): {speak.get('detail')}")
        else:
            print(f"Could not speak out loud: {speak.get('detail')}")
            print("(The answer is printed above, so nothing is lost.)")

    try:
        result = live_listen_loop(
            server._ask, mic=mic, stt=stt, tts=tts,
            max_seconds=args.max_seconds, silence_seconds=args.silence_seconds,
            turns=turns, on_turn=_show)
    except KeyboardInterrupt:
        print("\nStopped listening.")
        return 0
    if result["turns"] == 0:
        print(result.get("detail", "Nothing heard."))
        return 1
    print(f"Done — {result['turns']} turn(s).")
    return 0


def cmd_list(args) -> int:
    store = _store(args.store)
    today = _today()
    todos = store.list_todos(args.view, today)
    if not todos:
        print(f"No to-dos in view '{args.view}'.")
        return 0
    for t in todos:
        due = f" — due {t.due} ({t.due_label})" if t.due else ""
        print(f"[{t.priority.value}] {t.title}{due}")
        print(f"    {t.id} · {t.source_ref} · {t.reason}")
    return 0


def cmd_brief(args) -> int:
    store = _store(args.store)
    print(morning_brief(store, _today()))
    return 0


def cmd_prep(args) -> int:
    store = _store(args.store)
    print(meeting_prep(store, " ".join(args.person), _today()))
    return 0


def cmd_summary(args) -> int:
    store = _store(args.store)
    print(evening_summary(store, _today()))
    return 0


def cmd_ask(args) -> int:
    store = _store(args.store)
    provider = get_provider(args.provider)
    from .mcp_server import MCPServer
    server = MCPServer(store, args.provider)
    answer = server._ask(" ".join(args.question))
    print(answer)
    if args.voice:
        from .voice import get_voice_provider
        result = get_voice_provider(args.voice_provider).speak(answer)
        if result.get("ok"):
            print(f"(Spoken: {result.get('detail')})")
        else:
            print(f"(Could not speak: {result.get('detail')})")
    return 0


def cmd_mcp(args) -> int:
    store = _store(args.store)
    run_stdio(store, args.provider)
    return 0


def cmd_drafts(args) -> int:
    store = _store(args.store)
    gate = ApprovalGate(store)
    pending = gate.pending()
    if not pending:
        print("No drafts pending approval.")
        return 0
    for d in pending:
        print(f"{d.id} [{d.kind}] {d.title} → {d.target or '—'}")
        print(f"    {d.body[:200]}")
    return 0


def cmd_approve(args) -> int:
    store = _store(args.store)
    gate = ApprovalGate(store)
    draft = gate.approve(args.draft_id)
    if draft is None:
        print("Draft not found or not pending.")
        return 1
    print(f"Approved: {draft.id} — {draft.title}")
    print("Note: approval only marks the draft approved. To send it, run:")
    print(f"  python -m keepword send {draft.id}  (mock transport records it; add --transport live to really send)")
    return 0


def cmd_send(args) -> int:
    """Send an approved draft. Refuses unless the draft is approved."""
    store = _store(args.store)
    gate = ApprovalGate(store)
    draft = store.drafts.get(args.draft_id)
    if draft is None:
        print("Draft not found.")
        return 1
    if draft.status != "approved":
        print(f"Refused: draft {draft.id} is {draft.status} — only approved drafts can send.")
        print("Approve it first: python -m keepword approve " + draft.id)
        return 1
    transport = get_transport(args.transport)
    try:
        result = gate.send_approved(draft.id, transport,
                                    via=args.via or "", address=args.address or "")
    except ValueError as exc:
        print(f"Cannot send: {exc}")
        return 1
    if result is None:
        print("Refused: draft is not approved.")
        return 1
    if not result.get("ok"):
        print(f"Send failed: {result.get('detail', 'unknown error')}")
        return 1
    dest = result.get("to") or result.get("channel")
    print(f"Sent ({result.get('transport')} via {result.get('via')} to {dest}).")
    if result.get("transport") == "mock":
        print("Mock transport: recorded only — nothing actually left this machine.")
    return 0


def cmd_delegate(args) -> int:
    store = _store(args.store)
    todo = store.get_todo(args.todo_id)
    if todo is None:
        print("To-do not found.")
        return 1
    provider = get_provider(args.provider) if args.provider != "none" else None
    draft = create_delegation(store, todo, args.to, provider=provider,
                              via=args.via or "", address=args.address or "")
    print(f"Delegated to {args.to} — to-do is now under Monitoring.")
    print(f"Hand-off draft created ({draft.id}) — pending approval, nothing sent:")
    print(f"Subject: {draft.title}\n{draft.body}")
    print(f"Approve, then send: python -m keepword approve {draft.id} && python -m keepword send {draft.id}")
    return 0


def cmd_nudge(args) -> int:
    store = _store(args.store)
    notifier = get_notifier(args.notifier)
    results = nudge_urgent(store, _today(), notifier=notifier)
    if not results:
        print("Nothing urgent — no nudges fired.")
        return 0
    for r in results:
        extra = f" (fallback: {r['fallback']})" if r.get("fallback") else ""
        print(f"Nudged: {r['title']} [{r['notifier']}]{extra}")
    return 0


def cmd_draft(args) -> int:
    store = _store(args.store)
    todo = store.get_todo(args.todo_id)
    if todo is None:
        print("To-do not found.")
        return 1
    provider = get_provider(args.provider) if args.provider != "none" else None
    subject, body = draft_follow_up(todo, provider=provider, recipient=args.to or "")
    gate = ApprovalGate(store)
    draft = gate.create_draft("follow_up_email", subject, body,
                              target=args.to or "", todo_id=todo.id,
                              via=args.via or "", address=args.address or "")
    print(f"Draft created ({draft.id}) — pending approval, nothing sent:")
    print(f"Subject: {subject}\n{body}")
    if draft.via:
        print(f"Channel: {draft.via} → {draft.address or draft.target or '(no address yet)'}")
    return 0


def cmd_routines(args) -> int:
    from .notify import get_notifier
    from .routines import (add_routine, disable_routine, enable_routine,
                           list_routines, run_due_routines,
                           run_routines_forever)
    if args.action == "list":
        routines = list_routines()
        if not routines:
            print("No routines configured.")
            return 0
        for r in routines:
            print(f"{'ON ' if r.get('enabled', True) else 'OFF'} {r['id']} — {r['name']} "
                  f"({r['schedule'].get('kind')}) · last run: {r.get('last_run') or 'never'}")
        return 0
    if args.action == "add":
        routine = add_routine(None, " ".join(args.text))
        print(f"Added routine {routine['id']}: {routine['name']}")
        return 0
    if args.action in ("enable", "disable"):
        routine_id = args.routine_id or (args.text[0] if args.text else "")
        ok = (enable_routine if args.action == "enable" else disable_routine)(None, routine_id)
        print(f"Routine {routine_id} {'enabled' if args.action == 'enable' else 'disabled'}."
              if ok else f"Routine {routine_id} not found.")
        return 0 if ok else 1
    store = _store(args.store)
    notifier = get_notifier("auto")
    if args.action == "run":
        results = run_due_routines(store, notifier=notifier)
        if not results:
            print("No routines due right now.")
            return 0
        for r in results:
            status = "OK" if r["ok"] else f"FAILED: {r.get('error', '')}"
            print(f"[{r['name']}] {status} {str(r.get('result', ''))[:400]}")
        return 0
    # daemon
    print("Routine loop running (Ctrl+C to stop) — Daily Briefing, follow-up checks, shutdown, ...")
    result = run_routines_forever(store, notifier=notifier)
    print(result["detail"])
    return 0


def cmd_focus(args) -> int:
    from .focus import (build_digest_from, end_focus, focus_status,
                        start_focus)
    from .notify import get_notifier
    store = _store(args.store)
    if args.action == "start":
        result = start_focus(store, args.minutes)
        store.save()
        print(f"Focus on until {result['until']} — non-urgent notifications held; "
              "P0 / overdue still interrupt.")
        return 0
    if args.action == "end":
        held = list(store.held_notifications)
        result = end_focus(store, notifier=get_notifier("auto"))
        store.save()
        print(result.get("detail", "Focus ended."))
        if held:
            print(build_digest_from(held))
        return 0
    status = focus_status(store)
    print(f"Focus: {'ON until ' + status['until'] if status['active'] else 'off'}"
          f" · {status.get('held', 0)} notification(s) held.")
    return 0


def cmd_done(args) -> int:
    store = _store(args.store)
    todo = store.get_todo(args.todo_id)
    if todo is None:
        print("To-do not found.")
        return 1
    if store.complete_todo(args.todo_id, reason=args.reason or "Marked done"):
        print(f"Done: {todo.title} (undo with: python -m keepword undo)")
        return 0
    print("Already done.")
    return 1


def cmd_snooze(args) -> int:
    from datetime import timedelta
    store = _store(args.store)
    todo = store.get_todo(args.todo_id)
    if todo is None:
        print("To-do not found.")
        return 1
    until = args.until or (_today() + timedelta(days=1)).isoformat()
    if store.snooze_todo(args.todo_id, until):
        print(f"Snoozed: {todo.title} until {until} (undo with: python -m keepword undo)")
        return 0
    print("Could not snooze.")
    return 1


def cmd_undo(args) -> int:
    store = _store(args.store)
    result = store.undo()
    store.save()
    print(result.get("detail", "Nothing to undo."))
    return 0 if result.get("ok") else 1


def cmd_history(args) -> int:
    store = _store(args.store)
    for entry in store.history[-20:]:
        reason = f" — {entry['reason']}" if entry.get("reason") else ""
        print(f"{entry.get('at', '')}  {entry.get('event', '')}: {entry.get('detail', '')}{reason}")
    print("Checked off automatically (with reason):")
    for item in store.done_items_with_reasons():
        print(f"  {item['title']} — {item.get('done_reason', '')}")
    return 0


def cmd_brain(args) -> int:
    from .brain import (area_summary, person_profile, slipping_people,
                        what_matters_now, who_matters)
    store = _store(args.store)
    if args.action == "who":
        profile = person_profile(store, " ".join(args.name))
        print(f"{profile['name']}: {profile['interactions']} interaction(s), "
              f"{len(profile['open_todos'])} open to-do(s), "
              f"{len(profile['promises_made'])} promise(s) made, "
              f"{len(profile['promises_owed'])} owed to you; "
              f"areas: {', '.join(profile['areas']) or '—'}; "
              f"last seen: {profile['last_seen'] or '—'}")
        for t in profile["open_todos"][:5]:
            print(f"  [{t['status']}] {t['title']}")
        return 0
    if args.action == "matters":
        for p in who_matters(store):
            print(f"{p['name']}: {p['interactions']} interaction(s), "
                  f"last seen {p['last_seen'] or '—'}")
        return 0
    if args.action == "slipping":
        people = slipping_people(store, days=args.days)
        if not people:
            print(f"No one slipping (>{args.days} days quiet).")
            return 0
        for p in people:
            print(f"{p['name']}: quiet {p['days_quiet']} day(s), "
                  f"{p['open_todos']} open to-do(s), {p['open_promises']} open promise(s)")
        return 0
    if args.action == "areas":
        for area, info in area_summary(store).items():
            print(f"{area}: {info['open']} open, {info['done']} done")
        return 0
    now = what_matters_now(store, _today())
    print(now["summary"])
    print(f"Critical open: {now['p0_open']} · overdue: {now['overdue']} · "
          f"open promises: {now['open_promises']}")
    for p in now.get("slipping", [])[:5]:
        print(f"Slipping: {p['name']} ({p['days_quiet']} days quiet)")
    return 0


def cmd_sync(args) -> int:
    from .tasks_sync import SyncState, get_adapter, sync_adapter
    store = _store(args.store)
    adapter = get_adapter(args.adapter)
    if not adapter.configured():
        print(f"{args.adapter} is not configured — set its token (see README / keepword doctor).")
        return 1
    result = sync_adapter(store, adapter, SyncState(), direction=args.direction)
    store.save()
    print(f"Synced {result.adapter} ({args.direction}): "
          f"pulled {result.pulled_created} created / {result.pulled_updated} updated, "
          f"pushed {result.pushed_created} created / {result.pushed_updated} updated.")
    for note in result.notes:
        print(f"  note: {note}")
    for err in result.errors:
        print(f"  error: {err}")
    return 0 if not result.errors else 1


def cmd_crm(args) -> int:
    from .crm import crm_status, person_context
    if args.action == "status":
        status = crm_status()
        print(f"HubSpot: {'ready' if status['hubspot'] else 'not set (KEEPWORD_HUBSPOT_TOKEN)'} · "
              f"Attio: {'ready' if status['attio'] else 'not set (KEEPWORD_ATTIO_TOKEN)'}")
        return 0
    store = _store(args.store)
    ctx = person_context(store, " ".join(args.name))
    print(f"{ctx['name']}: {len(ctx['contacts'])} CRM contact(s), {len(ctx['deals'])} deal(s), "
          f"{len(ctx['todos'])} to-do(s), {len(ctx['promises'])} promise(s)")
    for c in ctx["contacts"]:
        print(f"  contact [{c['source']}]: {c.get('name') or c.get('email') or c}")
    for d in ctx["deals"]:
        print(f"  deal [{d['source']}]: {d.get('name')} ({d.get('stage', '—')})")
    for note in ctx["notes"]:
        print(f"  note: {note}")
    return 0


def cmd_mcp_http(args) -> int:
    from .mcp_http import run_http
    store = _store(args.store)
    run_http(store, host=args.host, port=args.port, provider_name=args.provider)
    return 0


def cmd_models(args) -> int:
    print("Providers (free by default; paid need YOUR OWN key):")
    for name, st in provider_status().items():
        print(f"  {name}: {'available' if st['available'] else 'not available'} — {st['reason']}")
    try:
        models = list_models()
    except Exception as exc:  # noqa: BLE001 — discovery must never crash the CLI
        print(f"  Could not list models: {exc}")
        return 0
    print("Models:")
    for m in models:
        print(f"  {m}")
    return 0


def cmd_style(args) -> int:
    from .style import describe, learn_from_texts, load_style
    if args.action == "show":
        print(describe(load_style()))
        return 0
    if not args.file:
        print("Usage: python -m keepword style learn --file SENT_MAIL.txt "
              "(one message per blank-line-separated block)")
        return 1
    text = Path(args.file).read_text(encoding="utf-8")
    texts = [block.strip() for block in text.split("\n\n") if block.strip()]
    profile = learn_from_texts(texts)
    print(f"Learned your style from {len(texts)} message(s): {describe(profile)}")
    return 0


def cmd_web(args) -> int:
    from .webapp import serve
    serve(args.store or DEFAULT_STORE, host=args.host, port=args.port)
    return 0


def cmd_slack_app(args) -> int:
    from .slack_app import serve as slack_serve
    slack_serve(store_path=args.store or DEFAULT_STORE, host=args.host, port=args.port)
    return 0


def cmd_team(args) -> int:
    from .team import format_overview, team_overview, team_slipping
    if args.action == "slipping":
        items = team_slipping(days=args.days, today=_today())
        if not items:
            print(f"Nothing slipping across the team (>{args.days} days quiet).")
            return 0
        for s in items:
            print(f"[{s['priority'] or '—'}] {s['title']} — {s['person']} ({s['reason']})")
        return 0
    print(format_overview(team_overview(today=_today())))
    print("Team stores live in ~/.keepword/team/<person>/store.json — "
          "share a store file per teammate to include them.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="keepword", description="Keepword — the free AI manager for your work.")
    p.add_argument("--store", default=None, help="path to the local JSON store")
    p.add_argument("--version", action="version", version=f"keepword {__version__}")
    # --store is accepted both before and after the subcommand. The
    # subparser copy uses SUPPRESS so its default never overwrites a
    # --store given before the subcommand.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--store", default=argparse.SUPPRESS, help="path to the local JSON store")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("demo", help="offline demo with sample data", parents=[common]); s.set_defaults(fn=cmd_demo)
    s = sub.add_parser("doctor", help="setup check", parents=[common]); s.set_defaults(fn=cmd_doctor)
    s = sub.add_parser("run", help="ingest sources and update the list", parents=[common])
    s.add_argument("--samples", action="store_true", help="ingest built-in samples")
    s.add_argument("--notes", default=None, help="folder of meeting-notes files")
    s.add_argument("--gmail", action="store_true", help="ingest Gmail (needs env config)")
    s.add_argument("--slack", action="store_true", help="ingest Slack (needs env config)")
    s.add_argument("--outlook", action="store_true", help="ingest Outlook mail via IMAP (needs env config)")
    s.add_argument("--outlook-graph", action="store_true", help="ingest Outlook mail via Graph (needs token)")
    s.add_argument("--teams", action="store_true", help="ingest Teams chats via Graph (needs token)")
    s.add_argument("--imessage", action="store_true", help="ingest iMessage (macOS only, read-only)")
    s.add_argument("--discord", action="store_true", help="ingest Discord channels (needs bot token)")
    s.add_argument("--granola", action="store_true", help="ingest Granola notes (API key or export files)")
    s.add_argument("--fireflies", action="store_true", help="ingest Fireflies transcripts (API key or export files)")
    s.add_argument("--fathom", action="store_true", help="ingest Fathom notes (API key or export files)")
    s.add_argument("--calendar", action="store_true", help="sync configured calendars (ICS/Google/Outlook, read-only)")
    s.add_argument("--calendar-samples", action="store_true", help="sync built-in sample calendar events")
    s.set_defaults(fn=cmd_run)
    s = sub.add_parser("calendar", help="list upcoming meetings", parents=[common])
    s.add_argument("--days", type=int, default=7, help="how many days ahead to show")
    s.set_defaults(fn=cmd_calendar)
    s = sub.add_parser("voice", help="one voice turn: listen, ask, speak the answer", parents=[common])
    s.add_argument("--provider", default="mock", choices=["mock", "local"],
                   help="mock: scripted phrase in, recorded reply out (default); local: system TTS + local STT")
    s.add_argument("--model-provider", default="mock",
                   help="auto|mock|ollama[:model]|api-key[:alias]|claude|gemini|openai (default mock)")
    s.add_argument("--text", default=None, help="question as typed text (instead of listening)")
    s.add_argument("--file", default=None, help="audio file to transcribe (local STT)")
    s.add_argument("--script", default=None, help="mock provider: phrase to 'hear'")
    s.set_defaults(fn=cmd_voice)
    s = sub.add_parser("listen", help="live mic: speak, get the answer out loud (Ctrl+C to stop)", parents=[common])
    s.add_argument("--provider", default="live", choices=["live", "mock"],
                   help="live: real mic + local STT (default); mock: scripted mic frames, offline")
    s.add_argument("--mic", default="auto", choices=["auto", "sounddevice", "pyaudio"],
                   help="capture library for live listening (default auto)")
    s.add_argument("--model-provider", default="mock",
                   help="auto|mock|ollama[:model]|api-key[:alias]|claude|gemini|openai (default mock)")
    s.add_argument("--max-seconds", type=float, default=30.0, help="longest one phrase can run (default 30)")
    s.add_argument("--silence-seconds", type=float, default=1.5, help="silence that ends a phrase (default 1.5)")
    s.add_argument("--turns", type=int, default=0, help="max turns (0 = until Ctrl+C; mock defaults to 1)")
    s.add_argument("--script", default=None, help="mock provider: phrase to 'hear'")
    s.set_defaults(fn=cmd_listen)
    s = sub.add_parser("list", help="show the to-do list", parents=[common])
    s.add_argument("view", nargs="?", default="active",
                   choices=["active", "monitoring", "snoozed", "history", "all"])
    s.set_defaults(fn=cmd_list)
    s = sub.add_parser("brief", help="morning brief", parents=[common]); s.set_defaults(fn=cmd_brief)
    s = sub.add_parser("prep", help="meeting prep for a person", parents=[common])
    s.add_argument("person", nargs="+"); s.set_defaults(fn=cmd_prep)
    s = sub.add_parser("summary", help="end-of-day summary", parents=[common]); s.set_defaults(fn=cmd_summary)
    s = sub.add_parser("ask", help="ask about your work", parents=[common])
    s.add_argument("question", nargs="+")
    s.add_argument("--provider", default="mock",
                   help="auto|mock|ollama[:model]|api-key[:alias]|claude|gemini|openai (default mock)")
    s.add_argument("--voice", action="store_true", help="speak the answer out loud")
    s.add_argument("--voice-provider", default="mock", choices=["mock", "local"],
                   help="voice provider for --voice")
    s.set_defaults(fn=cmd_ask)
    s = sub.add_parser("mcp", help="start the MCP server on stdio", parents=[common])
    s.add_argument("--provider", default="mock",
                   help="auto|mock|ollama[:model]|api-key[:alias]|claude|gemini|openai (default mock)")
    s.set_defaults(fn=cmd_mcp)
    s = sub.add_parser("drafts", help="list drafts pending approval", parents=[common]); s.set_defaults(fn=cmd_drafts)
    s = sub.add_parser("approve", help="approve a pending draft", parents=[common])
    s.add_argument("draft_id"); s.set_defaults(fn=cmd_approve)
    s = sub.add_parser("send", help="send an APPROVED draft (refuses unless approved)", parents=[common])
    s.add_argument("draft_id")
    s.add_argument("--transport", default="mock", choices=["mock", "live"],
                   help="mock records only (default); live really sends")
    s.add_argument("--via", default="", choices=["", "email", "slack"],
                   help="override the draft's channel")
    s.add_argument("--address", default="", help="override the draft's address (email or Slack channel)")
    s.set_defaults(fn=cmd_send)
    s = sub.add_parser("delegate", help="delegate a to-do: draft hand-off + move to Monitoring", parents=[common])
    s.add_argument("todo_id"); s.add_argument("--to", required=True)
    s.add_argument("--via", default="", choices=["", "email", "slack"])
    s.add_argument("--address", default="", help="email address or Slack channel for the hand-off")
    s.add_argument("--provider", default="none",
                   help="none|auto|mock|ollama[:model]|api-key[:alias]|claude|gemini|openai (default none)")
    s.set_defaults(fn=cmd_delegate)
    s = sub.add_parser("nudge", help="pop an OS notification for each urgent item", parents=[common])
    s.add_argument("--notifier", default="auto", choices=["mock", "console", "auto"])
    s.set_defaults(fn=cmd_nudge)
    s = sub.add_parser("draft", help="draft a follow-up for a to-do", parents=[common])
    s.add_argument("todo_id"); s.add_argument("--to", default="")
    s.add_argument("--via", default="", choices=["", "email", "slack"],
                   help="channel the draft would send on (email or slack)")
    s.add_argument("--address", default="", help="email address or Slack channel for the draft")
    s.add_argument("--provider", default="none",
                   help="none|auto|mock|ollama[:model]|api-key[:alias]|claude|gemini|openai (default none)")
    s.set_defaults(fn=cmd_draft)
    s = sub.add_parser("routines", help="routines: list, run due ones, daemon, add, enable/disable", parents=[common])
    s.add_argument("action", choices=["list", "run", "daemon", "add", "enable", "disable"])
    s.add_argument("text", nargs="*", help="plain-language routine for add, or routine id for enable/disable")
    s.add_argument("--routine-id", default=None, help="routine id for enable/disable")
    s.set_defaults(fn=cmd_routines)
    s = sub.add_parser("focus", help="focus mode: hold non-urgent notifications", parents=[common])
    s.add_argument("action", choices=["start", "end", "status"])
    s.add_argument("minutes", nargs="?", type=int, default=25, help="minutes for focus start (default 25)")
    s.set_defaults(fn=cmd_focus)
    s = sub.add_parser("undo", help="revert the last check-off / snooze / priority change", parents=[common])
    s.set_defaults(fn=cmd_undo)
    s = sub.add_parser("done", help="mark a to-do done (undoable)", parents=[common])
    s.add_argument("todo_id")
    s.add_argument("--reason", default="", help="why it is done (shown in history)")
    s.set_defaults(fn=cmd_done)
    s = sub.add_parser("snooze", help="snooze a to-do until a date (default tomorrow, undoable)", parents=[common])
    s.add_argument("todo_id")
    s.add_argument("--until", default="", help="ISO date, e.g. 2026-12-20 (default tomorrow)")
    s.set_defaults(fn=cmd_snooze)
    s = sub.add_parser("history", help="show what changed and why", parents=[common])
    s.set_defaults(fn=cmd_history)
    s = sub.add_parser("brain", help="company brain: per-person memory, slipping, areas", parents=[common])
    s.add_argument("action", choices=["who", "matters", "slipping", "areas", "now"])
    s.add_argument("name", nargs="*", help="person name for 'who'")
    s.add_argument("--days", type=int, default=7, help="quiet days for 'slipping' (default 7)")
    s.set_defaults(fn=cmd_brain)
    s = sub.add_parser("sync", help="two-way task sync with an external tool", parents=[common])
    s.add_argument("adapter", help="todoist|notion|trello|linear|asana|clickup|monday|jira")
    s.add_argument("--direction", default="both", choices=["pull", "push", "both"])
    s.set_defaults(fn=cmd_sync)
    s = sub.add_parser("crm", help="HubSpot / Attio context for a person", parents=[common])
    s.add_argument("action", choices=["status", "who"])
    s.add_argument("name", nargs="*", help="person name for 'who'")
    s.set_defaults(fn=cmd_crm)
    s = sub.add_parser("mcp-http", help="MCP server over HTTP (remote clients)", parents=[common])
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--provider", default="mock",
                   help="auto|mock|ollama[:model]|api-key[:alias]|claude|gemini|openai (default mock)")
    s.set_defaults(fn=cmd_mcp_http)
    s = sub.add_parser("models", help="list usable models + provider status", parents=[common])
    s.set_defaults(fn=cmd_models)
    s = sub.add_parser("style", help="learn your writing style from your own sent mail", parents=[common])
    s.add_argument("action", choices=["learn", "show"])
    s.add_argument("--file", default=None, help="sent-mail text file for 'learn'")
    s.set_defaults(fn=cmd_style)
    s = sub.add_parser("web", help="local dashboard in the browser", parents=[common])
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.set_defaults(fn=cmd_web)
    s = sub.add_parser("slack-app", help="Slack receiver: slash commands + events", parents=[common])
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8766)
    s.set_defaults(fn=cmd_slack_app)
    s = sub.add_parser("team", help="team / leader view: what is slipping across the team", parents=[common])
    s.add_argument("action", nargs="?", default="overview", choices=["overview", "slipping"])
    s.add_argument("--days", type=int, default=7, help="quiet days for 'slipping' (default 7)")
    s.set_defaults(fn=cmd_team)
    return p


def main(argv=None) -> int:
    # Windows consoles default to cp1252, which cannot print the
    # arrows/dashes Keepword uses (→, —). Switch stdout/stderr to
    # UTF-8 so the demo and every other command print cleanly there.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
