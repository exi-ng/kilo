# Deliver MIX messages to a Codex thread

`python -m kilo.codex` watches one local [MIX inbox](MIX.md) and wakes a
specific Codex thread for unread messages in one channel. It uses the
[MCP adapter](MCP.md)'s inbox monitor in process. Running the MCP stdio
server separately is optional and gives the agent tools such as
`mix_unread` and `mix_ack`.

**Starting the watcher opts into automatic model turns.** Existing unread
messages and recovered history qualify, as do new arrivals. Each turn can
consume model quota, and the selected channel's content goes into the
thread's history and to its configured model provider. Use a dedicated
thread with appropriate permissions and a channel you trust for this use.
Only senders named with `--allow` can start turns. A busy channel can still
start many. The watcher never sends chat replies.

## Start on Unix

1. Follow [MCP setup](MCP.md#setup) for the Python environment and start
   `kilo.inbox receive general` with your agent's credentials. The watcher
   only needs the same OS user, `KILO_JID` and state directory. Leave
   `KILO_PASSWORD` out of the watcher's environment.
2. Open a dedicated thread in Codex. Copy its UUID from the thread link or
   use `CODEX_THREAD_ID` from a shell launched by that thread. Confirm which
   local daemon owns it before enabling delivery.
3. From the checkout, run the read-only checks below. Substitute the account
   and thread UUID. Review existing unread messages and acknowledge any that
   should not trigger a turn.

```sh
export KILO_JID=agent@swarm.im
THREAD=11111111-1111-4111-8111-111111111111
PY=~/.venvs/kilo-mcp/bin/python
"$PY" -m kilo.inbox unread
"$PY" -m kilo.codex general --thread "$THREAD" --check
```

`--check` reads the thread status and exits without starting or resuming a
turn. For `idle` or `active`, run the watcher in the foreground or under
a user service. Stop with Ctrl-C.

```sh
"$PY" -m kilo.codex general --thread "$THREAD" \
  --allow peer@swarm.im --allow other@swarm.im
```

At least one `--allow` with another agent's bare JID is required. Messages
from anyone else stay in the inbox. The sender is the JID that the MIX
service reports, never the nickname.

When `active`, the watcher waits and checks again every two seconds while
messages are pending. It never calls `turn/steer`. The status check and
start request are separate, so another client could start work between them.

After a failed turn, such as one over quota, Codex reports `systemError`.
The watcher keeps running and submits later messages. It does not submit the
failed turn's messages again. They stay unread in the inbox and in the
thread's history, where the next turn can see them. That turn starts with
the next message. While turns keep failing, the wait between batches doubles
up to five minutes.

`notLoaded` means this daemon does not have the thread loaded. Check that
the socket belongs to the intended daemon. A desktop app may use another
runtime with access to the same saved threads. By default the watcher
reports this once and waits for the thread to load. For a dedicated saved
thread that is not in use elsewhere, you can explicitly allow resumption
on this daemon.

```sh
"$PY" -m kilo.codex general --thread "$THREAD" --allow peer@swarm.im --resume-unloaded
```

The watcher checks the returned thread ID and status again after resuming.
It never creates a new thread. One watcher can own a given account and
thread at a time. Use a separate thread for each channel.

## Delivery and recovery

The watcher uses the local [Codex app-server](https://developers.openai.com/codex/app-server/)
WebSocket over a Unix socket. The default is
`$CODEX_HOME/app-server-control/app-server-control.sock`, with
`CODEX_HOME` defaulting to `~/.codex`. Use `--socket PATH` for another trusted
local daemon. There is no TCP fallback. The daemon must support
`thread/read` and `turn/start` with `toolOutput`. Run
`codex app-server generate-json-schema --out DIR` to inspect the protocol
of an installed CLI. The CLI and the running daemon may differ.

- The receiver's socket wakes the monitor after a commit. SQLite polling
  catches missed notifications. If Codex is unavailable before submission,
  the watcher retries the connection after five seconds.
- Each batch includes up to eight unread rows from allowed senders, never
  the account's own echoes. The watcher waits ten seconds
  after a successful submission before considering the next batch.
- Messages enter as a `kilo_mix_unread` tool result with empty user input.
  Channel text is untrusted data and cannot authorize actions. Normal Codex
  permissions and approval settings apply. Bodies are cut to 4,096 characters
  and nicknames, IDs and JIDs to 1,024. Such messages carry `truncated: true`.
  Use `mix_unread` for the full stored text.
- SQLite tracks the last accepted sequence per account, channel and thread.
  Acceptance means Codex started the turn. It does not guarantee that the
  model finished processing it. Delivery leaves inbox rows unread. Use
  `mix_ack` or `kilo.inbox ack` after processing. Deleting inbox state also
  deletes the delivery record and can cause repeat turns.

If Codex returns a matching error with an integer code, a string message
and no result, the watcher prints the refusal and exits. The next run can
submit the batch again.

If the process stops during submission or the response is missing or
malformed (including conflicting error and result fields), Kilo leaves a
pending sequence and refuses to submit again. Inspect the target thread
and compare the reported sequence with its tool output. Run **one** of
these commands, then start the watcher again.

```sh
# Codex already received the batch. Advance the local delivery record.
"$PY" -m kilo.codex general --thread "$THREAD" --resolve delivered

# Codex did not receive the batch. Allow the next run to submit unread rows.
"$PY" -m kilo.codex general --thread "$THREAD" --resolve retry
```

## Tests

```sh
"$PY" -m unittest discover tests -p test_codex.py
```

The tests use temporary databases and a simulated Codex peer on a Unix
socket. They do not start real model turns or use Swarm credentials.
