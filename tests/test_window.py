# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests of the window: what kortex hands it (the conversation as data, what the user
does in it), and what its own program draws, on Qt's offscreen platform where PyQt6 is
installed."""

import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from test_kortex import PERMISSION, SEP, assistant, busy, kortex, new, step, text, tool, user

HAS_QT = all(importlib.util.find_spec(m) for m in ("PyQt6", "dbus"))


def started(*messages, status="idle", permissions=(), questions=()):
    """A kortex whose window shows a conversation of these messages."""
    k, oc, desk, clock = new()
    desk.has_window = True
    k.session, k.window = "ses_1", "front"
    oc.history, oc.state = list(messages), (status, "")
    oc.pending, oc.asking = list(permissions), list(questions)
    k.refresh()
    return k, oc, desk, clock


def kinds(talk):
    return [b["kind"] for b in talk["blocks"]]


class Talk(unittest.TestCase):
    def test_every_turn_is_there(self):
        k, *_ = started(user("a"), assistant(text("One."), tool("read"), tool("bash", command="df -h"), text("Two.")),
                        user("b"), assistant(text("Three.")))
        talk = k.talk()
        self.assertEqual(kinds(talk), ["you", "say", "steps", "say", "you", "say"])
        self.assertEqual([s["name"] for s in talk["blocks"][2]["steps"]], ["read a file", "df"])
        self.assertEqual(talk["title"], "a")
        self.assertIsNone(talk["live"])

    def test_an_empty_one_offers_examples(self):
        k, *_ = new()
        self.assertEqual(k.talk()["examples"], list(kortex.EXAMPLES))

    def test_a_step_that_asks_is_a_card_and_not_a_step_too(self):
        call = dict(tool("bash", "running", command="rm -rf x"), callID="c1")
        asked = step("per_1", "rm -rf x", tool={"callID": "c1"})
        k, *_ = started(user("a"), assistant(text("I'll delete x."), call), status="busy", permissions=[asked])
        talk = k.talk()
        self.assertEqual(kinds(talk), ["you", "say", "ask"])
        card = talk["blocks"][-1]
        self.assertEqual((card["label"], card["held"], card["step"]), ("Deletes", True, "rm -rf x"))
        self.assertEqual([c["id"] for c in card["choices"]], ["allow" + SEP + "per_1", "deny" + SEP + "per_1"])
        self.assertIsNone(talk["live"])  # nothing turns while it waits for the user

    def test_a_question_and_its_answer(self):
        asked = {"id": "q1", "index": 0, "of": 1, "question": "Which?", "options": ["A", "B"], "about": ["first", ""]}
        k, *_ = started(user("a"), assistant(), status="busy", questions=[asked])
        card = k.talk()["blocks"][-1]
        self.assertEqual((card["kind"], card["text"], [c["covers"] for c in card["choices"]]),
                         ("question", "Which?", ["first", ""]))
        done = tool("question", questions=[{"question": "Which?"}])
        done["state"]["metadata"] = {"answers": [["A"]]}
        k, *_ = started(user("a"), assistant(done, text("A it is.")))
        self.assertEqual([(b["kind"], b["text"]) for b in k.talk()["blocks"][1:]],
                         [("say", "Which?"), ("you", "A"), ("say", "A it is.")])

    def test_only_the_last_turn_can_be_asked_again(self):
        error = {"name": "APIError", "data": {"message": "boom"}}
        k, *_ = started(user("a"), assistant(error=error), user("b"), assistant(error=error))
        notes = [b for b in k.talk()["blocks"] if b["kind"] == "note"]
        self.assertEqual([bool(n["actions"]) for n in notes], [False, True])
        self.assertEqual(notes[1]["actions"][-1], ["continue" + SEP + "b", "Ask again"])

    def test_a_message_that_waits_says_so_and_the_answer_before_it_is_not_cut_off(self):
        messages = [user("a"), assistant(text("On it")), user("b")]
        messages[1]["info"]["time"] = {"created": 1}
        messages[2]["info"]["time"] = {"created": 5}
        k, *_ = started(*messages, status="busy")
        k.agent.history = messages
        blocks = k.talk()["blocks"]
        self.assertEqual([b["kind"] for b in blocks], ["you", "say", "you"])
        self.assertIn("waits", blocks[-1])

    def test_told_only_what_changed(self):
        k, _oc, desk, _clock = started(user("a"), assistant(text("One.")))
        told = len(desk.talks)
        k.tick()
        k.tick()
        self.assertEqual(len(desk.talks), told)

    def test_as_json(self):
        k, *_ = started(user("a"), assistant(text("One.")), status="busy", permissions=[PERMISSION])
        json.dumps(k.talk())


class Does(unittest.TestCase):
    """What the user does in the window."""

    def test_the_first_message_and_a_follow_up(self):
        k, oc, desk, _clock = new()
        desk.has_window, k.window = True, "front"
        k.say("  why?  ")
        k.say("and now?")
        self.assertEqual(oc.asked, [("ses_1", "why?"), ("ses_1", "and now?")])
        self.assertEqual((desk.queries, desk.opened), ([], 0))  # nothing opens over the window
        k.say("   ")
        self.assertEqual(len(oc.asked), 2)

    def test_typed_while_a_step_asks_says_no_first(self):
        k, oc, *_ = started(user("a"), assistant(text("I'll do it.")), status="busy", permissions=[PERMISSION])
        did = []
        oc.reply = lambda request, reply: (did.append((request, reply)), setattr(oc, "state", ("idle", "")))
        oc.ask = lambda session, t: did.append((session, t))
        k.say("use 12 instead")
        self.assertEqual(did, [("per_1", "reject"), ("ses_1", "use 12 instead")])

    def test_the_step_it_takes_the_place_of_is_told_of_no_more(self):
        k, oc, desk, _clock = started(user("a"), assistant(), status="busy", permissions=[PERMISSION])
        k.window = "open"
        k.tick()
        oc.reply = lambda request, reply: setattr(oc, "state", ("idle", ""))
        k.say("use 12 instead")
        k.refresh()  # a fetch begun before the no
        self.assertEqual((desk.dismissed, k.current()["permissions"]), ([1], []))

    def test_a_no_that_was_not_sent_asks_again(self):
        k, oc, *_ = started(user("a"), assistant(), status="busy", permissions=[PERMISSION])
        oc.fail = "gone"
        k.say("use 12 instead")
        oc.fail = None
        k.refresh()
        self.assertEqual(kinds(k.talk())[-1], "ask")

    def test_typed_over_a_step_kortex_cannot_show_answers_nothing(self):
        k, oc, *_ = started(user("a"), assistant(), status="busy")
        k.current()["permissions"] = [kortex.UNREADABLE]
        k.say("go on")
        self.assertEqual((oc.replies, oc.asked), ([], [("ses_1", "go on")]))

    def test_a_request_goes_where_it_was_made(self):
        k, oc, _desk, clock = started(user("a"), assistant(text("One.")))
        jobs = []
        k.background = lambda work, then: jobs.append((work, then))
        k.say("b")
        k.switch("ses_2")  # a notification's Show, before the request is sent
        for job in jobs:
            kortex.at_once(*job)
        self.assertEqual(oc.asked, [("ses_1", "b")])
        self.assertEqual((k.session, k.waiting, k.earlier), ("ses_2", "", {"ses_1": ("b", clock.t)}))

    def test_an_error_stays_in_its_conversation(self):
        k, oc, *_ = started(user("a"), assistant(text("One.")))
        oc.fail = "gone"
        k.say("b")
        self.assertIn("Not sent: gone", [b["text"] for b in k.talk()["blocks"]])
        oc.fail = None
        k.press("session" + SEP + "ses_2")
        self.assertNotIn("Not sent: gone", [b.get("text") for b in k.talk()["blocks"]])

    def test_try_again_asks_a_stopped_server(self):
        k, oc, *_ = started(user("a"), assistant(text("One.")))
        k.state, k.unreachable, oc.gone = None, "opencode did not start", True
        k.press("problem")
        self.assertIsNotNone(k.current())

    def test_a_list_that_did_not_come_says_why(self):
        k, oc, *_ = started(user("a"), assistant(text("One.")))
        oc.fail = "gone"
        k.list_recent()
        self.assertEqual(k.talk()["blocks"][-1]["text"], "gone")

    def test_typed_while_the_agent_asks_is_the_answer(self):
        asked = {"id": "q1", "index": 0, "of": 1, "question": "Which?", "options": ["A"], "about": [""]}
        k, oc, *_ = started(user("a"), assistant(), status="busy", questions=[asked])
        k.say("neither")
        self.assertEqual((oc.answered, oc.asked), ([("q1", [["neither"]])], []))

    def test_a_yes_in_words_allows_and_denies_nothing(self):
        k, oc, *_ = started(user("a"), assistant(), status="busy", permissions=[PERMISSION])
        k.say("Yes.")
        self.assertEqual((oc.replies, oc.asked), ([], []))
        self.assertIn(kortex.ALLOW_ONCE, k.talk()["blocks"][-1]["hint"])
        k.say("no")
        self.assertEqual((oc.replies, oc.asked), ([("per_1", "reject")], []))

    def test_stop_in_words(self):
        k, oc, *_ = started(*busy()["messages"], status="busy")
        k.say("stop")
        self.assertEqual((oc.aborted, oc.asked), (["ses_1"], []))

    def test_stop_and_new(self):
        k, oc, *_ = started(*busy()["messages"], status="busy")
        k.stop()
        self.assertEqual(oc.aborted, ["ses_1"])
        k.fresh()
        self.assertEqual((k.session, k.talk()["blocks"]), (None, []))


class Opens(unittest.TestCase):
    def test_meta_a_goes_on_with_what_was_just_talked_about(self):
        k, _oc, desk, clock = started(user("a"), assistant(text("One.")))
        k.window, k.talked_at = "closed", clock.t
        clock.t += kortex.TALKED - 1
        k.open()
        self.assertEqual((k.session, desk.opened, desk.queries), ("ses_1", 1, []))
        clock.t += 1
        k.open()
        self.assertEqual((k.session, desk.opened), (None, 2))

    def test_meta_a_leaves_an_open_window_on_its_conversation(self):
        k, _oc, desk, clock = started(user("a"), assistant(text("One.")))
        k.window, k.talked_at = "open", clock.t
        clock.t += kortex.TALKED * 4
        k.open()
        self.assertEqual((k.session, desk.opened), ("ses_1", 1))

    def test_asking_in_krunner_opens_it(self):
        k, oc, desk, _clock = new()
        desk.has_window = True
        k.run("ask" + SEP + "why?", "")
        self.assertEqual((len(oc.asked), desk.opened, desk.queries), (1, 1, []))

    def test_no_notification_before_the_users_eyes(self):
        for window, notes in (("front", 0), ("open", 1), ("closed", 1)):
            k, oc, desk, _clock = started(user("a"), assistant(), status="busy")
            k.window = window
            k.request, k.asked_at = "a", k.now()
            oc.pending = [PERMISSION]
            k.tick()
            k.tick()
            asked = [n for n in desk.notes if "Working" not in n[0]]
            self.assertEqual(min(len(asked), 1), notes, (window, desk.notes))

    def test_a_step_seen_and_left_is_told_of(self):
        k, _oc, desk, _clock = started(user("a"), assistant(), status="busy", permissions=[PERMISSION])
        k.tick()
        self.assertEqual(desk.notes, [])
        k.window_is("closed")
        k.tick()
        k.window_is("hidden")
        k.tick()
        self.assertEqual(len([n for n in desk.notes if "asks first" in n[0]]), 1)

    def test_the_end_reaches_the_window_beside_krunner(self):
        k, _oc, desk, _clock = started(user("a"), assistant(text("One.")))
        k.request, k.asked_at, k.shown = "a", k.now(), "kortex ›"
        k.tick()
        self.assertIsNone(desk.talks[-1]["live"])

    def test_off_by_choice_or_without_qt(self):
        with mock.patch.dict(os.environ, KORTEX_WINDOW="off"):
            self.assertFalse(kortex.window_on())
        with (mock.patch.dict(os.environ, KORTEX_WINDOW=""),
              mock.patch.object(kortex.importlib.util, "find_spec", return_value=None)):
            self.assertFalse(kortex.window_on())


@unittest.skipUnless(HAS_QT, "needs python3-pyqt6 and python3-dbus")
class Drawn(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        spec = importlib.util.spec_from_file_location("kortex_window", Path(kortex.__file__).with_name("kortex-window.py"))
        cls.w = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.w)
        cls.app = cls.w.QApplication([])
        cls.w.LOOK = cls.w.Look()

    def window(self, talk):
        calls = []
        window = self.w.Window(lambda *a: calls.append(a), lambda script: None)
        self.addCleanup(self.delete, window)
        window.show()
        window.activateWindow()
        window.show_talk(talk)
        self.pump()
        return window, calls

    def delete(self, widget):
        """Now: without the program's event loop, Qt leaves a `deleteLater` for ever, with
        the widget's timers running into the next test."""
        widget.deleteLater()
        self.app.sendPostedEvents(widget, self.w.QEvent.Type.DeferredDelete.value)

    def pump(self, seconds=0.05):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.app.processEvents()

    def test_draws_all_there_is(self):
        k, *_ = started(user("a"), assistant(text("# T\n\n- x\n\n|a|b|\n|-|-|\n|1|2|\n\n```sh\nls\n```\n<b>x</b>"),
                                             tool("bash", command="df")), status="busy", permissions=[PERMISSION])
        window, _calls = self.window(k.talk())
        self.assertEqual([type(b).__name__ for b in window.blocks], ["You", "Say", "Steps", "Ask"])
        self.assertEqual([p[0] for p in window.blocks[1].parts], ["prose", "code", "prose"])
        window.blocks[2].toggle()
        self.pump()

    def test_enter_in_the_field_never_allows(self):
        k, *_ = started(user("a"), assistant(), status="busy", permissions=[PERMISSION])
        window, calls = self.window(k.talk())
        self.pump(self.w.HOLD / 1000 + 0.2)
        from PyQt6.QtTest import QTest
        QTest.keyClick(window.field.edit, self.w.Qt.Key.Key_Return)
        QTest.keyClick(window.field.edit, self.w.Qt.Key.Key_Space)
        self.assertEqual([c for c in calls if c[0] in ("Press", "Say", "Stop")], [])

    def test_a_sentence_begun_on_allow_goes_to_the_field(self):
        k, *_ = started(user("a"), assistant(), status="busy", permissions=[PERMISSION])
        window, calls = self.window(k.talk())
        self.app.installEventFilter(window)
        self.addCleanup(self.app.removeEventFilter, window)
        self.pump(self.w.HOLD / 1000 + 0.2)
        from PyQt6.QtTest import QTest
        allow = next(b for b in window.blocks[-1].findChildren(self.w.QPushButton) if b.text() == kortex.ALLOW_ONCE)
        allow.setFocus()
        for key in "no keep":
            QTest.keyClicks(window.focusWidget(), key)
        self.assertEqual(window.field.edit.toPlainText(), "no keep")
        self.assertEqual([c for c in calls if c[0] == "Press"], [])

    def test_clicks_that_go_on_reach_no_later_card(self):
        k, *_ = started(user("a"), assistant(), status="busy", permissions=[PERMISSION])
        window, calls = self.window(k.talk())
        self.app.installEventFilter(window)
        self.addCleanup(self.app.removeEventFilter, window)
        from PyQt6.QtTest import QTest
        allow = next(b for b in window.blocks[-1].findChildren(self.w.QPushButton) if b.text() == kortex.ALLOW_ONCE)
        for _ in range(12):
            at = allow.mapTo(window, allow.rect().center())
            QTest.mouseClick(window.windowHandle(), self.w.Qt.MouseButton.LeftButton, pos=at)
            self.pump(0.1)
        self.assertFalse(allow.isEnabled())
        self.assertEqual([c for c in calls if c[0] == "Press"], [])

    def test_a_card_answers_once_and_not_at_once(self):
        k, *_ = started(user("a"), assistant(), status="busy", permissions=[PERMISSION])
        window, calls = self.window(k.talk())
        allow = next(b for b in window.blocks[-1].findChildren(self.w.QPushButton) if b.text() == kortex.ALLOW_ONCE)
        allow.click()
        self.assertNotIn(("Press", "allow" + SEP + "per_1", ""), calls)
        self.pump(self.w.HOLD / 1000 + 0.2)
        allow.click()
        allow.click()
        self.assertEqual(calls.count(("Press", "allow" + SEP + "per_1", "")), 1)

    def test_a_link_opens_only_the_web(self):
        prose = self.w.Prose("[a](file:///etc/passwd) ![x](file:///etc/passwd)")
        from PyQt6.QtCore import QUrl
        opened = []
        with mock.patch.object(self.w.QDesktopServices, "openUrl", opened.append):
            for url in ("file:///etc/passwd", "javascript:x", "https://example.org"):
                prose.follow(QUrl(url))
        self.assertEqual([u.toString() for u in opened], ["https://example.org"])
        self.assertIsNone(prose.loadResource(2, None))

    def test_a_picture_reads_no_file(self):
        from PyQt6.QtGui import QPixmap
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "x.png"
            picture = QPixmap(300, 200)
            picture.fill()
            self.assertTrue(picture.save(str(path)))
            for name in (path, path.as_uri()):
                prose = self.w.Prose(f"![x]({name})")
                self.addCleanup(self.delete, prose)
                prose.show()
                self.pump()
                self.assertLess(prose.height(), 100)

    def test_tooltips_are_plain_words(self):
        asked = {"id": "q1", "index": 0, "of": 1, "question": "Which?", "options": ["A"], "about": ["<img src='/x'>"]}
        k, *_ = started(user("a"), assistant(), status="busy", questions=[asked])
        window, _calls = self.window(k.talk())
        button = window.blocks[-1].findChild(self.w.QPushButton)
        self.assertEqual(button.toolTip(), "<qt>&lt;img src=&#x27;/x&#x27;&gt;</qt>")

    def test_long_words_do_not_widen_the_conversation(self):
        path = "/very" + "long" * 60
        note = {"kind": "note", "text": path, "tone": "info", "actions": [["a", path]]}
        steps = {"kind": "steps", "steps": [{"name": path, "detail": "", "how": "", "output": ""}]}
        window, _calls = self.window(dict(started()[0].talk(), blocks=[{"kind": "you", "text": path}, note, steps]))
        window.resize(400, 500)
        self.pump()
        self.assertEqual(window.log.widget().width(), window.log.viewport().width())

    def test_a_double_click_asks_once(self):
        window, calls = self.window(new()[0].talk())
        chip = window.blocks[0].findChild(self.w.QPushButton)
        chip.click()
        chip.click()
        self.assertEqual(len([c for c in calls if c[0] == "Press"]), 1)

    def test_a_card_whose_answer_was_lost_can_be_answered_again(self):
        k, *_ = started(user("a"), assistant(), status="busy", permissions=[PERMISSION])
        window, calls = self.window(k.talk())
        self.pump(self.w.HOLD / 1000 + 0.2)
        window.blocks[-1].pressed("allow" + SEP + "per_1")
        window.failed("Press", ("allow" + SEP + "per_1", ""), "gone")
        window.show_talk(k.talk())
        self.pump(self.w.HOLD / 1000 + 0.2)
        window.blocks[-1].findChild(self.w.QPushButton).click()
        self.assertEqual(calls.count(("Press", "allow" + SEP + "per_1", "")), 2)

    def test_a_message_not_taken_comes_back_before_what_was_typed_since(self):
        window, _calls = self.window(new()[0].talk())
        window.field.edit.setPlainText("and this")
        window.failed("Say", ("do that",), "gone")
        self.assertEqual(window.field.edit.toPlainText(), "do that\nand this")

    def test_code_that_streams_stays_the_same_widget(self):
        say = self.w.Say({"kind": "say", "text": "```\na"}, None)
        self.addCleanup(self.delete, say)
        code = say.parts[0][2]
        say.update({"kind": "say", "text": "```\na\nb"})
        self.assertIs(say.parts[0][2], code)
        self.assertEqual((code.text, code.view.toPlainText()), ("a\nb", "a\nb"))

    def test_a_change_is_coloured(self):
        code = self.w.Code("/etc/x\nadds: a\nremoves: b", diff=True)
        self.addCleanup(self.delete, code)
        block, colors = code.view.document().begin(), []
        while block.isValid():
            colors.append(block.begin().fragment().charFormat().foreground().color().name())
            block = block.next()
        self.assertEqual(colors[1:], [self.w.LOOK.good.name(), self.w.LOOK.wrong.name()])

    def test_code_blocks(self):
        self.assertEqual(self.w.pieces("```ls``` lists\n\nb"), [("prose", "```ls``` lists\n\nb")])
        began = time.monotonic()
        self.w.pieces("`" * 20000)
        self.assertLess(time.monotonic() - began, 1)
        self.assertEqual(self.w.pieces("a\n```py\nx\n```\nb"), [("prose", "a"), ("code", "x"), ("prose", "b")])
        self.assertEqual(self.w.pieces("a\n```\nstill open"), [("prose", "a"), ("code", "still open")])


if __name__ == "__main__":
    unittest.main()
