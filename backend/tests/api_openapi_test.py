"""OpenAPI wiring smoke tests that do not require a database connection."""
from src.app import app


def test_app_exports_meter_set_and_notice_routes():
    paths = set(app.openapi()["paths"])
    expected = {
        "/api/meter-sets",
        "/api/meter-sets/{meter_set_id}",
        "/api/meter-sets/{meter_set_id}/notices",
        "/api/meter-sets/{meter_set_id}/notices/{notice_id}/sign",
        "/api/meter-sets/{meter_set_id}/notices/{notice_id}/withdrawal",
        "/api/meter-sets/{meter_set_id}/notices/{notice_id}/withdrawal/confirm",
        "/api/meter-sets/{meter_set_id}/notices/{notice_id}/withdrawal/reject",
        "/api/meter-sets/{meter_set_id}/time-syncs",
        "/api/meter-sets/{meter_set_id}/time-syncs/replacement",
    }
    assert expected <= paths


def test_legacy_workflow_routes_remain_registered():
    paths = set(app.openapi()["paths"])
    assert "/api/workflow" in paths
    assert "/api/runs" in paths
    assert "/api/compost-station-shift-log" in paths


def test_meter_set_input_schema_documents_sync_and_offset_fields():
    schema = app.openapi()["components"]["schemas"]["MeterSetInput"]
    properties = schema["properties"]
    assert set(properties) >= {"name", "meters", "time_syncs", "parameters"}
    meter_log = app.openapi()["components"]["schemas"]["MeterLogInput"]["properties"]
    assert "allowed_offsets" in meter_log and "rows" in meter_log
