# Roadmap

## First release, done when

The unchecked items are for a real desktop: [the desktop run](desktop-run.md) is the
checklist for them.

- [ ] A request in KRunner on Debian 13's Plasma answers from a local model through
  opencode and Ollama, and from a cloud model with the same configuration switched.
  The first run on real hardware (0.3.4, a cloud model) stood still at "Thinking…":
  opencode keeps a part empty until it is done, which 0.4.1 fills in from its event
  stream. To try again with 0.4.1, with a cloud and with a local model.
- [x] A request that needs a change shows the Allow / Always / Deny rows, and nothing
  runs before one is chosen: the end-to-end tests, and patina's desktop workflow in a
  real Plasma 6.3 session.
- [x] KRunner follows the conversation by itself (0.4.0): patina's desktop workflow
  fails without kortex's "KRunner asked again".
- [ ] The panel (Show what the agent does, Meta+Shift+A) docks the agent's view of the
  session at the right edge on Wayland, on a real desktop (seen on X11 in a test
  session only).
- [ ] Installing and removing it per user leaves nothing behind but `~/.config/kortex`:
  the password file, and the agent's name and the hand-over setting where they were set.

## Choices still open

- **Leaving KRunner.** The design study of November 2026 ([design/](design/)) drew
  three other homes for the conversation: a window of kortex's own, a widget in the
  panel, and a session that docks beside the user's work. The decision was to stay in
  KRunner (0.9.0) and to keep the others on record. What would reopen it: users who
  hold sessions of many turns, for which the palette shows only the last answer, or a
  KRunner release that breaks the refresh kortex depends on. Taken up again in December
  2026, and decided for a window of kortex's own, with KRunner as the place to ask
  ([design/](design/)). To see on a real desktop with
  [the desktop run](desktop-run.md): that Meta+A and a notification bring it to the
  front with the keyboard.
- **The 0.9.0 palette on a real desktop.** The answer rows, their order under the row
  that asks, the notification's buttons and its closing were tested against fakes
  only. patina's desktop workflow has since shown the rows in their order in a real
  KRunner on Plasma 6.3 (kortex 0.9.1). Still to see, with
  [the desktop run](desktop-run.md): what Enter does on a row that only says
  something, and that Plasma's notifications show their buttons and close.

- **Streaming in KRunner.** The first run on real hardware (0.4.1) showed the window
  growing and shrinking with each refresh, as the answer grew a line and the thoughts
  below it came and went. 0.5.0 shows one-line rows while the agent works and the
  answer once it is done; whether that reads well, and whether the selection stays
  where it is, is still to see on Plasma 6.3 (Debian 13) and the current Plasma.
- **A name of its own.** The palette says kortex whichever agent answers (0.5.0), from
  one place, `NAME`, so that a name the user gives it can take its place later; the
  agent is named as a detail, in the hint and the row that says how long.
- **Other agents.** opencode and Hermes are the two backends, each a small adapter
  behind the same calls: send, follow, answer a permission. A third (Goose, for
  example) would be another.
- **Your own API without editing a file.** [docs/setup.md](setup.md) has the user
  write a `custom` provider into `opencode.json` by hand. The opencode plugin
  `@coool/opencode-custom-provider` (MIT) asks for the address and key instead and
  loads the models from `/models`. Version 0.1.8, read in November 2026, sends nothing
  but that request, starts no processes and runs no install script. To revisit once
  opencode 2 is released:
  - It is written for opencode 2's plugin API (`@opencode/plugin` 2.x). Under
    opencode 1.19.5, `opencode plugin` registers it in `tui.json` only, so
    `opencode serve`, which kortex talks to, never loads it.
  - The command in its README, `opencode plugin add …`, would install the npm
    package `add` under opencode 1.19.5, whose command takes the module directly.
  - It keeps a second copy of the key in opencode's plugin storage. The `read` rules
    of [docs/setup.md](setup.md) do not cover that file yet, so the agent could read
    it and send the key to the model.
  - One maintainer, on npm since October 2026, with no source repository named. Only
    a pinned version may go into the guide, read again before each new pin.

## How it reaches users

1. A release here, installed per user with `install.sh`, no root: what patina does
   today, from the tagged release (`manifest/upstream.yaml` in patina).
2. The KDE Store, where Plasma's "Get New Stuff" finds KRunner runners.
3. A Debian package, so that patina can install it from Debian's archive like the rest
   of what it installs.
