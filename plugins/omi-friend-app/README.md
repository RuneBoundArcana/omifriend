# Your AI friend on Omi

Load an AI friend's exported state (memories, links between them, chat history, inner monologue) and keep
talking to it through Omi hardware. You run your own copy, so your friend's data stays with you.

- **Press the button and speak:** your friend answers in the Omi main chat, with a notification.
- **Wear it:** your friend hears the live transcript and keeps forming memories.
- **Open your private page:** a zoomable map of every memory, and a chat where you can type.
- **Let it text first:** unprompted messages arrive in the Omi app on your phone.

Replies are written by Claude, so the state file's contents and what Omi hears are sent to Anthropic.
The default model, `claude-opus-5-6`, needs 30-day data retention on your Anthropic account.

## Limits

- Omi accepts **10 messages an hour** from an app. Extra replies wait and arrive later.
- Text **typed** into Omi chat does not reach your friend. Press the button, or type on your private page.
- Replies are text, not speech.
- The original app's prompts are not in a state file, so the personality is rebuilt from the memories and
  messages. It will be close, not identical.
- Memory search matches words. The file's embeddings are kept but not used.
- Anyone near you can be heard. Recording other people may need their consent where you live.

## 1. Load your friend

Needs Python 3.10+.

```bash
python3 -m venv venv && . venv/bin/activate
pip install -r requirements.txt
cp .env.example .env    # fill it in as you go
set -a && . ./.env && set +a
python -m friend import /path/to/friend_state.json
python -m friend chat   # try it before touching Omi
```

For Claude access run `ant auth login`, or set `ANTHROPIC_API_KEY`
([ant CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)).

## 2. Put the service online

Omi needs a public `https` address. Use any host that keeps the `data/` folder, or a tunnel from your own
computer. Put the address in `PUBLIC_URL`.

## 3. Set up Omi

1. **Your user id** goes in `OMI_UID`.
2. **A private app named after your friend** (Omi app > Apps > Create app), with the *external integration* capability:
   - Trigger: *transcript processed*
   - Webhook URL: `PUBLIC_URL/webhook/transcript?token=YOUR_FRIEND_WEBHOOK_TOKEN`
   - Chat tools manifest URL: `PUBLIC_URL/.well-known/omi-tools.json`

   Start the service first (step 4) so Omi can read the manifest, then install the app, create its API key,
   and set `OMI_APP_ID` and `OMI_APP_API_KEY`.
3. **An agent key** (Omi app > Settings > Integrations > connect your own agent), named after your friend.
   Set `OMI_AGENT_API_KEY`.

## 4. Run

```bash
python -m friend serve      # keep this running
python -m friend connect    # once, in a second terminal: sends button presses here
```

`serve` needs all the `OMI_*` values; for the first start, before the app exists, any placeholder works for
`OMI_APP_ID` and `OMI_APP_API_KEY`. Restart it after filling in the real ones.

## Memory map and chat

Set `FRIEND_VIEW_TOKEN`, restart, and open `PUBLIC_URL/#YOUR_TOKEN` in Safari on your iPhone. Use Share >
Add to Home Screen to keep it like an app.

- **Map:** pinch or scroll to zoom, drag to move, tap a bubble to read it, see how long ago it was placed,
  and follow its links. Search finds bubbles by words.
- **Chat:** type to your friend. These replies do not count against Omi's hourly limit and do not send a
  notification.

Anyone with that link can read every memory. Do not share it, and change the token if it leaks.

## Messages to your phone

Check the path first: `python -m friend ping` should make your iPhone buzz. Then set
`FRIEND_PROACTIVE=true`. Your friend may speak up after hearing something, and, if `FRIEND_CHECKIN_HOURS`
is above 0, after a long silence. `FRIEND_PROACTIVE_MINUTES` and `FRIEND_QUIET_HOURS` keep it polite.
Allow notifications for Omi in iOS settings.

## Keep a copy

```bash
python -m friend export friend_state.json
```

This writes the same format you imported. It holds the latest 1,000 chat events, and it is private: keep it
and `data/` out of git.

## State file format

A JSON object. Only `friendName` is required.

| Field | Contents |
|---|---|
| `friendName` | The friend's name |
| `interiority` | Current inner monologue |
| `memoryState.elements[]` | `id`, `description`, `dateCreated`, `useCount`, `relatedEvents` |
| `memoryState.connections[]` | `fromId`, `toId`, `connectionType` |
| `messageHistory[]`, `activeChatEvents[]` | `index`, `chatEvent` (`textData`, `isUserMessage`, `overheardSummaryText`, `dateOccured`) |

## Test

```bash
pip install pytest && python -m pytest tests
```
