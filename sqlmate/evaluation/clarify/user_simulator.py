"""M2 严格脚本化用户模拟器（阶段 4.3.1）。

把评测样本标注的真实意图（``ambiguity.slot`` / ``ambiguity.user_intent``）映射为
澄清协议内的选项 id，作为 ``run_clarification`` 的 ``answer_callback``。

严格模式（对应 G4 不把澄清成功率虚高）：

- 问对槽位且意图可唯一映射 → 返回真实 ``option_id``，记 ``matched``；
- 问错槽位（含 Clear / Edge 被误追问）→ **弃权返回 ``None``**，记 ``wrong_slot``，
  **不泄露**真实意图，也不让错误槽位的默认解释注入重生成（否则既可能巧合修对
  导致增益无法归因到「问对槽位」，也可能覆盖首轮正确答案造成退化）；编排循环
  收到 ``None`` 会保守回退基线；
- 问对槽位但意图无法映射 → 返回 ``None``，记 ``unmapped_intent``，由编排循环
  保守降级。

编排循环只消费选项 id，``outcome`` 仅供轨迹落盘（4.3.3）与汇总（4.3.4）读取。
模拟器只读取 ``slot`` / ``user_intent``，**不得读取 ``candidate_sqls``**（单测
``test_does_not_read_candidate_sqls`` 用爆炸属性守卫）。
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlmate.agent.clarify.protocol import ClarificationQuestion, ClarificationSlot
from .clarify_oracle import resolve_intent_option
from ..dataset.dataset import EvalSample

USER_SIMULATOR_VERSION = "v2"

# oracle 作答结果（轨迹落盘 / 汇总统计用）
OUTCOME_MATCHED = "matched"  # 问对槽位且意图可映射，返回真实选项
OUTCOME_WRONG_SLOT = "wrong_slot"  # 问错槽位（含 Clear/Edge 误追问），弃权返回 None
OUTCOME_UNMAPPED = "unmapped_intent"  # 问对槽位但意图无法映射，返回 None 让循环保守降级

ORACLE_OUTCOMES: tuple[str, ...] = (
    OUTCOME_MATCHED,
    OUTCOME_WRONG_SLOT,
    OUTCOME_UNMAPPED,
)


@dataclass(frozen=True)
class SimulatorAnswer:
    """一次作答：编排循环消费 ``option_id``，``outcome`` 供轨迹落盘。"""

    option_id: str | None
    outcome: str


class UserSimulator:
    """严格脚本化用户：按样本标注的真实意图作答，问错槽位不泄露意图。

    用法::

        sim = UserSimulator(sample)
        result = run_clarification(question, answer_callback=sim, gold_result=gold)
        outcome = sim.last_outcome  # 未落盘用；4.3.3 会写进 items.jsonl 的 clarify 块
    """

    def __init__(self, sample: EvalSample) -> None:
        self._sample = sample
        self._last_answer: SimulatorAnswer | None = None

    def respond(self, question: ClarificationQuestion) -> SimulatorAnswer:
        """返回 ``option_id + outcome``；不读取 ``ambiguity.candidate_sqls``。"""
        ambiguity = self._sample.ambiguity

        # Clear / Edge 或问错槽位：弃权（None），不泄露真实意图，也不让错误槽位的
        # 默认解释注入重生成去覆盖首轮终态。编排循环收到 None 会保守回退基线轮。
        if ambiguity is None or question.slot != ambiguity.slot:
            answer = SimulatorAnswer(
                option_id=None,
                outcome=OUTCOME_WRONG_SLOT,
            )
            self._last_answer = answer
            return answer

        # 问对槽位：查意图映射；无法唯一映射则弃权（None），由循环降级
        option_id = resolve_intent_option(question.slot, ambiguity.user_intent)
        if option_id is None:
            answer = SimulatorAnswer(option_id=None, outcome=OUTCOME_UNMAPPED)
        else:
            answer = SimulatorAnswer(option_id=option_id, outcome=OUTCOME_MATCHED)
        self._last_answer = answer
        return answer

    def __call__(self, question: ClarificationQuestion) -> str | None:
        """``answer_callback`` 适配器：只返回选项 id，供 ``run_clarification`` 消费。"""
        return self.respond(question).option_id

    @property
    def last_answer(self) -> SimulatorAnswer | None:
        """最近一次作答；未被追问时为 None。"""
        return self._last_answer

    @property
    def last_outcome(self) -> str | None:
        """最近一次作答的 outcome；未被追问时为 None。"""
        return self._last_answer.outcome if self._last_answer is not None else None


def outcome_for_sample(sample: EvalSample, asked_slot: ClarificationSlot) -> str:
    """离线判断某样本在被问及 ``asked_slot`` 时的 oracle outcome（不构造问题对象）。

    供校准 / 汇总侧在不跑循环时推算预期作答；与 ``UserSimulator.respond`` 同口径：
    只比对 ``ambiguity.slot`` 与解析 ``user_intent``，不读 ``candidate_sqls``。
    """
    ambiguity = sample.ambiguity
    if ambiguity is None or asked_slot != ambiguity.slot:
        return OUTCOME_WRONG_SLOT
    if resolve_intent_option(asked_slot, ambiguity.user_intent) is None:
        return OUTCOME_UNMAPPED
    return OUTCOME_MATCHED


__all__ = [
    "USER_SIMULATOR_VERSION",
    "OUTCOME_MATCHED",
    "OUTCOME_WRONG_SLOT",
    "OUTCOME_UNMAPPED",
    "ORACLE_OUTCOMES",
    "SimulatorAnswer",
    "UserSimulator",
    "outcome_for_sample",
]
