# How kortex works

```text
KRunner ──D-Bus (org.kde.krunner1)──> kortex ──HTTP on 127.0.0.1──> opencode serve
start menu                              │                            or hermes gateway
                                        │                                   │
notifications <─D-Bus───────────────────┘                 Ollama (local) or a cloud provider
```

One Python program, `kortex.py`, with a KRunner desktop file and a D-Bus service file;
and `kortex-window.py`, which draws [the window](#the-window).

## A KRunner D-Bus runner

KRunner calls `Config`, `Match`, `Actions`, `Run` and `Teardown` on kortex over the
session bus (`org.kde.krunner1`), the documented interface for runners that are not
compiled into KRunner. kortex is started on demand by D-Bus activation
(`io.github.patina_os.kortex`) and holds no state KRunner needs. Both KRunner and the
start menu send it every search; it tells the start menu (plasmashell) from KRunner by
who calls it over D-Bus.

KRunner never waits for the agent: every request to it goes to a thread of its own, and
a match shows what the agent said last. A request still on its way, or an agent that
starts, shows as "Working · 2 s", as the row that follows it; the list `ai` shows,
before the agent has listed the conversations, as "Loading your conversations…". The
conversation shown last is kept in `~/.local/state/kortex/session`, so `kortex ›`
shows it again after kortex restarts.

## The palette that pulls

KRunner asks for matches; it is not told about new ones. While the conversation is on
screen and changes, kortex runs the query again through KRunner's own D-Bus method
(`org.kde.krunner /App querySingleRunner`) with the marker and a space, `kortex › `, so
KRunner asks again and gets the news; the first time it does for a request, kortex
logs "KRunner asked again". KRunner asks only for a query that differs from the one it
shows, so each refresh puts an invisible word joiner (U+2060) after the marker or takes
it away again. While a request runs, the elapsed seconds are news too, except while a
row asks, which must hold still to be clicked.

A refresh replaces what the query line holds with what KRunner asked for last, so it
comes only while the line holds the bare marker (or `ai`), never while a follow-up is
typed after it: that one's rows show the news with each key, and once it runs the line
holds the bare marker again. kortex sends a refresh a moment after deciding on it, and
drops it if KRunner called meanwhile (a key typed, the line emptied, KRunner closed).
KRunner calls kortex from the first letter, so a letter typed over the conversation
reaches it, and the space after the marker is kortex's own, because KRunner does not
call again for a space typed at the end and a refresh would take it away. 0.5.0
refreshed a follow-up too: each refresh put back the line as KRunner had last asked
for it, without the key typed since, and emptied the rows for a moment, so Enter could
find nothing to run.

KRunner sizes its window to its rows and gives a one-line row a fixed height, while a
multi-line row grows by a line with each word that wraps; in the free-floating mode the
window hangs from a third of the screen's height, so its bottom edge moves. So while
the agent works, every row is one line: how long it has been at it and what it does,
its last whole sentence, its steps so far in a word each, and Show every step (the
panel shows the commands). The window changes its height when a step asks and when the
answer comes, the two multi-line rows, not with each word.

## A step that asks

opencode's permission request becomes a row and its answers. The row's first line is
what the step would do (`risk` in `kortex.py`): each part of the command, cut where a
shell cuts it, is read for the program it runs (`program_of`: past the shell's own
words, wrappers, `sudo` and a path, quotes and backslashes taken off), and that
program and its verb are matched against short lists (deletes, installs, services,
stops, network, files, looks); a part whose program kortex cannot read is held. A
pattern finds a command that hides another (`$(…)`, `xargs`, `sh -c`, `find -exec`),
a redirect finds a `>` that overwrites (not one to `/dev/null` or `2>&1`), and for a
step that is no command its kind decides (a change to a file, one in a folder of
services, a service's tool by its verb, a folder outside the home folder). Then the
agent's words and the step itself. The answers are matches of their own (`allow`,
`always`, `rest`, `deny` and the request's id), ordered by relevance under the row,
so they read as words and take Enter, with what they cover in their own text, since
KRunner shows a subtext only on the selected row; the asking row has no actions, and
its id with `allow-once` or `deny` still answers, for callers that run it by id.

Allow the rest of this task (`handover_on`: `KORTEX_HANDOVER`, else
`~/.config/kortex/handover`) is kortex answering for the user: it remembers the
conversation whose request was handed over and, each time it fetches the conversation,
replies `once` to every step that asks and is not held by `risk`, with KRunner open or
closed, and keeps what it allowed for the answer to list. A new request, another
conversation, a Deny or the agent's reply ends it. Nothing is written to opencode's
configuration, and no rule of opencode's changes.

While KRunner is closed (its `Teardown`), kortex follows the request with one
notification (`org.freedesktop.Notifications`): after three seconds that the agent
works on it, transient, then, in its place, how it ended. Show and a click on it are
its actions; kortex listens for `ActionInvoked` and opens KRunner on the conversation.
A notification that asks for a step has the step's answers as actions too (Allow once,
Deny, and Allow the rest where it is offered); kortex answers the agent on one and
closes the notification (`CloseNotification`) once the step is answered anywhere.

## opencode as the agent

kortex starts `opencode serve` on 127.0.0.1 with a random port and a password
(`OPENCODE_SERVER_PASSWORD`, generated once, kept in `~/.config/kortex/` with mode
0600), and stops it, and itself, after a quiet quarter of an hour: no request, no
panel open and no conversation of the server's at work (`GET /session/status`). It uses the server's
API:

| Call | For |
|---|---|
| `POST /session` | a new conversation |
| `POST /session/:id/prompt_async` | the request |
| `GET /session/:id/message`, `GET /session/status` | the answer, and whether the agent is at work |
| `GET /permission`, `POST /permission/:id/reply` | the rows that ask: `once` or `reject` (kortex keeps an Always itself) |
| `GET /event` | what the two above cannot tell |
| `GET /config`, `GET /config/providers`, `POST /instance/dispose` | before a request: whether the model's provider has a key |

It reads them when KRunner asks, and every 0.7 s while a conversation is on screen, a
request runs or the agent works or asks; otherwise not at all until the next look. The event stream fills three gaps of opencode 1.19:

- `GET /session/:id/message` keeps a text or reasoning part empty until the part is
  done, while the stream sends its words (`message.part.delta`); kortex keeps them and
  fills the part in, so the answer and the agent's thoughts grow on screen.
- `GET /permission` fails as a whole while a web fetch without a timeout waits; kortex
  takes the requests from the stream (`permission.asked`, `permission.replied`).
- An error that comes before the agent writes a reply (`session.error`, "Model not
  found" for a provider without a key) is said only on the stream: the request stays
  stored without a reply. kortex keeps the error and shows it as the reply.

Before a request goes, kortex checks that the provider of opencode's model (`model` of
`GET /config`) is among those opencode can use (`GET /config/providers`), which holds
only those with a key or an address. One that is not is said at once ("Mistral has no
key yet"), the request is not sent, and a row opens `patina ai login` (or opencode's
own `opencode auth login`) in a terminal. opencode reads its keys as it starts: when its
keys' file changed since and nothing of it works, kortex has it read them again
(`POST /instance/dispose`) before it says so. A conversation whose request the agent
stored and never answered, with an error kortex did not hear (it started after), says
so when it is opened, with Enter to ask again.

opencode reads its own configuration, so the model, the provider and the permissions
are the user's (patina writes them at install time).

## Hermes Agent as the agent

With `hermes` in `~/.config/kortex/agent`, kortex starts `hermes gateway run` with its
API server on 127.0.0.1 (`API_SERVER_KEY`, the same generated password,
`API_SERVER_PORT`, a free port) and stops it with itself.

| Call | For |
|---|---|
| `POST /api/sessions` | a new conversation |
| `POST /v1/runs` | the request |
| `GET /api/sessions/:id/messages`, `GET /v1/runs/:id` | the answer, and whether the run is done |
| `GET /v1/runs/:id/events` | the run's approval requests |
| `POST /v1/runs/:id/approval` | the answer to one: `once` or `deny` (kortex keeps an Always itself) |

Hermes asks first only before a command it counts as dangerous (deleting a folder,
formatting a disk, piping a download into a shell, root through `sudo -A`), not before
every change as opencode does: it edits files, deletes a single file, stops a process
or installs an app from Flathub without asking. With `approvals.mode: manual` (patina
sets it) no second model decides which commands to let through. A request left
unanswered is denied after Hermes' timeout (five minutes). Hermes' own extras,
messaging and its scheduler, run in that gateway only when you set them up
(`hermes setup`).

## Services connected on the fly

opencode reads its MCP servers (`mcp` in `opencode.json`) when its server starts, not
again. When the file changes while kortex's server runs, kortex adds the servers that
are new and enabled through `POST /mcp`, their `{file:...}` and `{env:...}` filled in as
opencode fills them in its file (a token file), before the next request and while a
conversation is on screen: a service connected mid-conversation (`patina ai connect`)
is there for the agent's next step. A server changed or removed takes effect at the
server's next start.

Hermes reads its own (`mcp_servers` in `~/.hermes/config.yaml`) when its gateway
starts, and keeps a conversation's tools as they were when it began: when the file
changed, kortex stops the gateway it started once no run is busy, and the next request
starts it again, so the service is there from the next conversation on.

## The window

`kortex-window.py` draws the conversation with Qt's widgets and decides nothing. kortex
builds what it shows as plain data (`Kortex.talk`: the blocks of the conversation in
order, what the agent does now, what is offered) from the functions the palette's rows
come from, and sends it as JSON in a D-Bus signal, `Conversation`, whenever it changed.
The window sends back what was typed (`Say`) or the id of what was pressed (`Press`),
the same ids KRunner sends for a row, and how it stands (`Window`: closed, hidden, open,
front), which decides whether a notification tells of an answer. A docked window
counts as seen.

D-Bus activation starts it for kortex's `Show`. Closed, it keeps what was typed for ten
minutes and then ends; a kortex that restarts hears of the window from the window.

On Wayland a program may neither place its window nor raise it without a token of the
window manager's, which Plasma did not always give one started from a shortcut. So the
window asks KWin with a script, as the panel does (`~/.local/state/kortex/window.js`).
Plasma's Qt plugin tells KWin a colour scheme for the title bar where the program names
one (`KDE_COLOR_SCHEME_PATH`): the window names the desktop's with the bar in its own
background, for the moment KWin takes it over.

The agent's Markdown is read without HTML, loads no picture and no file, and a link
opens only when it is a web or mail address and you click it.

## The panel

Show every step (the `steps` row; the `terminal` action is its icon) and `Panel` on kortex's own D-Bus
interface run the terminal Plasma names (`TerminalApplication` in `kdeglobals`, else
konsole) with `opencode attach <server> --session <id>` (Hermes: `hermes --resume
<id>`; without a conversation, `opencode attach <server>` or `hermes`), the password in
the environment, not on the command line. Then kortex writes a KWin script
(`~/.local/state/kortex/panel.js`) and loads it through `org.kde.KWin /Scripting`: it
waits for a window of the terminal's process and gives it the right edge of the work
area of its screen, full height, `PANEL_SHARE` of the width within `PANEL_MIN` and
`PANEL_MAX` pixels, kept above. kortex unloads it after 20 seconds. A terminal that
hands its window to a process already running (konsole's single process mode, kitty's
`--single-instance`) is not found and stays where it opens. kitty gets `--class
io.github.patina_os.kortex`, the app id of kortex's hidden application entry
(`kortex-panel.desktop`, installed under that name), so the taskbar shows the panel as
kortex with its icon, apart from the terminal's other windows; another terminal keeps
its own.
