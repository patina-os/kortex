# Using kortex

What kortex shows, where, and what each row does. The agent behind it is
[opencode](https://opencode.ai) or [Hermes Agent](https://github.com/NousResearch/hermes-agent);
kortex adds no prompt of its own beyond a conversation's title, so the agent's
instructions decide how it answers: patina's `defaults/agent.md` and your own, which
the hint row's Edit the agent's instructions opens
([below](#the-agents-instructions)). The palette calls itself kortex whichever agent
answers; the hint row of `ai` and the row that says how long name the agent.

```text
Meta+A       why is my wifi slow?
             ◉ Ask kortex: why is my wifi slow?                 Enter
             ─────────────────────────────────────────────────────────
kortex ›     ⚠ Changes your network
               Allow: I'll switch you to the 5 GHz network.
               nmcli connection up home-5G
             ✓ Allow this once
             ✗ Don't, stop here
             ◉ Waiting for your answer
```

## Asking

- **Meta+A** (patina's `ask` key) opens KRunner on kortex alone: whatever you type goes
  to the agent. Enter on "Ask kortex: …" sends it. While a request runs or a row waits
  for your answer, it opens on the conversation instead. With nothing running it opens
  on `ai`: the hint, your recent conversations and, before the first one, two requests
  to try (Enter puts one in the field).
- **Any search** of three letters or more, in KRunner (Meta+Space) or in Plasma's start
  menu, ends with "Ask kortex: …", below what Plasma finds. A search that reads as a
  question or a request comes first instead: it ends with `?`, or it has three words
  or more and starts with a question word or a request (how, why, what, can, please,
  fix, install, clean, free, delete, turn, connect, check, wie, warum, was, kann,
  bitte, hilf, installiere and the like), or it is a sentence of five words or more
  ("the fan is loud since this morning"). A sum, a web address, a command with options
  and most files' names stay searches, however long. With "install" two words are
  enough ("install photocraft"), since KRunner's own first row for them runs the
  `install` command. Words that start the names of settings as often as a request (do,
  set, show, make, change) are not among them. With a conversation going, a second row
  continues it.
- **`ai` and a request** asks at once, as in the versions before 0.4.0; `ai` alone
  lists the recent conversations to continue.
- Nothing reaches the agent before Enter. KRunner keeps its last queries, requests to
  the agent included, in `~/.local/share/krunnerstaterc`.

## The window

With `python3-pyqt6` installed (`sudo apt install python3-pyqt6`), the conversation opens
in a window of kortex's own; KRunner and the start menu stay where you ask. Without it, or
with `off` in `~/.config/kortex/window`, the conversation is in KRunner, as
[the next section](#the-conversation) describes; `echo off > ~/.config/kortex/window`
takes effect at the next request.

- **Meta+A** opens it, or brings it to the front as it is. Closed, it opens on the
  conversation of the last 15 minutes or one still at work, else on a new one.
- **It stays open** when you click elsewhere, and other windows may cover it. Dock
  (Ctrl+Shift+D) puts it at the right edge, full height and above other windows; it
  remembers both that and its size.
- **Enter sends**, Shift+Enter begins a new line. While the agent works, a message waits
  until its answer ends, and Stop is in the place of Send while nothing is typed; Esc
  stops too.
- **A step that asks** is a card: what it would do in kortex's words, the step itself,
  and its answers to click (or Tab and Enter). The keyboard stays in the text field, so
  Enter never allows, and what you type goes there wherever the keyboard was. What you
  send meanwhile is what to do instead: kortex says no to the step first. A "yes" in
  words allows nothing; the card says what does. A card takes a click only after half a
  second without one, in case it was meant for what stood there before.
- **The agent's steps** are one line, "3 steps: df, du, read a file"; a click shows each
  with its command and the end of its output.
- **A question of the agent's** has its answers as buttons; typing answers it as well.
- **The bar** has a new conversation (Ctrl+N), your conversations (Ctrl+H), Dock, and a
  menu with the agent's instructions, its own view in a terminal, and
  [Allow the rest of this task](#allow-the-rest-of-this-task).
- **Closing it** (Ctrl+W) stops nothing: a notification follows the request to its
  answer, as it does while the window is behind others.

## The conversation

Enter sends the request and opens KRunner on the conversation, `kortex ›` (`kortex >` and
`ai ›` work too). It reads like a chat with the agent: its words, not its commands, which
are in the panel (below). While the agent works, every row is one line, so KRunner's
window holds still instead of growing and shrinking with each word. It shows:

- **How long the agent has been at it and what it does**, on the first row: "Working ·
  12 s · running a command" ("reading a file", "using linear", or how many steps so
  far), or "Thinking · 12 s · …" while a reasoning model thinks (the start of the last
  sentence it finished), so a model that thinks for a minute does not look stuck. Stop,
  on that row, ends what the agent does (opencode), and what it wrote until then stays
  under "You stopped it here". While a row asks, it says "Waiting for your answer" and
  holds still, so that the rows can be clicked. While the agent tries a provider it
  cannot reach, it says so at once, in a few words: "Retrying · 7 s · can't reach
  api.example.eu · try 2", or "rate limit at Mistral"; the provider's own words are the
  row under it, "Your AI provider (Mistral): Rate limit exceeded", not the limit of a
  service the request is about. The rows stay the same between two tries. A limit that
  stops the request says whose it is and to wait a minute or pick another model; a key
  the provider refuses says which provider, "Check it with patina ai login", and has the
  login row under it, as a missing key has.
- **Its last words**: the last whole sentence it wrote, on a row of its own.
- **Its steps so far, each in a word**: "Done so far: nmcli · read a file · nextcloud:
  webdav list directory (failed)", a command's first word or the tool in words, a step
  that failed marked so; a step still running is not among them. The commands
  themselves are the panel's.
- **A connected service that did not start**, with its error and what to do: "Nextcloud
  did not start, so the agent cannot use it", then check the network and connect it
  again (`patina ai connect nextcloud`). The agent answers without it meanwhile.
- **A request of another conversation that waits for your answer**: "Another request
  waits for your answer: …"; Enter switches to that conversation, whose rows answer it.
- **Show every step**, which opens the panel.
- **The answer**, once the agent is done, in place of the row that said how long: what
  it said after its last step (what it said between the steps is how it got there),
  with how many steps it took beside it ("Enter copies · 3 steps"). A model that wrote
  its answer only in its thoughts has them shown as the answer, said so, with Ask again
  under it; one whose short last thought only plans says it stopped without an answer. The Markdown a
  model writes is read as far as a row can show it: bold, lists, a table's rows. An
  answer longer than twelve lines (as the row wraps them) or 1,500 characters shows
  its start, and a row below it, Show the whole answer, opens the panel on it. Enter or Copy puts the answer on the clipboard.
- **A row for each action the agent asks to take** (a command, a file change, a web
  request, a service's tool its permissions put on `ask`), in what the agent said right
  before that step ("Allow: I'll add the alias to your .bashrc, after a copy of it as
  .bashrc.bak."). Under the words is what the step does: the whole command as it
  will run, the path and the changed lines of a file, what a service's tool is given
  (without what is empty, a file's content cut short, and for a public link or a
  deletion a line that says what it means), or the folder outside your home it reaches
  ("access outside your home folder").
  Words can be wrong: in a test an agent called a folder that held a thesis "one
  stale cache file", and words may describe the step after this one ("I'll install
  it" over a command that only looks it up). So the row starts with what the step
  would do, in kortex's words, worked out from the step itself: "Deletes", "Runs as
  root", "Installs or removes software", "Changes a service", "Stops a program",
  "Reads from tracker", "Deletes in tracker" and "Changes something in tracker" (from
  the verbs anywhere in the tool's name, so `nc_webdav_read_file` reads), "Changes your
  network", "Shows other programs' passwords and keys" (`ps e`),
  "Creates or changes files", "Changes a file", "Can overwrite a file", "Only looks",
  several at once where a command does several ("Deletes · as root"). kortex reads each
  part of a command for the program it runs, past `sudo`, wrappers such as `env`,
  `nice` or `timeout`, the shell's `if … then`, `for … do` and `( … )`, and a path
  (`/bin/rm`); a command whose program it cannot read ("Runs a command kortex cannot
  read") asks like one that deletes. A step the agent did not explain shows as what it
  does alone. Its answers are the rows under it, to pick with Enter or the mouse:
  **Allow this once**, **Don't, stop here** and, where it may be offered, **Always
  allow** with what it would let through (`Always allow: ls …` lets an `ls` through, in
  this conversation and the next ones). kortex keeps an Always itself, in
  `~/.config/kortex/always` (a line a rule; delete one to take it back), and answers each
  step it covers once: the agent never gets an Always, since opencode's rule for it
  outranked patina's for redirects, and one on `ls` let `ls ~ >> ~/.bashrc` write
  unasked. A step with a redirect (`>`, `>>`), a substitution (`$( )`, backticks) or a
  second command (`;`, `&&`, `|`, a new line) still asks. Enter on the asking row itself answers nothing. Nothing runs before you
  choose. When two steps ask at once, the second has its answer rows once the first
  is answered. Always is offered only for commands that look and change nothing
  whatever they are given (`ls`, `df`, `systemctl status` and the like):
  its rule is the command's start and `*`, so one Always on a `find … | wc -l` let
  `find -delete` run unasked later, and one on a `sudo` every later `sudo`. Not for
  `du` or `wc` either, which print the lines of a file given `--files0-from`, nor `ps`
  (`ps e` prints other programs' environments, a service's token among them),
  `findmnt` and `apt-cache` (`-F` and `-c` print a file), or `git status`, which runs
  the programs a repository's settings name, nor for
  a web page or a search, which send what they are given out. A change to a file, a folder outside your
  home, a service's tool (one that only reads does not ask) and every other command
  offer Allow once and Deny: one Always on a service's delete would let every later
  delete of it through. With Hermes, which names no rule, the command that asks
  decides, and a question it gives up on after
  five minutes (`approvals.timeout`) leaves the palette. opencode asks before
  every change (patina's permissions); Hermes only before what it counts as
  dangerous.
- **What the agent asks you** (opencode's `question` tool: "Which team should the
  ticket go to?"), with a row for each answer it offers. Enter on one answers; so
  does typing your own after `kortex ›`. What a conversation the agent started for a
  part of the work asks is shown here too.
- **Why it stopped**, when the agent or its provider failed, with Show what the agent
  does.

## Allow the rest of this task

Off unless you turn it on. opencode asks before every change (with patina's rules), and
a task of five changes is five questions. If you would rather say yes once per task:

- **Turn it on** with the row "Allow the rest of this task: off" in the list `ai` shows
  (Meta+A with nothing running), or `patina ai handover on` with patina, or by writing
  `on` into `~/.config/kortex/handover`. The same row, `patina ai handover off` or
  `off` in the file turn it off; `KORTEX_HANDOVER` overrides the file.
- **A step that asks** then has a third answer, **Allow the rest of this task**: it
  allows this step and every later step of the same request. Typing `go` after
  `kortex ›` while a step asks is the same. The notification that asks has it too.
- **What still asks, every time** (the row says it in short: deleting, running as
  root, installing software, changing or enabling a service, and the connected
  services' changes): a step that deletes (`rm`, `rmdir`, `shred`, `truncate`,
  `git clean`, `find -delete`, `rsync --delete` and the like), runs as root (`sudo`,
  `pkexec`), installs or removes software (`apt install`, `flatpak uninstall`,
  `pip install`, `npm install`, `patina install`; not `flatpak list` or `dpkg -l`),
  changes or enables a service, a timer or a cron job (`systemctl enable`, `crontab`,
  a file in `~/.config/systemd/user/` or `~/.config/autostart/`), stops a program
  (`kill`, `pkill`), changes something in a connected service, reaches outside your
  home folder, reads what is in your files (opencode's read and grep, which ask where a
  file may hold a secret), or is a command kortex cannot judge: one that overwrites a
  file with `>` (not `2>/dev/null`), runs what another command printed or its own words
  (`$(…)`, `xargs`, `sh -c`, `python3 -c`, `find -exec`), or names its program in a way
  kortex cannot read (`$CMD`). Such a step shows "…: asks every time" in place of the
  third answer.
- **While it runs**, a row says "Allow the rest of this task: on · 2 steps ran on it";
  Enter on it, or typing `ask`, takes it back, and so does a Deny.
- **The answer** is followed by a row that lists every command that ran without a
  question of its own.
- **It ends with the request.** The next request, in the same conversation too, asks
  again from its first change.

What you give up: the yes covers commands you have not seen, and the list of what still
asks matches the shape of a command, not its effect. A `mv` over a file you need, or an
edit that empties one, would run. Hermes has no such answer: it asks only before what
it counts as dangerous, so each of its questions is answered by itself.

## The panel

Show every step, a row while the agent works and after its answer (or Show what the
agent does, the icon on the row that says how long and on the answer), opens the
agent's own interface on the conversation (`opencode attach`, `hermes --resume`) in the
terminal Plasma names, docked at the screen's right edge: as high as the screen's work
area, a fifth of its width but at least 480 and at most 720 pixels, above your other
windows. Every step is there, whole, and the conversation goes on there too, for
longer work such as code; close it when you have seen enough. There is one panel:
opening it again brings it to the front, or shows the current conversation in place
of another. patina puts it on
Meta+Shift+A, which opens the agent's interface alone when there is no conversation
yet. The docking is a small KWin script kortex loads over D-Bus for the moment the
window takes to appear (Plasma lets no program place its own window on Wayland);
without KWin the terminal opens where it would.

Typing after the marker continues the conversation (`kortex › and in dark mode?`).
Another search typed over it leaves the conversation alone.

## When KRunner is closed

A click elsewhere closes KRunner, and the agent keeps working. A few seconds later a
notification says that it works on your request; the same notification then says what
it answered (its last words, which after a task say how it went) or why it stopped. A
step that asks comes as a notification of its own, with what the step would do in its
title ("kortex asks first · Changes your network") and its answers as buttons: Allow
once and Deny, beside Show. It goes once the step is answered, there or in the palette.
A question of the agent's comes as a notification of its own too, and
so does a provider that puts the request off for more than a minute (a free limit
used up), with the time of its next try, or that the agent has tried for ten seconds
without reaching it. Show, or a click on the notification, opens
the conversation in KRunner. A request you leave for a new one, or for a conversation
from the list, while the agent works on it is followed on: a notification says when
it asks first, with Allow once and Deny as for the current one, and what it answered,
and its Show opens that conversation.

The start menu shows neither a long answer nor a row's actions, so a request sent from
there opens the conversation in KRunner.

## A key for the agent

patina puts the palette on Meta+A and the panel on Meta+Shift+A. On another desktop,
bind a key (System Settings, Shortcuts, Add New, Command) to:

```sh
dbus-send --session --print-reply --dest=io.github.patina_os.kortex /runner \
  io.github.patina_os.kortex.Open
```

kortex's `Open` opens the palette on kortex alone, or on the conversation while a
request runs or waits for an answer; D-Bus starts kortex for it. Earlier releases' key
called KRunner itself (`org.kde.krunner /App querySingleRunner string:kortex string:`),
which shows an empty field whatever runs.

The panel, the same way: `io.github.patina_os.kortex.Panel` in place of `Open`.

## opencode or Hermes

kortex talks to opencode. For Hermes, write `hermes` into `~/.config/kortex/agent`
(patina's `patina ai on hermes` does), or set `KORTEX_AGENT=hermes`. A kortex that runs
stops when the file names the other agent, and D-Bus starts one for it.

`KORTEX_OPENCODE_URL` (with `KORTEX_OPENCODE_PASSWORD`), or `KORTEX_HERMES_URL` (with
`KORTEX_HERMES_KEY`), points kortex at a server that runs already, which it then never
stops. `KORTEX_OPENCODE` and `KORTEX_HERMES` name the programs when they are not on
`PATH` or where their installers put them.

## The agent's instructions

The hint row ("Ask kortex: type your request") has one action, **Edit the agent's
instructions**: what the agent should always keep to, such as the language it answers
in, how short, or what it leaves alone.

- **With patina**, it runs `patina ai prompt` in a terminal: your editor opens
  `~/.config/patina/agent.md`, your instructions in addition to patina's own
  (`defaults/agent.md`, which keeps coming with each `patina update`). patina hands
  them to opencode or Hermes alike and stops kortex, so the next request starts the
  agent with them.
- **Without patina**, it opens the agent's own file of your instructions in the
  desktop's editor: `~/.config/opencode/AGENTS.md` for opencode, `~/.hermes/SOUL.md`
  for Hermes, empty when it was not there.

## When it seems stuck

kortex writes each request's way to the journal:

```sh
journalctl --user -b | grep kortex
```

- `asking opencode`: the request left kortex.
- `starting … opencode serve …`: the first request after a quiet quarter of an hour
  starts the agent's server; Hermes' gateway can take a minute.
- `opencode asks first: bash`: a row waits for your answer.
- `KRunner asked again: the palette follows the conversation`: KRunner shows what
  kortex sends it. Without this line the palette stands still while the agent works;
  the notification still comes.
- `kortex answered after 12 s`, or `kortex stopped after …` with the reason.

The agent's own output is in `~/.local/state/kortex/opencode.log` (or `hermes.log`).
