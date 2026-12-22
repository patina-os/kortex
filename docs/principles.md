# Principles

- **Free software**: GPL-3.0-or-later, like patina.
- **Local first.** kortex itself sends nothing anywhere; where a request goes is the
  agent's configuration. With Ollama, requests and answers stay on the machine, but two
  things around them do not: opencode fetches its list of models from
  `models.opencode.ai` whenever its server starts (`OPENCODE_DISABLE_MODELS_FETCH=1`
  stops that), and on its first prompt it fetches the provider's package from npm.
  KRunner keeps its last queries, requests to the agent included, in
  `~/.local/share/krunnerstaterc`.
- **No action without a yes.** kortex answers a permission request only with the
  answer you gave. "Always" is kortex's own rule, which its row spells out (`Always
  allow: ls …` lets an `ls` through), kept in `~/.config/kortex/always` for every
  conversation; the agent is answered once for each step it covers, and never gets an
  Always of its own, whose rule outranked patina's for redirects. A step with a
  redirect, a substitution or a second command still asks. Since that rule takes any
  arguments, Always is offered only for
  commands that look and change nothing and print no file whatever they are given,
  and never for a change to a file, a service's tool, a web page or a search. A request opencode cannot list comes from its
  event stream and is answered like any other.
- **Handing over is your choice, and off until you make it.** With Allow the rest of
  this task turned on, one yes can cover steps you have not seen: kortex then answers
  the later steps of that request for you. That gives up part of what opencode's rules
  are for, so it is off by default, it ends with the request, it never covers what
  deletes, runs as root, installs software, changes or enables a service or changes
  something in a connected service, nor a command kortex cannot read, and the answer
  lists what ran
  on it. The list of what it never covers matches a command's shape, not its effect:
  it is a guard, not a proof.
- **What a step would do is kortex's to say.** The line over a step that asks
  ("Deletes", "Runs as root") comes from the step, never from the agent's words, which
  may be wrong.
- **Root through a dialog.** The agent has no terminal, so `sudo` cannot ask for a
  password there. patina sets the session's `SUDO_ASKPASS` to a password dialog in the
  theme's colours and tells the agent to run `sudo -A`; on another desktop, point
  `SUDO_ASKPASS` at a dialog of your own (`ksshaskpass`, for one) for the same.
- **Python 3**, with `python3-dbus` and `python3-gi` from Debian's archive: a
  readable program, no build step; its window is a second one, on `python3-pyqt6`. kortex may be Python because it lives in a repository of its
  own; patina's own tooling is bash.
- **Small and boring**: one program that thinks and one that draws its window, a D-Bus
  service file for each, one icon. The window decides nothing: without it, or without
  Qt's Python bindings, the palette does all of it. No daemon beyond what D-Bus activation starts, no model runtime of
  its own, no telemetry.
- **Plasma 6 and its D-Bus runner interface only**; no compiled KRunner plugin, so it
  does not break with a Plasma update's ABI.
- **The words are yours, the rest the agent's**: kortex adds no prompt of its own
  beyond a conversation's title.
