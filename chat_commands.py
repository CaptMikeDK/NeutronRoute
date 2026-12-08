"""In-game chat command handling for the NeutronRoute plugin (``!nr``).

Mirrors EDMCModernOverlay's ``JournalCommandHelper.handle_entry`` pattern
(overlay_plugin/journal_commands.py:137-166): watch journal ``SendText``
events, match a case-insensitive bang prefix, tokenise the remainder with
:mod:`shlex`, and dispatch on the first token.

Journal contract (verified against the Elite Dangerous journal schemas,
schemas.edomh.nl):

* ``SendText`` is written when the *local* CMDR sends a chat message. Its
  fields are ``To`` / ``To_Localised`` / ``Message`` / ``Sent`` - there is
  no ``From`` field.
* Messages received from other players or NPCs arrive as a separate
  ``ReceiveText`` event (which does carry ``From``), so they never match
  here. A defensive ``From`` check is kept anyway.

Commands (namespace ``!nr`` to avoid clashing with other plugins):

* ``!nr plot``   - plot a neutron route to the current game-route destination
* ``!nr yes``    - confirm the ask-first prompt (same as ``plot``)
* ``!nr no``     - dismiss the ask-first prompt for this destination
* ``!nr cancel`` - cancel the active neutron route
* ``!nr status`` - report the current route status
* ``!nr help``   - list the commands

The actual command effects live in load.py; this module only parses and
dispatches, with every handler injected so it is fully unit-testable.
"""

from __future__ import annotations

import logging
import shlex
from collections.abc import Callable, Mapping
from typing import Any

log = logging.getLogger("NeutronRoute")

DEFAULT_PREFIX = "!nr"

HELP_LINES = (
    "NeutronRoute commands:",
    "!nr plot    - plot a neutron route to your game destination",
    "!nr yes     - confirm the plot prompt",
    "!nr no      - dismiss the plot prompt",
    "!nr cancel  - cancel the active neutron route",
    "!nr status  - show the current route status",
    "!nr help    - show this help",
)

# Actions that take no argument.
_SIMPLE_ACTIONS = frozenset({"plot", "yes", "no", "cancel", "status", "help"})


def _normalise_prefix(value: str) -> str:
    """Lower-case and ensure a leading ``!`` (mirrors journal_commands.py)."""
    text = (value or "").strip()
    if not text:
        return DEFAULT_PREFIX
    if not text.startswith("!"):
        text = "!" + text
    return text.lower()


class ChatCommands:
    """Parse ``!nr`` SendText journal entries and dispatch to handlers.

    Parameters
    ----------
    handlers:
        Mapping of action name -> callable. ``plot`` / ``yes`` / ``no`` /
        ``cancel`` are zero-argument callables. ``status`` and ``help``
        receive a single ``Sequence[str]`` of reply lines to emit.
    prefix:
        Command prefix; normalised to lower-case starting with ``!``.
    """

    def __init__(
        self,
        handlers: Mapping[str, Callable[..., None]],
        *,
        prefix: str = DEFAULT_PREFIX,
    ) -> None:
        self._prefix = _normalise_prefix(prefix)
        self._handlers = dict(handlers)

    # Public API ---------------------------------------------------------

    def handle_entry(self, entry: Mapping[str, Any]) -> bool:
        """Attempt to process a ``SendText`` journal entry.

        Returns ``True`` when the entry contained a supported command
        (whether or not the action itself succeeded).
        """
        if (entry.get("event") or "").lower() != "sendtext":
            return False
        # Defensive: received messages carry a From field (ReceiveText);
        # SendText itself never does, per the journal schema.
        if "From" in entry:
            return False
        raw_message = entry.get("Message")
        if not isinstance(raw_message, str):
            return False
        message = raw_message.strip()
        if not message.lower().startswith(self._prefix):
            return False
        content = message[len(self._prefix) :].strip()
        if content:
            try:
                tokens = shlex.split(content)
            except ValueError:
                tokens = content.split()
        else:
            tokens = []
        return self._dispatch(tokens)

    # Implementation details ---------------------------------------------

    def _dispatch(self, tokens: list[str]) -> bool:
        if not tokens:
            self._emit_help()
            return True
        action = tokens[0].lower()
        if action not in _SIMPLE_ACTIONS:
            log.debug("Ignoring unknown NeutronRoute command: %s", action)
            self._emit_help()
            return True
        handler = self._handlers.get(action)
        if handler is None:
            log.debug("No handler registered for NeutronRoute action: %s", action)
            return True
        try:
            if action in ("status", "help"):
                handler(HELP_LINES)
            else:
                handler()
        except Exception:  # pragma: no cover - defensive guard
            log.exception("NeutronRoute command handler failed: %s", action)
        return True

    def _emit_help(self) -> None:
        handler = self._handlers.get("help")
        if handler is not None:
            try:
                handler(HELP_LINES)
            except Exception:  # pragma: no cover - defensive guard
                log.exception("NeutronRoute help handler failed")
