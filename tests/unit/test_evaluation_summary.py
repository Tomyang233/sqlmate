from sqlmate.evaluation.results import EvalItem
from sqlmate.evaluation.summary import summarize


def test_partial_usage_does_not_invent_missing_or_zero_tokens():
    item = EvalItem(
        id='partial-usage', question='q', gold_sql='SELECT 1', max_turns=2,
        clarify_detection={'tokens': {'input_tokens': 2, 'output_tokens': 0}},
        attempts=[{'tokens': {'output_tokens': 3, 'total_tokens': None}}],
    )
    tokens = summarize([item])['clarify']['tokens']
    assert tokens == {
        'detection': {'input_tokens': 2, 'output_tokens': 0, 'total_tokens': 0},
        'first_turn': {'input_tokens': 0, 'output_tokens': 3, 'total_tokens': 0},
        'clarify_turns': {'input_tokens': 0, 'output_tokens': 0, 'total_tokens': 0},
        'total': {'input_tokens': 2, 'output_tokens': 3, 'total_tokens': 0},
    }
