import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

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


def _run_workflow_js(js_code: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Execute one n8n Code node offline in Node with `$input.all()` stubbed.

    The fixtures feed the workflow file's real ``jsCode`` strings, so the
    behavioural tests below assert what the nodes do, not what their source
    text contains.
    """
    node = shutil.which("node")
    if node is None:
        pytest.skip("node executable is required to run the workflow JS fixtures")
    script = (
        "const items = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));\n"
        "const $input = { all: () => items };\n"
        f"const __code = {json.dumps(js_code)};\n"
        "const __out = new Function('$input', __code)($input);\n"
        "process.stdout.write(JSON.stringify(__out));\n"
    )
    proc = subprocess.run(  # noqa: S603 - node from shutil.which; script embeds only repo workflow JS
        [node, "-e", script],
        input=json.dumps(items),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"Workflow JS failed:\n{proc.stderr}"
    loaded: Any = json.loads(proc.stdout)
    assert isinstance(loaded, list)
    rows: list[dict[str, Any]] = [item for item in loaded if isinstance(item, dict)]
    assert len(rows) == len(loaded)
    return rows


def _run_email_code(
    workflow: dict[str, Any], position: int, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    code_nodes = _nodes_by_type(workflow, "n8n-nodes-base.code")
    js_code = str(code_nodes[position]["parameters"].get("jsCode", ""))
    return _run_workflow_js(js_code, items)


def _run_email_pipeline(
    workflow: dict[str, Any], items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Split Attachments feeding the rendition-drop node (the non-ZIP path)."""
    split_out = _run_email_code(workflow, 0, items)
    return _run_email_code(workflow, 1, split_out)


def _attachment(
    filename: str, size: int, mime_type: str = "application/octet-stream"
) -> dict[str, Any]:
    return {
        "fileName": filename,
        "mimeType": mime_type,
        "fileSize": size,
        "data": "AA==",
    }


def _mail_item(
    attachments: list[tuple[str, int] | tuple[str, int, str]],
    *,
    message_id: str | None = None,
    uid: str | None = None,
    subject: str = "Invoice",
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "subject": subject,
        "from": {"text": "Supplier <ap@supplier.example>"},
    }
    if message_id is not None:
        meta["messageId"] = message_id
    if uid is not None:
        meta["uid"] = uid

    def _one(attachment: tuple[str, int] | tuple[str, int, str]) -> dict[str, Any]:
        if len(attachment) == 3:
            filename, size, mime_type = attachment
            return _attachment(filename, size, mime_type)
        filename, size = attachment
        return _attachment(filename, size)

    return {
        "json": meta,
        "binary": {
            f"attachment_{index}": _one(attachment) for index, attachment in enumerate(attachments)
        },
    }


def _zipped_item(entries: list[tuple[str, int]], *, message_id: str) -> dict[str, Any]:
    """Shape emitted by Compression (decompress): one item per archive, the
    input json carried over, extracted files under `extracted_0..N` binary
    keys whose fileName is the entry name inside the archive."""
    return {
        "json": {
            "messageId": message_id,
            "filename": "invoices.zip",
            "from": "Supplier <ap@supplier.example>",
        },
        "binary": {
            f"extracted_{index}": _attachment(filename, size)
            for index, (filename, size) in enumerate(entries)
        },
    }


def _filenames(items: list[dict[str, Any]]) -> list[str]:
    return [str(item["json"]["filename"]) for item in items]


def _review_reasons(item: dict[str, Any]) -> list[str]:
    reasons = item["json"].get("reviewReasons")
    assert isinstance(reasons, list)
    return [str(reason) for reason in reasons]


def _by_filename(items: list[dict[str, Any]], filename: str) -> dict[str, Any]:
    matches = [item for item in items if item["json"]["filename"] == filename]
    assert len(matches) == 1, f"Expected exactly one preserved item for {filename}"
    return matches[0]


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
    assert "10 * 1024" in joined_code  # small-file ambiguity threshold, not a drop rule
    assert "messageId" in joined_code  # per-message grouping
    assert ".xml" in joined_code
    assert "$input.all()" in joined_code  # Code-node API (not legacy _input)
    # MIME is derived from the extension, never trusted from mail metadata.
    for expected_mime in (
        "application/xml",
        "application/pdf",
        "image/png",
        "image/jpeg",
        "application/zip",
    ):
        assert expected_mime in joined_code
    assert "needsReview" in joined_code
    assert "reviewReasons" in joined_code

    # Loss prevention: neither Code node may pick/drop files by stem, size,
    # or the (human-readable, shared) subject. The second node preserves
    # every candidate and only flags ambiguity for downstream review; the
    # sole drop is the explicit tiny-decoration heuristic in both nodes.
    split_code = str(code_nodes[0]["parameters"].get("jsCode", ""))
    assert ".subject" not in split_code
    assert ".subject" not in joined_code
    assert "same-stem-ambiguous" in joined_code
    rendition_node = code_nodes[1]
    assert rendition_node["name"] == "Preserve Candidates And Flag Review"
    connections = workflow["connections"]
    assert [t["node"] for t in connections["Is ZIP Archive?"]["main"][1]] == [
        "Preserve Candidates And Flag Review"
    ]
    assert [t["node"] for t in connections["Unzip Archive"]["main"][0]] == [
        "Preserve Candidates And Flag Review"
    ]
    assert [t["node"] for t in connections["Preserve Candidates And Flag Review"]["main"][0]] == [
        "Send To Intake Webhook"
    ]

    unzip_nodes = _nodes_by_type(workflow, "n8n-nodes-base.compression")
    assert len(unzip_nodes) == 1
    assert unzip_nodes[0]["parameters"]["operation"] == "decompress"

    http_nodes = _nodes_by_type(workflow, "n8n-nodes-base.httpRequest")
    assert len(http_nodes) == 1
    assert http_nodes[0]["parameters"]["url"].endswith("/webhook/ap-invoice-intake")
    assert http_nodes[0]["parameters"]["contentType"] == "multipart-form-data"


# Loss-prevention policy and limits, also documented in the workflow JS:
# - No candidate is dropped for sharing a stem, being < 10 KB, or having an
#   unsupported extension; those are flagged needsReview and forwarded.
#   The only drop is a tiny raster whose filename tokens are all decoration
#   words with an explicit logo/signature token, in Split and (identically)
#   for ZIP members in the second node.
# - Duplicates: same-stem different-content files (XML+PDF renditions, two
#   distinct PDFs with one name) are all forwarded. Byte-identical replay
#   duplicates are caught downstream by SHA-256; different-content
#   duplicates need downstream human review -- the workflow must not guess.
# - Archive: one unzip level only. A nested archive member is forwarded
#   flagged nested-archive for intake to reject/route visibly.
# - Replay: the IMAP trigger fetches UNSEEN mail and marks it read, so a
#   mail whose intake POST fails is not re-fetched automatically. Re-running
#   an execution replays these deterministic Code nodes and re-POSTs the
#   files; de-duplication on replay then relies on the intake SHA-256 check,
#   not on anything in this workflow.


def test_email_pipeline_keeps_two_pdf_attachments_from_one_message() -> None:
    workflow = _load_workflow(EMAIL_WORKFLOW_PATH)
    items = [
        _mail_item(
            [("inv-a.pdf", 20_000), ("inv-b.pdf", 30_000)],
            message_id="msg-1",
        )
    ]
    assert _filenames(_run_email_pipeline(workflow, items)) == ["inv-a.pdf", "inv-b.pdf"]


def test_email_pipeline_keeps_small_xml_and_drops_only_explicit_decorations() -> None:
    workflow = _load_workflow(EMAIL_WORKFLOW_PATH)
    items = [
        _mail_item(
            [("invoice.xml", 2_048), ("logo.png", 1_500), ("signature.jpg", 9_000)],
            message_id="msg-1",
        )
    ]
    # logo.png/signature.jpg are the evidenced drop: tiny rasters whose
    # filename is nothing but an explicit decoration token. A structured
    # XML invoice is legitimately a few KB and is preserved unflagged.
    out = _run_email_pipeline(workflow, items)
    assert _filenames(out) == ["invoice.xml"]
    assert out[0]["json"]["needsReview"] is False
    assert _review_reasons(out[0]) == []


def test_email_split_preserves_unsupported_and_tiny_visual_files_flagged() -> None:
    workflow = _load_workflow(EMAIL_WORKFLOW_PATH)
    items = [
        _mail_item(
            [
                ("notes.txt", 20_000),
                ("scan.pdf", 5_000),
                ("invoice.xml", 3_000),
                ("photo.jpg", 50_000),
            ],
            message_id="msg-1",
        )
    ]
    # Nothing is silently dropped: the unsupported .txt and the genuinely
    # small 5 KB PDF scan are forwarded and flagged for review instead of
    # vanishing on extension/size alone.
    out = _run_email_pipeline(workflow, items)
    assert _filenames(out) == ["notes.txt", "scan.pdf", "invoice.xml", "photo.jpg"]
    assert "unsupported-extension" in _review_reasons(_by_filename(out, "notes.txt"))
    assert _by_filename(out, "notes.txt")["json"]["needsReview"] is True
    assert "small-visual-file" in _review_reasons(_by_filename(out, "scan.pdf"))
    assert _review_reasons(_by_filename(out, "photo.jpg")) == []


def test_email_split_does_not_merge_independent_messages_sharing_a_subject() -> None:
    workflow = _load_workflow(EMAIL_WORKFLOW_PATH)
    items = [
        _mail_item([("inv-a.pdf", 20_000)], subject="April invoices"),
        _mail_item([("inv-b.pdf", 20_000)], subject="April invoices"),
    ]
    split_out = _run_email_code(workflow, 0, items)
    message_ids = {str(item["json"]["messageId"]) for item in split_out}
    assert len(message_ids) == 2
    assert _filenames(_run_email_pipeline(workflow, items)) == ["inv-a.pdf", "inv-b.pdf"]


def test_email_pipeline_keeps_xml_and_unrelated_pdf() -> None:
    workflow = _load_workflow(EMAIL_WORKFLOW_PATH)
    items = [
        _mail_item(
            [("invoice-001.xml", 4_000), ("invoice-002.pdf", 25_000)],
            message_id="msg-1",
        )
    ]
    assert _filenames(_run_email_pipeline(workflow, items)) == [
        "invoice-001.xml",
        "invoice-002.pdf",
    ]


def test_email_pipeline_preserves_same_stem_files_and_flags_ambiguity() -> None:
    workflow = _load_workflow(EMAIL_WORKFLOW_PATH)

    # A filename stem cannot prove the PDF is a mere rendition of the XML:
    # it may be a distinct document (extra pages, signature, credit note).
    # Both are forwarded, flagged same-stem-ambiguous for downstream
    # de-duplication/review, in input order regardless of which came first.
    same_stem = [
        _mail_item(
            [("invoice-001.xml", 4_000), ("invoice-001.pdf", 25_000)],
            message_id="msg-1",
        )
    ]
    out = _run_email_pipeline(workflow, same_stem)
    assert _filenames(out) == ["invoice-001.xml", "invoice-001.pdf"]
    for item in out:
        assert item["json"]["needsReview"] is True
        assert "same-stem-ambiguous" in _review_reasons(item)

    pdf_first = [
        _mail_item(
            [("invoice-001.pdf", 25_000), ("invoice-001.xml", 4_000)],
            message_id="msg-1",
        )
    ]
    assert _filenames(_run_email_pipeline(workflow, pdf_first)) == [
        "invoice-001.pdf",
        "invoice-001.xml",
    ]

    different_case = [
        _mail_item(
            [("INV-001.XML", 4_000), ("inv-001.PDF", 25_000)],
            message_id="msg-1",
        )
    ]
    out = _run_email_pipeline(workflow, different_case)
    assert _filenames(out) == ["INV-001.XML", "inv-001.PDF"]
    assert "same-stem-ambiguous" in _review_reasons(out[1])

    png_rendition = [
        _mail_item(
            [("invoice-001.xml", 4_000), ("invoice-001.png", 25_000)],
            message_id="msg-1",
        )
    ]
    assert _filenames(_run_email_pipeline(workflow, png_rendition)) == [
        "invoice-001.xml",
        "invoice-001.png",
    ]


def test_email_pipeline_keeps_same_stem_files_from_different_messages() -> None:
    workflow = _load_workflow(EMAIL_WORKFLOW_PATH)
    items = [
        _mail_item([("inv-001.xml", 4_000)], message_id="msg-a"),
        _mail_item([("inv-001.pdf", 25_000)], message_id="msg-b"),
    ]
    assert _filenames(_run_email_pipeline(workflow, items)) == [
        "inv-001.xml",
        "inv-001.pdf",
    ]


def test_email_unzip_output_expands_every_member_and_preserves_same_stem() -> None:
    workflow = _load_workflow(EMAIL_WORKFLOW_PATH)
    item = _zipped_item(
        [("2026/inv-a.xml", 4_000), ("inv-a.pdf", 25_000), ("inv-b.pdf", 25_000)],
        message_id="msg-zip",
    )
    out = _run_email_code(workflow, 1, [item])
    # 2026/inv-a.xml and inv-a.pdf live in different ZIP folders and may be
    # entirely different documents; member paths are preserved verbatim
    # and nothing is dropped on a basename-stem collision.
    assert _filenames(out) == ["2026/inv-a.xml", "inv-a.pdf", "inv-b.pdf"]
    # The intake HTTP node sends binary field `data`, one file per item.
    for out_item in out:
        assert list(out_item["binary"].keys()) == ["data"]
        assert out_item["pairedItem"]["item"] == 0

    # Documented archive limit: a nested archive is forwarded flagged
    # (one unzip level only) instead of being opened or silently dropped.
    nested = _zipped_item(
        [("nested.zip", 25_000), ("inv-b.pdf", 25_000)],
        message_id="msg-nested",
    )
    nested_out = _run_email_code(workflow, 1, [nested])
    assert _filenames(nested_out) == ["nested.zip", "inv-b.pdf"]
    assert "nested-archive" in _review_reasons(_by_filename(nested_out, "nested.zip"))


def test_email_code_nodes_are_deterministic_and_keep_lineage_on_replay() -> None:
    workflow = _load_workflow(EMAIL_WORKFLOW_PATH)
    items = [
        _mail_item([("inv-a.pdf", 20_000)], subject="April invoices"),
        _mail_item([("inv-b.pdf", 20_000), ("inv-c.pdf", 20_000)], subject="April invoices"),
    ]
    split_out = _run_email_code(workflow, 0, items)
    assert [item["pairedItem"]["item"] for item in split_out] == [0, 1, 1]

    first = _run_email_pipeline(workflow, items)
    second = _run_email_pipeline(workflow, items)
    assert _filenames(first) == _filenames(second) == ["inv-a.pdf", "inv-b.pdf", "inv-c.pdf"]
    assert [item["pairedItem"]["item"] for item in first] == [0, 1, 2]
    # This fixture carries no stable message id, so the mail-position
    # fallback identity is (correctly) flagged visible on every item.
    for item in first:
        assert "ambiguous-message-identity" in _review_reasons(item)


def test_email_pipeline_preserves_same_stem_different_content_candidates() -> None:
    workflow = _load_workflow(EMAIL_WORKFLOW_PATH)

    # Same stem, different extensions/sizes = different content until
    # proven otherwise. The old rendition-drop guessed from the filename
    # alone and could delete a distinct invoice; now every candidate is
    # forwarded and the ambiguity is flagged for downstream review.
    items = [
        _mail_item(
            [
                ("invoice-001.xml", 4_000),
                ("invoice-001.pdf", 25_000),
                ("invoice-001.png", 26_000),
            ],
            message_id="msg-1",
        )
    ]
    out = _run_email_pipeline(workflow, items)
    assert _filenames(out) == ["invoice-001.xml", "invoice-001.pdf", "invoice-001.png"]
    for item in out:
        assert "same-stem-ambiguous" in _review_reasons(item)

    # Two different PDFs sharing one filename in a single mail: both
    # survive (different sizes here stand in for different content).
    dupes = [_mail_item([("inv.pdf", 20_000), ("inv.pdf", 31_000)], message_id="msg-2")]
    out = _run_email_pipeline(workflow, dupes)
    assert _filenames(out) == ["inv.pdf", "inv.pdf"]
    assert [item["json"]["size"] for item in out] == [20_000, 31_000]
    for item in out:
        assert "same-stem-ambiguous" in _review_reasons(item)


def test_email_small_genuine_invoices_survive_size_alone() -> None:
    workflow = _load_workflow(EMAIL_WORKFLOW_PATH)
    items = [
        _mail_item(
            [
                ("scan.pdf", 5_000),
                ("receipt.png", 3_000),
                ("photo.jpg", 9_000),
                ("tiny.xml", 1_200),
                ("logo.png", 1_200),
                ("company-logo.jpg", 8_000),
                ("signature-scan.png", 4_000),
                ("invoice-signature.pdf", 4_000),
            ],
            message_id="msg-1",
        )
    ]
    out = _run_email_pipeline(workflow, items)
    # Only the two pure-decoration tiny rasters drop. Every genuinely
    # small invoice survives: a 5 KB one-page PDF, a small scan, and even
    # a signature-named scan (the scan token defeats the decoration
    # heuristic, and PDFs are never decoration-dropped).
    assert _filenames(out) == [
        "scan.pdf",
        "receipt.png",
        "photo.jpg",
        "tiny.xml",
        "signature-scan.png",
        "invoice-signature.pdf",
    ]
    for filename in ("scan.pdf", "receipt.png", "photo.jpg"):
        assert "small-visual-file" in _review_reasons(_by_filename(out, filename))
    assert _by_filename(out, "tiny.xml")["json"]["needsReview"] is False
    signature_scan = _by_filename(out, "signature-scan.png")
    assert "possible-decoration-name" in _review_reasons(signature_scan)
    assert "small-visual-file" in _review_reasons(_by_filename(out, "invoice-signature.pdf"))


def test_email_zip_members_get_same_policy_with_member_paths() -> None:
    workflow = _load_workflow(EMAIL_WORKFLOW_PATH)
    item = _zipped_item(
        [
            ("2026/invoice-001.xml", 4_000),
            ("2026/invoice-001.pdf", 25_000),
            ("2026/small-scan.pdf", 4_000),
            ("tiny/logo.png", 1_200),
            ("big/logo.png", 50_000),
            ("notes/readme.txt", 2_000),
            ("2026.v1/invoice-noext", 20_000),
            ("a/inv-dupe.pdf", 20_000),
            ("b/inv-dupe.pdf", 31_000),
            ("inner/nested.zip", 25_000),
        ],
        message_id="msg-zip",
    )
    out = _run_email_code(workflow, 1, [item])
    # ZIP members previously bypassed Split's filters entirely. Now the
    # same loss-prevention policy applies per member path: only the tiny
    # explicit decoration drops; small, unsupported, no-extension (the
    # dotted 2026.v1 folder must not fake an extension), cross-folder
    # same-stem, and nested-archive members are all preserved+flagged.
    assert _filenames(out) == [
        "2026/invoice-001.xml",
        "2026/invoice-001.pdf",
        "2026/small-scan.pdf",
        "big/logo.png",
        "notes/readme.txt",
        "2026.v1/invoice-noext",
        "a/inv-dupe.pdf",
        "b/inv-dupe.pdf",
        "inner/nested.zip",
    ]
    for filename in ("2026/invoice-001.xml", "2026/invoice-001.pdf"):
        assert "same-stem-ambiguous" in _review_reasons(_by_filename(out, filename))
    assert "small-visual-file" in _review_reasons(_by_filename(out, "2026/small-scan.pdf"))
    big_logo = _by_filename(out, "big/logo.png")
    assert "possible-decoration-name" in _review_reasons(big_logo)
    assert "unsupported-extension" in _review_reasons(_by_filename(out, "notes/readme.txt"))
    noext = _by_filename(out, "2026.v1/invoice-noext")
    assert noext["json"]["extension"] == ""
    assert "unsupported-extension" in _review_reasons(noext)
    # Same stem in different ZIP folders is not one ambiguous group.
    for filename in ("a/inv-dupe.pdf", "b/inv-dupe.pdf"):
        assert "same-stem-ambiguous" not in _review_reasons(_by_filename(out, filename))
    assert "nested-archive" in _review_reasons(_by_filename(out, "inner/nested.zip"))
    # MIME is remapped from the member extension (fixtures claim octet-stream).
    assert _by_filename(out, "2026/invoice-001.xml")["binary"]["data"]["mimeType"] == (
        "application/xml"
    )
    assert _by_filename(out, "2026/invoice-001.pdf")["json"]["mime"] == "application/pdf"


def test_email_mime_is_mapped_from_extension_not_mail_metadata() -> None:
    workflow = _load_workflow(EMAIL_WORKFLOW_PATH)
    items = [
        _mail_item(
            [
                ("wrong.pdf", 25_000, "image/png"),
                ("wrong.xml", 4_000, "application/octet-stream"),
                ("wrong.png", 25_000, "application/pdf"),
                ("wrong.jpg", 25_000, "text/plain"),
                ("wrong.JPEG", 25_000, "application/octet-stream"),
                ("bundle.zip", 25_000, "application/octet-stream"),
            ],
            message_id="msg-mime",
        )
    ]
    split_out = _run_email_code(workflow, 0, items)
    expected = {
        "wrong.pdf": "application/pdf",
        "wrong.xml": "application/xml",
        "wrong.png": "image/png",
        "wrong.jpg": "image/jpeg",
        "wrong.JPEG": "image/jpeg",
        "bundle.zip": "application/zip",
    }
    assert _filenames(split_out) == list(expected)
    for item in split_out:
        mime = expected[item["json"]["filename"]]
        assert item["json"]["mime"] == mime
        assert item["binary"]["data"]["mimeType"] == mime

    # The mapping also survives the second Code node (non-ZIP path).
    pipeline_out = _run_email_pipeline(
        workflow,
        [_mail_item([("wrong.pdf", 25_000, "image/png")], message_id="msg-mime")],
    )
    assert pipeline_out[0]["json"]["mime"] == "application/pdf"
    assert pipeline_out[0]["binary"]["data"]["mimeType"] == "application/pdf"


def test_email_unsupported_and_ambiguous_identity_are_visible_fallbacks() -> None:
    workflow = _load_workflow(EMAIL_WORKFLOW_PATH)
    # No stable message id and a shared subject: identity falls back to
    # the per-mail execution position (never the subject), flagged so the
    # ambiguity is visible instead of silently merging the two mails.
    items = [
        _mail_item([("notes.txt", 2_000), ("inv-a.pdf", 20_000)], subject="April invoices"),
        _mail_item([("data.bin", 2_000), ("inv-b.pdf", 20_000)], subject="April invoices"),
    ]
    split_out = _run_email_code(workflow, 0, items)
    assert [item["json"]["messageId"] for item in split_out] == [
        "mail-0",
        "mail-0",
        "mail-1",
        "mail-1",
    ]
    for item in split_out:
        assert "ambiguous-message-identity" in _review_reasons(item)

    out = _run_email_pipeline(workflow, items)
    assert _filenames(out) == ["notes.txt", "inv-a.pdf", "data.bin", "inv-b.pdf"]
    assert all(item["json"]["needsReview"] is True for item in out)
    assert "unsupported-extension" in _review_reasons(_by_filename(out, "notes.txt"))
    assert "unsupported-extension" in _review_reasons(_by_filename(out, "data.bin"))

    # A ZIP item with no message id at all is likewise preserved+flagged,
    # scoped to its own input item rather than merged with anything else.
    orphan_zip = {
        "json": {"filename": "orphan.zip", "from": "Supplier <ap@supplier.example>"},
        "binary": {"extracted_0": _attachment("inv-orphan.pdf", 25_000)},
    }
    orphan_out = _run_email_code(workflow, 1, [orphan_zip])
    assert _filenames(orphan_out) == ["inv-orphan.pdf"]
    assert orphan_out[0]["json"]["messageId"] == "item:0"
    assert "ambiguous-message-identity" in _review_reasons(orphan_out[0])
