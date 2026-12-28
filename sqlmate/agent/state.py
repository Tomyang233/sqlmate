"""运行节点与合法转移；轨迹只记录状态，不保存对话或评测答案。"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable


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
    AgentPhase.EXECUTING: {AgentPhase.GENERATING, AgentPhase.CLARIFYING, AgentPhase.FIXING, AgentPhase.FINISHED},
    AgentPhase.FIXING: {AgentPhase.EXECUTING, AgentPhase.FINISHED},
    AgentPhase.FINISHED: set(),
}


@dataclass
class AgentState:
    """每次调用独立创建；终态不可继续转移，不承担 checkpoint 或对话存储。

    ``on_transition`` 只在状态真正切换后触发，供服务层推送进度（阶段 6 SSE）；
    回调异常不改变状态，也不参与路由。
    """

    phase: AgentPhase = field(default=AgentPhase.INIT, init=False)
    _history: list[AgentPhase] = field(default_factory=lambda: [AgentPhase.INIT], init=False)
    on_transition: Callable[[AgentPhase], None] | None = None

    def transition(self, phase: AgentPhase) -> None:
        if phase not in _TRANSITIONS[self.phase]:
            raise ValueError(f"非法状态转移: {self.phase.value} -> {phase.value}")
        self.phase = phase
        self._history.append(phase)
        if self.on_transition is not None:
            self.on_transition(phase)

    @property
    def history(self) -> tuple[AgentPhase, ...]:
        return tuple(self._history)

    def finish(self) -> tuple[AgentPhase, ...]:
        self.transition(AgentPhase.FINISHED)
        return self.history
