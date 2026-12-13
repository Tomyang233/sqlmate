"""运行节点与合法转移；轨迹只记录状态，不保存对话或评测答案。"""
from dataclasses import dataclass, field
from enum import Enum


class AgentPhase(str, Enum):
    INIT = "INIT"
    DETECTING = "DETECTING"
    CLARIFYING = "CLARIFYING"
    GENERATING = "GENERATING"
    EXECUTING = "EXECUTING"
    FIXING = "FIXING"
    FINISHED = "FINISHED"


_TRANSITIONS = {
    AgentPhase.INIT: {AgentPhase.DETECTING, AgentPhase.GENERATING, AgentPhase.FIXING},
    AgentPhase.DETECTING: {AgentPhase.GENERATING},
    AgentPhase.CLARIFYING: {AgentPhase.GENERATING, AgentPhase.FINISHED},
    AgentPhase.GENERATING: {AgentPhase.EXECUTING, AgentPhase.CLARIFYING, AgentPhase.FINISHED},
    AgentPhase.EXECUTING: {AgentPhase.CLARIFYING, AgentPhase.FIXING, AgentPhase.FINISHED},
    AgentPhase.FIXING: {AgentPhase.EXECUTING, AgentPhase.FINISHED},
    AgentPhase.FINISHED: set(),
}


@dataclass
class AgentState:
    """每次调用独立创建；终态不可继续转移，不承担 checkpoint 或对话存储。"""

    phase: AgentPhase = field(default=AgentPhase.INIT, init=False)
    _history: list[AgentPhase] = field(default_factory=lambda: [AgentPhase.INIT], init=False)

    def transition(self, phase: AgentPhase) -> None:
        if phase not in _TRANSITIONS[self.phase]:
            raise ValueError(f"非法状态转移: {self.phase.value} -> {phase.value}")
        self.phase = phase
        self._history.append(phase)

    @property
    def history(self) -> tuple[AgentPhase, ...]:
        return tuple(self._history)

    def finish(self) -> tuple[AgentPhase, ...]:
        self.transition(AgentPhase.FINISHED)
        return self.history
