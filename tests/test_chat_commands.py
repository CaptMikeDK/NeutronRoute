"""Tests for chat_commands.ChatCommands: SendText matching, tokenising, dispatch."""

from __future__ import annotations

from chat_commands import DEFAULT_PREFIX, HELP_LINES, ChatCommands, _normalise_prefix


class Recorder:
    """Records handler invocations with their arguments."""

    def __init__(self):
        self.calls: list[tuple[str, tuple]] = []

    def zero_arg(self, name):
        def handler():
            self.calls.append((name, ()))

        return handler

    def help_handler(self, name="help"):
        def handler(lines):
            self.calls.append((name, (lines,)))

        return handler


def _sendtext(message, **extra):
    entry = {"event": "SendText", "Message": message}
    entry.update(extra)
    return entry


def _commands(**overrides):
    rec = Recorder()
    handlers = {
        "plot": rec.zero_arg("plot"),
        "yes": rec.zero_arg("yes"),
        "no": rec.zero_arg("no"),
        "cancel": rec.zero_arg("cancel"),
        "status": rec.help_handler("status"),
        "help": rec.help_handler("help"),
    }
    handlers.update(overrides)
    return ChatCommands(handlers), rec


class TestNormalisePrefix:
    def test_empty_gives_default(self):
        assert _normalise_prefix("") == DEFAULT_PREFIX
        assert _normalise_prefix("   ") == DEFAULT_PREFIX
        assert _normalise_prefix(None) == DEFAULT_PREFIX

    def test_adds_bang(self):
        assert _normalise_prefix("nr") == "!nr"

    def test_lowercases(self):
        assert _normalise_prefix("!NR") == "!nr"

    def test_keeps_existing_bang(self):
        assert _normalise_prefix("!ovr") == "!ovr"


class TestHandleEntryMatching:
    def test_sendtext_command_matches(self):
        chat, rec = _commands()
        assert chat.handle_entry(_sendtext("!nr plot")) is True
        assert rec.calls == [("plot", ())]

    def test_case_insensitive(self):
        chat, rec = _commands()
        assert chat.handle_entry(_sendtext("!NR PLOT")) is True
        assert rec.calls == [("plot", ())]

    def test_leading_trailing_whitespace_tolerated(self):
        chat, rec = _commands()
        assert chat.handle_entry(_sendtext("  !nr yes  ")) is True
        assert rec.calls == [("yes", ())]

    def test_non_sendtext_ignored(self):
        chat, rec = _commands()
        assert chat.handle_entry({"event": "ReceiveText", "From": "X", "Message": "!nr plot"}) is False
        assert chat.handle_entry({"event": "Location", "Message": "!nr plot"}) is False
        assert rec.calls == []

    def test_from_field_rejected(self):
        # Defensive: ReceiveText carries From; even mislabelled it must not match.
        chat, rec = _commands()
        assert chat.handle_entry(_sendtext("!nr plot", From="Someone")) is False
        assert rec.calls == []

    def test_non_string_message_ignored(self):
        chat, rec = _commands()
        assert chat.handle_entry({"event": "SendText", "Message": 42}) is False
        assert rec.calls == []

    def test_other_prefix_ignored(self):
        chat, rec = _commands()
        assert chat.handle_entry(_sendtext("!ovr plot")) is False
        assert rec.calls == []

    def test_plain_text_ignored(self):
        chat, rec = _commands()
        assert chat.handle_entry(_sendtext("hello everyone")) is False
        assert rec.calls == []

    def test_custom_prefix(self):
        rec = Recorder()
        chat = ChatCommands({"plot": rec.zero_arg("plot")}, prefix="!myroute")
        assert chat.handle_entry(_sendtext("!myroute plot")) is True
        assert chat.handle_entry(_sendtext("!nr plot")) is False
        assert rec.calls == [("plot", ())]


class TestDispatch:
    def test_bare_prefix_shows_help(self):
        chat, rec = _commands()
        assert chat.handle_entry(_sendtext("!nr")) is True
        assert rec.calls == [("help", (HELP_LINES,))]

    def test_prefix_with_only_whitespace_shows_help(self):
        chat, rec = _commands()
        assert chat.handle_entry(_sendtext("!nr    ")) is True
        assert rec.calls == [("help", (HELP_LINES,))]

    def test_unknown_command_shows_help(self):
        chat, rec = _commands()
        assert chat.handle_entry(_sendtext("!nr frobnicate")) is True
        assert rec.calls == [("help", (HELP_LINES,))]

    def test_status_receives_help_lines(self):
        chat, rec = _commands()
        assert chat.handle_entry(_sendtext("!nr status")) is True
        assert rec.calls == [("status", (HELP_LINES,))]

    def test_help_receives_help_lines(self):
        chat, rec = _commands()
        assert chat.handle_entry(_sendtext("!nr help")) is True
        assert rec.calls == [("help", (HELP_LINES,))]

    def test_zero_arg_commands_get_no_arguments(self):
        chat, rec = _commands()
        for cmd in ("plot", "yes", "no", "cancel"):
            rec.calls.clear()
            chat.handle_entry(_sendtext(f"!nr {cmd}"))
            assert rec.calls == [(cmd, ())]

    def test_extra_arguments_ignored(self):
        chat, rec = _commands()
        assert chat.handle_entry(_sendtext("!nr plot Sol")) is True
        assert rec.calls == [("plot", ())]

    def test_action_case_insensitive(self):
        chat, rec = _commands()
        assert chat.handle_entry(_sendtext("!nr CaNcEl")) is True
        assert rec.calls == [("cancel", ())]

    def test_missing_handler_returns_true_without_call(self):
        rec = Recorder()
        chat = ChatCommands({"plot": rec.zero_arg("plot")})  # no "yes" handler
        assert chat.handle_entry(_sendtext("!nr yes")) is True
        assert rec.calls == []

    def test_handler_exception_swallowed(self):
        def boom():
            raise RuntimeError("handler exploded")

        chat, _ = _commands(plot=boom)
        assert chat.handle_entry(_sendtext("!nr plot")) is True  # must not propagate

    def test_help_lines_is_seven_tuple(self):
        assert isinstance(HELP_LINES, tuple)
        assert len(HELP_LINES) == 7
        assert HELP_LINES[0] == "NeutronRoute commands:"

    def test_shlex_tokenisation_with_quotes(self):
        # shlex handles quoted content; the first token still dispatches.
        chat, rec = _commands()
        assert chat.handle_entry(_sendtext('!nr "plot"')) is True
        assert rec.calls == [("plot", ())]

    def test_unbalanced_quote_falls_back_to_split(self):
        chat, rec = _commands()
        # shlex.split raises ValueError on unbalanced quotes -> .split() fallback.
        assert chat.handle_entry(_sendtext("!nr plot 'unclosed")) is True
        assert rec.calls == [("plot", ())]
