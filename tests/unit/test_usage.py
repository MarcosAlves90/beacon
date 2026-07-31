import json

from beacon.usage import Usage, estimate_cost, extract_model, extract_usage


def test_extracts_anthropic_usage_without_hiding_cache_tokens():
    usage = extract_usage(json.dumps({
        "model": "claude-test",
        "usage": {
            "input_tokens": 100,
            "cache_read_input_tokens": 50,
            "cache_creation_input_tokens": 25,
            "output_tokens": 20,
        },
    }).encode())

    assert usage == Usage(100, 50, 25, 20, "claude-test")


def test_extracts_openai_usage_aliases():
    usage = extract_usage(b'{"model":"gpt-test","usage":{"prompt_tokens":12,"completion_tokens":8}}')
    assert usage.input_tokens == 12
    assert usage.output_tokens == 8
    assert usage.model == "gpt-test"


def test_request_model_is_available_before_upstream_response():
    assert extract_model(b'{"model":"request-model","messages":[]}') == "request-model"
    assert extract_model(b'not-json') is None


def test_estimated_cost_is_local_and_model_specific():
    usage = Usage(1_000_000, 500_000, 250_000, 100_000, "m")
    pricing = {"m": {
        "input_per_million": 3,
        "cache_read_per_million": .3,
        "cache_write_per_million": 3.75,
        "output_per_million": 15,
    }}
    assert estimate_cost(usage, "m", pricing) == 5.5875
    assert estimate_cost(usage, "unknown", pricing) == 0
