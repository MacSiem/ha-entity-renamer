"""Committed-effect outcome for final post-effect verification fences."""
from __future__ import annotations

from dataclasses import replace
import logging

from .transaction import Refused

_LOGGER = logging.getLogger(__name__)

# Typed outcome when the committed effect stands but the final post-effect
# recorder/history fence could not re-confirm it (e.g. the recorder compiled
# new statistics metadata meanwhile). The durable journal already records the
# committed status; the reply must describe that state, not a refusal.
POST_EFFECT_HISTORY_UNVERIFIED = 'post_effect_history_unverified'


async def post_effect_history(session, snapshot, result):
    """Final history fence AFTER the coordinator committed ``result``.

    Pre-effect fences keep refusing. After the effect, a Refused fence cannot
    undo or deny the committed state, so the outcome keeps the committed status
    with a typed warning; the operation stays visible to recovery/inverse.
    """
    try:
        await session._final_loaded_history(snapshot)
    except Refused as error:
        _LOGGER.warning('Post-effect history verification unconfirmed for operation %s (%s): '
                        'state %s stands', result.operation_id,
                        error.args[0] if error.args else 'refused', result.status)
        return replace(result, reason=POST_EFFECT_HISTORY_UNVERIFIED)
    return result
