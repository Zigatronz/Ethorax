from __future__ import annotations

from core.ui.chat.center_pane.turn_controller.clarification import TurnClarificationMixin
from core.ui.chat.center_pane.turn_controller.lifecycle import TurnLifecycleMixin
from core.ui.chat.center_pane.turn_controller.modes import TurnModesMixin
from core.ui.chat.center_pane.turn_controller.pruning import TurnPruningMixin
from core.ui.chat.center_pane.turn_controller.react_loop import TurnReactLoopMixin
from core.ui.chat.center_pane.turn_controller.submit import TurnSubmitMixin


class CenterPaneTurnControllerMixin(
    TurnLifecycleMixin,
    TurnSubmitMixin,
    TurnModesMixin,
    TurnReactLoopMixin,
    TurnClarificationMixin,
    TurnPruningMixin,
):
    # Composes the modular turn controller mixins.
    pass
