"""M2 用户模拟器（阶段 4.3.1）：matched / wrong_slot / unmapped_intent 与不泄漏边界。"""

from __future__ import annotations

from pathlib import Path

from sqlmate.agent.clarify.protocol import build_question
from sqlmate.evaluation.clarify.clarify_oracle import resolve_intent_option
from sqlmate.evaluation.dataset.dataset import Ambiguity, EvalSample
from sqlmate.evaluation.clarify.user_simulator import (
    ORACLE_OUTCOMES,
    OUTCOME_MATCHED,
    OUTCOME_UNMAPPED,
    OUTCOME_WRONG_SLOT,
    USER_SIMULATOR_VERSION,
    SimulatorAnswer,
    UserSimulator,
    outcome_for_sample,
)

AGENT_DIR = Path(__file__).resolve().parents[2] / "sqlmate" / "agent"


def _ambig(slot: str, user_intent: str) -> Ambiguity:
    return Ambiguity(slot=slot, user_intent=user_intent, candidate_sqls=("SELECT 1", "SELECT 2"))


def _sample(category: str = "clear", ambiguity: Ambiguity | None = None) -> EvalSample:
    return EvalSample(
        id=f"{category}_001",
        question="测试问题",
        gold_sql="SELECT 1",
        category=category,
        ambiguity=ambiguity,
    )


# --- matched：问对槽位且意图可映射 -----------------------------------------------

def test_matched_returns_true_intent_option():
    sim = UserSimulator(_sample("ambiguous", _ambig("time_range", "近 30 天滚动窗口")))
    answer = sim.respond(build_question("time_range"))

    assert answer == SimulatorAnswer(option_id="rolling_30d", outcome=OUTCOME_MATCHED)
    assert answer.option_id == resolve_intent_option("time_range", "近 30 天滚动窗口")
    assert sim.last_outcome == OUTCOME_MATCHED


def test_matched_for_amount_basis():
    sim = UserSimulator(_sample("ambiguous", _ambig("amount_basis", "按支付金额 payment_value 统计")))
    answer = sim.respond(build_question("amount_basis"))

    assert answer.option_id == "payment_value"
    assert answer.outcome == OUTCOME_MATCHED


# --- wrong_slot：问错槽位弃权返回 None，不泄露真实意图 ----------------------------

def test_wrong_slot_abstains_and_does_not_leak_true_intent():
    # 真实意图是 time_range=rolling_30d，但被问 sales_amount
    sim = UserSimulator(_sample("ambiguous", _ambig("time_range", "滚动 30 天")))
    answer = sim.respond(build_question("sales_amount"))

    assert answer.outcome == OUTCOME_WRONG_SLOT
    # 弃权：既不返回所问问题（sales_amount）的默认项 goods_only，也不泄露真实意图
    assert answer.option_id is None
    assert answer.option_id != "goods_only"
    assert answer.option_id != "rolling_30d"


def test_wrong_slot_out_of_v1_ambiguous_sample():
    # 13 条非目标槽位样本（如 customer_grain）被问及 v1 槽位 → 一律 wrong_slot
    sim = UserSimulator(_sample("ambiguous", _ambig("customer_grain", "按唯一客户去重")))
    answer = sim.respond(build_question("time_range"))

    assert answer.outcome == OUTCOME_WRONG_SLOT
    assert answer.option_id is None  # 弃权，不返回所问问题默认项


def test_wrong_slot_clear_misclarified():
    sim = UserSimulator(_sample("clear", ambiguity=None))
    answer = sim.respond(build_question("null_policy"))

    assert answer.outcome == OUTCOME_WRONG_SLOT
    assert answer.option_id is None  # 弃权，不返回默认项 exclude_null


def test_wrong_slot_edge_misclarified():
    sim = UserSimulator(_sample("edge", ambiguity=None))
    answer = sim.respond(build_question("sales_volume"))

    assert answer.outcome == OUTCOME_WRONG_SLOT
    assert answer.option_id is None  # 弃权，不返回默认项 units


# --- unmapped_intent：问对槽位但意图无法映射 → None，让循环降级 -------------------

def test_unmapped_intent_returns_none():
    sim = UserSimulator(_sample("ambiguous", _ambig("time_range", "看情况再说")))
    answer = sim.respond(build_question("time_range"))

    assert answer.outcome == OUTCOME_UNMAPPED
    assert answer.option_id is None  # 编排循环会保守降级


# --- 适配器与轨迹 ----------------------------------------------------------------

def test_call_adapter_returns_option_id_only():
    sim = UserSimulator(_sample("ambiguous", _ambig("sales_amount", "含运费")))
    option_id = sim(build_question("sales_amount"))

    assert option_id == "with_freight"
    assert sim.last_answer is not None
    assert sim.last_answer.outcome == OUTCOME_MATCHED


def test_call_adapter_returns_none_for_wrong_slot():
    # wrong_slot 经适配器只吐 None，编排循环据此保守回退基线（不生成澄清轮）
    sim = UserSimulator(_sample("clear"))
    option_id = sim(build_question("sales_amount"))

    assert option_id is None
    assert sim.last_outcome == OUTCOME_WRONG_SLOT


def test_last_outcome_is_none_before_asked():
    sim = UserSimulator(_sample("clear"))
    assert sim.last_outcome is None
    assert sim.last_answer is None


def test_respond_is_deterministic():
    sim = UserSimulator(_sample("ambiguous", _ambig("aggregation_grain", "先按订单聚合再平均")))
    first = sim.respond(build_question("aggregation_grain"))
    second = sim.respond(build_question("aggregation_grain"))

    assert first == second


# --- 不泄漏边界：不得读取 candidate_sqls -----------------------------------------

class _ExplodingAmbiguity:
    """读取 candidate_sqls 会爆炸，用于守卫模拟器不得访问该字段。"""

    slot = "time_range"
    user_intent = "滚动 30 天窗口"

    @property
    def candidate_sqls(self):  # type: ignore[override]
        raise AssertionError("user simulator must not read candidate_sqls")


def test_does_not_read_candidate_sqls():
    sample = EvalSample(
        id="ambiguous_001",
        question="q",
        gold_sql="SELECT 1",
        category="ambiguous",
        ambiguity=_ExplodingAmbiguity(),  # type: ignore[arg-type]
    )
    sim = UserSimulator(sample)
    answer = sim.respond(build_question("time_range"))

    assert answer.option_id == "rolling_30d"
    assert answer.outcome == OUTCOME_MATCHED


# --- outcome_for_sample 与 respond 同口径 ----------------------------------------

def test_outcome_for_sample_matches_respond():
    sample = _sample("ambiguous", _ambig("time_range", "自然月日历月"))
    assert outcome_for_sample(sample, "time_range") == OUTCOME_MATCHED
    assert outcome_for_sample(sample, "sales_amount") == OUTCOME_WRONG_SLOT
    assert outcome_for_sample(sample, "time_range") == UserSimulator(sample).respond(
        build_question("time_range")
    ).outcome


def test_outcome_for_sample_unmapped():
    sample = _sample("ambiguous", _ambig("null_policy", "无所谓"))
    assert outcome_for_sample(sample, "null_policy") == OUTCOME_UNMAPPED


def test_outcome_constants_complete():
    assert set(ORACLE_OUTCOMES) == {OUTCOME_MATCHED, OUTCOME_WRONG_SLOT, OUTCOME_UNMAPPED}
    assert USER_SIMULATOR_VERSION == "v2"


# --- 生成链路不得引入模拟器（读 gold 标注，只能在评测侧） -------------------------

def test_agent_runtime_does_not_import_user_simulator():
    import ast

    offenders: list[str] = []
    for path in AGENT_DIR.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                if any("user_simulator" in (alias.name or "") for alias in node.names):
                    offenders.append(path.name)
            elif isinstance(node, ast.ImportFrom):
                if node.module and "user_simulator" in node.module:
                    offenders.append(path.name)
    assert offenders == []
