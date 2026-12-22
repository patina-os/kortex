#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""kortex: the AI agent in KDE Plasma's command palette.

A KRunner D-Bus runner (org.kde.krunner1). Any search in KRunner or Plasma's start menu
ends with "Ask kortex: …" (first when it reads as a question), `ai <request>` asks at
once, `ai` alone lists the recent conversations, and `kortex ›` (`ai ›` too) shows the
current one: while the agent works, a row that says how long it has been at it and what
it wrote or thought last, and a row for each step it took; then its answer. Every action
the agent wants to take is a match of its own with Allow once, Always and Deny. Each of
those rows is one line, except an answer and a row that asks, so KRunner's window holds
still while the agent works. The start menu shows neither the answer nor those actions,
so the conversation opens in KRunner. While KRunner is closed, a notification follows
the request until the agent answers. The agent is opencode or Hermes Agent
(~/.config/kortex/agent, KORTEX_AGENT): kortex starts its server (`opencode serve`,
`hermes gateway run`) on 127.0.0.1 when it is first needed and talks to its HTTP API
from a thread of its own, so KRunner never waits for the agent.

D-Bus activation starts kortex (see install.sh); it stops itself and the server after
a quiet quarter of an hour.
"""

import base64
import configparser
import functools
import html
import http.client
import importlib.util
import json
import os
import queue
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

VERSION = "0.13.1"
SERVICE = "io.github.patina_os.kortex"
OBJECT_PATH = "/runner"
WINDOW = SERVICE + ".window"  # the name of the window's own program, kortex-window.py
IFACE = "org.kde.krunner1"
RUNNER_ID = "kortex"  # X-KDE-PluginInfo-Name in kortex.desktop
TRIGGER = "ai"
NAME = "kortex"  # what the palette, its rows and its notifications call it, whatever the agent
VIEW_MARK = "›"  # after kortex's name (`kortex ›`), or `ai`: the current conversation
# KRunner asks again only for a query that differs from the one it shows, so a refresh
# puts an invisible word joiner after the marker, or takes it away again. A refresh
# rewrites KRunner's field, so it comes only while the field holds the bare `kortex ›`
# (or `ai`), never while a follow-up is typed after it.
JOINER = "\u2060"
ICON = "kortex"
SEP = "\x1f"  # between the kind of a match and its argument in a match id
MAX_ANSWER = 1500  # characters of an answer KRunner shows; the panel has the rest
# and lines: twelve, a line of the answer as long as it wraps to at about LINE characters,
# so the answer's row stays well inside a screen 768 px high
MAX_LINES, LINE = 12, 90
MAX_LATEST = 40  # characters of what the agent wrote or thought last, after the seconds
PANEL_SHARE, PANEL_MIN, PANEL_MAX = 0.2, 480, 720  # the panel's width: a fifth of the screen, in px
MAX_NOTE = 300  # characters a notification shows of what the agent said last; Show has the rest
MIN_SEARCH = 3  # letters a search needs before it is offered to the agent
TELL_AFTER = 3  # seconds a request runs before a closed KRunner gets a notification
SHOW_PROBLEM = 10  # seconds a failed answer, Stop or panel shows before a fetch that works clears it
TELL_RETRY = 10  # seconds the provider is retried before a closed KRunner is told
REFRESH_MS = 700
BUSY_WAIT = 150  # seconds a busy server kortex started is asked again before it reads as not reachable
SEND_WAIT = 150  # seconds a request is held for a busy server kortex started, then sent again if it is not there
IDLE_EXIT = 15 * 60  # seconds without a request before kortex and its server stop
# What a user types at a card in place of a button, in English and German
YES_WORDS = frozenset({"yes", "y", "yep", "ok", "okay", "sure", "allow", "go", "ja", "klar", "mach"})
NO_WORDS = frozenset({"no", "n", "nope", "don't", "dont", "deny", "stop", "cancel", "nein", "nicht", "stopp"})
TALKED = 15 * 60  # seconds after which Meta+A begins a new conversation in the window
RECENT = 20  # conversations the window lists
MAX_OUTPUT = 1500  # characters of a step's output the window shows, its end
CATEGORY_RELEVANCE = 100  # KRunner::QueryMatch::CategoryRelevance::Highest
CATEGORY_LOWEST = 0  # ::Lowest, for "Ask kortex" below what a search finds
# A search that starts with one of these and has three words or more reads as a request
# to the agent, and so does one that ends with a question mark: "Ask kortex" comes
# first then. English and German, the words a question or a request starts with.
ASKING = frozenset({
    "how", "why", "what", "what's", "whats", "when", "where", "who", "which", "can",
    "could", "would", "should", "is", "are", "does", "did", "explain", "help", "fix",
    "write", "install", "tell", "please", "update", "wie", "warum", "wieso",
    "weshalb", "was", "wann", "wo", "wer", "welche", "welcher", "welches", "welchen",
    "welchem", "wozu", "woher", "wieviel", "kann", "kannst", "können", "könnt",
    "könntest", "könnte", "koennte", "koennen", "soll", "sollte", "ist", "sind", "gibt",
    "erkläre", "erklaere", "erklär", "hilf", "bitte", "mach", "mache", "schreib",
    "schreibe", "installiere", "repariere", "aktualisiere", "zeig", "zeige", "ändere",
    "aendere", "stell",
    # what a request to tidy, connect or switch something starts with (the test round of
    # 8 December 2026: "clean up my disk" came last, under Plasma's results)
    "clean", "clear", "free", "delete", "remove", "uninstall", "turn", "connect", "disconnect", "give", "check",
    "speed", "find", "repair", "restore", "lösche", "loesche", "entferne", "räume", "raeume", "prüfe", "pruefe",
    "verbinde", "schalte", "gib", "finde", "suche",
    # what a request to make or arrange something starts with (the test round of 17
    # December 2026: "create a folder test" and "list large files" came last)
    "add", "create", "list", "compress", "extract", "move", "rename", "enable", "disable",
    "configure", "erstelle", "füge", "fuege", "verschiebe", "benenne", "aktiviere", "deaktiviere",
})
# Not among them: do, set, show, make and change, which start the names of settings
# ("do not disturb", "show hidden files") as often as a request. A search of five words
# or more that starts with none of these reads as a request only with one of SPEAKING
# in it, the words of a sentence ("the fan is loud since this morning"): a sum, a
# conversion or a file's name has as many words, and Enter on it would send it to the
# agent, a cloud one too ("Rechnung Stadtwerke Dezember 2026 pdf").
ASKING_WORDS = 5
SPEAKING = frozenset({
    "i", "i'm", "i've", "my", "me", "we", "our", "it", "it's", "you", "your", "is", "are", "isn't", "aren't",
    "doesn't", "don't", "can't", "won't", "not", "need", "want", "please", "ich", "mein", "meine", "meinen",
    "meinem", "meiner", "mir", "mich", "wir", "unser", "unsere", "es", "du", "ist", "sind", "nicht", "kein",
    "keine", "keinen", "brauche", "will", "möchte", "moechte", "bitte",
})
# Words of ASKING that are programs too: with an option after them ("find . -name x",
# "install -m 755 x") the search is a command, for KRunner's own "Run …".
ASKING_PROGRAMS = frozenset({"find", "install"})
OPTION = re.compile(r"--?[a-zA-Z]")
# With one of these, two words are a request: "install photocraft" would else leave
# KRunner's own "Run install photocraft" first, which runs coreutils' install.
ASKING_TWO = frozenset({"install", "installiere"})
# Always is offered only for a command that looks and nothing else, whatever it is
# given: opencode's rule for Always is the command's start and `*` ("find *"), so it
# lets any of its arguments through later, in every conversation; one Always on a
# `find … | wc -l` let `find -delete` and `find -exec sudo …` run unasked. None of
# these writes a file, prints one's content (cat, head and grep would read the secrets
# opencode's read tool keeps back) or changes the system. Not du or wc either: given
# `--files0-from`, they print the lines of a file, a private key, in their errors (the
# test round of 25 November 2026). Nor ps, findmnt, apt-cache or git status (the test
# round of 30 November 2026): `ps e` prints other programs' environments, the token a
# connected service is given among them; `findmnt -F` and `apt-cache -c` print a file
# they are given; and git status runs the programs a repository's settings name
# (core.fsmonitor). A command of two words is one of opencode's rules of two words
# ("systemctl status *").
LOOK_ONLY = frozenset({
    "df", "free", "lsblk", "uname", "uptime", "whoami", "id", "locale",
    "lscpu", "lsusb", "lspci", "lsmod", "nproc", "ls", "stat", "pwd", "which", "type",
    "pgrep", "ss", "realpath", "basename", "dirname", "readlink",
    "dpkg-query", "systemctl status", "systemctl is-active",
    "systemctl is-enabled", "systemctl list-units", "systemctl list-timers",
})

# The kinds of step besides bash for which Always may be offered: opencode's tools that
# look and change nothing. Not a change to a file, a folder outside the home folder
# (its rule holds for any step in it) or a service's tool: a service's tools that only
# read are allowed without asking (patina's rules), so one that asks changes something,
# and its rule is any call of it ("any cloud_delete_note"), in every conversation. Not
# grep either: it prints what it finds in a file, so one Always would let it read token
# files and private keys in every later conversation (the test round of November 2026).
# Nor a fetch or a search: what it is given goes out, and one Always let every later
# address, with anything in it, go to any host in every conversation.
ALWAYS_KINDS = frozenset({"glob", "list", "lsp"})


def looks_only(command):
    """True for a command that only looks (LOOK_ONLY), with any arguments; a rule's
    `*` is any arguments. A redirect, a substitution or a second command is more."""
    command = command.strip().removesuffix("*").strip()
    if not command or re.search(r"[<>`$;&|(){}\n]", command):
        return False
    words = command.split()
    return any(" ".join(words[:n]) in LOOK_ONLY for n in (1, 2))


# What a step that asks would do, in words kortex works out from the step itself, not
# from what the agent says of it: in a test an agent called a folder that held a thesis
# "one stale cache file". Each part of a command is read for the program it runs, past
# the shell's own words (`then`, `do`, `{`), wrappers (`env`, `nice`, `timeout`), `sudo`
# and a path (`/bin/rm`), and that program and its verb decide. What deletes, runs as
# root, installs or removes software or changes a service is HELD: it asks every time,
# whatever the user handed over with "Allow the rest of this task" (the maintainer's
# list, November 2026), and so is what kortex cannot read.
ROOT = frozenset({"sudo", "su", "pkexec", "doas", "run0"})
DELETES = frozenset({"rm", "rmdir", "shred", "unlink", "truncate", "wipefs", "mkfs", "dd", "trash", "trash-put",
                     "trash-rm", "trash-empty", "gio trash", "gio remove", "git clean", "git reset", "git rm",
                     "git restore"})
INSTALLS = frozenset({"patina install", "patina update"})
# Package managers install or remove only with one of these verbs: `flatpak list`,
# `dpkg -l` and `pip show` only look.
PACKAGES = frozenset({"apt", "apt-get", "aptitude", "dpkg", "flatpak", "snap", "pip", "pip3", "pipx", "npm", "pnpm",
                      "yarn", "cargo", "uv", "zypper", "dnf", "pacman", "gem", "go", "make"})
CHANGES_SOFTWARE = frozenset({
    "install", "i", "in", "add", "remove", "rm", "uninstall", "un", "erase", "purge", "autoremove", "upgrade",
    "full-upgrade", "dist-upgrade", "dup", "update", "up", "refresh", "reinstall", "build-dep", "satisfy", "clean",
    "autoclean", "sync", "ci", "get", "link", "repair", "patch", "-i", "--install", "-r", "--remove", "-P",
    "--purge", "--unpack", "--configure"})
LOOKS_AT_SOFTWARE = frozenset({"list", "search", "show", "info", "policy", "remote-info", "remote-ls", "remotes",
                               "history", "outdated", "freeze", "view", "ls", "why", "help", "depends", "rdepends",
                               "madison", "changelog", "documentation", "version"})
# Services, timers and cron: a change to them runs later, unasked, and again.
SERVICES = frozenset({"systemctl", "service", "crontab", "at", "batch", "atrm", "loginctl", "systemd-run",
                      "update-rc.d"})
LOOKS_AT_SERVICES = frozenset({"status", "is-active", "is-enabled", "is-failed", "list-units", "list-timers",
                               "list-unit-files", "list-sockets", "list-dependencies", "list-jobs", "list-sessions",
                               "list-users", "show", "show-session", "show-user", "user-status", "session-status",
                               "cat", "help", "get-default"})

# A file there is a service, a timer, an autostart entry or a cron job.
SERVICE_PATHS = re.compile(r"systemd/(user|system)|/autostart\b|/cron|/etc/init\.d|\.(service|timer|socket|path)$")
STOPS = frozenset({"kill", "pkill", "killall", "xkill", "skill"})
NETWORK = frozenset({"nmcli", "ip", "iw", "networkctl", "rfkill", "bluetoothctl", "resolvectl", "hostnamectl"})
CHANGES_NETWORK = frozenset({"up", "down", "add", "delete", "del", "modify", "mod", "connect", "disconnect", "set",
                             "flush", "replace", "change", "on", "off", "block", "unblock", "reload", "reconnect",
                             "remove", "pair", "trust", "untrust", "power", "hostname", "dns", "domain", "edit",
                             "renew", "reconfigure", "forget", "import"})
FILES = frozenset({"mkdir", "touch", "cp", "mv", "ln", "chmod", "chown", "tar", "unzip", "zip", "gzip", "gunzip",
                   "install", "rsync", "patch", "tee", "split", "xdg-user-dirs-update"})
# What only looks, for the line over a row (Always is LOOK_ONLY's); ps, findmnt and
# apt-cache only when they are not given what prints more (`looks_more`)
LOOKS = frozenset({w for w in LOOK_ONLY if " " not in w} | {"du", "wc", "cat", "head", "tail", "grep", "egrep",
                                                           "fgrep", "rg", "echo", "printf", "test", "[", "[[", "ps",
                                                           "findmnt", "apt-cache"})
# ps's options that take the next word as their value (`-o pid,etime`), whose letters are
# no BSD modifier
PS_VALUED = frozenset({"-o", "-O", "-u", "-U", "-g", "-G", "-p", "-q", "-C", "-t", "-s", "--format", "--pid",
                       "--ppid", "--user", "--group", "--sort", "--cols", "--columns", "--rows", "--lines",
                       "--width", "--sid", "--tty"})
# Programs that print what is in a file they are given (or search it, grep's family)
READERS = frozenset({"cat", "head", "tail", "less", "more", "tac", "nl", "strings", "xxd", "od", "hexdump", "base64",
                     "base32", "sed", "awk", "gawk", "mawk", "sort", "uniq", "cut", "diff", "cmp", "jq", "yq", "bat",
                     "batcat", "column", "fold", "fmt", "paste", "rev", "tr", "iconv", "zcat", "bzcat", "xzcat",
                     "zless", "openssl", "grep", "egrep", "fgrep", "rg", "ag", "ack", "zgrep"})
SEARCHERS = frozenset({"grep", "egrep", "fgrep", "rg", "ag", "ack", "zgrep"})
# What patina's read rules keep from the agent (defaults/apps.yaml there): private keys,
# tokens, the keys of the agent and of patina's services, a process's environment; a
# cat or a grep of them reached the model as "Only looks" (the test round of 8 December
# 2026). A public key and ~/.ssh's config are not among them.
SECRET_PATHS = re.compile(
    r"(?:^|/)\.ssh/?$|(?:^|/)\.ssh/(?!(?:[^/]*\.pub|config|known_hosts(?:\.old)?|authorized_keys)$)"
    r"|(?:^|/)\.gnupg(?:/|$)|/patina/(?:services|ai)(?:/|$)|\.(?:token|key|keyx|kdbx|pem|env)$"
    r"|(?:^|/)(?:\.netrc|\.pgpass|\.git-credentials|\.pypirc|rclone\.conf|logins\.json|key4\.db|cookies\.sqlite)$"
    r"|/opencode/auth\.json$|/\.hermes/\.env$|/\.aws/credentials$|/\.docker/config\.json$|/\.kube/config$"
    r"|/\.config/gh/hosts\.yml$|/\.cargo/credentials|/\.config/gcloud/|/\.local/share/(?:keyrings|kwalletd)(?:/|$)"
    r"|/kortex/password$|/proc/[^/\s]+/(?:environ|cmdline|mem)$")
# Folders a search goes through into those: ~/.config/patina holds services/, ~/.config
# holds gh's and gcloud's, and so on. A search there finds a token's line.
SECRET_PARENTS = re.compile(r"(?:^|/)(?:\.config(?:/patina)?|\.local(?:/share(?:/opencode)?)?|\.hermes|\.aws"
                            r"|\.docker|\.kube|\.cargo)/?$|^/proc(?:/[^/\s]+)?/?$")


def secret_path(path, search=False):
    """None, "secrets" for another program's environment (/proc/…/environ), or "keys"
    for a file patina's read rules keep back (SECRET_PATHS), or with `search` a folder
    a search goes through into them (SECRET_PARENTS)."""
    path = re.sub(r"[\"']", "", str(path)).strip()
    if not path or not (SECRET_PATHS.search(path) or search and SECRET_PARENTS.search(path)):
        return None
    return "secrets" if path.startswith("/proc/") else "keys"


SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish"})
INTERPRETERS = frozenset({"python", "python3", "perl", "ruby", "node", "php", "lua"})
# The shell's own words before a program, words that run nothing, and heads of a loop
SHELL_WORDS = frozenset({"if", "then", "else", "elif", "while", "until", "do", "!", "{", "time", "coproc"})
SHELL_ENDS = frozenset({"fi", "done", "esac", "}", "true", "false", ":", ";;"})
SHELL_HEADS = frozenset({"for", "case", "select", "in"})
WRAPPERS = frozenset({"command", "builtin", "env", "nice", "timeout", "nohup", "stdbuf", "ionice", "setsid", "chrt",
                      "taskset", "unbuffer", "xargs"} | ROOT)
# A wrapper's options that take the next word as their value
VALUED = {"sudo": {"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U", "-T"}, "doas": {"-u", "-C"},
          "run0": {"-u", "-D", "--user"}, "pkexec": {"--user", "-u"}, "nice": {"-n"}, "ionice": {"-c", "-n", "-p"},
          "timeout": {"-s", "-k", "--signal", "--kill-after"}, "stdbuf": {"-i", "-o", "-e"},
          "env": {"-u", "-C", "--unset", "--chdir"}, "git": {"-C", "-c"}, "taskset": {"-c"},
          "xargs": {"-I", "-n", "-d", "-L", "-P", "-s", "-a", "-E"}}
# Redirects that write no file: to /dev/null, or one output to another (`2>&1`)
QUIET = re.compile(r"(?:\d+|&)?>>?\s*/dev/(?:null|stdout|stderr|tty)(?![\w/])|\d*[<>]&(?:\d+-?|-)(?![\w/.])")
# A quoted word, whose `;`, `|` and `>` are no shell's
QUOTED = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")
# A command cut where a shell cuts it: `&&`, `||`, `;`, a pipe, a line, `&`
PARTS = re.compile(r"&&|\|\||\|&|[;|\n]|(?<![<>&])&(?![<>&])")
# A command that can do more than its words say: another program's words as a
# command, a substitution, find's own commands.
HIDES = re.compile(r"\$\(|`|<\(|>\(|\b(eval|xargs|exec)\b|\b(ba|z|da|k)?sh\s+(-\w+\s+)*-\w*c\b|\s-(exec|execdir|ok|okdir)\b")
# A substitution's command ($( ), backticks, <( )), which runs before the command
SUBSTITUTION = re.compile(r"\$\(([^()]*)\)|`([^`]*)`|[<>]\(([^()]*)\)")
# A program downloaded and run at once: `curl … | sudo sh`, `sh -c "$(wget …)"`, `bash <(curl …)`
DOWNLOADS = re.compile(r"\b(?:curl|wget|aria2c)\b[^;&\n]*\|\s*(?:(?:sudo|doas|pkexec|run0|env)\s+(?:-\S+\s+)*)?"
                       r"(?:(?:ba|z|da|k)?sh|python3?|perl|ruby|node)\b"
                       r"|\b(?:(?:ba|z|da|k)?sh|python3?)\b[^;&\n|]*(?:\$\(|<\()\s*(?:curl|wget)\b")
# The time of a cron job before its command: five fields, or @daily and the like
CRON_TIME = re.compile(r"^\s*(?:@\w+|(?:\S+\s+){5})")
HELD_KINDS = (("downloads", "Downloads a program from the internet and runs it"), ("deletes", "Deletes"), ("installs", "Installs or removes software"), ("services", "Changes a service"),
              ("stops", "Stops a program"), ("overwrites", "Can overwrite a file"),
              ("secrets", "Shows other programs' passwords and keys"), ("keys", "Shows passwords and keys"),
              ("hides", "Runs a command that can do more than it says"), ("unreadable", "Runs a command kortex cannot read"))
OTHER_KINDS = (("network", "Changes your network"), ("files", "Creates or changes files"), ("runs", "Runs a command"),
               ("looks", "Only looks"))
# What the user still answers every time with "Allow the rest of this task": patina says
# the same, in the same words.
ALWAYS_COVERS = "In every conversation; with a redirect or a second command it still asks"
STILL_ASKS = ("Still asks: deleting, running as root, installing software, changing or enabling a service, "
              "and the connected services' changes")
# The verbs of a service's tools (MCP) that read, those that delete and those that
# change. A tool's name may start with its server's own words (nextcloud-mcp-server's
# `nc_webdav_read_file`) and hold a noun that is a verb too (`nc_shopping_list_add_item`),
# so each word of the name is looked at: a delete anywhere deletes, a change anywhere
# changes, and a read without either reads. A name with none of them changes.
SERVICE_READS = frozenset({"list", "get", "search", "read", "find", "query", "fetch", "view", "show", "describe",
                           "count", "lookup", "download", "export", "status", "info", "stat", "stats"})
SERVICE_DELETES = frozenset({"delete", "remove", "archive", "trash", "destroy", "drop", "purge", "clear", "erase",
                             "wipe", "empty", "unlink", "revoke"})
SERVICE_CHANGES = frozenset({"create", "add", "new", "update", "edit", "set", "write", "put", "post", "patch",
                             "upload", "move", "rename", "copy", "send", "toggle", "mark", "unmark", "assign",
                             "unassign", "save", "insert", "append", "replace", "import", "restore", "lock", "unlock",
                             "close", "reopen", "complete", "invite", "publish", "comment", "reply", "merge",
                             "approve", "upsert", "sync", "run", "execute", "trigger", "start", "stop", "enable",
                             "disable", "apply", "change", "modify", "make", "unshare", "favorite", "check",
                             "star", "uncheck", "tick", "untick", "commit", "push", "transfer", "convert", "mkdir"})
# opencode's own tools; any other tool that asks is a connected service's (MCP).
OWN_KINDS = frozenset({"bash", "edit", "write", "patch", "multiedit", "read", "glob", "grep", "list", "webfetch",
                       "websearch", "codesearch", "external_directory", "task", "todowrite", "question", "lsp",
                       "skill", "doom_loop"})


def looks_more(name, args):
    """True for a command that reads like looking but prints what it should not: `ps e` (BSD's e: every process's environment, tokens and
    passwords among them), `findmnt -F file` and `apt-cache -c file` (any file, a
    credentials file too)."""
    if name == "ps":
        i = 0
        while i < len(args):
            arg = args[i]
            if arg in PS_VALUED or re.fullmatch(r"-[a-zA-Z]*[oOuUgGpqCts]", arg):  # -eo pid,etime
                i += 2
                continue
            if not arg.startswith("-") and "=" not in arg and "e" in arg:
                return True
            i += 1
        return False
    if name == "findmnt":
        return any(a == "--tab-file" or a.startswith("--tab-file=") or re.fullmatch(r"-[a-zA-Z]*F.*", a) for a in args)
    if name == "apt-cache":
        return any(a == "--config-file" or a.startswith("--config-file=") or re.fullmatch(r"-[a-zA-Z]*c.*", a)
                   for a in args)
    return False


def without_heredocs(command):
    """A command without the text of its here-documents (`cat > x <<EOF … EOF`), which
    is a file's or a program's input, not commands of the shell's."""
    lines, until = [], None
    for line in command.split("\n"):
        if until is not None:
            if line.strip() == until:
                until = None
            continue
        lines.append(line)
        tag = re.search(r"<<-?\s*['\"]?(\w+)['\"]?", line)
        until = tag.group(1) if tag else None
    return "\n".join(lines)


def program_of(words):
    """What a part of a command runs: (its program's name, the words after it, whether
    it runs as root). The name is "" where the part runs nothing (a loop's head, `fi`,
    a redirect alone) and None where kortex cannot tell (a program named by a variable,
    a function's definition, `su -c`)."""
    root, wrapper, rest = False, "", list(words)
    while rest:
        word = rest.pop(0)
        if re.fullmatch(r"\d*(<|>|>>|>\||<<-?|<<<)|&>>?", word):  # a redirect; its target is the next word
            rest[:1] = []
            continue
        if re.match(r"\d*[<>]|&>", word):  # a redirect and its target
            continue
        if wrapper and (word.startswith("-") or re.fullmatch(r"(0x)?[\d.]+[smhd]?|\w+=\S*", word)):
            if wrapper == "env" and word.startswith(("-S", "--split-string")):
                return None, rest, root  # a command in one word
            if word in VALUED.get(wrapper, ()):
                rest[:1] = []
            continue
        name = re.sub(r"[\\'\"]", "", word).lstrip("({!")
        if not name or name in SHELL_WORDS or re.fullmatch(r"\w+=\S*", name):  # FOO=1 before the program
            continue
        if name in SHELL_HEADS:
            return "", [], root
        name = name.rstrip(");")
        if name in SHELL_ENDS or not name:
            return "", [], root
        if name == "function" or not re.fullmatch(r"[\w.+@:,%~/-]+|\[\[?", name):
            return None, rest, root
        name = name.rsplit("/", 1)[-1] or None
        if name == "su" and "-c" in rest:
            return None, rest, True
        if name in WRAPPERS:
            root, wrapper = root or name in ROOT, name
            continue
        return name, rest, root
    return "", [], root


def kinds_of(part):
    """What one part of a command does: the kinds of HELD_KINDS and OTHER_KINDS it is,
    and whether it runs as root."""
    name, args, root = program_of(part.split())
    if name is None:
        return {"unreadable"}, root
    if not name:
        return set(), root
    i = 0
    while i < len(args) and args[i].startswith("-"):  # git -C ~/x clean: its verb is clean
        i += 2 if args[i] in VALUED.get(name, ()) else 1
    sub = args[i] if i < len(args) else ""
    two = f"{name} {sub}"
    found = set()
    if (name in DELETES or two in DELETES or name.startswith("mkfs.") or name == "find" and "-delete" in args
            or name == "rsync" and any(a.startswith(("--delete", "--remove-source")) for a in args)
            or name == "mv" and "/dev/null" in args):
        found.add("deletes")
    if two in INSTALLS or name in PACKAGES and sub not in LOOKS_AT_SOFTWARE and (
            any(re.match(r"-(R|U|S(?![a-z]*[sigl]))", a) for a in args) if name == "pacman"
            else any(a in CHANGES_SOFTWARE for a in args)):
        found.add("installs")
    subs = [a for a in args if not a.startswith("-")]
    if name in SERVICES:
        if name in ("crontab", "at", "batch"):
            changes = "-l" not in args  # `crontab -l` lists; any other takes a new table
        elif name in ("atrm", "systemd-run", "update-rc.d"):
            changes = True
        elif name == "service":
            changes = len(subs) > 1 and subs[1] != "status"
        else:
            changes = bool(subs) and subs[0] not in LOOKS_AT_SERVICES
        if changes:
            found.add("services")
    if name not in LOOKS and any(SERVICE_PATHS.search(a) for a in args):
        found.add("services")
    if name in STOPS:
        found.add("stops")
    if (name in ("cp", "dd") and {"/dev/null", "/dev/zero", "if=/dev/null", "if=/dev/zero"} & set(args)
            or name == "tee" and subs and not {"-a", "--append"} & set(args)):
        found.add("overwrites")
    if (name in SHELLS and (not subs or "-s" in args) or name in INTERPRETERS
            and (not args or {"-c", "-e", "-E", "--eval", "-"} & set(args)) or name in (".", "source", "eval", "exec")):
        found.add("hides")  # a program read from its input, or given as words
    if name in NETWORK and any(a in CHANGES_NETWORK for a in args):
        found.add("network")
    if name in FILES or name == "sed" and any(a.startswith(("-i", "--in-place")) for a in args):
        found.add("files")
    if name == "ps" and looks_more(name, args):
        found.add("secrets")
    if name in READERS:  # what patina's read rules keep back, printed by a command
        found |= {k for k in (secret_path(a, name in SEARCHERS) for a in args if not a.startswith("-")) if k}
    if not found:
        looks = (name in LOOKS and not looks_more(name, args) or two in LOOK_ONLY or name in NETWORK or name in SERVICES
                 or name in PACKAGES and (sub in LOOKS_AT_SOFTWARE or not sub and name in ("dpkg", "pacman")))
        found.add("looks" if looks else "runs")
    return found, root


def tool_verbs(tool):
    """The words of a service's tool's name, lower case: `nc_webdav_readFile {…}` is
    nc, webdav, read, file; what follows the name (Hermes' gate gives what it is given
    after it) is not the name."""
    name = (tool.split() or [""])[0]
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return [w for w in re.split(r"[_.\-]+", name.lower()) if w]


def service_risk(service, tool):
    """What a connected service's tool would do, from the verbs in its name: every one
    that asks is held, a read too (patina lets the reads it knows of run without a
    question)."""
    verbs = set(tool_verbs(tool))
    if verbs & SERVICE_DELETES:
        return f"Deletes in {service}", True
    if verbs & SERVICE_READS and not verbs & SERVICE_CHANGES:
        return f"Reads from {service}", True
    return f"Changes something in {service}", True


def command_kinds(command):
    """(the kinds of every part of a command, whether one runs as root, the command as
    read: its quoted words' `;`, `|` and `>` no shell's, its quiet redirects gone)."""
    command = QUOTED.sub(lambda m: re.sub(r"[;&|<>\n()]", " ", m.group()), command)
    command = QUIET.sub(" ", command)
    found, root = set(), False
    for part in PARTS.split(command):
        kinds, as_root = kinds_of(part)
        found |= kinds
        root = root or as_root
    return found, root, command


def risk(p):
    """(what a step that asks would do, in a few words; whether it is held): a held
    step asks every time, also after "Allow the rest of this task". Held are what
    deletes, runs as root, installs or removes software, changes or enables a service
    or a timer, stops a program or changes something in a connected service, and what
    kortex cannot judge: a command that hides another or that it cannot read, a step
    outside the home folder, a tool that prints files, anything of Hermes' without a
    command."""
    kind = p.get("permission", "")
    command = (p.get("metadata") or {}).get("command")
    if not isinstance(command, str) or not command.strip():
        # Hermes names what it asks for in its own words and gives the command as a
        # pattern; opencode's patterns for bash are the command, cut where a shell cuts it
        command = "\n".join(p.get("patterns") or []) if p.get("always") is None or kind == "bash" else ""
    if p.get("service") and command.strip():  # Hermes' gate before a service's tool: "update_issue {…}"
        return service_risk(kind, command)
    if command.strip():
        command = without_heredocs(command)
        hides = HIDES.search(command)
        # what runs inside a substitution, and in a cron job a command adds, is read too
        inner = [next(g for g in m.groups() if g is not None) for m in SUBSTITUTION.finditer(command)]
        if re.search(r"\bcrontab\b|/cron", command):
            inner += [CRON_TIME.sub("", q.group()[1:-1]) for q in QUOTED.finditer(command)]
        downloads = DOWNLOADS.search(command)
        inputs = re.findall(r"(?<![<\d])\d?<(?![<(&])\s*([^\s<>&|;()]+)", command)  # `cat < ~/.ssh/id_ed25519`
        found, root, command = command_kinds(command)
        for text in inner:
            kinds, as_root = command_kinds(text)[:2]
            found |= kinds - {"looks", "runs"}
            root = root or as_root
        found |= {k for k in map(secret_path, inputs) if k}
        if hides:
            found.add("hides")
        if downloads:  # its own words: "can do more than it says" said nothing of it
            found = found - {"hides"} | {"downloads"}
        if re.search(r"(?<!>)>(?!>)", command):
            found.add("overwrites")  # `>`, `2>`, `&>`: a file emptied before it is written
        elif ">>" in command:
            found.add("files")
        if any(SERVICE_PATHS.search(target) for target in re.findall(r">>?\|?\s*(\S+)", command)):
            found.add("services")  # `cat > ~/.config/systemd/user/x.timer`
        held = [label for name, label in HELD_KINDS if name in found]
        if held:
            return " · ".join(held + (["as root"] if root else [])), True
        if root:
            return "Runs as root", True
        if kind == "external_directory":
            return "Reaches outside your home folder", True
        label = next((label for name, label in OTHER_KINDS if name in found), "Runs a command")
        if label == "Only looks" and not all(kinds_of(part)[0] <= {"looks"} for part in PARTS.split(command)):
            label = "Runs a command"
        return label, p.get("always") is None and kind not in OWN_KINDS  # Hermes' gate for a service
    if kind == "external_directory":
        return "Reaches outside your home folder", True
    if kind in ("edit", "write", "patch", "multiedit"):
        path = str((p.get("metadata") or {}).get("filepath") or " ".join(p.get("patterns") or []))
        if SERVICE_PATHS.search(path):
            return "Changes a service", True
        return "Changes a file", False
    if kind in ("read", "grep"):
        meta = p.get("metadata") or {}
        paths = [meta.get(k) for k in ("path", "filePath", "filepath") if meta.get(k)] + list(p.get("patterns") or [])
        if any(secret_path(path, kind == "grep") for path in paths if path != "*"):
            return "Shows passwords and keys", True
        return "Reads what is in your files", True
    if kind == "webfetch":
        return "Sends this address to the web", False
    if kind in ("websearch", "codesearch"):
        return "Sends this search to the web", False
    if kind in OWN_KINDS:
        return "Takes a step", False
    if "_" in kind:
        return service_risk(*kind.split("_", 1))
    return (f"Changes something in {kind}" if kind else "Takes a step"), True


def handover_on():
    """True when the user turned on "Allow the rest of this task": KORTEX_HANDOVER, else
    ~/.config/kortex/handover, `on`. Off unless they did: opencode asks before every
    change, and a yes that covers steps not seen yet is the user's own choice."""
    given = os.environ.get("KORTEX_HANDOVER")
    if given is None:
        try:
            given = (config_dir() / "handover").read_text()
        except OSError:
            given = ""
    return given.strip() == "on"


def window_on():
    """True when the conversation opens in a window of kortex's own: the window's program
    is installed, Qt's Python bindings (python3-pyqt6) too, and the user did not choose the
    palette: KORTEX_WINDOW, else ~/.config/kortex/window, `off`."""
    given = os.environ.get("KORTEX_WINDOW")
    if given is None:
        try:
            given = (config_dir() / "window").read_text()
        except OSError:
            given = ""
    return (given.strip() != "off" and Path(__file__).with_name("kortex-window.py").exists()
            and importlib.util.find_spec("PyQt6") is not None)


def set_handover(on):
    path = config_dir() / "handover"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("on\n" if on else "off\n")


# The KWin script that docks the panel (Desktop.dock): the window of one process, at
# the right edge of the screen it opens on, as high as the work area, kept above and
# active (a second Meta+Shift+A brings it back).
PANEL_SCRIPT = """
const pid = %d, share = %s, least = %d, most = %d;
function dock(window) {
    if (!window || window.pid !== pid || !window.normalWindow) {
        return false;
    }
    const area = workspace.clientArea(KWin.MaximizeArea, window);
    const width = Math.round(Math.min(most, Math.max(least, area.width * share)));
    window.frameGeometry = {x: area.x + area.width - width, y: area.y, width: width, height: area.height};
    window.keepAbove = true;
    window.minimized = false;
    workspace.activeWindow = window;
    return true;
}
if (!workspace.windowList().some(dock)) {
    workspace.windowAdded.connect(dock);
}
"""

# The answers to a step that asks, as its rows and a notification's buttons say them
ALLOW_ONCE, ALLOW_REST, DENY = "Allow this once", "Allow the rest of this task", "Don't, stop here"
# The actions a match can offer: id, text, icon. KRunner asks for them once.
ACTIONS = [
    ("allow-once", ALLOW_ONCE, "dialog-ok-apply"),
    ("allow-always", "Always allow", "media-playlist-repeat"),  # not a second check mark
    ("deny", DENY, "dialog-cancel"),
    ("copy", "Copy the answer", "edit-copy"),
    ("terminal", "Show what the agent does", "view-right-new"),  # the panel, docked on the right
    ("stop", "Stop", "process-stop"),
    ("instructions", "Edit the agent's instructions", "document-edit"),  # on the hint row
]
# kortex never hands the agent an Always: opencode's rule for it ("ls *") outranked
# patina's rules for redirects, and one Always on `ls` let `ls ~ >> ~/.bashrc` write
# without a row (the test round of 8 December 2026). kortex keeps the Always itself
# (`Kortex.kept`) and answers each step it covers once.
REPLIES = {"allow-once": "once", "allow-always": "once", "deny": "reject"}
# The rows that answer a step that asks, by the kind of their match id
ANSWERS = {"allow": "allow-once", "always": "allow-always", "rest": "rest", "deny": "deny"}
HERMES_CHOICES = {"once": "once", "always": "always", "reject": "deny"}  # Hermes' words for them
# opencode 1.19 answers GET /permission with a 400 for the whole list while one request in
# it lacks an optional field (a webfetch without a timeout). kortex then takes the requests
# from opencode's event stream; one it did not see there is shown as waiting, unanswerable.
UNREADABLE = {"id": "unreadable", "permission": "a request kortex cannot show"}


def log(*words):
    print("kortex:", *words, file=sys.stderr, flush=True)


class AgentError(Exception):
    """The agent is missing, did not start, or did not answer."""


class Busy(AgentError):
    """The server kortex started runs but did not answer in time: busy, not gone."""


def until_free(call, wait=SEND_WAIT):
    """`call`'s result, asked again every few seconds while the server kortex started is
    busy, for `wait` seconds at most; then its Busy is raised."""
    deadline = time.monotonic() + wait
    while True:
        try:
            return call()
        except Busy:
            if time.monotonic() >= deadline:
                raise
            time.sleep(3)


class NotReady(AgentError):
    """The agent cannot answer at all: its model's provider has no key (NO_KEY)."""


def http_status(error):
    """The HTTP status the agent answered a failed request with, or None."""
    cause = error.__cause__
    return cause.code if isinstance(cause, urllib.error.HTTPError) else None


def config_dir():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "kortex"


def state_dir():
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kortex"


def opencode_config():
    """opencode's own configuration file, where its MCP servers (`mcp`) are."""
    given = os.environ.get("OPENCODE_CONFIG")
    if given:
        return Path(given)
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode" / "opencode.json"


def opencode_auth():
    """opencode's own login, the keys of its providers, which its server reads as it starts."""
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "opencode" / "auth.json"


@functools.lru_cache(maxsize=8)
def listed_provider_name(cache, _changed, provider):
    """A provider's name in opencode's copy of models.dev: megabytes, which the window
    asks with every look at the conversation, so it is read once per change of the file."""
    try:
        return str(json.loads(cache.read_text())[provider]["name"]) or provider
    except (OSError, ValueError, LookupError, TypeError):
        return provider


def known_provider_name(provider):
    """A provider's name for the palette: from opencode's settings ("Your own ·
    api.example.eu"), else from its copy of the providers it knows (models.dev, "Mistral"),
    else the id."""
    name = provider_name(provider)
    if name != provider:
        return name
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "opencode" / "models.json"
    return listed_provider_name(cache, mtime(cache), provider)


def hermes_config():
    """Hermes' own configuration file, where its MCP servers (`mcp_servers`) are."""
    return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes") / "config.yaml"


def agent_name():
    """The agent kortex talks to: KORTEX_AGENT, else ~/.config/kortex/agent, else opencode."""
    given = os.environ.get("KORTEX_AGENT")
    if not given:
        try:
            given = (config_dir() / "agent").read_text().strip()
        except OSError:
            given = ""
    return "hermes" if given == "hermes" else "opencode"


def fill_placeholders(text, base):
    """opencode's placeholders in a piece of its configuration, filled as opencode fills
    them when it reads its file: {env:NAME} and {file:path} (~/ or relative to `base`),
    the file's content trimmed; `text` is JSON and stays JSON."""
    def file(m):
        return json.dumps((base / Path(m.group(1)).expanduser()).read_text().strip())[1:-1]
    text = re.sub(r"\{env:([^}]+)\}", lambda m: json.dumps(os.environ.get(m.group(1), ""))[1:-1], text)
    return re.sub(r"\{file:([^}]+)\}", file, text)


def mtime(path):
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def server_password():
    """The password of the server kortex starts: made once, readable by the user only."""
    path = config_dir() / "password"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(32) + "\n")
    return path.read_text().strip()


def find_opencode():
    """opencode on PATH, or where its installers put it; KORTEX_OPENCODE overrides."""
    given = os.environ.get("KORTEX_OPENCODE")
    if given:
        return given
    home = Path.home()
    path = os.pathsep.join([os.environ.get("PATH", ""), str(home / ".local/bin"), str(home / ".opencode/bin")])
    found = shutil.which("opencode", path=path)
    if not found:
        raise AgentError("opencode is not installed (https://opencode.ai)")
    return found


def find_patina():
    """patina's command, when this desktop has patina, or None: it keeps the user's own
    instructions for the agent beside its own (`patina ai prompt`). PATINA_PATH names
    its checkout."""
    given = os.environ.get("PATINA_PATH")
    if given and (Path(given) / "bin/patina").is_file():
        return str(Path(given) / "bin/patina")
    path = os.pathsep.join([os.environ.get("PATH", ""), str(Path.home() / ".local/bin")])
    return shutil.which("patina", path=path)


def find_hermes():
    """hermes on PATH, or where its installer links it; KORTEX_HERMES overrides."""
    given = os.environ.get("KORTEX_HERMES")
    if given:
        return given
    home = Path.home()
    path = os.pathsep.join([os.environ.get("PATH", ""), str(home / ".local/bin"),
                            str(home / ".hermes/hermes-agent/venv/bin")])
    found = shutil.which("hermes", path=path)
    if not found:
        raise AgentError("Hermes Agent is not installed (https://hermes-agent.nousresearch.com)")
    return found


def note_event(asked, line, streamed=None, errors=None):
    """Keep `asked`, the pending permission requests by id, current with one line of
    opencode's event stream (`data: {"type": ..., "properties": ...}`), and `streamed`, the
    text of each part still being written, by part id: opencode 1.19 keeps a text or
    reasoning part empty in GET /session/:id/message until the part is done, and sends
    the words on its event stream meanwhile. `errors`: the error each conversation stopped
    on last, by session id, with when it came (ms): opencode 1.19 says one that comes
    before it writes a reply ("Model not found" for a provider without a key) only here,
    and stores the request without a reply."""
    if not line.startswith("data:"):
        return
    try:
        event = json.loads(line[5:])
        kind, props = event["type"], event["properties"]
        if kind == "permission.asked":
            asked[props["id"]] = props
        elif kind == "permission.replied":
            asked.pop(props["requestID"], None)
        elif streamed is not None and kind == "message.part.delta" and props.get("field") == "text":
            streamed[props["partID"]] = streamed.get(props["partID"], "") + props["delta"]
        elif streamed is not None and kind == "message.part.updated" and props["part"].get("text"):
            streamed.pop(props["part"]["id"], None)  # done: GET /message has the whole of it now
        elif errors is not None and kind == "session.error" and props.get("sessionID"):
            errors[props["sessionID"]] = (time.time() * 1000, props.get("error") or {})
    except (ValueError, LookupError, TypeError, AttributeError):
        pass  # not an event kortex follows


def retry_message(status, now=time.time):
    """Why opencode waits before it tries a request again, and when it will: its own
    title for the reason ("Free limit reached") where it gives one, since the provider's
    words may be an offer ("subscribe to …"), and the time of the next try once that is
    a minute or more away, so a limit that lasts hours does not read as a moment."""
    words = (status.get("action") or {}).get("title") or status.get("message", "")
    try:
        at = float(status.get("next") or 0) / 1000
    except (TypeError, ValueError):
        at = 0
    if at - now() >= 60:
        words += (" · " if words else "") + "next try " + time.strftime("%H:%M", time.localtime(at))
    elif isinstance(status.get("attempt"), int) and status["attempt"] > 1:
        words += (" · " if words else "") + f"try {status['attempt']}"
    return words


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """An agent's HTTP server on this machine, started by kortex on first use and stopped
    with it; or one the environment names that runs already, which kortex never stops."""

    def __init__(self, url=None, password=None):
        self.url = url
        self.password = password
        self.process = None
        # Never through a proxy: the server is on this machine.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.asked = {}  # permission requests from an event stream, by id; under self.lock
        self.streamed = {}  # the text of parts still being written, by part id; under self.lock
        self.errors = {}  # the error each conversation stopped on last, (when, error) by id; under self.lock
        self.lock = threading.Lock()
        self.listened = None  # the server the event stream is followed for
        self.config_seen = None  # the agent's configuration's mtime as the server in use read it
        self.auth_seen = None  # and its keys' file's

    def owned(self):
        return self.process is not None

    def not_ready(self):
        """Why the agent cannot answer at all, said before a request goes to it, or None:
        Hermes says a provider's error in its run, which kortex follows."""

    def failed_services(self):
        """The connected services (MCP servers) that did not start, with why, by name."""
        return {}

    def stopped(self):
        """True when the server kortex started has exited since."""
        return self.process is not None and self.process.poll() is not None

    def launch(self, command, env, log_name, health, wait=30):
        """Start the server and wait until `health` answers."""
        state_dir().mkdir(parents=True, exist_ok=True)
        log(f"starting {' '.join(command)}")
        with open(state_dir() / log_name, "ab") as output:
            begun = output.tell()
            self.process = subprocess.Popen(
                command, cwd=Path.home(), env=dict(os.environ, **env), stdin=subprocess.DEVNULL,
                stdout=output, stderr=output, start_new_session=True)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                with open(state_dir() / log_name, "rb") as output:
                    output.seek(begun)
                    said = output.read().decode("utf-8", "replace")
                error = start_error(said)
                advice = start_advice(error)
                raise AgentError(f"{self.title} did not start: " + (f"{advice}\nIts words: {error}" if advice else error))
            try:
                # opencode leaves the first connection it accepts while it starts
                # unanswered; a short wait per try moves on to the next one.
                # A quarter of a second: a one-second try cost a first question a
                # second more than the start (the test round of 17 December 2026).
                self.request("GET", health, start=False, timeout=0.25, quiet=True)
                return
            except AgentError:
                time.sleep(0.1)
        raise AgentError(f"{command[0]} did not answer within {wait} seconds")

    def stop(self):
        if self.process is None:
            return
        self.process.terminate()
        try:
            self.process.wait(5)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.process = None
        self.url = None
        self.listened = None  # a new server may get the same port
        with self.lock:
            self.asked.clear()
            self.streamed.clear()
            self.errors.clear()

    def request(self, method, path, body=None, start=True, timeout=10, quiet=False):
        if start:
            self.start()
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        self.authorize(req)
        try:
            with self.opener.open(req, timeout=timeout) as response:
                raw = response.read()
            return json.loads(raw) if raw else None
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
            if not quiet:  # the details, for the journal; not each try while a server starts
                log(f"{method} {path}: {e}")
            if isinstance(getattr(e, "reason", e), TimeoutError) and self.owned() and self.process.poll() is None:
                # its process runs: busy (right after an install, or on a loaded machine),
                # which read as "not reachable" while it answered a minute later
                raise Busy(f"{self.title} is busy: it did not answer within {timeout} s") from e
            raise AgentError(f"{self.title} {failure(e, timeout)}") from e


def start_error(output):
    """Why an agent's server exited as it started, from what it wrote: its error line and
    the details under it (opencode on a broken opencode.json: "Config file at … is not
    valid JSON(C)", then "ValueExpected at line 1, column 2"). The palette showed the
    path of the program and of its log."""
    lines = [line.strip() for line in re.sub(r"\x1b\[[0-9;]*m", "", output).splitlines() if line.strip()]
    error = next((line for line in lines if line.startswith("Error:")), lines[-1] if lines else "")
    error = error.removeprefix("Error:").strip().rstrip(":")
    if "--- Errors ---" in lines:
        details = lines[lines.index("--- Errors ---") + 1:][:1]
        error += "".join(f": {d}" for d in details if not d.startswith("---"))
    return shorten_end(error, 300) if error else "it exited without a word (its log is in ~/.local/state/kortex)"


def start_advice(error):
    """What to do about an agent that did not start, for what a user can mend: a file its
    settings name that is gone (the key of `patina ai login`), a settings file that is
    not valid JSON. "" for anything else; the agent's own words follow either way."""
    missing = re.search(r"\{file:([^}]+)\}", error)
    if missing and re.search(r"bad file reference|does not exist|not found|ENOENT", error):
        return (f"A file its settings name is missing ({missing.group(1)}). Run patina ai login to set the key "
                "again, or mend the agent's own settings.")
    if re.search(r"not valid JSON|JSON\(C\)|Expected at line|parse error", error, re.IGNORECASE):
        return ("Its settings file is not valid. Undo your last change to it, or run patina ai on to write it "
                "again.")
    return ""


def failure(error, timeout):
    """Why a request to the agent's server failed, in words for the palette: what
    urllib says ("<urlopen error [Errno 111] Connection refused>") explains nothing to
    a user, and the log has it."""
    if isinstance(error, urllib.error.HTTPError):
        if error.code in (401, 403):
            return f"refused kortex's password (HTTP {error.code})"
        if error.code >= 500:
            return f"failed on the request (HTTP {error.code})"
        return f"did not take the request (HTTP {error.code})"
    reason = getattr(error, "reason", error)
    if isinstance(reason, ConnectionRefusedError):
        return "is not running"
    if isinstance(reason, TimeoutError):
        return f"did not answer within {timeout} s"
    if isinstance(error, ValueError):
        return "sent an answer kortex cannot read"
    return "could not be reached"


class Opencode(Server):
    """opencode's HTTP server (`opencode serve`). KORTEX_OPENCODE_URL names one that runs
    already."""

    title = "opencode"  # the agent's name, which the palette says once, as a detail

    @classmethod
    def from_environment(cls):
        url = os.environ.get("KORTEX_OPENCODE_URL")
        if url:
            return cls(url.rstrip("/"), os.environ.get("KORTEX_OPENCODE_PASSWORD"))
        return cls(None, server_password())

    def start(self):
        if self.url and (self.process is None or self.process.poll() is None):
            self.listen()
            return
        command = find_opencode()
        port = free_port()
        self.config_seen = mtime(opencode_config())  # the new server reads it as it is now
        self.auth_seen = mtime(opencode_auth())  # and its keys
        self.url = f"http://127.0.0.1:{port}"
        self.launch([command, "serve", "--hostname", "127.0.0.1", "--port", str(port)],
                    {"OPENCODE_SERVER_PASSWORD": self.password}, "opencode.log", "/global/health")
        self.listen()

    def add_services(self):
        """MCP servers added to opencode's configuration since its server started, added
        to the running server (POST /mcp), which does not read its configuration again: a
        service connected mid-conversation (`patina ai connect`) is there at once. One
        changed or removed waits for the next start. opencode fills {file:...} and {env:...}
        only in what it reads from its file, so kortex fills them in what it sends."""
        path = opencode_config()
        now = mtime(path)
        if self.url is None or now == self.config_seen:
            return
        seen, self.config_seen = self.config_seen, now
        try:
            wanted = json.loads(path.read_text()).get("mcp") or {}
            running = self.request("GET", "/mcp", start=False) or {}
            for name, config in wanted.items():
                if name not in running and isinstance(config, dict) and config.get("enabled", True):
                    log(f"adding the MCP server {name} to the running agent")
                    config = json.loads(fill_placeholders(json.dumps(config), path.parent))
                    self.request("POST", "/mcp", {"name": name, "config": config}, start=False)
        except Busy:
            self.config_seen = seen  # not added yet: the next call adds it
            raise
        except (OSError, ValueError, AttributeError, AgentError) as e:
            log(f"MCP servers of {path} not added: {e}")  # opencode reports its own file's problems

    def failed_services(self):
        """The MCP servers opencode could not start (GET /mcp says `failed`), with its
        error, by name: the agent then answered without the service, with advice of its
        own making, and nothing said that the service was down."""
        try:
            found = self.request("GET", "/mcp", start=False) or {}
        except AgentError:
            return {}
        if not isinstance(found, dict):
            return {}
        return {name: str(s.get("error") or "") for name, s in found.items()
                if isinstance(s, dict) and s.get("status") == "failed"}

    def listen(self):
        """Follow the event stream of the server in use, in a thread of its own."""
        if self.listened != self.url:
            self.listened = self.url
            threading.Thread(target=self.follow, args=(self.url,), daemon=True).start()

    def follow(self, url):
        """The thread: read the stream while `url` is the server in use; no GLib or D-Bus
        here, only the requests under the lock."""
        req = urllib.request.Request(url + "/event")
        self.authorize(req)
        while self.url == url:
            try:
                with self.opener.open(req, timeout=60) as response:
                    for raw in response:
                        if self.url != url:
                            break
                        with self.lock:
                            note_event(self.asked, raw.decode("utf-8", "replace"), self.streamed, self.errors)
            except (OSError, http.client.HTTPException):
                pass  # the server stopped or restarts; try again while it is the one in use
            time.sleep(1)

    def authorize(self, req):
        if self.password:
            token = base64.b64encode(f"opencode:{self.password}".encode()).decode()
            req.add_header("Authorization", "Basic " + token)

    def attach(self, session):
        """The command, and its environment, that continues a session in opencode's own
        interface, or a new one without `session`; the password goes in the environment,
        not on the command line."""
        self.start()
        return ([find_opencode(), "attach", self.url] + (["--session", session] if session else []),
                {"OPENCODE_SERVER_PASSWORD": self.password or ""})

    def new_session(self, title):
        return until_free(lambda: self.request("POST", "/session", {"title": title})["id"])

    def instructions_file(self):
        """The user's own instructions for opencode, which it reads beside a project's."""
        return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode" / "AGENTS.md"

    def ask(self, session, text):
        """Sends the request; a server that is busy (on its first request after an install
        opencode fetches its plugin package and answers nothing for a minute) is asked
        again until it answers, and the request is sent again only if it is not in the
        conversation by then: it was lost, and the test saw it."""
        since = time.time() * 1000 - 5000  # opencode's clock is this machine's, in ms

        def send():
            self.request("POST", f"/session/{session}/prompt_async", {"parts": [{"type": "text", "text": text}]})

        def landed():
            found = self.request("GET", f"/session/{session}/message", quiet=True) or []
            return any(m.get("info", {}).get("role") == "user"
                       and (m["info"].get("time") or {}).get("created", 0) >= since
                       and any(p.get("type") == "text" and p.get("text") == text for p in m.get("parts") or [])
                       for m in found if isinstance(m, dict))

        try:
            send()
        except Busy:
            until_free(lambda: landed() or send())

    def not_ready(self):
        """Why opencode cannot answer at all, said before a request goes to it: the
        provider of its model is not among those it can use (GET /config/providers),
        since it has no key; NO_KEY with its name, or None. opencode took such a request,
        said "Model not found" on its event stream only, and stopped without a reply. Its
        server reads the keys as it starts: one added since (opencode's own login) is read
        again first, while nothing of it works."""
        try:
            model = (self.request("GET", "/config") or {}).get("model") or ""
            provider = model.partition("/")[0] if "/" in model else ""
            usable = self.usable() if provider else None
            if usable is not None and provider not in usable and mtime(opencode_auth()) != self.auth_seen \
                    and self.owned() and not self.busy():
                self.auth_seen = mtime(opencode_auth())
                log("opencode's keys changed since its server started; it reads them again")
                self.request("POST", "/instance/dispose")
                usable = self.usable()
        except AgentError as e:
            if http_status(e) in (400, 404):  # an opencode without these
                return None
            raise
        if usable is None or provider in usable:
            return None
        return NO_KEY.format(name=known_provider_name(provider))

    def usable(self):
        """The providers opencode can use, by id, or None when it does not say."""
        found = (self.request("GET", "/config/providers") or {}).get("providers")
        if not isinstance(found, list):
            return None
        return {p.get("id") for p in found if isinstance(p, dict)}

    def login_command(self):
        """opencode's own login to a provider, for a desktop without patina."""
        return [find_opencode(), "auth", "login"]

    def messages(self, session):
        """The conversation, with the parts still being written filled in from the event
        stream, so the answer, and what the agent thinks first, grow on screen; and the
        error it stopped on, from the event stream, as its reply where the request has
        none (opencode stores the request and says the error only there). "Model not
        found" for a provider without a key says that."""
        found = self.request("GET", f"/session/{session}/message")
        with self.lock:
            for message in found:
                for part in message.get("parts", []):
                    if not part.get("text") and part.get("id") in self.streamed:
                        part["text"] = self.streamed[part["id"]]
            stopped = self.errors.get(session)
        i = last_user(found)
        if (stopped and i >= 0 and stopped[0] >= ((found[i]["info"].get("time") or {}).get("created") or 0)
                and not any(m["info"].get("role") == "assistant" for m in found[i + 1:])):
            error = stopped[1] if isinstance(stopped[1], dict) else {}
            if NO_MODEL.search(str((error.get("data") or {}).get("message") or "")):
                try:
                    reason = self.not_ready()
                except AgentError:
                    reason = None
                if reason:
                    error = {"name": "NotReady", "data": {"message": reason}}
            found.append({"info": {"role": "assistant", "error": error,
                                   "time": {"created": stopped[0], "completed": stopped[0]}}, "parts": []})
        return found

    def status(self, session):
        """idle, busy or retry, with the retry's message."""
        status = self.request("GET", "/session/status").get(session) or {"type": "idle"}
        return status.get("type", "idle"), retry_message(status)

    def busy(self):
        """True while any conversation of the server works: one in the panel too."""
        found = self.request("GET", "/session/status", start=False) or {}
        return any(isinstance(s, dict) and s.get("type", "idle") != "idle" for s in found.values())

    def family(self, session):
        """The conversation and the ones its agent started for a part of the work (the
        `task` tool): what one of those asks is asked of this conversation's user."""
        try:
            children = self.request("GET", f"/session/{session}/children") or []
        except AgentError:
            children = []
        return {session} | {c["id"] for c in children if isinstance(c, dict) and c.get("id")}

    def permissions(self, session):
        mine = self.family(session)
        try:
            found = self.request("GET", "/permission")
        except AgentError as e:
            if http_status(e) != 400:
                raise
            with self.lock:
                found = list(self.asked.values())
            # A request of another conversation the stream did show explains the 400.
            return [p for p in found if p.get("sessionID") in mine] or ([] if found else [UNREADABLE])
        return [p for p in found if p.get("sessionID") in mine]

    def questions(self, session):
        """What the agent asks the user (its `question` tool) and waits for: each with
        its id, the question and the answers it offers."""
        mine = self.family(session)
        try:
            found = self.request("GET", "/question") or []
        except AgentError as e:
            if http_status(e) in (400, 404):  # an opencode without it
                return []
            raise
        asked = []
        for q in found:
            if q.get("sessionID") not in mine:
                continue
            for i, one in enumerate(q.get("questions") or []):
                options = [o for o in one.get("options") or [] if isinstance(o, dict) and o.get("label")]
                asked.append({"id": q["id"], "index": i, "of": len(q["questions"]),
                              "question": one.get("question") or one.get("header") or "A question",
                              "options": [o["label"] for o in options],
                              "about": [str(o.get("description") or "") for o in options]})
        return asked

    def answer(self, request_id, answers):
        """Answer a question: one list of labels (or the user's own words) per question."""
        try:
            self.request("POST", f"/question/{request_id}/reply", {"answers": answers})
        except AgentError as e:
            if http_status(e) != 404:  # answered already, in the terminal say
                raise

    def abort(self, session):
        """Stop what the agent does in the conversation."""
        self.request("POST", f"/session/{session}/abort")

    def reply(self, request_id, reply):
        try:
            self.request("POST", f"/permission/{request_id}/reply", {"reply": reply})
        except AgentError as e:
            if http_status(e) != 404:  # 404: answered already, in the terminal say
                raise

    def sessions(self, limit):
        found = self.request("GET", f"/session?roots=true&limit={limit}")
        found.sort(key=lambda s: s.get("time", {}).get("updated", 0), reverse=True)
        return found[:limit]


class Hermes(Server):
    """Hermes Agent's API server (`hermes gateway run`, its API server switched on by a
    key in the environment). KORTEX_HERMES_URL and KORTEX_HERMES_KEY name one that runs
    already. Hermes asks before a command it counts as dangerous, not before every
    change; the request comes on the run's event stream."""

    title = "Hermes"
    DONE = ("completed", "failed", "cancelled", "interrupted", "stopped")

    def __init__(self, url=None, password=None):
        super().__init__(url, password)
        self.runs = {}  # the last run of each conversation, by session id

    @classmethod
    def from_environment(cls):
        url = os.environ.get("KORTEX_HERMES_URL")
        if url:
            return cls(url.rstrip("/"), os.environ.get("KORTEX_HERMES_KEY"))
        return cls(None, server_password())

    def start(self):
        if self.url and (self.process is None or self.process.poll() is None):
            return
        command = find_hermes()
        port = free_port()
        self.config_seen = mtime(hermes_config())
        self.url = f"http://127.0.0.1:{port}"
        self.launch([command, "gateway", "run"],
                    {"API_SERVER_KEY": self.password, "API_SERVER_PORT": str(port), "API_SERVER_HOST": "127.0.0.1"},
                    "hermes.log", "/health", wait=60)

    def authorize(self, req):
        if self.password:
            req.add_header("Authorization", "Bearer " + self.password)

    def attach(self, session):
        return [find_hermes()] + (["--resume", session] if session else []), {}

    def stop(self):
        super().stop()
        self.runs.clear()  # a new gateway knows none of them

    def instructions_file(self):
        """Hermes' own file of the user's instructions, its persona."""
        return hermes_config().parent / "SOUL.md"

    def add_services(self):
        """Hermes reads its MCP servers (`mcp_servers` in config.yaml) when its gateway
        starts. When the file changed since, the gateway kortex started stops once no run
        is busy, and the next request starts it again with them; the conversations stay."""
        now = mtime(hermes_config())
        if not self.owned() or self.url is None or now == self.config_seen:
            return
        if any(self.status(session)[0] == "busy" for session in list(self.runs)):
            return
        log("Hermes' configuration changed; restarting its gateway for the next request")
        self.stop()

    def follow(self, run, session):
        """The thread: keep the approval requests of one run, from its event stream."""
        req = urllib.request.Request(f"{self.url}/v1/runs/{run}/events")
        self.authorize(req)
        try:
            with self.opener.open(req, timeout=600) as response:
                for raw in response:
                    with self.lock:
                        if note_hermes_event(self.asked, raw.decode("utf-8", "replace"), session, run):
                            break
        except (OSError, http.client.HTTPException):
            pass  # the run ended or the server stopped; its status says which
        with self.lock:
            for key in [k for k, p in self.asked.items() if p["run"] == run]:
                del self.asked[key]

    def new_session(self, title):
        """A conversation named after the request. Hermes takes a title once: the same
        request asked again (the first 60 characters of it) was refused for good, with
        an HTTP error as the palette's answer. The second gets the time behind it."""
        try:
            return self.request("POST", "/api/sessions", {"title": title})["session"]["id"]
        except AgentError as e:
            if http_status(e) != 400:
                raise
        again = f"{title[:50]} · {time.strftime('%d.%m. %H:%M:%S')}"
        return self.request("POST", "/api/sessions", {"title": again})["session"]["id"]

    def ask(self, session, text):
        run = self.request("POST", "/v1/runs", {"input": text, "session_id": session})["run_id"]
        self.runs[session] = run
        threading.Thread(target=self.follow, args=(run, session), daemon=True).start()

    def run_state(self, session):
        """The last run of a conversation; {} for none, or one this gateway does not know."""
        run = self.runs.get(session)
        if not run:
            return {}
        try:
            return self.request("GET", f"/v1/runs/{run}")
        except AgentError as e:
            if http_status(e) == 404:
                return {}
            raise

    def messages(self, session):
        found = self.request("GET", f"/api/sessions/{session}/messages")
        return hermes_messages(found.get("data") or [], self.run_state(session))

    def status(self, session):
        state = self.run_state(session).get("status")
        return ("idle", "") if state is None or state in self.DONE else ("busy", "")

    def busy(self):
        """True while a run of the gateway works: one in its own interface kortex does
        not know of is not seen."""
        return any(self.status(session)[0] == "busy" for session in list(self.runs))

    def permissions(self, session):
        with self.lock:
            return [p for p in self.asked.values() if p["sessionID"] == session]

    def questions(self, session):
        return []  # Hermes asks in its answer

    def reply(self, request_id, reply):
        """The request is kept until Hermes has the answer, so one that did not reach it
        is shown again and can be answered again."""
        with self.lock:
            asked = self.asked.get(request_id)
        if not asked:
            return
        try:
            self.request("POST", f"/v1/runs/{asked['run']}/approval",
                         {"request_id": request_id, "choice": HERMES_CHOICES[reply]})
        except AgentError as e:
            # 404: the run is over; 409: Hermes gave up on the question. Nothing waits
            # for the answer either way.
            if http_status(e) not in (404, 409):
                raise
        with self.lock:
            self.asked.pop(request_id, None)

    def sessions(self, limit):
        found = self.request("GET", f"/api/sessions?limit={limit}").get("data") or []
        found = [{"id": s["id"], "title": s.get("title"),
                  "time": {"updated": int((s.get("last_active") or s.get("started_at") or 0) * 1000)}} for s in found]
        found.sort(key=lambda s: s["time"]["updated"], reverse=True)
        return found[:limit]


def note_hermes_event(asked, line, session, run):
    """Keep `asked` current with one line of a Hermes run's event stream; True once the
    run has ended."""
    if not line.startswith("data:"):
        return False
    try:
        event = json.loads(line[5:])
        kind = event.get("event")
        if kind == "approval.request":
            what, command = event.get("description") or "a command", event.get("command", "")
            service = command.endswith("(plugin approval rule)") and ": " in what
            if service:
                # A hook sent the tool to the approval (patina's gate before a service's
                # tool): its message says what is asked, "tracker: update_issue {…}";
                # the command is Hermes' name for the rule.
                what, command = what.split(": ", 1)
            asked[event["request_id"]] = {
                "id": event["request_id"], "sessionID": session, "run": run,
                "permission": what, "patterns": [command], **({"service": True} if service else {})}
        elif kind == "approval.responded":
            asked.pop(event.get("request_id"), None)
        elif kind in ("message.delta", "message.interim", "reasoning.available", "reasoning.delta"):
            # The model writes or thinks again: no command of this run waits any more.
            # Hermes gives up on a question after a while (`approvals.timeout`, five
            # minutes) and goes on without the command, and says so nowhere: its run
            # still reads "waiting_for_approval". The row stood in the palette, "Waiting
            # for your answer", while the agent worked on.
            for key in [k for k, p in asked.items() if p["run"] == run]:
                del asked[key]
        return kind in ("run.completed", "run.failed", "run.cancelled", "run.interrupted")
    except (ValueError, LookupError, TypeError, AttributeError):
        return False  # not an event kortex follows


def hermes_messages(found, run):
    """Hermes' messages of a conversation in the shape the palette shows (opencode's):
    text parts, and one tool part per call with the result's status."""
    results = {m.get("tool_call_id"): m for m in found if m.get("role") == "tool"}
    messages = []
    for m in found:
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        parts = [{"type": "text", "text": m["content"]}] if m.get("content") else []
        for call in m.get("tool_calls") or []:
            function = call.get("function") or {}
            try:
                given = json.loads(function.get("arguments") or "{}")
            except ValueError:
                given = {}
            result, status = results.get(call.get("id")), "running"
            if result is not None:
                try:
                    outcome = json.loads(result.get("content") or "{}")
                except ValueError:
                    outcome = {}
                failed = isinstance(outcome, dict) and (outcome.get("error") or outcome.get("exit_code") not in (None, 0))
                status = "error" if failed else "completed"
            parts.append({"type": "tool", "tool": function.get("name", "tool"), "state": {"status": status, "input": given},
                          "hermes": True})
        messages.append({"info": {"role": role}, "parts": parts})
    if run.get("status") == "failed":
        error = run.get("error") or run.get("last_error") or "the run failed"
        error = error.get("message", str(error)) if isinstance(error, dict) else str(error)
        messages.append({"info": {"role": "assistant", "error": {"data": {"message": error}}}, "parts": []})
    return messages


# ---- what the palette shows: plain functions of opencode's data ------------------------


def parse(query, agent=None):
    """(kind, text): ask with the request, list for `ai` alone, view with an optional
    follow-up after `kortex ›` or `ai ›` (`>` is read as `›`), or (None, "") for any other search. The
    agent's name with the marker (`opencode ›`), as 0.4 called the conversation, shows
    it too. Any case, and a tab, are read as typed."""
    q = query.replace(JOINER, "").strip()
    if q.lower() == TRIGGER:
        return "list", ""
    for word in dict.fromkeys(w for w in (NAME, TRIGGER, agent) if w):
        head, rest = q[:len(word)], q[len(word):]
        # `kortex ›`, `kortex›`, not `kortexx ›`
        # `>` too: few keyboards have a key for ›, which the hint names
        if head.lower() == word.lower() and rest.lstrip().startswith((VIEW_MARK, ">")) and not rest[:1].isalnum():
            return "view", rest.lstrip()[1:].strip()
    if q[:len(TRIGGER)].lower() != TRIGGER or not q[len(TRIGGER):][:1].isspace():
        return None, ""
    return "ask", q[len(TRIGGER):].strip()


def asking(text):
    """True when a search reads as a request to the agent rather than a search: it ends
    with a question mark, it has three words or more and starts with a question or a
    request (ASKING), or two and starts with install (ASKING_TWO), or it is a sentence:
    ASKING_WORDS words or more, one of SPEAKING among them. A web address and a command
    with options do not."""
    words = [w.strip(",.:;!").replace("\u2019", "'") for w in text.lower().split()]
    if not words or "://" in words[0]:
        return False
    if text.rstrip().endswith("?"):
        return True
    first = words[0]
    if any(OPTION.match(w) for w in words[1:]) and (first in ASKING_PROGRAMS or first not in ASKING):
        return False
    return ((len(words) >= 3 and first in ASKING) or (len(words) >= 2 and first in ASKING_TWO)
            or (len(words) >= ASKING_WORDS and not SPEAKING.isdisjoint(words)))


def given_words(given, most=60):
    """What a tool is given, as "name=value" each: without what is empty or None (a
    model sends `if_match="None"` and `scope=""`), and a long value, a file's content,
    cut at `most` characters on one line."""
    if not isinstance(given, dict):
        return []
    told = []
    for k, v in given.items():
        if not isinstance(v, (str, int, float, bool)) or isinstance(v, str) and v.strip().lower() in ("", "none", "null"):
            continue
        told.append(f"{k}={shorten_end(' '.join(str(v).split()), most)}")
    return told


def tool_line(part):
    """A step the agent took, on one line: the tool and what it was given."""
    state = part.get("state") or {}
    given = state.get("input") or {}
    detail = given.get("command") or given.get("filePath") or given.get("path") or given.get("url") or state.get("title") or ""
    if not detail and isinstance(given, dict):
        # A service's tool (MCP): what it was given says which issue or note it touched.
        detail = shorten_end(", ".join(given_words(given)), 100)
    line = " ".join(f"{part.get('tool', 'tool')} {detail}".splitlines()).rstrip()  # a heredoc's too
    if state.get("status") == "error":
        line += " (denied)" if denied(part) else " (failed)"
    return line


def composing(part):
    """True for a tool call the model is still writing: it has no input yet, and its
    row would be the tool's bare name."""
    state = part.get("state") or {}
    return state.get("status") == "pending" and not state.get("input")


def denied(part):
    """True for a step the user denied: opencode marks it failed, with these words."""
    state = part.get("state") or {}
    return state.get("status") == "error" and "rejected permission" in str(state.get("error", ""))


EXAMPLES = ("why is my wifi slow?", "what keeps the fan busy?")  # for the empty palette; both only look
# The row under the answer still on its way when a follow-up was sent (answered_meanwhile)
NEXT_WAITS = "Your next message waits until this answer ends"
# After a Deny, first, before what the agent had said it would do (the test round of 8
# December 2026: its "…doing so." came first and read as done); "nothing was changed"
# only where no step ran before it
DENIED = "Stopped: you said no, nothing was changed. Say what to do instead."
DENIED_AFTER = "Stopped: you said no, so that step did not run. Say what to do instead."
PLANNED = "What it had planned: "
# The user's own Stop: what the agent wrote until then stays, under these words, not an error
STOPPED = "You stopped it here. Say what to do instead."
# What an agent's provider that cannot be reached, or refuses its key, says (opencode
# passes the provider's or the network's words on): the palette names the provider and
# where to check it, the words go under that.
UNREACHABLE = re.compile(r"cannot connect|connection|econn\w+|enotfound|etimedout|getaddrinfo|fetch failed|tunnel"
                         r"|bad gateway|certificate", re.IGNORECASE)
# A key the provider refuses: "Invalid or inactive API token" (HTTP 401, invalid_api_key)
# read as a bare error, with no provider and no login (the test round of 8 December 2026)
REFUSED = re.compile(r"unauthori[sz]ed|forbidden|authenticat|invalid_api_key|x-api-key|api[ _-]?key|\b40[13]\b"
                     r"|\b(?:invalid|inactive|expired|revoked|missing|bad|wrong|incorrect)\b[\w\s-]{0,20}\b(?:token|key)\b",
                     re.IGNORECASE)
# A provider's limit: said with the provider and what to do, not as bare words
RATE = re.compile(r"rate.?limit|too many requests|\b429\b", re.IGNORECASE)
# A model the provider does not have ("Model not found: Qwen 9.9 99B")
NO_MODEL = re.compile(r"model.{0,80}(not found|does not exist|not available|not supported|unknown)"
                      r"|(unknown|no such|invalid) model", re.IGNORECASE)
LOGIN = "patina ai login"


def provider_name(provider):
    """A provider's name as opencode's settings give it ("Your own · api.example.eu"),
    else its id: the id ("custom") said nothing to the user."""
    try:
        return str(json.loads(opencode_config().read_text())["provider"][provider]["name"]) or provider
    except (OSError, ValueError, LookupError, TypeError):
        return provider


def error_words(error):
    """The message of an error a provider sent as data ("{'error': {'message': …}}"),
    which the palette showed as it came."""
    found = re.search(r"""['"]message['"]\s*:\s*(['"])(.+?)\1\s*[,}]""", error)
    return found.group(2) if found else error


def provider_label(name):
    """A provider's name for a sentence that says "Your AI provider" already: the host
    of "Your own · api.example.eu", which read "Your AI provider (Your own · …)"."""
    return name.rsplit(" · ", 1)[-1] if name else ""


def provider_who(provider=""):
    label = provider_label(provider)
    return f"Your AI provider ({label})" if label else "Your AI provider"


def why_stopped(messages, error):
    """The error that stopped the agent, in words for the palette and the notification:
    for a provider it cannot reach, which provider and where to check it, with the error
    under it; a raw "Cannot connect to API: ECONNREFUSED" after a minute of retries said
    neither. For a key it refuses, which provider and to check the key (`needs_login`
    then offers the login); for its limit, whose and what to do. For a model the provider
    lacks, where to pick another."""
    if error == "Aborted":
        return STOPPED
    words = error_words(error)
    if NO_MODEL.search(words):
        return f"{words}\nPick another model with {LOGIN}."
    who = provider_who(provider_of(messages))
    if REFUSED.search(error):
        return f"{who} refused its key. Check it with {LOGIN}.\n{words}"
    if RATE.search(error):
        return f"{who}: {words}\nWait a minute and ask again, or pick another model with {LOGIN}."
    if not UNREACHABLE.search(error):
        return words
    name = provider_label(provider_of(messages))
    return (f"The agent could not reach its provider{f' ({name})' if name else ''}. Check its address and "
            f"key with {LOGIN}.\n{words}")


def provider_of(messages):
    """The name of the AI provider that answered last in the conversation ("Mistral",
    "Your own · api.example.eu"), or "" where the agent does not say (Hermes)."""
    provider = next((m["info"].get("providerID") for m in reversed(messages)
                     if m["info"].get("role") == "assistant" and m["info"].get("providerID")), "")
    return known_provider_name(provider) if provider else ""


def retry_words(retry, provider=""):
    """Why the agent tries its provider again, in a few words, with whose words they
    are: a limit said during a request to a connected service read as the service's
    ("Rate limit exceeded: 100/minute" during a Nextcloud request). One it cannot reach
    says so, and where to check it, at once; the provider's words, a line of 125
    characters the row cut, are the log's."""
    who = provider_who(provider)
    if not UNREACHABLE.search(retry):
        return f"{who}: {retry}"
    tail = re.search(r" · ((?:next )?try [\d:]+)$", retry)
    return f"Can't reach {who[0].lower()}{who[1:]}" + (f" · {tail.group(1)}" if tail else "") + " · patina ai login checks it"


def retry_short(retry, provider=""):
    """Why the agent tries its provider again, in the few words the status row has room
    for: "rate limit at api.example.eu", not the provider's words, which KRunner cut in
    the middle ("Yo…limit exceeded"); they are the row under it (`retry_words`)."""
    where = provider_label(provider) or "the provider"
    tail = re.search(r" · ((?:next )?try [\d:]+)$", retry)
    if UNREACHABLE.search(retry):
        short = f"can't reach {where}"
    elif RATE.search(retry):
        short = f"rate limit at {where}"
    else:
        return head(retry)
    return short + (f" · {tail.group(1)}" if tail else "")


# A model may end its turn after it thought, without a word or a step (Qwen 3.6 did it
# again and again): the palette showed nothing, and the notification "Done.".
NO_ANSWER = "The agent stopped without an answer."
# A request the agent stored and went idle on, without a reply or an error: opencode does
# so for a model its settings do not list, and says why only on its event stream, which
# kortex may not have heard (it started after, or the agent's server did). The palette
# showed nothing for minutes, and a conversation opened later its request alone.
NOT_TAKEN = (f"The agent did not answer, and said nothing of why. Its model may be one its provider does not "
             f"have: pick another with {LOGIN}.")
NOT_TAKEN_AFTER = 20  # seconds a request may sit unanswered while the agent is idle
# The agent's model is of a provider it has no key for (`not_ready`): opencode took the
# request, said "Model not found" on its event stream only and stopped, and the palette
# showed nothing. Said before the request goes, with a row that logs in (LOGIN_ROW).
NO_KEY = "{name} has no key yet, so the agent cannot answer. Log in with " + LOGIN + "."
LOGIN_ROW = ("Log in to the agent's provider", "Enter opens the login in a terminal")
WELCOME_ROW = ("Open patina's welcome", "Mail, cloud, passwords, phone and git, without the agent")


def needs_login(text):
    """True for an error that says the provider has no key (NO_KEY), or refused it."""
    return "has no key yet, so the agent cannot answer" in text or ") refused its key. Check it with" in text \
        or text.startswith("Your AI provider refused its key")
# A reply whose message never completed although the agent is idle: its server stopped
# (or was killed) mid-answer and a new one read the conversation; the text it has is cut
# off, and showed as a finished answer.
CUT_OFF = "Cut off: the agent stopped before it finished, and what follows is all it wrote. Ask again."


def cut_off(messages):
    """True when the agent's last message of the reply never completed: opencode stamps
    `time.completed` on each that does. Hermes stamps none, and is never taken as cut off."""
    last = next((m for m in reversed(messages[last_user(messages) + 1:]) if m["info"].get("role") == "assistant"), None)
    if last is None:
        return False
    info = last["info"]
    return isinstance(info.get("time"), dict) and not info["time"].get("completed") and not info.get("error")


# A turn that ends after a step without a word, or on words that announce more ("I'll
# clean what's safe now:", "Let me create the timer."): what it said before read as done
# ("I'll add the cron job…" with no cron job), and steps alone read "Done." after a
# folder was made and nothing in it.
UNFINISHED = "The agent stopped here without saying it is done. If it is not, say “go on”."
ANNOUNCES = re.compile(r"(?:(?:ok(?:ay)?|now|next|first|then|so|alright),?\s+)?(?:i'll|i’ll|i will|i'm going to"
                       r"|i am going to|let me|let's)\b(?!\s+(?:know|be)\b)", re.IGNORECASE)


def unfinished(words):
    """True when what the agent said last announces more than it did: it ends on a colon,
    or its last sentence says what it will do next."""
    words = words.strip()
    return words.endswith(":") or bool(ANNOUNCES.match(last_sentence(words + "\n")))


def step_words(part):
    """A step that ran, in a few words: its command, else the tool in words and what it
    was given, and whether it failed; None for one that is no step (`invalid`)."""
    command = ((part.get("state") or {}).get("input") or {}).get("command")
    if isinstance(command, str) and command.strip():
        return head(" ".join(command.split()), 80) + how_it_went(part)
    name = tool_words(part)
    if not name:
        return None
    given = ", ".join(given_words((part.get("state") or {}).get("input") or {}, 40))
    return name + (f" ({shorten_end(given, 80)})" if given else "") + how_it_went(part)


def thought_of(messages):
    """What the agent thought last in its reply, as it wrote it, or ""."""
    return next((p.get("text", "").strip() for p in reversed(reply_parts(messages)) if p.get("type") == "reasoning"
                 and p.get("text", "").strip()), "")


def last_thought(messages):
    """What the agent thought last in its reply, on a line, or "": the list a model put
    only in its thoughts was lost behind "Done."."""
    thought = thought_of(messages)
    return "Its last thought: " + head(" ".join(thought.split()), MAX_NOTE) if thought else ""


# A model may write its whole answer into its thoughts and end its turn (the test round
# of 30 November 2026: the steps to a calendar in Thunderbird, under "stopped without an
# answer"). A thought that long and that does not announce more is shown as the answer,
# with this under it; a short one ("The user is asking") is no answer.
THOUGHT_ONLY = "The agent wrote this only in its thoughts, not as its answer. If it is not what you asked, ask again."
THOUGHT_ANSWER = 160  # characters from which a thought may be the answer


def thought_answer(messages):
    """The agent's last thought when it reads as its answer (THOUGHT_ONLY), else ""."""
    thought = thought_of(messages)
    return thought if len(thought) >= THOUGHT_ANSWER and not unfinished(thought) else ""


def answer_of(messages):
    """The agent's reply to the last request as the palette gives it: what it said
    after its last step, since what it said between the steps ("let me check…") is how
    it got there, not the answer; all it said when nothing follows the last step;
    UNFINISHED after it when it took steps and said nothing since, or announced more;
    NO_ANSWER when it did neither. When the last thing in the reply is a step the user
    denied, that it stopped there, what ran before it and what it said before that step,
    as what it had planned: opencode ends the turn on a Deny, and the words before read
    as if it went on. A Stop
    of the user's keeps what it wrote."""
    said, steps, error = reply_of(messages)
    parts = [p for p in reply_parts(messages) if p.get("type") in ("text", "tool")
             and not p.get("synthetic") and not p.get("ignored") and (p.get("type") == "tool" or p.get("text", "").strip())]
    last = max((i for i, p in enumerate(parts) if p["type"] == "tool"), default=-1)
    after = [p["text"].strip() for p in parts[last + 1:]]
    if parts and parts[-1]["type"] == "tool" and denied(parts[-1]):
        ran = [w for w in (step_words(p) for p in parts[:-1] if p["type"] == "tool"
                           and (p.get("state") or {}).get("status") in ("completed", "error")) if w]
        before = ["What ran before it: " + ("… · " if len(ran) > 4 else "") + " · ".join(ran[-4:])] if ran else []
        return [DENIED_AFTER if ran else DENIED] + before + [PLANNED + w for w in said[-1:]]
    if error == "Aborted":
        return (after or said[-1:]) + [STOPPED]
    if cut_off(messages):
        return [CUT_OFF] + said[-1:]
    if not said and not steps:
        thought = thought_answer(messages)
        return [thought, THOUGHT_ONLY] if thought else [NO_ANSWER]
    if after:
        return after + ([UNFINISHED] if unfinished(after[-1]) else [])
    if said:  # it said what it would do, then took a step, and ended without a word
        return [said[-1], UNFINISHED]
    thought = last_thought(messages)
    return ([thought] if thought else []) + [UNFINISHED]


def last_user(messages):
    return max((i for i, m in enumerate(messages) if m["info"].get("role") == "user"), default=-1)


def answered_meanwhile(messages, ended=False):
    """The conversation up to the last request, when the agent was still answering the
    one before as the last was sent (opencode queues a follow-up and ends that answer
    first), else None: what is read after the last request alone showed "Nothing said
    yet" for a minute while that answer streamed, and it was never shown. `ended`: only
    once that answer is stamped complete, after the last request: one cut off long ago
    has no stamp either."""
    i = last_user(messages)
    before = messages[:i] if i > 0 else []
    last = next((j for j in range(len(before) - 1, -1, -1) if before[j]["info"].get("role") == "assistant"), None)
    if last is None or last < last_user(before):
        return None
    asked = (messages[i]["info"].get("time") or {}).get("created")
    times = before[last]["info"].get("time")
    if not asked or not isinstance(times, dict) or (times.get("completed") or (0 if ended else asked)) < asked:
        return None
    return before


# What a model thinks, in its text as tags ("<think>…</think>", one still open)
THINKING = re.compile(r"<think(?:ing)?>.*?(?:</think(?:ing)?>|$)", re.DOTALL)


def reply_parts(messages):
    """The parts of the agent's reply to the last request, in order; a text part without
    the thoughts a model wrote into it."""
    parts = []
    for m in messages[last_user(messages) + 1:]:
        if m["info"].get("role") != "assistant":
            continue
        for p in m.get("parts", []):
            if p.get("type") == "text" and "<think" in str(p.get("text", "")):
                p = dict(p, text=THINKING.sub("", p["text"]))
            parts.append(p)
    return parts


def reply_of(messages):
    """The agent's reply to the last request: what it said (its text parts), the steps
    it took (a line per tool it used) and the error that stopped it, if one did."""
    said, steps, error = [], [], ""
    for part in reply_parts(messages):
        if part.get("type") == "text" and not part.get("synthetic") and not part.get("ignored"):
            if part.get("text", "").strip():
                said.append(part["text"].strip())
        elif part.get("type") == "tool" and not composing(part) and part.get("tool") not in NOT_A_STEP:
            steps.append(tool_line(part))
    for message in messages[last_user(messages) + 1:]:
        info = message["info"]
        if info.get("role") == "assistant" and info.get("error"):
            data = info["error"].get("data") or {}
            error = str(data.get("message") or info["error"].get("name", "error"))
            # the provider's status and code, which say a refused key where its words may not
            told = [f"HTTP {data['statusCode']}"] if isinstance(data.get("statusCode"), int) else []
            code = data.get("code") or (re.search(r'"code"\s*:\s*"([\w.-]+)"', str(data.get("responseBody") or ""))
                                        or [None, None])[1]
            told += [str(code)] if code else []
            told = [t for t in told if t not in error]
            if told:
                error += f" ({', '.join(told)})"
    return said, steps, error


def latest_of(messages):
    """What the agent wrote last while it works, on one line: (True, its thoughts) when a
    reasoning model thinks, (False, its words) when it writes, (False, "") when it took a
    step last or has written nothing yet."""
    parts = [p for p in reply_parts(messages) if p.get("type") in ("text", "reasoning", "tool")
             and not p.get("synthetic") and not p.get("ignored")]
    if not parts or parts[-1]["type"] == "tool":
        return False, ""
    return parts[-1]["type"] == "reasoning", last_sentence(parts[-1].get("text", ""))


def plain(line):
    """A line of Markdown in plain words: without the mark of a heading, a list's item or
    a quote, and without bold and code marks."""
    line = re.sub(r"^\s*(#{1,6}\s+|[-*+]\s+|\d+[.)]\s+|>\s*)", "", line)
    return line.replace("**", "").replace("__", "").replace("`", "").strip()


def last_sentence(text):
    """The last sentence of `text` that is complete, on one line, in plain words, or ""
    before the first is: what streams in is cut off mid-sentence, and its end changes
    with every word. A line that has ended is complete (a heading, a list's item); a
    code block's lines are no sentences."""
    # a stop ends a sentence only before a space or the end: "8.0G" and "df.py" go on.
    # Only the ends are searched for, the last two of them, in linear time: a pattern
    # for the whole sentence took seconds on a long answer, on the D-Bus thread.
    raw = text.split("\n")
    lines, code = [], False
    for i, line in enumerate(raw):
        if line.strip().startswith("```"):
            code = not code
        elif not code:
            lines.append((line, i < len(raw) - 1))  # the last line may still be written
    for line, complete in reversed(lines):
        line = " ".join(plain(line).split())
        ends = [m.end() for m in re.finditer(r"[.!?](?= |$)", line)]
        if complete and line and (not ends or ends[-1] != len(line)):
            ends.append(len(line))
        if ends:
            return line[ends[-2] if len(ends) > 1 else 0:ends[-1]].strip()
    return ""


DOING = {"bash": "running a command", "read": "reading a file", "edit": "changing a file",
         "write": "writing a file", "glob": "looking for files", "grep": "searching files",
         "list": "looking at a folder", "webfetch": "reading a web page", "task": "handing part of it on",
         "todowrite": "planning", "question": "asking you"}


def doing(messages):
    """What the agent does right now, in words, while its last part is a step: the
    palette shows no commands, and "Working" alone looks stuck during a long one."""
    parts = [p for p in reply_parts(messages) if p.get("type") in ("text", "reasoning", "tool")
             and not p.get("synthetic") and not p.get("ignored")]
    if not parts or parts[-1]["type"] != "tool" or composing(parts[-1]):
        return ""
    tool = str(parts[-1].get("tool", ""))
    if tool in DOING:
        return DOING[tool]
    service = tool.split("_", 1)[0] if "_" in tool else ""
    return f"using {service}" if service else "taking a step"


def explained(p, messages):
    """What the agent said, in its own words, right before the step that asks: the
    text after the step before it, its lines kept. "" when it said nothing in between."""
    parts = [x for x in reply_parts(messages) if not x.get("synthetic") and not x.get("ignored")
             and (x.get("type") == "tool" or x.get("type") == "text" and x.get("text", "").strip())]
    call = (p.get("tool") or {}).get("callID")
    # the last step of that call: a model may give two calls one id
    at = max((i for i, x in enumerate(parts) if call and x.get("type") == "tool" and x.get("callID") == call),
             default=None)
    if at is None:  # Hermes names no call: the step that asks is the last, or not stored yet
        last = parts[-1] if parts else {}
        running = last.get("type") == "tool" and (last.get("state") or {}).get("status") in ("pending", "running")
        at = len(parts) - 1 if running else len(parts)
    for x in reversed(parts[:at]):
        if x["type"] == "tool":
            return ""
        return re.sub(r"\n\s*\n+", "\n", x["text"].strip())
    return ""


def gist(words, most=240):
    """At most `most` characters of what the agent said before a step: its start and its
    last sentence, which says what it will do now; a cut at the end dropped the plan."""
    if len(words) <= most:
        return words
    sentences = [s for s in re.split(r"(?<=[.!?])\s+|\n+", words) if s.strip()]
    last = sentences[-1].strip()
    if len(sentences) < 2 or len(last) > most * 2 // 3:
        return head(" ".join(words.split()), most)
    return head(" ".join(" ".join(sentences[:-1]).split()), most - len(last) - 1) + " " + last


def is_service_tool(p):
    """True for opencode's request for a connected service's tool (`tracker_update_issue`)."""
    kind = p.get("permission", "")
    return kind not in OWN_KINDS and "_" in kind and p.get("always") is not None


def asking_html(p, messages):
    """What a row, or a notification, that asks says after the line of what the step
    would do, as styled text: "Allow", the agent's own words right before the step, as in
    a chat, its Markdown read, with what the step does under them as it is written: the
    command (the words may describe the next step: "I'll install it" over an
    `apt-cache show`), the path and the changed lines of a file, what a service's tool
    is given, since words can be wrong and name no file or ticket ("I'll set both
    tickets to Done." over the first of them). What the step does alone when the agent
    said nothing first, not a blind Allow. The panel shows every step."""
    what = asked_for(p, messages)
    told = asks(p)
    if what != "*":  # a tool that is given nothing
        told += f" ({what})" if is_service_tool(p) else f": {what}"
    if p.get("permission") == "external_directory" and (p.get("metadata") or {}).get("command"):
        # the command reaches outside the home folder: where, then the command
        told = f"{asks(p)} ({', '.join(p.get('patterns') or [])}): {what}"
    words = explained(p, messages)
    note = service_note(p)
    note = "<br>" + markup(note) if note else ""
    if not words:
        return markup("Allow " + told) + note
    step = what if p.get("permission") in ("bash", None) else told[:1].upper() + told[1:]
    return "Allow: " + rich(gist(words)) + "<br>" + markup(step) + note


def service_note(p):
    """One plain line under a service's step that a user may not see the weight of: a
    public link, a deletion. "" for any other."""
    if not is_service_tool(p):
        return ""
    verbs = set(tool_verbs(p["permission"].split("_", 1)[1]))
    if verbs & SERVICE_DELETES:
        return "You may not be able to undo this."
    if "public" in verbs or {"share", "link"} <= verbs or "publish" in verbs:
        return "Anyone who gets the link can open what it shares, until the share is removed."
    return ""


def replied(messages, request):
    """True when the agent has replied to `request`: it is the last request the
    conversation has (in what the agent stored of it, which may hold more), and a reply of
    the agent follows it."""
    i = last_user(messages)
    if i < 0 or not any(m["info"].get("role") == "assistant" for m in messages[i + 1:]):
        return False
    said = " ".join(p.get("text", "") for p in messages[i].get("parts", [])
                    if p.get("type") == "text" and not p.get("synthetic"))
    return request.strip() in said


MORE = "… (the rest: Show the whole answer, below)"
TABLE_RULE = re.compile(r"\|?[\s:|-]*-[\s:|-]*\|?")


def table_rule(line):
    """True for the rule under a table's head (`|---|---|`), which an answer's row drops."""
    line = line.strip()
    return "|" in line and bool(TABLE_RULE.fullmatch(line))


def shorten(text, most=MAX_ANSWER, lines=MAX_LINES):
    """The start of an answer KRunner can show, cut at a line's or a word's end: an
    answer starts with what matters, and a list cut at its head is no list. At most
    `most` characters and `lines` lines as the row wraps them: a long answer was a
    row taller than a 768-px screen, with a scrollbar. A code fence and a table's rule
    are lines the row does not show, and the cut never ends on a table's head."""
    used, end, code = 0, 0, False
    for line in text.split("\n"):
        fence = line.strip().startswith("```")
        rows = 0 if fence or not code and table_rule(line) else max(1, -(-len(line) // LINE))
        code = code != fence
        if used + rows > lines:  # what of this line still fits
            most = min(most, end + (lines - used) * LINE)
            break
        used, end = used + rows, end + len(line) + 1
    if len(text) <= most:
        return text
    start = text[:most]
    cut = max(start.rfind("\n"), start.rfind(" "))
    kept = (start[:cut] if cut > most // 2 else start).rstrip().split("\n")
    full = text.split("\n")
    while kept and (not kept[-1].strip() or table_rule(kept[-1]) or kept[-1].strip().startswith("```")
                    or kept[-1].strip().startswith("|") and len(kept) < len(full) and table_rule(full[len(kept)])):
        kept.pop()  # a table's head without a row of it, or its rule
    return "\n".join(kept).rstrip() + "\n" + MORE


def shorten_end(text, most):
    """The start of `text`, at most `most` characters."""
    return text if len(text) <= most else text[:most - 1] + "…"


def head(text, most=MAX_LATEST):
    """The start of `text`, at most `most` characters, cut at a word's end."""
    if len(text) <= most:
        return text
    start = text[:most - 1]
    return (start.rsplit(" ", 1)[0] if " " in start else start).rstrip(",;: ") + "…"


def seconds(elapsed):
    """How long the agent has been at it, as the palette says it."""
    s = int(elapsed)
    return f"{s} s" if s < 60 else f"{s // 60} min {s % 60} s"


def markup(text):
    """Text as KRunner's styled text (HTML), where `<x ...>` would vanish and a line break
    would be a space."""
    return html.escape(text, quote=False).replace("\n", "<br>")


_accent = {}  # the desktop's accent colour, by the mtime of the file it is read from


def accent():
    """The desktop's accent colour as "#rrggbb", from Plasma's kdeglobals (the accent the
    user picked, else the colour scheme's focus colour), or "" without one."""
    path = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "kdeglobals"
    seen = mtime(path)
    if seen not in _accent:
        found = ""
        try:
            config = configparser.ConfigParser(strict=False, interpolation=None)
            config.read_string(path.read_text(errors="replace"))
            for section, key in (("General", "accentcolor"), ("Colors:View", "decorationfocus")):
                rgb = config.get(section, key, fallback="").split(",")
                if len(rgb) >= 3 and all(c.strip().isdigit() for c in rgb[:3]):
                    found = "#" + "".join(f"{min(int(c), 255):02x}" for c in rgb[:3])
                    break
        except (OSError, configparser.Error):
            pass
        _accent.clear()
        _accent[seen] = found
    return _accent[seen]


# A number and its unit, which a row's wrap split ("2.1 / GB"): joined by a no-break space
UNIT = re.compile(r"(\d) +(?=(?:[KMGTP]i?B|[kKMGTP]?B|bytes?|°C|ms|min|s|h|[kMG]?Hz|W|V|px|dpi|fps)(?![\w/]))")


def rich(text, color=None):
    """An answer as KRunner's styled text: escaped, and the Markdown a model writes
    whatever it is told, read as far as a row can show it: **bold** and *italics*, a
    heading as a bold line, a list's dash as a bullet, a table's row with · between its
    cells, a link as its words, a quote without its mark, code without its backticks
    and fences, and inline code in the desktop's accent colour (`color`, `accent()`;
    "" for none: a notification's markup has no colour), as written. A number and its
    unit stay on one line. A code block's lines stay as written, their indent too: a
    `# comment` in it was a heading."""
    color = accent() if color is None else color
    lines, code = [], False
    for line in text.split("\n"):
        bare = line.strip()
        if bare.startswith("```"):
            code = not code
            continue
        if code:
            line = html.escape(line, quote=False)
            lines.append(re.sub(r"^ +", lambda m: "&nbsp;" * len(m.group()), line))
            continue
        if table_rule(bare):
            continue  # the rule under a table's head
        if bare.startswith("|") and bare.endswith("|") and len(bare) > 1:
            line = " · ".join(cell.strip() for cell in bare.strip("|").split("|"))
        line = re.sub(r"^\s*>\s?", "", line)  # a quote's mark
        spans = []  # inline code, kept as written, away from what reads bold and italics

        def keep(m, spans=spans):
            spans.append(html.escape(m.group(1), quote=False))
            return f"\x02{len(spans) - 1}\x03"
        line = re.sub(r"`([^`\n]+)`", keep, line)
        line = re.sub(r"\[([^\]\n]+)\]\([^)\s]+\)", r"\1", line)  # a link: its words
        line = line.replace("\\*", "\x00").replace("\\_", "\x01")  # escaped by the model: shown as written
        line = UNIT.sub("\\1\u00a0", html.escape(line, quote=False).replace("`", ""))
        heading = re.match(r"\s*#{1,6}\s+(.*)", line)
        if heading:
            line = "**" + heading.group(1).replace("**", "") + "**"
        line = re.sub(r"^(\s*)[-*+]\s+", "\\1• ", line)
        line = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: f"<b>{m.group(1) or m.group(2)}</b>", line)
        line = re.sub(r"(?<![\w*])\*(?![\s*])([^*]+?)(?<![\s*])\*(?![\w*])", r"<i>\1</i>", line)
        line = re.sub(r"(?<![\w_])_(?![\s_])([^_]+?)(?<![\s_])_(?![\w_])", r"<i>\1</i>", line)
        line = line.replace("**", "")  # a bold a cut left open
        line = re.sub(r"\x02(\d+)\x03", lambda m, spans=spans: (f'<font color="{color}">{spans[int(m.group(1))]}</font>'
                                                              if color else spans[int(m.group(1))]), line)
        lines.append(line.replace("\x00", "*").replace("\x01", "_"))
    return "<br>".join(lines)


def match(match_id, text, icon=ICON, relevance=1.0, subtext="", actions=(), multiline=False,
          category=CATEGORY_RELEVANCE, styled=False):
    """One match. KRunner shows a multiline one as styled text, so its text goes as
    escaped HTML, unless it is that already (`styled`)."""
    if multiline and not styled:
        text = markup(text)
    return (match_id, text, icon, relevance,
            {"subtext": subtext, "actions": list(actions), "multiline": multiline, "category": category})


def tool_input(p, messages):
    """What the tool call behind a permission request was given, from the conversation:
    opencode names the call (`tool.callID`) but sends a service's tool as `*`."""
    call = (p.get("tool") or {}).get("callID")
    if not call:
        return {}
    for message in messages:
        for part in message.get("parts", []):
            if part.get("type") == "tool" and part.get("callID") == call:
                given = (part.get("state") or {}).get("input")
                return given if isinstance(given, dict) else {}
    return {}


def diff_lines(diff):
    """The lines a unified diff adds (+) and takes away (-)."""
    return [line for line in (diff or "").splitlines() if line[:1] in "+-" and not line.startswith(("+++", "---"))]


def changed_lines(diff, most=6):
    """The lines a unified diff adds and takes away, the first `most` of them, in words."""
    lines = diff_lines(diff)
    shown = [("adds: " if line[0] == "+" else "removes: ") + shorten_end(line[1:], 110) for line in lines[:most]]
    if len(lines) > most:
        shown.append(f"… {len(lines) - most} more changed lines")
    return shown


def asked_for(p, messages=()):
    """What a permission request would do: opencode's whole command for bash (its
    patterns are the command cut at pipes, `&&` and `;`); for a change to a file, its
    whole path and the lines that change; for a service's tool, what it is given;
    else the patterns."""
    meta = p.get("metadata") or {}
    command = meta.get("command")
    if isinstance(command, str) and command.strip():
        return command
    if p.get("permission") == "edit" and meta.get("filepath"):
        return "\n".join([str(meta["filepath"])] + changed_lines(meta.get("diff")))
    patterns = p.get("patterns") or []
    if p.get("permission") == "grep" and meta.get("path"):  # what it looks for, and where
        return f"{', '.join(patterns) or '*'} in {meta['path']}"
    if patterns in ([], ["*"]):
        told = ", ".join(given_words(tool_input(p, messages)))
        if told:
            return shorten_end(told, 300)
    return ", ".join(patterns) or p.get("permission", "")


def ran_line(p, messages=()):
    """What a step allowed on "Allow the rest of this task" did, on a line for the
    answer: its command, or the file it changed and how many lines, not the diff."""
    meta = p.get("metadata") or {}
    if p.get("permission") == "edit" and meta.get("filepath"):
        lines = diff_lines(meta.get("diff"))
        added = sum(line.startswith("+") for line in lines)
        return f"Changed {meta['filepath']} ({added} line{'s' if added != 1 else ''} added, {len(lines) - added} removed)"
    return asked_for(p, messages)


# How a row names what is asked for, after "Allow": plain words for opencode's tools
ASKS = {"bash": "this command", "edit": "a change to", "external_directory": "access outside your home folder",
        "webfetch": "reading a web page", "websearch": "a web search", "codesearch": "a code search",
        "read": "reading", "grep": "searching files", "glob": "looking for files", "list": "looking at a folder"}


def asks(p):
    """How a row names what is asked for: plain words for opencode's tools, a service's
    tool as the service and what it does ("tracker: update issue"), else the agent's word."""
    kind = p.get("permission", "this")
    if kind in ASKS:
        return ASKS[kind]
    if is_service_tool(p):
        return service_words(*kind.split("_", 1))
    return kind


def always_offered(p):
    """True when Always may be offered: only for commands that look and nothing else
    (LOOK_ONLY), since its rule (kortex's, `always_rules`) lets any arguments through,
    in every conversation, and for opencode's tools that only look (ALWAYS_KINDS). A
    change to a file, a service's tool and any other command offer Allow once and Deny.
    opencode says what its rule would be (`always`); Hermes does not, so there the
    command itself decides, each of its parts, cut where a shell would cut it."""
    rules = p.get("always")
    if rules is None:
        # Hermes names no rule; its own Always held for every command of the kind that
        # asked ("sudo with privilege flag": every sudo), and kortex's for the program.
        command = " ".join(p.get("patterns") or [])
        return all(looks_only(part) for part in re.split(r"&&|\|\||[;|\n]", command))
    if p.get("permission") == "bash":
        return all(looks_only(rule) for rule in rules)
    return p.get("permission") in ALWAYS_KINDS


def always_rules(p):
    """The shape of the steps an Always covers, as kortex keeps it: (the kind of step,
    its rules as opencode writes them, "ls *"). opencode names the rules for a step;
    for Hermes, which names none, the command's program and `*`."""
    if p.get("always") is not None and p.get("permission") != "bash":
        return p.get("permission", ""), ["*"]
    rules = [r for r in p.get("always") or [] if isinstance(r, str) and r.strip()]
    if not rules:
        words = " ".join(p.get("patterns") or []).split()
        rules = [" ".join(words[:2 if " ".join(words[:2]) in LOOK_ONLY else 1]) + " *"] if words else []
    return "bash", rules


def always_covers(kept, p):
    """True when the user's Always, kept by kortex (`kept`: "kind rule" lines), answers
    this step: a step of the kind it was given for that only looks and, for a command,
    one alone, without a redirect, a substitution or a second command (`looks_only`),
    whose words start as a kept rule's do. Those always ask."""
    kind, _rules = always_rules(p)
    if kind != "bash":
        return p.get("permission") in ALWAYS_KINDS and f"{kind} *" in kept
    command = (p.get("metadata") or {}).get("command")
    if not isinstance(command, str) or not command.strip():
        command = "\n".join(p.get("patterns") or [])
    if not looks_only(command) or risk(p)[0] != "Only looks":
        return False
    given = command.split()
    for line in kept:
        rule_kind, _, rule = line.partition(" ")
        words = rule.removesuffix("*").split()
        if rule_kind == "bash" and words and (given[:len(words)] == words if rule.endswith("*") else given == words):
            return True
    return False


def rule_words(p):
    """What Always would let through, in words: "ls …, df …" for opencode's rules
    `ls *` and `df *`."""
    rules = p.get("always")
    if rules is None:
        return "commands like this"
    if rules == ["*"]:
        return asks(p) + ", whatever it is given"
    return ", ".join(r.removesuffix("*").rstrip() + " …" if r.endswith("*") else r for r in rules)


def step_name(command):
    """A command in a word or two: its program, and the `sudo` before it ("sudo apt-get")."""
    words = PARTS.split(QUIET.sub(" ", command))[0].split()
    name, _args, root = program_of(words)
    first = words[0].rsplit("/", 1)[-1] if words else "command"
    return (f"{first} " if root and first in ROOT else "") + (name or first)


# The agents' own tools in words, for the steps they took ("read a file"); opencode's
# by their ids, Hermes' by its names. opencode's `invalid` is a call the model got wrong,
# not a step.
OWN_WORDS = {"read": "read a file", "glob": "look for files", "grep": "search files", "list": "look at a folder",
             "edit": "change a file", "multiedit": "change a file", "patch": "change files", "write": "write a file",
             "webfetch": "read a web page", "websearch": "search the web", "codesearch": "search code",
             "task": "a part of the work", "todowrite": "a to-do list", "todoread": "a to-do list",
             "question": "a question to you", "lsp": "look up code", "skill": "a skill", "bash": "a command",
             "external_directory": "outside your home folder"}
HERMES_WORDS = {"read_file": "read a file", "write_file": "write a file", "search_files": "search files",
                "patch": "change a file", "terminal": "a command", "web_search": "search the web",
                "web_extract": "read a web page", "execute_code": "run code", "todo": "a to-do list",
                "clarify": "a question to you", "delegate_task": "a part of the work"}
NOT_A_STEP = frozenset({"invalid"})


def service_words(service, tool):
    """A connected service's tool in words: "nextcloud: webdav list directory" for
    nextcloud's `nc_webdav_list_directory`, without the short word for the service its
    server puts before every tool (nc, gh)."""
    words = tool_verbs(tool)
    letters = iter(service.lower())
    verbs = SERVICE_READS | SERVICE_DELETES | SERVICE_CHANGES
    if len(words) > 1 and len(words[0]) <= 3 and words[0] not in verbs and all(c in letters for c in words[0]):
        words = words[1:]
    return f"{service}: {' '.join(words) or tool}"


def tool_words(part):
    """A tool the agent used, in words, or None for one that is no step (`invalid`)."""
    name = str(part.get("tool") or "step")
    if part.get("hermes"):
        if name.startswith("mcp_") and "_" in name[4:]:
            return service_words(*name[4:].split("_", 1))
        return HERMES_WORDS.get(name, name.replace("_", " "))
    if name in NOT_A_STEP:
        return None
    if name in OWN_WORDS:
        return OWN_WORDS[name]
    if "_" in name:
        return service_words(*name.split("_", 1))
    return name


def how_it_went(part):
    """" (failed)" or " (denied)" after a step that did not go through, else ""."""
    if (part.get("state") or {}).get("status") != "error":
        return ""
    return " (denied)" if denied(part) else " (failed)"


def done_so_far(messages, most=6):
    """The steps the agent took for this request, each in a word or a few: a command's
    program, else the tool in words, and a step that failed marked so. A step still
    running is not done yet: the status row says what the agent does."""
    names = []
    for part in reply_parts(messages):
        state = part.get("state") or {}
        if part.get("type") != "tool" or composing(part) or state.get("status") in ("pending", "running"):
            continue
        command = (state.get("input") or {}).get("command")
        name = step_name(command) if isinstance(command, str) and command.split() else tool_words(part)
        if name:
            names.append(name + how_it_went(part))
    if not names:
        return "No steps yet"
    return "Done so far: " + ("… · " if len(names) > most else "") + " · ".join(names[-most:])


CHOICE_ICONS = {"allow": "dialog-ok-apply", "always": "media-playlist-repeat", "rest": "dialog-ok-apply",
                "info": "dialog-information", "deny": "dialog-cancel"}


def choices(p, handover=False):
    """The answers a step that asks offers, in their order: (kind, words, what it covers),
    the kind one of ANSWERS, or "info" for a line that only says something. Allow this
    once, then Always (where it may be offered) or, with `handover`, Allow the rest of
    this task (not for a held step), then Don't."""
    label, held = risk(p)
    offered = [("allow", ALLOW_ONCE, "")]
    if always_offered(p) and (p.get("always") or p.get("always") is None) and (not held or p.get("always") is None):
        # kortex keeps it, for every conversation: a command alone, without a redirect or
        # a second command, starting as this one does
        offered.append(("always", f"Always allow: {rule_words(p)}", ALWAYS_COVERS))
    elif handover and not held:
        offered.append(("rest", ALLOW_REST, STILL_ASKS))
    elif handover:
        offered.append(("info", f"{label}: asks every time, also with {ALLOW_REST}", ""))
    return offered + [("deny", DENY, "")]


def view(state, elapsed=None, agent="", stop=False, handover=False, rest=False, ran=(), cut=True):
    """The matches of the conversation (`kortex ›`), as a chat shows it: what the agent
    asks to do, in its own words, and what it asks the user; while it works, a status
    row (how long it has been at it, `elapsed` seconds or None, and what it thinks or
    does), its last words, its steps so far in a word each and the way to the panel;
    then its answer. Every row but a question, a step that asks with its answers and
    the answer is one line, which KRunner gives a fixed height, so its window holds
    still while the agent works.

    A step that asks is a row that says what it would do (`risk`), the agent's words
    and the step itself, and its answers are rows of their own, to read and to pick
    with Enter, with what they cover in their own text (KRunner shows a subtext only on
    the selected row, cut): Allow this once, then Always (where it may be offered) or,
    with `handover`, Allow the rest of this task (not for a held step), then Don't.
    `rest`: the user allowed the rest of this request; `ran`: what ran on that yes.
    `stop`: the agent's work can be stopped, so the status row offers it. `cut`: an
    answer that reads as cut off read so twice; opencode may say idle a moment before
    it stamps the message complete, and until then it shows as working."""
    said, steps, error = reply_of(state["messages"])
    matches = []
    first = True
    for i, p in enumerate(state["permissions"]):
        if p["id"] == UNREADABLE["id"]:
            matches.append(match("stuck", "The agent waits for an answer kortex cannot show (an opencode bug)",
                                 "dialog-warning", 1.0, "Clears when opencode restarts"))
            continue
        label = risk(p)[0]
        at = 1.0 - i * 0.05
        text = f"<b>{html.escape(label, quote=False)}</b><br>" + asking_html(p, state["messages"])
        # all of it, never elided; Enter on it answers nothing, its answers are the rows below
        matches.append(match("permission" + SEP + p["id"], text, "dialog-warning", at, "Asks first", (), True,
                             styled=True))
        if not first:  # one question at a time has its answers as rows; the next has them once this is answered
            continue
        first = False
        for n, (kind, words, covers) in enumerate(choices(p, handover), 1):
            matches.append(match(kind + SEP + (p["id"] if kind in ANSWERS else "held"),
                                 words + (f"\n{covers}" if covers else ""), CHOICE_ICONS[kind], at - n * 0.01,
                                 "Enter" if kind in ANSWERS else "", (), bool(covers) or kind not in ANSWERS))
    questions = state.get("questions") or []
    if questions:
        q = questions[0]
        text = f"{NAME} asks: {q['question']}"
        if not q["options"]:
            text += "\nType your answer after " + f"{NAME} {VIEW_MARK}" + " and press Enter"
        matches.append(match("question" + SEP + q["id"], text, "dialog-question", 0.79,
                             "Pick an answer below, or type one", (), True))
        about = q.get("about") or []
        for i, label in enumerate(q["options"]):
            told = f"{label} · {about[i]}" if i < len(about) and about[i] else label
            matches.append(match(SEP.join(("option", q["id"], str(q["index"]), label)), told, "dialog-ok-apply",
                                 0.78 - i * 0.001, "Enter answers with this"))
    for name, why in sorted((state.get("failed") or {}).items()):
        # a service that did not start: the agent answers without it
        matches.append(match("info" + SEP + "service" + SEP + name, SERVICE_DOWN.format(
            title=service_title(name), name=name, why=f": {why}" if why else ""), "dialog-warning", 0.72,
            "A connected service", (), True))
    status, retry = state["status"]
    cutting = cut_off(state["messages"])
    if cutting and not cut and status == "idle":
        status = "busy"  # read as cut off once: it may be stamped complete a moment later
    working = status != "idle"
    actions = ["terminal"] + (["stop"] if stop else [])
    if error and error != "Aborted":
        stopped = why_stopped(state["messages"], error)
        matches.append(match("answer", stopped, "dialog-error", 0.7, "The agent stopped", ["terminal"], True))
        if needs_login(stopped):
            matches.append(match("login", LOGIN_ROW[0], "dialog-password", 0.69, LOGIN_ROW[1]))
    elif working and (state["permissions"] or questions):
        # holds still while a row asks, to be clicked
        matches.append(match("answer", "Waiting for your answer", ICON, 0.7, agent, actions))
    elif working:
        messages = state["messages"]
        queued = answered_meanwhile(messages) if not reply_parts(messages) else None
        if queued is not None:  # the answer before a follow-up, still on its way: its words and steps
            messages = queued
            said, steps, _error = reply_of(messages)
        took = f"{len(steps)} step{'s' if len(steps) > 1 else ''} so far" if steps else ""
        if status == "retry":
            line = "Retrying" + (f" · {seconds(elapsed)}" if elapsed is not None else "")
            line += f" · {retry_short(retry, provider_of(state['messages']))}" if retry else ""
        else:
            thinking, words = latest_of(messages)
            line = ("Thinking" if thinking else "Working") + (f" · {seconds(elapsed)}" if elapsed is not None else "")
            # its thoughts, or what it does; its words are the row below
            words = head(words) if thinking and words else doing(messages) or took
            if words:
                line += " · " + words
        matches.append(match("answer", line, ICON, 0.7, agent, actions))
        # the same rows while the provider is retried, so the palette holds still: the
        # provider's words are the row of the agent's then
        if status == "retry" and retry:
            matches.append(match("info" + SEP + "said", retry_words(retry, provider_of(state["messages"])),
                                 "dialog-messages", 0.69, "Your AI provider's words"))
        else:
            latest = last_sentence(said[-1]) if said else ""
            matches.append(match("info" + SEP + "said", latest or "Nothing said yet", "dialog-messages", 0.69,
                                 "The agent's words"))
        matches.append(match("info" + SEP + "done", done_so_far(messages), "view-list-details", 0.68,
                             "Its steps, each in a word"))
        if queued is not None:
            matches.append(match("info" + SEP + "next", NEXT_WAITS, "dialog-information", 0.675,
                                 head(asked_last(state["messages"]), 60)))
        if rest:
            n = len(ran)
            matches.append(match("ask-again", f"{ALLOW_REST}: on" + (f" · {n} step{'s' if n > 1 else ''} ran on it"
                                                                     if n else ""),
                                 "dialog-ok-apply", 0.67, "Enter takes it back: the next change asks again"))
        elif handover:
            matches.append(match("info" + SEP + "asks", "Every change asks", "dialog-information", 0.67,
                                 f"A question offers {ALLOW_REST}"))
        matches.append(match("steps", "Show every step", "view-right-new", 0.66, "Opens the panel beside your windows"))
    elif (last_user(state["messages"]) >= 0 and not replied(state["messages"], "")
          and (elapsed is None or elapsed >= NOT_TAKEN_AFTER)):
        # stored and never answered, the agent idle: what stopped it was said while kortex
        # did not listen (NOT_TAKEN). A conversation opened later showed its request alone,
        # or nothing. Enter asks the same again.
        request = asked_last(state["messages"])
        matches.append(match(("continue" + SEP + request) if request else "answer", NOT_TAKEN, "dialog-warning", 0.7,
                             (agent + " · " if agent else "") + ("Enter asks again" if request else "Ask again"), (),
                             True))
    elif (not said and not steps and replied(state["messages"], "") and not cutting and not error
          and thought_answer(state["messages"])):
        # its answer was in its thoughts: shown as the answer, said so, and a row to ask again
        shown = shorten("\n".join(answer_of(state["messages"])))
        matches.append(match("answer", rich(shown), ICON, 0.7, (agent + " · " if agent else "") + "Enter copies",
                             ["copy", "terminal"], True, styled=True))
        request = asked_last(state["messages"])
        if request:
            matches.append(match("continue" + SEP + request, "Ask again", ICON, 0.685, "Enter asks it again"))
    elif not said and not steps and replied(state["messages"], "") and not cutting and not error:
        # it thought, and stopped: Enter asks the same again
        request = asked_last(state["messages"])
        thought = last_thought(state["messages"])
        matches.append(match(("continue" + SEP + request) if request else "answer",
                             NO_ANSWER + (f"\n{thought}" if thought else ""), "dialog-warning", 0.7,
                             (agent + " · " if agent else "") + ("Enter asks again" if request else "Ask again"), (),
                             bool(thought)))
    elif said or steps or cutting or error:
        took = f" · {len(steps)} step{'s' if len(steps) > 1 else ''}" if steps else ""
        said = "\n".join(answer_of(state["messages"]))
        before = answered_meanwhile(state["messages"], ended=True)
        if before is not None:  # the answer to the request before, which ended after this one was sent
            said = "\n".join(answer_of(before)) + f"\n\n**To “{head(asked_last(state['messages']), 60)}”:**\n" + said
        shown = shorten(said)
        matches.append(match("answer", rich(shown), ICON, 0.7,
                             (agent + " · " if agent else "") + "Enter copies" + took, ["copy", "terminal"], True,
                             styled=True))
        if ran:  # what no row asked for: said, never left to the agent's own account of it
            matches.append(match("info" + SEP + "ran", f"Ran on {ALLOW_REST}, without a question of its own:\n"
                                 + "\n".join(shorten_end(" ".join(r.split()), 110) for r in ran),
                                 "dialog-information", 0.69, "", (), True))
        request = asked_last(state["messages"])
        if cutting and request:  # Enter asks the same again
            matches.append(match("continue" + SEP + request, "Ask again", ICON, 0.685, "Enter asks it again"))
        if shown != said:  # a row of its own: the row's icon for the panel says nothing of the rest
            matches.append(match("more", "Show the whole answer", "view-right-new", 0.68,
                                 "Enter opens the conversation in the panel beside your windows"))
        elif steps:
            matches.append(match("steps", "Show every step", "view-right-new", 0.66, "Opens the panel beside your windows"))
    return matches


# ---- what the window shows ---------------------------------------------------------------
#
# The window (kortex-window.py) draws; what it says is decided here, from the same
# functions as the palette's rows. It gets the conversation as plain data (`Kortex.talk`)
# and sends back what the user typed, or the id of what they pressed: a match id, as
# KRunner would.


def turns(messages):
    """The conversation cut at the user's requests: (the messages up to the end of a turn,
    the messages of the turn alone), one for each request."""
    starts = [i for i, m in enumerate(messages) if m["info"].get("role") == "user"] or [0]
    ends = starts[1:] + [len(messages)]
    return [(messages[:end], messages[start:end]) for start, end in zip(starts, ends, strict=True)]


def step_shown(part):
    """A step for the window: what it is in words, what it ran or was given, what came of
    it (`how`: "", "failed", "stopped", "denied" or "running") and the end of its output."""
    state = part.get("state") or {}
    given = state.get("input") or {}
    command = given.get("command")
    if isinstance(command, str) and command.strip():
        name, detail = step_name(command), command.strip()
    else:
        name = tool_words(part)
        detail = str(given.get("filePath") or given.get("path") or given.get("url") or ", ".join(given_words(given)))
    how = how_it_went(part).strip(" ()") or ("running" if state.get("status") in ("pending", "running") else "")
    if how == "failed" and "aborted" in str(state.get("error")):
        how = "stopped"  # by the user's Stop
    output = state.get("output") if how != "denied" else ""
    output = output.strip() if isinstance(output, str) else ""
    if len(output) > MAX_OUTPUT:
        output = "…" + output[-MAX_OUTPUT:]
    return {"name": name, "detail": detail, "how": how, "output": output}


def question_shown(part):
    """A question of the agent's that has its answers, as what was said: the question,
    then the user's answer. Empty for any other step, and where the answers are not kept."""
    state = part.get("state") or {}
    asked = (state.get("input") or {}).get("questions")
    answers = (state.get("metadata") or {}).get("answers")
    if part.get("tool") != "question" or not isinstance(asked, list) or not isinstance(answers, list):
        return []
    blocks = []
    for one, given in zip(asked, answers, strict=False):
        if isinstance(one, dict) and isinstance(given, list):
            blocks += [{"kind": "say", "text": str(one.get("question") or one.get("header") or "")},
                       {"kind": "you", "text": ", ".join(map(str, given)) or "No answer"}]
    return blocks


def turn_shown(turn, asking=()):
    """The blocks of one turn, in order: the user's words (`you`), what the agent said
    (`say`, Markdown) and its steps between two of its sentences together (`steps`).
    `asking`: the calls that wait for the user's answer, which their card shows."""
    blocks = []
    asked = asked_last(turn)
    if asked:
        blocks.append({"kind": "you", "text": asked})
    for part in reply_parts(turn):
        if part.get("synthetic") or part.get("ignored"):
            continue
        if part.get("type") == "text" and part.get("text", "").strip():
            blocks.append({"kind": "say", "text": part["text"].strip()})
        elif (part.get("type") == "tool" and not composing(part) and part.get("tool") not in NOT_A_STEP
              and part.get("callID") not in asking):
            if part.get("tool") in ("question", "clarify") and (part.get("state") or {}).get("status") in ("pending", "running"):
                continue  # the question has its card
            told = question_shown(part)
            if told:
                blocks += told
                continue
            if not blocks or blocks[-1]["kind"] != "steps":
                blocks.append({"kind": "steps", "steps": []})
            blocks[-1]["steps"].append(step_shown(part))
    return blocks


def note(text, tone="info", *actions):
    """A line of kortex's own in the conversation; its actions as (id, words)."""
    return {"kind": "note", "text": text, "tone": tone, "actions": [list(a) for a in actions]}


def turn_end(messages):
    """What kortex adds under a turn that ended, where the agent's words do not say how it
    ended: an error, a Deny, a Stop, an answer cut off or missing (as `answer_of` for the
    palette). `messages`: the conversation up to the turn's end."""
    error = reply_of(messages)[2]
    again = ("continue" + SEP + asked_last(messages), "Ask again")
    if error and error != "Aborted":
        why = why_stopped(messages, error)
        return [note(why, "error", *([("login", LOGIN_ROW[0])] if needs_login(why) else []), again)]
    if not replied(messages, ""):
        return []
    answer = answer_of(messages)
    if answer[0] in (DENIED, DENIED_AFTER):
        return [note(answer[0], "stopped")]
    if answer[0] == CUT_OFF:
        return [note("Cut off: the agent stopped before it finished.", "warning", again)]
    if answer == [NO_ANSWER]:
        return [note(NO_ANSWER, "warning", again)]
    if answer[-1] == THOUGHT_ONLY:
        return [{"kind": "say", "text": answer[0]}, note(THOUGHT_ONLY, "info", again)]
    if answer[-1] in (STOPPED, UNFINISHED):
        return [note(answer[-1], "stopped" if answer[-1] == STOPPED else "info")]
    return []


def past(blocks):
    """The end of a turn (`turn_end`) once another followed: how it ended, without what it
    offered or told the user to do."""
    return [dict(b, text=b["text"].removesuffix(" Say what to do instead."), actions=[]) if b["kind"] == "note" else b
            for b in blocks if b["text"] != UNFINISHED]


def asking_shown(p, messages, handover=False, more=0):
    """A step that asks, as the window's card: what it would do (`risk`), the step as it is
    written and the answers. The agent's own words stand above the card in the
    conversation. `more`: how many wait after this one."""
    if p["id"] == UNREADABLE["id"]:
        return note("The agent waits for an answer kortex cannot show (an opencode bug). It clears when opencode "
                    "restarts.", "warning")
    label, held = risk(p)
    kind = p.get("permission")
    told = asks(p)
    if kind == "external_directory" and (p.get("metadata") or {}).get("command"):
        told += f" ({', '.join(p.get('patterns') or [])})"
    what = asked_for(p, messages)
    return {"kind": "ask", "id": p["id"], "label": label, "held": held, "more": more,
            "told": "" if kind in ("bash", "edit", None) else told[:1].upper() + told[1:],
            "step": "" if what == "*" else what, "diff": kind == "edit", "note": service_note(p),
            "hint": "This kind of step asks every time." if handover and held else "",
            "choices": [{"id": k + SEP + p["id"], "kind": k, "text": words, "covers": covers}
                        for k, words, covers in choices(p, handover) if k in ANSWERS]}


# A connected service whose server did not start (the test round of 30 November 2026:
# Nextcloud's, "Connection closed", and the agent's answer advised a client patina does
# not install)
SERVICE_DOWN = ("{title} did not start, so the agent cannot use it{why}\nCheck your network, then connect it again "
                "with patina ai connect {name}.")
# The names of patina's presets (defaults/services.yaml there), as the welcome says them
SERVICE_TITLES = {"nextcloud": "Nextcloud", "github": "GitHub", "linear": "Linear", "notion": "Notion"}


def service_title(name):
    """A connected service's name as people write it: "Nextcloud" for `nextcloud`."""
    return SERVICE_TITLES.get(name.lower(), name[:1].upper() + name[1:])


def asked_last(messages):
    """The user's last request in the conversation, as they wrote it."""
    i = last_user(messages)
    if i < 0:
        return ""
    return " ".join(p.get("text", "") for p in messages[i].get("parts", [])
                    if p.get("type") == "text" and not p.get("synthetic")).strip()


def ending(messages, meanwhile=True):
    """How the agent's reply to the last request ended, for a notification: its summary
    and body. Its last words, not the steps it took: after a task they say how it went,
    and a plain answer is its last words anyway. Cut at a word's end. The answer to the
    request before comes first when it ended after this one was sent (`meanwhile`)."""
    before = answered_meanwhile(messages, ended=True) if meanwhile else None
    if before is not None:
        summary, body = ending(messages, False)
        return summary, head(ending(before, False)[1], MAX_NOTE // 2) + "\n" + body
    said, _steps, error = reply_of(messages)
    if error and error != "Aborted":
        return f"{NAME} stopped", why_stopped(messages, error)
    answer = answer_of(messages)
    if answer[0] == CUT_OFF:
        return f"{NAME} stopped", CUT_OFF
    end = answer[-1]
    if end == NO_ANSWER:
        return f"{NAME} stopped", NO_ANSWER + " Show opens the conversation, to ask again."
    if answer[0] in (DENIED, DENIED_AFTER):
        return f"{NAME} answered", head("\n".join(answer), MAX_NOTE)
    if end in (UNFINISHED, STOPPED, THOUGHT_ONLY):
        before = answer[-2] if len(answer) > 1 else ""
        body = (head(before, MAX_NOTE - len(end) - 1) + "\n" if before else "") + end
        return (f"{NAME} stopped" if end == STOPPED else f"{NAME} answered"), body
    return f"{NAME} answered", head(said[-1] if said else end, MAX_NOTE)


def ago(ms):
    minutes = int((time.time() - ms / 1000) // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} h ago"
    return f"{minutes // (24 * 60)} days ago"


def terminal_command(attach, terminal):
    """The terminal command that runs `attach`, the agent's own interface on a session.
    kitty's window takes kortex's app id, which names kortex's hidden application entry
    (kortex-panel.desktop), so the taskbar shows the panel as kortex, with its icon, and
    not among the terminal's other windows; another terminal keeps its own."""
    words = shlex.split(terminal) or ["konsole"]
    if Path(words[0]).name.startswith("kitty"):
        return words + ["--class", SERVICE] + attach  # kitty takes the program as it is
    return words + ["-e"] + attach


# ---- the runner ------------------------------------------------------------------------


def at_once(work, then):
    """Run `work` and hand `then` its result and error: how the tests run kortex's
    requests to the agent; main() runs them in a thread of their own."""
    try:
        result = work()
    except AgentError as e:
        then(None, e)
    else:
        then(result, None)


class Kortex:
    """What KRunner's calls do, without D-Bus: the D-Bus service in main() forwards to
    it, and the tests drive it directly. `agent` is the agent's server (Opencode or
    Hermes); `desktop` reopens KRunner with a query, copies, starts programs and
    notifies; `now` is a clock; `background(work, then)` runs requests to the agent.

    KRunner waits for nothing here: every request to the agent goes to `background`,
    and a match shows what the agent said last. A request still on its way, or an agent
    that starts (Hermes can take a minute), shows as a waiting row, and the tick shows
    KRunner again when there is news. Only `background`'s jobs call the agent, and only
    they set `session` while a request is sent, in the order they were made.

    The request the user made last is followed until the agent has replied (`asked_at`,
    `request`): the palette says how long it has been at it, and while KRunner is closed
    one notification says that the agent works on it, then what it answered."""

    def __init__(self, agent, desktop, now=time.monotonic, background=at_once, memory=None, always=None):
        self.agent = agent
        self.desktop = desktop
        self.now = now
        self.background = background
        self.session = None  # the conversation `kortex ›` shows
        self.settled_on = None  # the query KRunner shows on a finished answer, looked at once
        self.state = None  # (session, what the agent said of it last)
        self.sessions = None  # the recent conversations, as the agent listed them last
        self.down = False  # the last request found no server, or none that answered
        self.unreachable = ""  # why the agent did not answer the last request
        self.waiting = ""  # a request on its way to the agent
        self.jobs = 0  # requests in the background
        self.fetching = set()  # what is being fetched, once at a time
        self.shown = None  # the query of kortex's matches KRunner shows, or None
        self.heard = 0  # KRunner's calls so far; a refresh decided before the latest is dropped
        self.view_query = self.opening
        self.closing_at = None  # when a run closed KRunner that `reopen` reopens
        self.signature = None  # what KRunner was shown, to compare with what is known now
        self.notified = set()  # the permission requests and questions told of in a notification
        self.answers = {}  # the answers picked so far to a request of several questions, by its id
        self.replied = set()  # the permission requests answered here, which a fetch begun before may bring back
        self.put_off = False  # told once that the provider puts the request off
        self.retrying_since = None  # when the agent began to try its provider again
        self.cut_fetches = 0  # the fetches in a row that read the reply as cut off
        self.logged = set()  # and in the journal
        self.problem = ""  # why the last request to the agent failed
        self.problem_was = ""  # and what did not happen: "Not sent", "Not answered" …
        self.problem_at = None  # and when
        self.last_activity = now()
        self.request = ""  # the request followed until the agent has replied to it
        self.asked_at = None  # when it was made; None once the agent has replied
        self.told = 0  # the notification that follows it, once there is one
        self.followed = False  # KRunner showed the news of it once (logged once)
        self.panel_of = None  # the panel open last: (its process id, the session it shows)
        self.shows = {}  # the notifications whose Show opens a conversation: its session, or None for the current
        # Requests followed in a conversation left for another (a new request, one picked
        # from the list) while the agent worked on them: (request, asked_at) by session,
        # until the agent has replied; a notification says so then.
        self.earlier = {}
        self.earlier_asks = {}  # the steps that ask in those conversations: their session, by request id
        self.earlier_questions = {}  # and the agent's questions there: (session, question) by (id, index)
        # Since when a conversation waits for the user's answer, by session: a question
        # left unanswered kept kortex and its server from stopping, for good
        self.waits_since = {}
        self.sends, self.last_new = 0, 0  # the requests made so far; the last that began a conversation
        self.rest = None  # the conversation whose request the user allowed the rest of
        self.ran = []  # what ran on that yes, without a row of its own, for the answer to say
        self.asks = {}  # the notification that asks, by the step's request id or the question's (id, index)
        self.quiet_at = None  # when the agent's server said last that nothing of it works
        self.window = "closed"  # kortex's window: closed, hidden (minimised), open (behind others) or front
        self.said_yes = None  # the step the user typed a yes to, which allows nothing
        self.in_window = False  # what runs now was pressed in the window: nothing is to be opened for it
        self.told_window = None  # what the window was told last
        self.drawn = None  # (session, messages) the window drew last, shown on while newer ones are fetched
        self.recent = None  # the conversations the window lists
        self.clock = (None, 0)  # (asked_at, the same moment as the wall clock says it)
        self.busy_since = None  # since when the server kortex started runs and does not answer in time
        # The conversation shown last, kept across a restart of kortex: after one, `kortex ›`
        # showed nothing and the list's examples.
        self.memory = memory
        try:
            kept = memory.read_text().split() if memory else []
        except OSError:
            kept = []
        self.talked_at = None  # when the user or the agent said something last
        if len(kept) == 2 and kept[0] == agent.title:
            self.session = kept[1]
            self.talked_at = now() - max(0, time.time() - memory.stat().st_mtime)
        # The user's Always, kept by kortex and not by the agent ("kind rule" lines, as
        # "bash ls *"), across restarts in `always` (~/.config/kortex/always)
        self.always = always
        try:
            self.kept = {line.strip() for line in always.read_text().splitlines() if line.strip()} if always else set()
        except OSError:
            self.kept = set()

    @property
    def handover(self):
        """Allow the rest of this task is offered: the user turned it on, and the agent
        asks before every change. Hermes asks only before what it counts as dangerous,
        so each of its questions is answered by itself."""
        return self.agent.title != "Hermes" and handover_on()

    def remember(self):
        """Keep the conversation shown, for the next start of kortex."""
        if self.memory is None:
            return
        try:
            self.memory.parent.mkdir(parents=True, exist_ok=True)
            self.memory.write_text(f"{self.agent.title} {self.session}\n" if self.session else "")
        except OSError as e:
            log(f"the conversation is not kept for the next start: {e}")

    @property
    def marker(self):
        """The query that shows the current conversation: kortex's name and ›."""
        return f"{NAME} {VIEW_MARK}"

    @property
    def opening(self):
        """What kortex puts in KRunner's field to show the conversation: the marker and a
        space, so what is typed next is a follow-up as it stands. KRunner does not ask
        again for a space typed at the end, so a space of the user's there would be lost
        to the next refresh."""
        return self.marker + " "

    def parse(self, query):
        return parse(query, self.agent.title)

    @property
    def viewing(self):
        """KRunner shows the conversation right now."""
        return self.shown is not None and self.parse(self.shown)[0] == "view"

    def elapsed(self):
        """Seconds since the request followed was made, while the agent is at it and asks
        for nothing (a waiting Allow row must hold still to be clicked), else None."""
        state = self.current() or {}
        if self.asked_at is None or state.get("permissions") or state.get("questions"):
            return None
        return int(self.now() - self.asked_at)

    def work(self, job, then, key=None):
        """Run `job`, requests to the agent, in the background; `then(result, error)` gets
        what it brought. A job with a key runs once at a time."""
        if key in self.fetching:
            return
        if key:
            self.fetching.add(key)
        self.jobs += 1

        def done(result, error):
            self.jobs -= 1
            self.fetching.discard(key)
            if error:
                log(error)
            then(result, error)
            self.tell_window()

        self.background(job, done)

    def failed(self, _result, error, what="Not sent"):
        """A request to the agent failed: the conversation shows why, with `what` did
        not happen. A request not sent stays until the next is; anything else (an
        answer to a row, Stop, the panel) until the conversation is fetched again."""
        if error:
            self.problem, self.problem_was, self.problem_at = str(error), what, self.now()

    def failing(self, what):
        """A `then` for work whose failure says `what` did not happen."""
        return lambda result, error: self.failed(result, error, what)

    def config(self, menu=False):
        # Each program that searches asks for this once. Both send every query, so any
        # search can go to the agent; KRunner from one letter, so kortex hears the first
        # one typed over the conversation and no refresh puts the conversation back.
        return {"MinLetterCount": MIN_SEARCH if menu else 1}

    def match(self, query, menu=False):
        kind, text = self.parse(query)
        if not menu:
            self.heard += 1
        if kind is None:
            if not menu:
                self.shown = None  # another search: nothing of kortex's to keep current
            return self.anything(query)
        self.last_activity = self.now()
        if menu:
            if kind == "ask":
                return self.ask_matches(text)
            return self.list_matches(menu) if kind == "list" else self.menu_view_matches(text)
        if JOINER in query and not self.followed and self.asked_at is not None:
            self.followed = True
            log("KRunner asked again: the palette follows the conversation")
        self.shown = query.strip() if kind != "ask" else None
        if kind == "ask":
            matches = self.ask_matches(text)
        elif kind == "list":
            matches = self.list_matches()
        else:
            self.view_query = self.shown if text else self.opening
            matches = self.view_matches(text)
        self.signature = self.seen()
        return matches

    def ask_matches(self, text):
        if not text:
            return [self.hint()]
        matches = [match("ask" + SEP + text, text, ICON, 1.0, f"Ask {NAME} · Enter")]
        if self.session:
            matches.append(match("continue" + SEP + text, text, ICON, 0.9, "This conversation"))
        return matches

    def list_matches(self, menu=False):
        def listed(found, error):
            self.unreachable = str(error) if error else ""
            if found is not None:
                self.sessions = found

        self.work(lambda: self.agent.sessions(5), listed, "sessions")
        if self.unreachable:
            return [self.unreachable_match()]
        matches = [self.hint()]
        if self.sessions is None and not menu:  # the start menu does not show it again
            matches.append(match("waiting", "Loading your conversations…", ICON, 0.9,
                                 "" if self.agent.url and not self.agent.stopped() else "The agent starts for it"))
        for i, s in enumerate(self.sessions or []):
            matches.append(match(
                "session" + SEP + s["id"], s.get("title") or "Conversation", "view-history", 0.8 - i * 0.1,
                "Continue · " + ago(s.get("time", {}).get("updated", 0))))
        if not menu:
            # nothing asked yet: what a request looks like. Not while the list is from
            # before this conversation, which the fetch just begun brings, nor before
            # the agent listed none.
            if self.sessions == [] and not self.session:
                for i, example in enumerate(EXAMPLES):
                    matches.append(match("try" + SEP + example, f"Try: {example}", ICON, 0.3 - i * 0.01,
                                         "Enter puts it in the field"))
            if self.agent.title != "Hermes":
                on = handover_on()
                matches.append(match("handover", f"{ALLOW_REST}: {'on' if on else 'off'}",
                                     "dialog-ok-apply" if on else "dialog-information", 0.2,
                                     "Enter turns it off: every change asks again" if on else
                                     "Enter turns it on: one yes covers the rest of a request · "
                                     + STILL_ASKS[:1].lower() + STILL_ASKS[1:]))
        return matches

    def hint(self):
        # The one place outside the conversation that names the agent behind kortex.
        return match("hint", f"Ask {NAME}: type your request", ICON, 1.0, f"{self.agent.title} answers",
                     ["instructions"])

    def waiting_match(self):
        """The row while a request is on its way, worded as the row that follows it once
        the agent has it, its seconds counted from the start; or while the conversation
        is fetched."""
        if self.asked_at is None or not self.waiting:
            return match("waiting", "Loading the conversation…", ICON, 0.9, "")
        starts = not self.agent.url or self.agent.stopped()
        return match("waiting", f"Working · {seconds(self.now() - self.asked_at)}", ICON, 0.9,
                     "The agent starts first" if starts else self.agent.title)

    def unreachable_match(self):
        busy = " is busy: " in self.unreachable
        return match("problem", "The agent is busy" if busy else "The agent is not reachable", "dialog-error", 1.0,
                     self.unreachable)

    def anything(self, query):
        """Any search, offered to the agent ("Ask kortex: …" reads as something to
        press): below what Plasma finds, or first when it reads as a question or a
        request, with a conversation to continue then too."""
        text = query.replace(JOINER, "").strip()
        if len(text) < MIN_SEARCH:
            return []
        if not asking(text):
            return [match("ask" + SEP + text, f"Ask {NAME}: {text}", ICON, 0.1,
                          "Search, ask, fix", category=CATEGORY_LOWEST)]
        matches = [match("ask" + SEP + text, f"Ask {NAME}: {text}", ICON, 1.0,
                         "New conversation · Enter")]
        if self.session:
            matches.append(match("continue" + SEP + text, f"Continue with {NAME}: {text}", ICON, 0.9,
                                 "This conversation"))
        return matches

    def menu_view_matches(self, followup):
        """The conversation (`kortex ›`) in the start menu, which shows neither the
        answer nor its actions: the conversation opens in KRunner instead."""
        matches = []
        if followup:
            matches.append(match("continue" + SEP + followup, followup, ICON, 1.0, "Continue the conversation · Enter"))
        if self.session:
            matches.append(match("show", "The current conversation", ICON, 0.9, "Opens in the command palette · Enter"))
        return matches or [self.hint()]

    def view_matches(self, followup):
        matches = []
        asked = (self.current() or {}).get("questions") or []
        if followup and asked:
            # What is typed while the agent asks is the answer to it, not a new request.
            q = asked[0]
            matches.append(match(SEP.join(("option", q["id"], str(q["index"]), followup)), followup, ICON, 1.0,
                                 "Your answer · Enter"))
        elif followup:
            waits = next((p for p in (self.current() or {}).get("permissions", []) if p["id"] != UNREADABLE["id"]), None)
            if followup.lower() == "go" and waits and self.handover and not risk(waits)[1]:
                # the word for it, for hands on the keyboard
                matches.append(match("rest" + SEP + waits["id"], f"{ALLOW_REST}\n{STILL_ASKS}", "dialog-ok-apply", 1.0,
                                     "Enter", (), True))
            elif followup.lower() == "ask" and self.rest == self.session:
                matches.append(match("ask-again", f"Take back {ALLOW_REST}", "dialog-information", 1.0,
                                     "Enter: the next change asks again"))
            matches.append(match("continue" + SEP + followup, followup, ICON, 0.999, "Continue · Enter"))
        if self.problem:
            again = self.request if self.problem_was == "Not sent" else ""  # Enter sends it again
            matches.append(match("problem" + (SEP + again if again else ""), self.problem, "dialog-error", 0.95,
                                 self.problem_was + (" · Enter asks again" if again else ""), (), True))
            if needs_login(self.problem):
                matches.append(match("login", LOGIN_ROW[0], "dialog-password", 0.94, LOGIN_ROW[1]))
                # Without a working agent, patina's welcome still sets up what a first day
                # asks for (the test round of 17 December 2026).
                if self.desktop.patina():
                    matches.append(match("welcome", WELCOME_ROW[0], "system-help", 0.935, WELCOME_ROW[1]))
        matches += self.earlier_waiting()
        if self.waiting:
            return matches + [self.waiting_match()]
        if not self.session:
            return matches or [self.hint()]
        self.refresh()
        if self.unreachable:
            return matches + [self.unreachable_match()]
        if self.busy_since is not None:
            matches.append(match("waiting", "The agent is busy, your request waits", ICON, 0.97,
                                 f"{self.agent.title} is slow to answer; kortex asks again"))
        state = self.current()
        if not state:
            return matches + [self.waiting_match()]
        rows = view(state, self.elapsed(), self.agent.title, hasattr(self.agent, "abort"),
                    self.handover, self.rest == self.session, self.ran, self.cut_fetches >= 2)
        if not rows and not matches and self.asked_at is not None:
            # the agent has the request and has not said yet that it works on it: no
            # rows would empty the palette for that moment
            rows = [match("waiting", f"Working · {seconds(self.now() - self.asked_at)}", ICON, 0.9, self.agent.title)]
        return matches + rows

    def current(self):
        """What the agent said last of the conversation `kortex ›` shows, or None."""
        if self.state and self.state[0] == self.session:
            return self.state[1]
        return None

    def seen(self):
        """What KRunner's matches are made of, to compare with what it was shown."""
        if self.shown is None:
            return None
        if self.parse(self.shown)[0] == "list":
            return repr((self.sessions, self.unreachable))
        return repr((self.session, self.current(), self.problem, self.waiting, self.unreachable, self.elapsed(),
                     self.busy_since is not None,
                     self.rest, len(self.ran), self.handover, len(self.earlier_asks), len(self.earlier_questions)))

    def refresh(self, start=True):
        """Ask the agent for the conversation in the background; the tick shows what
        changed. A stopped server starts again for KRunner's request (`start`), not for
        the tick's."""
        session = self.session
        if not session:
            return

        def fetch():
            if not start and (not self.agent.url or self.agent.stopped()):
                return None
            self.agent.add_services()
            return {
                "failed": self.agent.failed_services() if hasattr(self.agent, "failed_services") else {},
                "messages": self.agent.messages(session),
                "status": self.agent.status(session),
                "permissions": self.agent.permissions(session),
                "questions": self.unanswered(self.agent.questions(session)),
            }

        def fetched(state, error):
            if isinstance(error, Busy):
                self.busy_since = self.busy_since or self.now()
                if self.now() - self.busy_since < BUSY_WAIT:
                    return  # what is shown stays, said to wait; the next tick asks again
            else:
                self.busy_since = None
            if error is not None and http_status(error) == 404 and session == self.session and not self.waiting:
                # a conversation the agent no longer has (kept from before a restart)
                log("the agent has no such conversation; showing none")
                self.session, self.state, self.unreachable = None, None, ""
                self.remember()
                return
            self.down = error is not None or state is None
            self.unreachable = str(error) if error else ""
            if state is not None:
                self.cut_fetches = self.cut_fetches + 1 if cut_off(state["messages"]) else 0
                # A fetch that began before an Allow brings the request back once more: it
                # was answered, and would show again, or be told of in a notification.
                state["permissions"] = [p for p in state["permissions"] if p["id"] not in self.replied]
                self.state = (session, state)
                self.run_always(state)
                self.note_waits(session, state)
                if self.rest == session:
                    self.run_rest(state)
                if (self.problem and self.problem_was not in ("Not sent", "No answer")
                        and self.now() - self.problem_at >= SHOW_PROBLEM):
                    # the agent answers again: an answer or a Stop may go again
                    self.problem = self.problem_was = ""
            elif self.asked_at is not None and not self.waiting and self.agent.stopped():
                # The agent's server exited while it worked on the request: nothing more
                # comes, and "working" would stand until kortex stops.
                self.state = None
                self.unreachable = f"{self.agent.title} stopped while it worked; ask again"
                self.finish(f"{NAME} stopped", self.unreachable)

        self.work(fetch, fetched, "state")

    def keep_always(self, p):
        """The user's Always on a step: its shape kept by kortex, for every conversation."""
        kind, rules = always_rules(p)
        new = {f"{kind} {rule}" for rule in rules} - self.kept
        if not new:
            return
        self.kept |= new
        log(f"always allowed from now on: {', '.join(sorted(new))}")
        if self.always is None:
            return
        try:
            self.always.parent.mkdir(parents=True, exist_ok=True)
            self.always.write_text("".join(f"{line}\n" for line in sorted(self.kept)))
        except OSError as e:
            log(f"the Always is kept until kortex stops: {e}")

    def run_always(self, state):
        """Answer once each step the user's Always covers (`always_covers`), without a row."""
        for p in list(state["permissions"]):
            if p["id"] != UNREADABLE["id"] and always_covers(self.kept, p):
                log(f"allowed on the user's Always: {' '.join(asked_for(p).split())[:120]}")
                self.reply(state, p["id"], "allow-once")

    def run_rest(self, state):
        """The user allowed the rest of this request: a step that asks and is not held
        (`risk`) is allowed once, without a row; the answer says what ran so."""
        for p in list(state["permissions"]):
            if p["id"] == UNREADABLE["id"] or risk(p)[1]:
                continue  # it asks, as ever
            what = ran_line(p, state["messages"])
            log(f"allowed on the user's yes for the rest: {' '.join(what.split())[:120]}")
            self.ran.append(what)
            self.reply(state, p["id"], "allow-once")

    def settle(self, state, request):
        """Take a step that has its answer from what is shown and told of."""
        self.replied.add(request)
        self.waits_since.clear()  # an answer: things move again, and are waited for anew
        if state:  # answered: KRunner shows it again without it
            state["permissions"] = [p for p in state["permissions"] if p["id"] != request]
        if request in self.asks:  # the notification that asked for it has its answer
            self.desktop.dismiss(self.asks.pop(request))

    def reply(self, state, request, action):
        """Answer a step that asks."""
        self.settle(state, request)

        def answered(_result, error):
            if error:  # not answered: the row comes back with the next fetch, to answer again
                self.replied.discard(request)
            self.failed(None, error, "Not answered")

        self.work(lambda: self.agent.reply(request, REPLIES[action]), answered)

    def answer_step(self, request, action):
        """The user's answer to a step that asks: allow-once, allow-always (only where
        it is offered), deny, or rest: this once and, of this request, every later step
        that is not held."""
        state = self.current()
        asked = next((p for p in (state or {}).get("permissions", []) if p["id"] == request), None)
        if action == "allow-always" and asked and not always_offered(asked):
            return  # not offered for this row; nothing is answered
        if action == "allow-always" and asked:
            self.keep_always(asked)
        if action == "rest":
            if not asked or not self.handover or risk(asked)[1]:
                return  # not offered for this row either
            self.rest = self.session
            log("the user allowed the rest of this request")
            action = "allow-once"
        elif action == "deny":
            self.rest = None  # a no takes the rest back as well
        if action in REPLIES:
            self.reply(state, request, action)

    def deny_first(self, session, request):
        """In the background, before a request that takes a step's place: say no to the
        step, and wait until the agent ended its turn. opencode leaves a request that
        reaches it before that unanswered."""
        self.agent.reply(request, REPLIES["deny"])
        for _ in range(50):
            if self.agent.status(session)[0] == "idle":
                return
            time.sleep(0.1)

    def pick(self, request, index, label, asked=None):
        """The user's answer to a question of the agent's: sent once every question of
        its request has one; the notification that asked it goes. `asked`: the question,
        when it is of a conversation left (`earlier_questions`)."""
        state = self.current()
        if asked is None:
            asked = [q for q in (state or {}).get("questions", []) if q["id"] == request]
        self.earlier_questions.pop((request, index), None)
        self.waits_since.clear()  # an answer: things move again, and are waited for anew
        if asked:
            picked = self.answers.setdefault(request, {})
            picked[index] = [label]
            if state:
                state["questions"] = self.unanswered(state["questions"])
            if len(picked) >= asked[0]["of"]:  # every question of the request has its answer
                answers = [picked[i] for i in sorted(picked)]
                del self.answers[request]
                self.work(lambda: self.agent.answer(request, answers), self.failing("Not answered"))
        if (request, index) in self.asks:
            self.desktop.dismiss(self.asks.pop((request, index)))

    def unanswered(self, questions):
        """The questions still to answer: without those of a request of several whose
        answer was picked already and waits for the others."""
        return [q for q in questions if q["index"] not in self.answers.get(q["id"], {})]

    def run(self, match_id, action, menu=False, instead=None):
        """What Enter on a match does. `instead`: the step that asks whose place a
        request takes."""
        kind, _, arg = match_id.partition(SEP)
        self.last_activity = self.now()
        if kind in ("ask", "continue"):
            if kind == "ask" and self.asked_at is not None and self.session and not self.waiting:
                # a new conversation: the request of this one is followed on in the background
                self.earlier[self.session] = (self.request, self.asked_at)
            # where a follow-up goes, whatever is opened before it is sent; None while a
            # request before it may still begin that conversation
            into = self.session if kind == "continue" and not self.waiting else None
            self.problem = ""
            self.waiting = arg
            self.rest, self.ran = None, []  # a yes for the rest was for the request before
            self.request, self.asked_at, self.told, self.followed = arg, self.now(), 0, False
            self.talked_at = self.now()
            self.put_off, self.retrying_since = False, None
            self.sends += 1
            mine, at = self.sends, self.asked_at
            if kind == "ask":
                self.last_new = mine
            log(f"asking {self.agent.title}" + (" in the conversation" if kind == "continue" else ""))

            def send():
                # A model whose provider has no key: said now, and the request not sent
                # (opencode took it and said why only on its event stream).
                reason = until_free(self.agent.not_ready) if hasattr(self.agent, "not_ready") else None
                if reason:
                    raise NotReady(reason)
                session = into
                if not session:
                    if kind == "ask" or not self.session:
                        self.session = self.agent.new_session(head(arg, 60))
                    session = self.session
                if instead:
                    self.deny_first(session, instead)
                try:
                    until_free(self.agent.add_services)
                except Busy as e:
                    log(f"a connected service may be missing from this request: {e}")
                self.agent.ask(session, arg)
                return session

            def sent(session, error):
                if error:  # the step was not answered: it asks again
                    self.replied.discard(instead)
                if mine != self.sends:
                    # Another request was made before this one reached the agent: once it
                    # has a conversation that a later request left, it is followed there
                    # (`earlier`), as one left after it was sent is; it was lost.
                    if not error and session and self.last_new > mine:
                        self.earlier[session] = (arg, at)
                    return
                self.waiting = ""
                if not error and session != self.session:
                    self.earlier[session] = (arg, at)  # another conversation was opened meanwhile
                    return
                if not error:
                    self.request, self.asked_at = arg, at  # which a switch meanwhile forgot
                    # What is known of the conversation is from before this request: a
                    # follow-up that repeats the last request would read as replied to.
                    self.state = None
                    self.remember()
                self.failed(None, error)
                if error:
                    self.finish(f"{NAME} cannot answer yet" if isinstance(error, NotReady)
                                else f"{NAME} did not get the request", str(error))

            self.reopen(self.opening, menu)
            self.work(send, sent)
        elif kind == "session":
            self.switch(arg)
            self.reopen(self.opening, menu)
        elif kind == "show":
            self.reopen(self.opening, menu)
        elif kind in ANSWERS or kind == "permission":
            # a row that answers, or a caller that runs the asking row with an answer (kx, a test)
            self.answer_step(arg, ANSWERS.get(kind, action))
            self.reopen(self.opening if kind == "rest" else self.view_query, menu)
        elif kind == "ask-again":
            self.rest = None
            self.reopen(self.opening, menu)
        elif kind == "info":
            self.reopen(self.view_query, menu)  # it says something; Enter leaves the conversation open
        elif kind == "try":
            self.reopen(f"{TRIGGER} {arg}", menu)
        elif kind == "handover":
            set_handover(not handover_on())
            self.reopen(TRIGGER, menu)
        elif kind == "option":
            request, index, label = arg.split(SEP, 2)
            self.pick(request, int(index), label)
            self.reopen(self.opening, menu)
        elif kind == "question":
            self.reopen(self.view_query, menu)  # the question itself: its answers are the rows below
        elif kind in ("more", "steps"):
            self.panel()
        elif kind == "login":
            self.login()
        elif kind == "welcome":
            self.last_activity = self.now()
            self.desktop.launch([self.desktop.patina(), "welcome", "--window"], {})
        elif kind == "hint" and action == "instructions":
            self.instructions()
        elif kind in ("hint", "waiting"):
            # it says something; Enter leaves the palette on what it showed
            self.reopen(self.view_query if self.viewing else TRIGGER + " ", menu)
        elif kind == "problem":
            if arg:  # a request that was not sent goes again
                self.run(("continue" if self.session else "ask") + SEP + arg, "", menu)
            else:  # the agent was not reached: Enter asks it again
                self.unreachable = ""
                self.reopen(self.view_query if self.viewing else TRIGGER + " ", menu)
        elif kind == "answer" and action == "stop" and self.session:
            session = self.session
            self.work(lambda: self.agent.abort(session), self.failing("Not stopped"))
            self.reopen(self.view_query, menu)
        elif kind == "answer" and self.session:
            state = self.current()
            if action == "terminal":
                self.panel()
            elif state and state["status"][0] != "idle" and not reply_of(state["messages"])[2]:
                # the row that says how long: there is no answer to copy yet, and Enter
                # on it emptied the clipboard
                self.reopen(self.view_query, menu)
            else:
                session = self.session
                def read(messages, error):
                    if messages is not None:
                        said, steps, stopped = reply_of(messages)
                        self.desktop.copy("\n".join(said) or stopped or thought_answer(messages) or "\n".join(steps))
                    self.failed(None, error, "Not copied")

                self.work(lambda: self.agent.messages(session), read)

    # ---- the window ----

    @property
    def closed(self):
        """Nothing of the conversation is open: neither KRunner on it nor the window."""
        return self.shown is None and self.window in ("closed", "hidden")

    @property
    def unseen(self):
        """The user does not look at the conversation: the palette does not show it, and
        the window is closed, minimised or behind others."""
        return self.shown is None and self.window != "front"

    def present(self):
        """Show the conversation: in the window, or in KRunner where there is none."""
        if self.desktop.windowed():
            self.desktop.open_window()
        else:
            self.desktop.query(self.opening)

    def window_is(self, state):
        """The window says how it stands (`self.window`), when it opens and at each change."""
        came = state == "front" and self.window != "front"
        self.window = state
        self.last_activity = self.now()
        if state in ("closed", "hidden"):  # what asked before the user's eyes, and has no answer, asks in a notification
            self.notified &= self.asks.keys()
        if state == "closed":
            self.told_window = None
            return
        if came:
            self.refresh()  # what the panel, or a kortex before this one, did meanwhile
        self.tell_window()

    def say(self, text):
        """What the user typed in the window: the answer to what the agent asks, what to do
        in place of a step that asks (a no to it, then the request), a follow-up, or the
        first request of a conversation."""
        text = text.strip()
        if not text:
            return
        state = self.current() or {}
        asked = state.get("questions") or []
        step = next((p["id"] for p in state.get("permissions", []) if p["id"] != UNREADABLE["id"]), None)
        word = text.lower().rstrip(".!")
        if step and not self.waiting and word in YES_WORDS:
            self.said_yes = step  # words allow nothing; the card says what does
            self.tell_window()
        elif step and not self.waiting and word in NO_WORDS:
            self.press("deny" + SEP + step)
        elif step and not self.waiting:
            self.settle(state, step)
            self.press("continue" + SEP + text, instead=step)
        elif word in ("stop", "stopp") and state and state["status"][0] != "idle":
            self.stop()
        elif asked and not self.waiting:
            self.press(SEP.join(("option", asked[0]["id"], str(asked[0]["index"]), text)))
        else:
            self.press(("continue" if self.session else "ask") + SEP + text)

    def press(self, match_id, action="", instead=None):
        """Something pressed in the window, by its match id: what Enter on that row does in
        the palette, with nothing opened after it, since the window is."""
        self.in_window = True
        try:
            self.run(match_id, action, instead=instead)
        finally:
            self.in_window = False
        if match_id.startswith("session" + SEP):
            self.problem = ""  # it was the other conversation's
        if match_id == "problem" or match_id.startswith("session" + SEP):
            self.refresh()  # as KRunner's next question does; it starts a stopped server too
        self.tell_window()

    def stop(self):
        """The window's Stop."""
        if self.session:
            session = self.session
            self.last_activity = self.now()
            self.work(lambda: self.agent.abort(session), self.failing("Not stopped"))

    def fresh(self):
        """A new, empty conversation; what this one has under way goes on, and a
        notification follows it. Not while a request is on its way: the conversation it
        begins would take the new one's place."""
        if not self.waiting:
            self.problem = self.unreachable = ""
            self.busy_since = None
            self.switch(None)
            self.tell_window()

    def list_recent(self):
        """The conversations for the window's list, which shows them once they are here."""
        def listed(found, error):
            self.unreachable = str(error) if error else ""
            if found is not None:
                self.recent = found

        self.last_activity = self.now()
        self.work(lambda: self.agent.sessions(RECENT), listed, "recent")

    def tell_window(self):
        """Hand the window the conversation when what it shows changed."""
        if self.window == "closed":
            return
        talk = self.talk()
        if talk != self.told_window:
            self.told_window = talk
            self.desktop.tell_window(talk)

    def talk(self):
        """The conversation as the window shows it: its title, its blocks in order (what
        the user and the agent said, the steps, kortex's notes, a step or a question that
        asks) and, last, what the agent does now (`live`), or None."""
        state = self.current()
        if state:
            self.drawn = (self.session, state["messages"])
        begins = bool(self.waiting) and self.last_new == self.sends  # this request begins a conversation
        messages = self.drawn[1] if self.drawn and self.drawn[0] == self.session and not begins else []
        asking = bool(state and not self.waiting and (state["permissions"] or state.get("questions")))
        # what the user asked and the agent does not show yet: on its way, or not sent
        asked = self.waiting or (self.request if self.asked_at is not None or self.problem_was == "Not sent"
                                 and self.problem else "")
        pending = asked if asked and (self.waiting or not state or asked_last(messages) != asked.strip()) else ""
        working = bool(asked and not self.problem) or bool(state and state["status"][0] != "idle") or asking
        cutting = bool(state) and cut_off(messages) and self.cut_fetches < 2
        blocks, cut = [], turns(messages) if messages else []
        waits = {(p.get("tool") or {}).get("callID") for p in state["permissions"]} - {None} if asking else ()
        # The last request came while the agent answered the one before, and still does
        queued = bool(state and state["status"][0] != "idle" and len(cut) + bool(pending) > 1 and (
            pending or answered_meanwhile(messages) and not answered_meanwhile(messages, ended=True)))
        for i, (until, turn) in enumerate(cut):
            blocks += turn_shown(turn, waits)
            if queued and i == len(cut) - 1 - (not pending):
                continue  # not ended
            if i < len(cut) - 1 or not (working or cutting):
                blocks += turn_end(until) if i == len(cut) - 1 else past(turn_end(until))
        if (state and not working and not pending and messages and not replied(messages, "")
                and not reply_of(messages)[2]):
            blocks.append(note(NOT_TAKEN, "warning", ("continue" + SEP + asked_last(messages), "Ask again")))
        if pending:
            blocks.append({"kind": "you", "text": pending})
        if queued and blocks[-1]["kind"] == "you":
            blocks[-1] = dict(blocks[-1], waits="Waits until this answer ends")
        if self.ran and not working:  # what no card asked for: said, never left to the agent's own account
            blocks.append(note(f"Ran on {ALLOW_REST}, without a question of its own:\n" + "\n".join(
                shorten_end(" ".join(line.split()), 200) for line in self.ran)))
        blocks += self.notes(state)
        if asking:
            blocks += self.asking_blocks(state)
        empty = not blocks and not self.session
        others = self.earlier_waiting()
        if others:
            more = f" · {len(others) - 1} more" if len(others) > 1 else ""
            blocks.append(note(others[0][1] + more, "warning", (others[0][0], "Show it")))
        return {"session": self.session or "", "title": head(" ".join((asked_last(cut[0][1]) if cut else pending).split()), 80),
                "agent": " · ".join(w for w in (self.agent.title, provider_label(provider_of(messages))) if w),
                "blocks": blocks, "live": None if asking else self.live(state, messages, working or cutting),
                "loading": bool(self.session and not state and not blocks and not self.unreachable),
                "examples": list(EXAMPLES) if empty else [], "sending": bool(self.waiting),
                "rest": self.rest is not None and self.rest == self.session,
                "handover": handover_on() if self.agent.title != "Hermes" else None,
                "recent": None if self.recent is None else [
                    {"id": s["id"], "title": s.get("title") or "Conversation",
                     "at": s.get("time", {}).get("updated", 0), "working": s["id"] in self.earlier}
                    for s in self.recent]}

    def notes(self, state):
        """What kortex says itself at the conversation's end: what went wrong, a service that
        did not start."""
        found = []
        for name, why in sorted(((state or {}).get("failed") or {}).items()):
            found.append(note(SERVICE_DOWN.format(title=service_title(name), name=name, why=f": {why}" if why else ""),
                              "warning"))
        if self.problem:
            again = self.request if self.problem_was == "Not sent" else ""
            offered = [("problem" + SEP + again, "Ask again")] if again else []
            if needs_login(self.problem):
                offered.insert(0, ("login", LOGIN_ROW[0]))
                if self.desktop.patina():
                    offered.append(("welcome", WELCOME_ROW[0]))
            found.append(note(f"{self.problem_was}: {self.problem}", "error", *offered))
        elif self.unreachable:
            found.append(note(self.unreachable, "error", ("problem", "Try again")))
        return found

    def asking_blocks(self, state):
        """The step that asks first, or else the agent's question, as a card."""
        if state["permissions"]:
            p = state["permissions"][0]
            card = asking_shown(p, state["messages"], self.handover, len(state["permissions"]) - 1)
            return [dict(card, hint=f"To allow it, press {ALLOW_ONCE}.") if p["id"] == self.said_yes else card]
        q = state["questions"][0]
        about = q.get("about") or []
        return [{"kind": "question", "id": f"{q['id']} {q['index']}", "text": q["question"], "choices": [
            {"id": SEP.join(("option", q["id"], str(q["index"]), label)), "text": label,
             "covers": about[i] if i < len(about) else ""} for i, label in enumerate(q["options"])]}]

    def live(self, state, messages, working):
        """What the agent does now, as {line, since, stop}: `since` is the wall clock's time
        the request was made, so the window counts the seconds itself; None when it rests."""
        if not working:
            return None
        if self.clock[0] != self.asked_at:
            self.clock = (self.asked_at, 0 if self.asked_at is None else int(time.time() - (self.now() - self.asked_at)))
        stop = bool(self.session and not self.waiting and hasattr(self.agent, "abort"))
        status, retry = state["status"] if state else ("busy", "")
        if self.waiting and (not self.agent.url or self.agent.stopped()):
            line = f"Starting {self.agent.title}"
        elif self.busy_since is not None:
            line = f"{self.agent.title} is slow to answer; your request waits"
        elif status == "retry" and retry:
            line = retry_words(retry, provider_of(messages))
        else:
            now = messages if state and not self.waiting else []
            thinking, words = latest_of(now)
            line = "Thinking" + (f" · {words}" if words else "") if thinking else (doing(now) or "working")
            line = line[:1].upper() + line[1:]
        return {"line": line, "since": self.clock[1], "stop": stop}

    def login(self):
        """Log in to the agent's provider, the row under an error that says it has no key:
        `patina ai login` in a terminal, which also picks another provider, else the
        agent's own login. Enter on the error then asks again."""
        self.last_activity = self.now()
        patina = self.desktop.patina()
        try:
            command = [patina, "ai", "login"] if patina else self.agent.login_command()
        except (AgentError, AttributeError) as e:
            self.failed(None, e, "Not opened")
            return
        self.desktop.launch(terminal_command(command, self.desktop.terminal()), {})

    def instructions(self):
        """Edit the agent's instructions, the hint row's action. With patina, `patina ai
        prompt` in a terminal: the user's own instructions in addition to patina's, handed
        to either agent, which follows them from the next request. Without it, the agent's
        own file of the user's instructions in the desktop's editor."""
        self.last_activity = self.now()
        patina = self.desktop.patina()
        if patina:
            self.desktop.launch(terminal_command([patina, "ai", "prompt"], self.desktop.terminal()), {})
        else:
            self.desktop.edit(self.agent.instructions_file())

    def panel(self):
        """Show what the agent does: its own interface on the conversation, in a terminal
        docked to the screen's right edge, so the user works on beside it; the agent's
        interface alone when there is no conversation (Meta+Shift+A)."""
        self.last_activity = self.now()
        session = self.session
        if self.panel_of and self.desktop.alive(self.panel_of[0]):
            if self.panel_of[1] == session:  # open on this conversation: docked and brought to the front
                self.desktop.dock(self.panel_of[0])
                return
            self.desktop.close(self.panel_of[0])  # on another: one panel, on this one

        def opened(found, error):
            if found:
                attach, env = found
                pid = self.desktop.launch(terminal_command(attach, self.desktop.terminal()), env)
                self.panel_of = (pid, session)
                self.desktop.dock(pid)
            self.failed(None, error, "The panel did not open")
            if error and self.unseen:  # Meta+Shift+A with the palette closed: nothing else would say so
                self.notify(f"{NAME}: the panel did not open", str(error))

        self.work(lambda: self.agent.attach(session), opened, "panel")  # a second press while it starts adds none

    def reopen(self, query, menu=False):
        """After a run, which closes KRunner, or the start menu (`menu`): open KRunner
        on the conversation, or the window where there is one. Only a run in KRunner is
        followed by KRunner's teardown."""
        if self.in_window:
            return
        if self.desktop.windowed() and self.parse(query)[0] == "view":
            self.present()
            return
        self.closing_at = None if menu else self.now()
        self.desktop.query(query)

    def teardown(self, menu=False):
        # The start menu's teardown ends its search, never the conversation, which it
        # does not show. KRunner's one right after a run in it is the closing that run
        # caused, which `reopen` undoes; any other means the user closed KRunner.
        if menu:
            return
        self.heard += 1  # KRunner closed, or its field was emptied
        if self.closing_at is not None and self.now() - self.closing_at < 1.5:
            self.closing_at = None
            return
        self.closing_at = None
        self.shown = None

    def open(self):
        """Meta+A (patina's `ask` key): KRunner on kortex alone, on the conversation while
        a request runs or waits for an answer, else on `ai` for a new request: KRunner
        calls no runner for an empty field, so an empty one showed nothing at all.
        With the window: the window, on the conversation when it is open already, at work
        or talked in within TALKED seconds, else on a new one."""
        self.last_activity = self.now()
        state = self.current() or {}
        busy = self.asked_at is not None or self.waiting or state.get("permissions") or state.get("questions")
        if self.desktop.windowed():
            if self.window == "closed" and not busy and (
                    self.talked_at is None or self.now() - self.talked_at >= TALKED):
                self.fresh()
            self.present()
            return
        # `ai`: the hint, what a request looks like and the recent conversations; what is
        # typed after it is a new request
        self.desktop.query(self.opening if busy and self.session else TRIGGER + " ")

    def show(self, note):
        """A notification's Show: KRunner opens on the conversation, or on the one the
        notification is of."""
        if note in self.shows:
            if self.shows[note]:
                self.switch(self.shows[note])
            self.present()

    def act(self, note, action):
        """A notification's action: Show (or a click on it) opens the conversation; one
        that asks for a step also takes its answer, with KRunner left closed."""
        if action in ("allow-once", "rest", "deny"):
            request = next((r for r, n in self.asks.items() if n == note), None)
            if request and request in self.earlier_asks:  # a step of a conversation left
                self.last_activity = self.now()
                del self.earlier_asks[request]
                if action in REPLIES:
                    self.reply(None, request, action)
            elif request:
                self.last_activity = self.now()
                self.answer_step(request, action)
            return
        if action.startswith("option-"):  # an answer to the agent's question
            key = next((r for r, n in self.asks.items() if n == note and isinstance(r, tuple)), None)
            q = next((q for q in (self.current() or {}).get("questions", []) if (q["id"], q["index"]) == key), None)
            left = self.earlier_questions.get(key) if q is None else None  # one of a conversation left
            q = q or (left and left[1])
            i = int(action.removeprefix("option-")) if action.removeprefix("option-").isdigit() else -1
            if q and 0 <= i < len(q["options"]):
                self.last_activity = self.now()
                self.pick(q["id"], q["index"], q["options"][i], [q] if left else None)
            return
        self.show(note)

    def switch(self, session):
        """Show another conversation: the request followed in this one is followed on
        in the background (`earlier`), and one followed so in that one is followed here."""
        if session == self.session:
            return
        if self.asked_at is not None and self.session and not self.waiting:
            self.earlier[self.session] = (self.request, self.asked_at)
        self.session = session
        self.remember()
        self.rest, self.ran, self.cut_fetches = None, [], 0
        self.request, self.asked_at = self.earlier.pop(session, ("", None))
        self.forget_earlier_asks(session)  # its steps are this conversation's rows now
        self.told, self.followed, self.put_off = 0, False, False

    def notify(self, summary, body, replaces=0, transient=False, follows=False, session=None, asks=None, actions=(),
               styled=False):
        """A notification with Show, which opens the conversation (or `session`). Its
        body is markup to the notification server, as a multiline match is to KRunner,
        unless it is that already (`styled`). One that `follows` the request is the one
        the next replaces; one that `asks` for a step or a question has `actions` that
        answer it, and goes once it is answered."""
        def sent(note):
            self.shows[note] = session
            if follows:
                self.told = note
            if asks:
                self.asks[asks] = note

        self.desktop.notify(summary, body if styled else markup(body), replaces, transient, sent, list(actions))

    def finish(self, summary, body):
        """The request followed has ended: the agent replied, or it never got it. While
        KRunner is closed a notification says how, in place of the one that followed it."""
        if self.asked_at is None:
            return
        log(f"{summary} after {seconds(self.now() - self.asked_at)}")
        self.talked_at = self.now()
        if self.unseen:  # an answer's Markdown read, as in the palette
            self.notify(summary, rich(body or "Done.", ""), max(self.told, 0), styled=True)
        self.asked_at = None
        self.rest = None  # the yes was for this request; `ran` stays for its answer to show

    def follow(self):
        """The request followed, while it runs: done once the agent has replied to it;
        while KRunner is closed, told of once after TELL_AFTER seconds, and of its end."""
        state = self.current()
        if self.asked_at is None or self.waiting or not state:
            return
        error = reply_of(state["messages"])[2]
        if replied(state["messages"], self.request) and (error or state["status"][0] == "idle"):
            summary, body = ending(state["messages"])
            if body == CUT_OFF and self.cut_fetches < 2:
                # opencode may say idle a moment before it stamps the message complete:
                # cut off only when the next fetch says so too
                return
            self.finish(summary, body)
            return
        status, why = state["status"]
        if (status == "idle" and not state["permissions"] and not state.get("questions")
                and self.now() - self.asked_at >= NOT_TAKEN_AFTER
                and asked_last(state["messages"]) == self.request.strip()
                and not any(m["info"].get("role") == "assistant" for m in state["messages"][last_user(state["messages"]):])):
            # The agent stored the request and went idle without a reply: nothing more comes.
            # The conversation says so as its answer (view); a notification while closed.
            self.finish(f"{NAME} stopped", NOT_TAKEN)
            return
        if status != "retry":
            self.retrying_since = None
        elif self.retrying_since is None:
            self.retrying_since = self.now()
        if (status == "retry" and self.closed and not self.put_off
                and ("next try" in why or self.now() - self.retrying_since >= TELL_RETRY)):
            # A limit that lasts, or a provider that cannot be reached: said once, in a
            # notification that stays in the history; "working on it" said nothing of it
            # for over a minute.
            self.put_off = True
            self.notify(f"{NAME} waits for the provider", f"{retry_words(why, provider_of(state['messages']))}\n{self.request}\nIt tries again by "
                        "itself. Show opens the conversation, where Stop ends it.", max(self.told, 0), follows=True)
            return
        if (self.closed and not self.told and self.now() - self.asked_at >= TELL_AFTER
                and not state["permissions"] and not state.get("questions")):
            # not while a step or a question waits: its own notification asks, and
            # "working on it" after it read as if the agent went on
            log("KRunner closed while the agent works; a notification follows the request")
            self.told = -1  # asked for; its id comes with the notification server's answer
            self.notify(f"{NAME} is working on it", f"{self.request}\nA notification follows when it answers.",
                        transient=True, follows=True)

    def follow_earlier(self):
        """The requests of conversations left while the agent worked on them: a
        notification when one asks first and when the agent has replied, whose Show
        opens that conversation. One whose server stopped is dropped: nothing comes."""
        for session, (request, _at) in list(self.earlier.items()):
            if self.waits_long(session):
                continue  # left unanswered for a quarter of an hour: kortex may stop
            def fetch(session=session):
                if not self.agent.url or self.agent.stopped():
                    return None
                return {"messages": self.agent.messages(session), "status": self.agent.status(session),
                        "permissions": self.agent.permissions(session),
                        "questions": self.unanswered(self.agent.questions(session))}

            def fetched(state, error, session=session, request=request):
                if error:
                    return  # asked again on the next tick
                if state is None or session not in self.earlier:  # dropped, or shown again meanwhile
                    self.earlier.pop(session, None)
                    self.forget_earlier_asks(session)
                    return
                self.run_always(state)
                waiting = [p for p in state["permissions"] if p["id"] not in self.replied]
                self.forget_earlier_asks(session)
                self.note_waits(session, state)
                for q in state["questions"]:
                    # a question of the agent's there: told, with its answers as buttons, and
                    # a row in the palette, as a step that asks is (the test round of 8 December)
                    key = (q["id"], q["index"])
                    self.earlier_questions[key] = (session, q)
                    if key not in self.notified:
                        self.notified.add(key)
                        self.notify(f"{NAME} asks you", markup(head(request, 60)) + "<br>" + markup(
                            q["question"] + "".join(f"\n• {o}" for o in q["options"])), session=session, styled=True,
                            asks=key, actions=[(f"option-{i}", o) for i, o in enumerate(q["options"][:3])])
                for p in waiting:
                    self.earlier_asks[p["id"]] = session
                    if p["id"] not in self.notified:
                        self.notified.add(p["id"])
                        # answered where it is, as the current conversation's: a held step
                        # offers no yes for the rest, and this one is no current task
                        self.notify(f"{NAME} asks first · {risk(p)[0]}", markup(head(request, 60)) + "<br>"
                                    + asking_html(p, state["messages"]), session=session, styled=True,
                                    asks=p["id"], actions=[("allow-once", ALLOW_ONCE), ("deny", DENY)])
                if (replied(state["messages"], request)
                        and (reply_of(state["messages"])[2] or state["status"][0] == "idle")):
                    self.earlier.pop(session, None)
                    self.forget_earlier_asks(session)
                    self.waits_since.pop(session, None)
                    summary, body = ending(state["messages"])
                    log(f"{summary} in an earlier conversation")
                    self.notify(summary, markup(head(request, 60)) + "<br>" + rich(body, ""), session=session,
                                styled=True)

            self.work(fetch, fetched, "earlier" + SEP + session)

    def forget_earlier_asks(self, session):
        """The steps and questions of a conversation left that asked are no longer waited
        for there."""
        for request in [r for r, s in self.earlier_asks.items() if s == session]:
            del self.earlier_asks[request]
        for key in [k for k, (s, _q) in self.earlier_questions.items() if s == session]:
            del self.earlier_questions[key]

    def note_waits(self, session, state):
        """Keep since when a conversation waits for the user's answer."""
        if state.get("permissions") or state.get("questions"):
            self.waits_since.setdefault(session, self.now())
        else:
            self.waits_since.pop(session, None)

    def waits_long(self, session):
        """True when a conversation has waited for the user's answer for kortex's idle time:
        it no longer keeps kortex and the agent's server from stopping."""
        since = self.waits_since.get(session)
        return since is not None and self.now() - since >= IDLE_EXIT

    def earlier_waiting(self):
        """The rows of requests in conversations left that wait for a yes: Enter switches
        to the conversation, where the step's rows answer it. A request waiting there
        was seen nowhere in the palette (the test round of 30 November 2026)."""
        rows, seen = [], set()
        for session in [*self.earlier_asks.values(), *(s for s, _q in self.earlier_questions.values())]:
            if session in seen or session not in self.earlier:
                continue
            seen.add(session)
            request = self.earlier[session][0]
            rows.append(match("session" + SEP + session, f"Another request waits for your answer: {head(request, 60)}",
                              "dialog-warning", 0.96 - len(rows) * 0.001, "Enter switches to it"))
        return rows

    def tick(self):
        """Every REFRESH_MS: ask the agent for news; while KRunner shows kortex's matches
        and what they are made of changed, show them again; while it is closed, notify
        of a new permission request, and follow the request with a notification. With
        KRunner on something else and the agent done, there is nothing to ask it: the
        next look at the conversation fetches it."""
        self.follow_earlier()
        state = self.current() or {}
        busy = (self.asked_at is not None or self.waiting or not state or state["status"][0] != "idle"
                or state.get("permissions") or state.get("questions")
                or self.down or self.unreachable or self.busy_since is not None)
        # KRunner open on a finished answer: one more look, then none until something
        # changes; it asked the agent ten times a second while the user read (the test
        # round of 17 December 2026).
        settled = not busy and self.shown is not None and self.settled_on == self.shown
        if (busy or self.shown is not None) and not settled and not (self.shown is None and self.waits_long(self.session)):
            self.refresh(start=False)
        self.settled_on = self.shown if not busy else None
        for p in (self.current() or {}).get("permissions", []):
            if p["id"] not in self.logged:
                self.logged.add(p["id"])
                log(f"{self.agent.title} asks first: {p.get('permission', 'a request')}")
        if self.shown is not None:
            kind, followup = self.parse(self.shown)
            # A follow-up being typed is the user's: a refresh would put back what KRunner
            # asked for last, without the keys typed since. Its rows refresh with each
            # key, and once it runs the field holds the bare marker again.
            if not followup and self.seen() != self.signature:
                self.signature = self.seen()
                # KRunner asks again only for a query that differs from the one it shows:
                # an invisible word joiner goes after `kortex ›` or `ai`, or away again,
                # with the space after them (`ai ›` and `AI ›` become `kortex ›`).
                head = self.marker if kind == "view" else TRIGGER
                q = head + ("" if JOINER in self.shown else JOINER) + " "
                heard = self.heard
                # Sent a moment later, and only if KRunner has called kortex since: the
                # user typed or emptied the field meanwhile.
                self.desktop.query(q, lambda: self.heard == heard)
            self.follow()
            self.tell_window()
            return
        self.follow()
        self.tell_window()
        state = self.current() or {}
        if not self.unseen:  # asked in the window, before the user's eyes
            self.notified.update(p["id"] for p in state.get("permissions", []))
            self.notified.update((q["id"], q["index"]) for q in state.get("questions", []))
            return
        for p in state.get("permissions", []):
            if p["id"] not in self.notified:
                self.notified.add(p["id"])
                label, held = risk(p)
                self.notify(f"{NAME} asks first · {label}", asking_html(p, state.get("messages", ())), styled=True,
                            asks=p["id"], actions=[("allow-once", ALLOW_ONCE)]
                            + ([("rest", ALLOW_REST)] if self.handover and not held else []) + [("deny", DENY)])
        for q in state.get("questions", []):
            key = (q["id"], q["index"])
            if key not in self.notified:
                self.notified.add(key)
                # its answers as buttons, the first three; the others in the palette
                self.notify(f"{NAME} asks you", q["question"] + "".join(f"\n• {o}" for o in q["options"]), asks=key,
                            actions=[(f"option-{i}", o) for i, o in enumerate(q["options"][:3])])

    def idle(self):
        """True when kortex may stop: nothing asked for a while, nothing on its way to the
        agent, no panel open on it and nothing of the agent's at work, which its server
        is asked for: a task given in the panel was stopped mid-step after a quarter of
        an hour without a palette."""
        if self.now() - self.last_activity < IDLE_EXIT or self.jobs:
            return False
        # a conversation that waits for an answer the user has not given in that time
        # keeps nothing running: the agent's server says it is busy all the while
        if any(not self.waits_long(session) for session in self.earlier):
            return False
        if self.panel_of and self.desktop.alive(self.panel_of[0]):
            return False
        state = self.current()
        if not (self.down or not state or state["status"][0] == "idle" or self.waits_long(self.session)):
            return False
        if self.quiet_at is None or self.now() - self.quiet_at > 5:
            def heard(busy, _error):  # a server that does not answer is quiet
                if busy and not any(self.waits_long(session) for session in self.waits_since):
                    self.last_activity, self.quiet_at = self.now(), None
                else:
                    self.quiet_at = self.now()

            self.work(lambda: bool(self.agent.url) and not self.agent.stopped() and self.agent.busy(), heard, "busy")
        return self.quiet_at is not None and self.now() - self.quiet_at <= 5 and not self.jobs


# ---- D-Bus -----------------------------------------------------------------------------


def main():
    import dbus
    import dbus.service
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib

    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    loop = GLib.MainLoop()
    # When the session bus goes away (a session that ends without a signal for kortex),
    # libdbus would end kortex on the spot and leave the agent's server running.
    bus.set_exit_on_disconnect(False)
    bus.call_on_disconnection(lambda _bus: loop.quit())

    NOTIFICATIONS = ("org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications")

    def ignore(*_):
        pass

    def logged(e):
        log(e)

    class Desktop:
        """The few things kortex asks of the desktop, over D-Bus where Plasma offers it."""

        def query(self, text, still=None):
            """Open KRunner on kortex with `text`, a moment later; a refresh passes
            `still`, which says whether it is still wanted then."""
            def call():
                if still is None or still():
                    bus.get_object("org.kde.krunner", "/App").querySingleRunner(
                        RUNNER_ID, text, dbus_interface="org.kde.krunner.App",
                        reply_handler=ignore, error_handler=logged)
                return False

            GLib.timeout_add(150, call)

        def windowed(self):
            return window_on()

        def open_window(self):
            """Bring kortex's window to the front; D-Bus starts its program. One that does
            not start leaves the conversation to KRunner."""
            def failed(e):
                log(f"the window did not open: {e}")
                self.query(kortex.opening)

            bus.call_async(WINDOW, "/window", WINDOW, "Show", "s", (os.environ.pop("XDG_ACTIVATION_TOKEN", ""),),
                           ignore, failed, timeout=20)

        def tell_window(self, talk):
            runner.Conversation(json.dumps(talk))

        def copy(self, text):
            try:
                bus.get_object("org.kde.klipper", "/klipper").setClipboardContents(
                    text, dbus_interface="org.kde.klipper.klipper")
            except dbus.DBusException:
                if shutil.which("wl-copy"):
                    subprocess.run(["wl-copy"], input=text.encode(), check=False)

        def terminal(self):
            try:
                out = subprocess.run(
                    ["kreadconfig6", "--file", "kdeglobals", "--group", "General", "--key", "TerminalApplication"],
                    capture_output=True, text=True, check=False).stdout.strip()
            except OSError:
                out = ""
            if out:
                return out
            return next((t for t in ("konsole", "kitty", "x-terminal-emulator") if shutil.which(t)), "konsole")

        def __init__(self):
            self.started = {}  # the programs launched, by process id

        def patina(self):
            return find_patina()

        def edit(self, path):
            """Open a text file in the desktop's editor, empty when it was not there."""
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
            self.launch(["xdg-open", str(path)], {})

        def launch(self, command, env):
            process = subprocess.Popen(command, env=dict(os.environ, **env), start_new_session=True,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)
            self.started[process.pid] = process
            return process.pid

        def alive(self, pid):
            process = self.started.get(pid)
            return process is not None and process.poll() is None

        def close(self, pid):
            process = self.started.pop(pid, None)
            if process is not None:
                process.terminate()

        def dock(self, pid):
            """Place the window of process `pid` at the screen's right edge, full height, a
            fifth of the width (PANEL_*), above other windows: a KWin script, loaded over
            D-Bus for the moment the window takes to appear. Plasma lets no program place
            its own window on Wayland."""
            script = state_dir() / "panel.js"
            state_dir().mkdir(parents=True, exist_ok=True)
            script.write_text(PANEL_SCRIPT % (pid, PANEL_SHARE, PANEL_MIN, PANEL_MAX))
            try:
                kwin = bus.get_object("org.kde.KWin", "/Scripting")
                kwin.unloadScript("kortex-panel", dbus_interface="org.kde.kwin.Scripting")
                # loadScript is overloaded (path; path and name): the signature picks one
                number = kwin.loadScript(str(script), "kortex-panel", signature="ss",
                                         dbus_interface="org.kde.kwin.Scripting")
                bus.get_object("org.kde.KWin", f"/Scripting/Script{int(number)}").run(
                    dbus_interface="org.kde.kwin.Script")
            except (dbus.DBusException, TypeError) as e:  # no KWin, or another one
                log(f"the panel stays where the terminal put it: {e}")
                return

            def unload():
                try:
                    kwin.unloadScript("kortex-panel", dbus_interface="org.kde.kwin.Scripting")
                except dbus.DBusException:
                    pass
                return False

            GLib.timeout_add_seconds(20, unload)

        def dismiss(self, note):
            """Close a notification that asked for something answered since."""
            bus.call_async(*NOTIFICATIONS, "CloseNotification", "u", (note,), ignore, ignore)

        def notify(self, summary, body, replaces=0, transient=False, then=None, actions=()):
            # "default" is a click on the notification, "show" its button; both open the
            # conversation (ActionInvoked below); `actions` (id, label) come before Show
            # and answer what the notification asks. A transient one leaves no trace in
            # the history.
            hints = {"transient": dbus.Boolean(True)} if transient else {}
            buttons = [word for action in actions for word in action]
            # Not through get_object, which waits for the server: kortex stood still for
            # 20 seconds where none ran
            bus.call_async(*NOTIFICATIONS, "Notify", "susssasa{sv}i",
                           ("kortex", replaces, ICON, summary, body,
                            ["default", "Show"] + buttons + ["show", "Show"], hints, -1),
                           lambda note: then and then(int(note)), logged)

    class Worker:
        """The thread that makes every request to the agent, one after another, so the
        D-Bus loop answers KRunner at once however long the agent takes (Hermes' gateway
        can take a minute to start). What a request brings goes back to the loop."""

        def __init__(self):
            self.jobs = queue.SimpleQueue()
            threading.Thread(target=self.serve, daemon=True).start()

        def __call__(self, work, then):
            self.jobs.put((work, then))

        def serve(self):
            while True:
                work, then = self.jobs.get()
                try:
                    result, error = work(), None
                except AgentError as e:
                    result, error = None, e
                except Exception as e:  # noqa: BLE001 - the thread must outlive any job
                    log(f"a request failed: {e!r}")
                    result, error = None, AgentError(f"kortex failed on it ({type(e).__name__}); its log says more")
                GLib.idle_add(hand_back, then, result, error)

    def hand_back(then, result, error):
        try:
            then(result, error)
        except Exception as e:  # noqa: BLE001 - a callback that raises would be called again
            log(f"after a request: {e!r}")
        return False

    chosen = agent_name()
    agent = Hermes.from_environment() if chosen == "hermes" else Opencode.from_environment()
    kortex = Kortex(agent, Desktop(), background=Worker(), memory=state_dir() / "session",
                    always=config_dir() / "always")

    def to_dbus(m):
        match_id, text, icon, relevance, props = m
        properties = dbus.Dictionary({
            "subtext": dbus.String(props["subtext"]),
            "actions": dbus.Array(props["actions"], signature="s"),
            "multiline": dbus.Boolean(props["multiline"]),
        }, signature="sv")
        return dbus.Struct((match_id, text, icon, dbus.Int32(props["category"]), dbus.Double(relevance), properties),
                           signature="sssida{sv}")

    def from_menu(sender):
        """True when plasmashell calls, which runs the start menu (Kickoff, and Plasma's other
        launchers); KRunner and everything else get the command palette's matches."""
        try:
            return sender == bus.get_name_owner("org.kde.plasmashell")
        except dbus.DBusException:
            return False

    class Runner(dbus.service.Object):
        @dbus.service.method(IFACE, out_signature="a{sv}", sender_keyword="sender")
        def Config(self, sender=None):
            return dbus.Dictionary(kortex.config(from_menu(sender)), signature="sv")

        @dbus.service.method(IFACE, out_signature="a(sss)")
        def Actions(self):
            return ACTIONS

        @dbus.service.method(IFACE, in_signature="s", out_signature="a(sssida{sv})", sender_keyword="sender")
        def Match(self, query, sender=None):
            return dbus.Array([to_dbus(m) for m in kortex.match(str(query), from_menu(sender))],
                              signature="(sssida{sv})")

        @dbus.service.method(IFACE, in_signature="ss", sender_keyword="sender")
        def Run(self, match_id, action_id, sender=None):
            kortex.run(str(match_id), str(action_id), from_menu(sender))

        @dbus.service.method(IFACE, sender_keyword="sender")
        def Teardown(self, sender=None):
            kortex.teardown(from_menu(sender))

        @dbus.service.method(IFACE, in_signature="s")
        def SetActivationToken(self, token):
            os.environ["XDG_ACTIVATION_TOKEN"] = str(token)

        @dbus.service.method(SERVICE)
        def Open(self):
            # Not KRunner's: what Meta+A calls (patina's ask.desktop)
            kortex.open()

        @dbus.service.method(SERVICE)
        def Panel(self):
            # Not KRunner's: what Meta+Shift+A calls (patina's agent.desktop)
            kortex.panel()

        # What the window calls (kortex-window.py), and the signal that tells it the news.

        @dbus.service.method(SERVICE, in_signature="s")
        def Window(self, state):
            kortex.window_is(str(state))

        @dbus.service.method(SERVICE, in_signature="s")
        def Say(self, text):
            kortex.say(str(text))

        @dbus.service.method(SERVICE, in_signature="ss")
        def Press(self, match_id, action):
            kortex.press(str(match_id), str(action))

        @dbus.service.method(SERVICE)
        def Stop(self):
            kortex.stop()

        @dbus.service.method(SERVICE)
        def New(self):
            kortex.fresh()

        @dbus.service.method(SERVICE)
        def Recent(self):
            kortex.list_recent()

        @dbus.service.signal(SERVICE, signature="s")
        def Conversation(self, talk):
            pass

    try:
        name = dbus.service.BusName(SERVICE, bus, do_not_queue=True)
    except dbus.exceptions.NameExistsException:
        log(f"{SERVICE} runs already")
        return 0
    runner = Runner(name, OBJECT_PATH)
    # A window that ended without a word (killed, crashed) is closed.
    bus.add_signal_receiver(
        lambda _name, _old, new: None if new else kortex.window_is("closed"), signal_name="NameOwnerChanged",
        dbus_interface="org.freedesktop.DBus", path="/org/freedesktop/DBus", arg0=WINDOW)

    def tick():
        try:
            kortex.tick()
        except Exception as e:  # noqa: BLE001 - a timer that raises is never called again
            log(f"tick: {e!r}")
        if kortex.idle():
            log("quiet for a while; stopping")
            loop.quit()
        elif agent_name() != chosen:  # `patina ai on hermes`, say: D-Bus starts a kortex for it
            log(f"the agent is {agent_name()} now; stopping")
            loop.quit()
        return True

    # A notification's action (Show, a click on it, an answer to what it asks): the
    # server tells every program; kortex takes those of its own notifications.
    bus.add_signal_receiver(
        lambda note, action: kortex.act(int(note), str(action)), signal_name="ActionInvoked",
        dbus_interface="org.freedesktop.Notifications", path="/org/freedesktop/Notifications")
    GLib.timeout_add(REFRESH_MS, tick)
    for sig in (signal.SIGTERM, signal.SIGINT):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, lambda: loop.quit() or False)
    log(f"{VERSION} ready on {SERVICE}")
    try:
        loop.run()
    finally:
        agent.stop()
    return 0


if __name__ == "__main__":
    if sys.argv[1:] in (["--version"], ["-V"]):
        print(f"kortex {VERSION}")
        sys.exit(0)
    sys.exit(main())
