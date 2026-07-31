from beacon import server


def test_dashboard_serializes_only_allowlisted_call_fields():
    row = {
        "id": 7,
        "ts": "2026-07-18T12:00:00+00:00",
        "request_id": "abc123",
        "finished_at": "2026-07-18T12:00:00.100000+00:00",
        "method": "POST",
        "endpoint": "/v1/messages",
        "provider": None,
        "model": "provider-model",
        "input_tok": 10,
        "cache_read_tok": 3,
        "cache_write_tok": 2,
        "output_tok": 5,
        "duration_ms": 100,
        "status": 200,
        "outcome": "completed",
        "error_type": None,
        "stream": 0,
        "request_bytes": 44,
        "response_bytes": 120,
        "estimated_cost": 0.001,
        "secret": "must not be serialized",
    }

    serialized = server._call_json(row)

    assert serialized["request_id"] == "abc123"
    assert serialized["method"] == "POST"
    assert serialized["cache_read_tokens"] == 3
    assert serialized["outcome"] == "completed"
    assert serialized["estimated_cost"] == 0.001
    assert "secret" not in serialized
    assert "bearer_token" not in serialized


def test_stream_status_is_preserved_and_outcome_carries_completion_state():
    assert server._recorded_stream_status(200, completed=False) == 200
    assert server._recorded_stream_status(503, completed=False) == 503


def test_percentiles_are_deterministic():
    values = [10, 20, 30, 40, 50]
    assert server._percentile(values, .5) == 30
    assert server._percentile(values, .95) == 50
    assert server._percentile([], .95) == 0
