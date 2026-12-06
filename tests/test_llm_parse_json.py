import pytest

from src.llm_client import LLMError, _parse_json


def test_plain_object():
    assert _parse_json('{"score": 9}') == {"score": 9}


def test_fenced_object():
    assert _parse_json('```json\n{"score": 9}\n```') == {"score": 9}


def test_single_object_in_list_is_unwrapped():
    assert _parse_json('[{"score": 9, "verdict": "real"}]') == {"score": 9, "verdict": "real"}


@pytest.mark.parametrize("text", ['[{"a": 1}, {"b": 2}]', "[]", "[1]", '"text"', "42"])
def test_other_shapes_still_rejected(text):
    with pytest.raises(LLMError):
        _parse_json(text)
