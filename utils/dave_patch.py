from __future__ import annotations
import logging

log = logging.getLogger(__name__)
_PATCHED = False


def apply_dave_patch() -> None:
    """Work around Rapptz/discord.py#10557 where DAVE transitions are acked without updating davey ratchets."""
    global _PATCHED
    if _PATCHED:
        return

    try:
        from discord.gateway import DiscordVoiceWebSocket
        from discord.voice_state import VoiceConnectionState
    except ImportError:
        return

    orig_send_ready = getattr(DiscordVoiceWebSocket, "send_transition_ready", None)
    orig_execute = getattr(VoiceConnectionState, "_execute_transition", None)
    if orig_send_ready is None or orig_execute is None:
        return

    async def patched_send_transition_ready(self, transition_id: int) -> None:
        state = getattr(self, "_connection", None)
        if state is not None:
            dave_session = getattr(state, "dave_session", None)
            pending = getattr(state, "dave_pending_transitions", {})
            if dave_session is not None and hasattr(dave_session, "prepare_transition"):
                protocol_version = pending.get(transition_id, getattr(state, "dave_protocol_version", 1))
                try:
                    dave_session.prepare_transition(transition_id, protocol_version)
                    log.info("DAVE prepare_transition(id=%s, version=%s)", transition_id, protocol_version)
                except Exception as exc:
                    log.debug("DAVE prepare_transition skipped/failed for id=%s: %s", transition_id, exc)
        await orig_send_ready(self, transition_id)

    async def patched_execute_transition(self, transition_id: int) -> None:
        dave_session = getattr(self, "dave_session", None)
        pending = getattr(self, "dave_pending_transitions", {})
        protocol_version = pending.get(transition_id, getattr(self, "dave_protocol_version", 1))
        await orig_execute(self, transition_id)
        if dave_session is not None:
            if hasattr(dave_session, "prepare_transition") and transition_id != 0:
                try:
                    dave_session.prepare_transition(transition_id, protocol_version)
                except Exception:
                    pass
            if hasattr(dave_session, "execute_transition"):
                try:
                    executed = dave_session.execute_transition(transition_id)
                    log.info("DAVE execute_transition(id=%s) -> %s", transition_id, executed)
                except Exception as exc:
                    log.debug("DAVE execute_transition skipped/failed for id=%s: %s", transition_id, exc)

    DiscordVoiceWebSocket.send_transition_ready = patched_send_transition_ready  # type: ignore[method-assign]
    VoiceConnectionState._execute_transition = patched_execute_transition  # type: ignore[method-assign]
    _PATCHED = True
    log.info("Applied discord.py DAVE transition patch")
