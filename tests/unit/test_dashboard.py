from beacon import server


def test_dashboard_serializes_only_safe_call_fields():
    row = {
        "ts": "2026-07-18T12:00:00+00:00",
        "endpoint": "/v1/messages",
        "model": "provider-model",
        "input_tok": 10,
        "output_tok": 5,
        "duration_ms": 100,
        "status": 200,
        "secret": "must not be serialized",
    }

    serialized = server._call_json(row)

    assert serialized == {
        "timestamp": "2026-07-18T12:00:00+00:00",
        "endpoint": "/v1/messages",
        "model": "provider-model",
        "input_tokens": 10,
        "output_tokens": 5,
        "duration_ms": 100,
        "status": 200,
    }
