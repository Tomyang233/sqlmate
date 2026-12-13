"""当前澄清节点的白名单上下文；不接受历史消息、候选 SQL 或旧回答。"""
from dataclasses import dataclass

from sqlmate.agent.clarify.protocol import ClarificationSlot, build_question


@dataclass(frozen=True)
class ClarificationContext:
    slot: ClarificationSlot
    latest_answer: str

    def to_prompt(self) -> str:
        question = build_question(self.slot)
        selected = next((option for option in question.options if option.id == self.latest_answer), None)
        if selected is None:
            raise ValueError("回答不属于当前歧义点的合法选项")
        return (
            f"当前歧义点：{question.question}\n"
            f"用户最新回答：{selected.label}\n"
            f"对应口径：{selected.interpretation}。"
            "只按该口径解释问题，输出列与问题要求保持一致，不要额外增加列。"
        )
