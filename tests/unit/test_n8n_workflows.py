import json
import re
from pathlib import Path
from typing import Any

WORKFLOWS_DIR = Path(__file__).resolve().parents[2] / "workflows" / "n8n"
INTAKE_WORKFLOW_PATH = WORKFLOWS_DIR / "ap-invoice-intake.workflow.json"
ERROR_WORKFLOW_PATH = WORKFLOWS_DIR / "ap-invoice-error-handler.workflow.json"
EMAIL_WORKFLOW_PATH = WORKFLOWS_DIR / "ap-invoice-email-intake.workflow.json"

SECRET_PATTERNS = (
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"https://discord(?:app)?\.com/api/webhooks/\d+/"),
    re.compile(r"https://hooks\.slack\.com/services/"),
)


def _load_workflow(path: Path) -> dict[str, Any]:
    assert path.is_file(), f"Missing workflow file: {path}"
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _nodes_by_type(workflow: dict[str, Any], node_type: str) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = workflow["nodes"]
    return [node for node in nodes if node.get("type") == node_type]


def _assert_valid_graph(workflow: dict[str, Any]) -> None:
    nodes = workflow.get("nodes")
    connections = workflow.get("connections")
    assert isinstance(nodes, list) and len(nodes) > 0
    assert isinstance(connections, dict) and len(connections) > 0

    node_names = [node["name"] for node in nodes]
    node_ids = [node["id"] for node in nodes]
    assert len(node_names) == len(set(node_names)), "Duplicate node names detected"
    assert len(node_ids) == len(set(node_ids)), "Duplicate node IDs detected"

    valid_names = set(node_names)
    for source_name, outputs in connections.items():
        assert source_name in valid_names, f"Unknown connection source: {source_name}"
        main_branches = outputs.get("main", [])
        assert isinstance(main_branches, list)
        for branch in main_branches:
            for target in branch:
                assert target["node"] in valid_names, f"Unknown target node: {target['node']}"


def _assert_no_hardcoded_secrets(path: Path) -> None:
    raw_text = path.read_text(encoding="utf-8")
    for pattern in SECRET_PATTERNS:
        assert pattern.search(raw_text) is None, (
            f"Potential hardcoded secret matched {pattern.pattern} in {path.name}"
        )


def test_intake_workflow_structure_and_required_nodes() -> None:
    workflow = _load_workflow(INTAKE_WORKFLOW_PATH)
    error_workflow = _load_workflow(ERROR_WORKFLOW_PATH)

    assert workflow["name"] == "PEB AP Invoice Intake -> FastAPI AI -> Alert"
    _assert_valid_graph(workflow)

    settings = workflow["settings"]
    assert settings["executionOrder"] == "v1"
    assert settings["saveManualExecutions"] is True
    assert settings["errorWorkflow"] == error_workflow["name"]

    webhook_nodes = _nodes_by_type(workflow, "n8n-nodes-base.webhook")
    http_nodes = _nodes_by_type(workflow, "n8n-nodes-base.httpRequest")
    switch_nodes = _nodes_by_type(workflow, "n8n-nodes-base.switch")
    respond_nodes = _nodes_by_type(workflow, "n8n-nodes-base.respondToWebhook")

    assert len(webhook_nodes) == 1
    assert webhook_nodes[0]["parameters"]["httpMethod"] == "POST"
    assert webhook_nodes[0]["parameters"]["path"] == "ap-invoice-intake"
    assert webhook_nodes[0]["parameters"]["responseMode"] == "responseNode"

    assert len(switch_nodes) == 1
    switch_name = switch_nodes[0]["name"]
    switch_outputs = workflow["connections"][switch_name]["main"]
    assert len(switch_outputs) == 4

    # Regression N1: binaryPropertyName renamed the multipart field to `file0` and
    # binaryData swallowed the whole body, so the HTTP node found no binary `file`.
    webhook_options = webhook_nodes[0]["parameters"].get("options", {})
    assert "binaryPropertyName" not in webhook_options
    assert "binaryData" not in webhook_options

    switch_serialized = json.dumps(switch_nodes[0]["parameters"])
    assert "SUBMITTED" in switch_serialized
    assert "linked_invoice_status" in switch_serialized
    assert "AUTO_VALIDATED" in switch_serialized
    assert "NEEDS_FINANCE_REVIEW" in switch_serialized
    assert "MANUAL_ENTRY" in switch_serialized

    # Each ledger-status rule must route on the real 3-way-match result (linked_invoice_status),
    # not only on the stateless math preview.
    rules = switch_nodes[0]["parameters"]["rules"]["values"]
    for outcome in ("AUTO_VALIDATED", "NEEDS_FINANCE_REVIEW"):
        rule = next(r for r in rules if outcome in json.dumps(r))
        status_conditions = [
            c for c in rule["conditions"]["conditions"] if c["rightValue"] == outcome
        ]
        assert len(status_conditions) == 1
        assert "linked_invoice_status" in status_conditions[0]["leftValue"]

    assert len(respond_nodes) == 1
    response_body = str(respond_nodes[0]["parameters"]["responseBody"])
    for expected_key in (
        "ok",
        "extraction_id",
        "status",
        "linked_invoice_id",
        "linked_invoice_status",
        "deduplicated",
    ):
        assert expected_key in response_body

    assert len(http_nodes) >= 4


def test_intake_fastapi_node_contract_and_env_auth() -> None:
    workflow = _load_workflow(INTAKE_WORKFLOW_PATH)
    http_nodes = _nodes_by_type(workflow, "n8n-nodes-base.httpRequest")

    fastapi_nodes = [
        node
        for node in http_nodes
        if "/api/v1/ai-extraction/invoices" in str(node["parameters"].get("url", ""))
    ]
    assert len(fastapi_nodes) == 1
    fastapi_node = fastapi_nodes[0]
    params = fastapi_node["parameters"]

    assert params["method"] == "POST"
    assert "auto_submit=true" in params["url"]
    assert params["contentType"] == "multipart-form-data"
    assert fastapi_node.get("retryOnFail") is True
    assert fastapi_node.get("maxTries") == 3
    assert fastapi_node.get("waitBetweenTries") == 2000
    assert params["options"]["timeout"] == 30000

    headers = params["headerParameters"]["parameters"]
    api_key_headers = [h for h in headers if h["name"] == "X-API-Key"]
    assert len(api_key_headers) == 1
    assert "$env.FINANCE_N8N_API_KEY" in api_key_headers[0]["value"]

    body_fields = params["bodyParameters"]["parameters"]
    file_fields = [field for field in body_fields if field.get("name") == "file"]
    assert len(file_fields) == 1
    assert file_fields[0]["parameterType"] == "formBinaryData"

    alert_nodes = [
        node
        for node in http_nodes
        if "$env.OPS_ALERT_WEBHOOK_URL" in str(node["parameters"].get("url", ""))
    ]
    assert len(alert_nodes) == 3
    for alert_node in alert_nodes:
        assert alert_node.get("continueOnFail") is True
        body_expr = str(alert_node["parameters"]["jsonBody"])
        for field in ("severity", "status", "invoice_id", "file_sha256", "validation_errors"):
            assert field in body_expr
        # Deep link into the React portal (served by the BFF), never the removed /hitl page.
        assert "$env.PORTAL_BASE_URL + '/invoices/'" in body_expr
        assert "/hitl" not in body_expr


def test_error_handler_workflow_structure_and_incident_alert() -> None:
    workflow = _load_workflow(ERROR_WORKFLOW_PATH)

    assert workflow["name"] == "PEB AP Invoice Error Handler"
    _assert_valid_graph(workflow)

    error_triggers = _nodes_by_type(workflow, "n8n-nodes-base.errorTrigger")
    set_nodes = _nodes_by_type(workflow, "n8n-nodes-base.set")
    http_nodes = _nodes_by_type(workflow, "n8n-nodes-base.httpRequest")

    assert len(error_triggers) == 1
    assert len(set_nodes) == 1
    assert len(http_nodes) == 1

    alert_params = http_nodes[0]["parameters"]
    assert alert_params["method"] == "POST"
    assert "$env.OPS_ALERT_WEBHOOK_URL" in str(alert_params["url"])
    assert http_nodes[0].get("continueOnFail") is True

    alert_body = str(alert_params["jsonBody"])
    for field in ("workflow_name", "failed_node", "error_message", "execution_id", "execution_url"):
        assert field in alert_body


def test_workflows_contain_no_hardcoded_secrets() -> None:
    _assert_no_hardcoded_secrets(INTAKE_WORKFLOW_PATH)
    _assert_no_hardcoded_secrets(ERROR_WORKFLOW_PATH)
    _assert_no_hardcoded_secrets(EMAIL_WORKFLOW_PATH)


def test_reupload_of_already_processed_invoice_skips_alerts() -> None:
    """Regression: re-uploading the file of an APPROVED/REJECTED/POSTED_TO_ERP invoice returns
    status=SUBMITTED + deduplicated, which matched neither rule and fell through to the
    MANUAL_ENTRY fallback, firing a false high-severity "AI below threshold" alert.
    """
    workflow = _load_workflow(INTAKE_WORKFLOW_PATH)
    switch = _nodes_by_type(workflow, "n8n-nodes-base.switch")[0]
    rules = switch["parameters"]["rules"]["values"]
    outputs = workflow["connections"][switch["name"]]["main"]
    respond_name = _nodes_by_type(workflow, "n8n-nodes-base.respondToWebhook")[0]["name"]

    final_rules = [
        index
        for index, rule in enumerate(rules)
        if all(status in json.dumps(rule) for status in ("APPROVED", "REJECTED", "POSTED_TO_ERP"))
    ]
    assert len(final_rules) == 1, "Switch needs one rule for already-processed invoices"
    final_index = final_rules[0]
    rule_conditions = rules[final_index]["conditions"]["conditions"]
    assert any(c["rightValue"] == "SUBMITTED" for c in rule_conditions)
    assert [target["node"] for target in outputs[final_index]] == [respond_name]

    # The fallback (last output) still alerts for genuine MANUAL_ENTRY results.
    fallback_targets = [target["node"] for target in outputs[len(rules)]]
    assert fallback_targets == ["Notify Ops / Finance (Manual Entry)"]


def test_email_intake_workflow_structure_and_nodes() -> None:
    workflow = _load_workflow(EMAIL_WORKFLOW_PATH)
    error_workflow = _load_workflow(ERROR_WORKFLOW_PATH)

    assert workflow["name"] == "PEB AP Invoice Email Intake"
    _assert_valid_graph(workflow)
    assert workflow["settings"]["errorWorkflow"] == error_workflow["name"]

    email_triggers = _nodes_by_type(workflow, "n8n-nodes-base.emailReadImap")
    assert len(email_triggers) == 1
    params = email_triggers[0]["parameters"]
    assert params["mailbox"] == "INBOX"
    assert params["postProcessAction"] == "read"
    assert params["format"] == "resolved"
    assert "UNSEEN" in str(params["options"]["customEmailConfig"])
    # IMAP secrets live only in n8n Credentials: the GitOps file carries a
    # placeholder reference, never a host password.
    credential = email_triggers[0]["credentials"]["imap"]
    assert credential["id"] == "REPLACE_WITH_GREENMAIL_CREDENTIAL_ID"
    assert "greenmail" in credential["name"].lower()

    code_nodes = _nodes_by_type(workflow, "n8n-nodes-base.code")
    joined_code = "\n".join(str(n["parameters"].get("jsCode", "")) for n in code_nodes)
    assert ".zip" in joined_code
    assert "10 * 1024" in joined_code  # signature-logo size filter
    assert "messageId" in joined_code  # per-message grouping
    assert ".xml" in joined_code  # XML-priority selection
    assert "$input.all()" in joined_code  # Code-node API (not legacy _input)

    unzip_nodes = _nodes_by_type(workflow, "n8n-nodes-base.compression")
    assert len(unzip_nodes) == 1
    assert unzip_nodes[0]["parameters"]["operation"] == "decompress"

    http_nodes = _nodes_by_type(workflow, "n8n-nodes-base.httpRequest")
    assert len(http_nodes) == 1
    assert http_nodes[0]["parameters"]["url"].endswith("/webhook/ap-invoice-intake")
    assert http_nodes[0]["parameters"]["contentType"] == "multipart-form-data"
