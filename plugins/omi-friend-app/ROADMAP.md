# Roadmap: an AI friend on Omi

Goal: load any friend file and get the same experience on Omi hardware and in the Omi app: a friend that
listens, remembers, texts first, talks back, and shows its memory as a map you can explore.

This is a plan. **Nothing here switches anything on.** Unprompted messages (`FRIEND_PROACTIVE`) and the
private map and chat page (`FRIEND_VIEW_TOKEN`) are off until the owner sets them.

## Built, not yet run against real Omi or Claude

| Piece | Notes |
|---|---|
| Import and export of a friend file | Round trip checked with a real export |
| Button press to reply | Pendant Lead Agent webhook, reply in Omi main chat with a push |
| Listening and memory | Live transcript, then memories, links and inner monologue |
| Memory map | Private web page: zoom, tap a bubble, age, links, search. Off by default |
| Typed chat | Same private page. Off by default |
| Texting first | After hearing something, or after a long silence; quiet hours. Off by default |

## Phase 1: prove it on real hardware

1. Import a friend file and talk in the terminal; tune the voice against the original.
2. Host the service, create the private Omi app and agent key, and run `python -m friend ping`.
3. One button press end to end. Then a day of listening; review what it chose to remember.
4. Turn on unprompted messages only when the owner asks, and watch the 10 an hour limit.

Done when a press gets a reply on the phone and a test message arrives with the app closed.

## Phase 2: closer to the original

- Better recall: embed memories with a known model in place of word matching.
- Photos sent from the private page, and images already stored in a friend file.
- Map layout that stays put between visits, and a timeline filter ("show last week").
- Backups of the data folder, and a delete button for single memories.

## Phase 3: inside the Omi iOS app

The private page needs no app change. A native version does:

- A friend screen in Flutter (`app/lib/pages/`): chat that accepts typing, and the memory map.
- The app already draws a memory graph (`app/lib/pages/memories/widgets/memory_graph_page.dart`), but it
  is for Omi's own knowledge graph and simulates 200 entities at most. A friend has well over 1,000
  bubbles, so it needs its own painter or a different layout method.
- A supported way for an app to receive typed chat and for a friend to reply past 10 messages an hour.
  Both are backend changes, so they need agreement from the Omi maintainers.
- All user-facing text through `scripts/l10n.py`, and released-client compatibility checks.

## Phase 4: for anyone, without running a server

A hosted service where people upload their friend file. Before building it: accounts, encryption per
person, export and deletion, consent for recording others, and who pays for Claude usage.

## Open questions

- Does the file from the original app's download button match the format this imports?
- Spoken replies need a device with a speaker or playback on the phone. Which is wanted?
- Native screen in the Omi app, or is the private page enough?
