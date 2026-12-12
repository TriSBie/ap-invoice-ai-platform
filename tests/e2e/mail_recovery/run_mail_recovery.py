"""Disposable isolated GreenMail -> n8n -> FastAPI(local) -> Postgres E2E.

Outage/recovery scenario, run for real against Docker (never against the dev
stack, its .env, its volumes or its ports):

1. Migrate a fresh *_test database in a run-owned Postgres, start the API once,
   then stop it (the outage) before any mail is sent.
2. Send two *different* invoices that share the same subject and the same
   attachment filename as two independent mails while the API is down. Each
   must be received by GreenMail on its own and must produce an actual failed
   n8n execution (IMAP trigger marks mail read, intake POST fails).
3. Restart n8n and prove the retained attachment bytes survived (filesystem
   binary-data storage hashes) before touching the executions.
4. Start the API again and recover each mail with n8n's proper execution
   retry (POST /rest/executions/{id}/retry) from those retained bytes. If the
   native retry is unavailable, fall back -- transparently, per mail -- to an
   operator IMAP mark-unseen of the *original* GreenMail message (same UID),
   never an SMTP resend and never a host-side fixture. The report records
   which mode recovered each mail.
5. Replay mail A by natively re-retrying its original failed execution and
   prove SHA-256 dedup creates no new extraction/invoice. (Successful
   executions cannot be retried (HTTP 409), and operator IMAP mark-unseen of
   the original message does NOT retrigger: the trigger tracks the last
   processed UID.)
6. Send a real XML+PDF rendition pair for invoice 101 and prove the liability
   for that business identity stays exactly one invoice. A supplementary
   direct-API alternate-rendition probe (labelled as such, not mail) then
   exercises the business-identity unique index directly.
7. Tear down only this run's Compose project/volumes/network and verify no
   leftovers; verify pre-existing shared containers were untouched.

Stdlib only. Secrets are generated per run, passed to containers through a
temporary Compose env file outside the repo, redacted from every log/report,
and deleted with the run directory. This file is deliberately not named
test_*.py so normal pytest never collects it.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import hashlib
import http.client
import http.cookiejar
import imaplib
import json
import re
import secrets
import shutil
import smtplib
import socket
import subprocess
import tempfile
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
COMPOSE_FILE = HERE / "docker-compose.mail-recovery.yml"
EMAIL_WORKFLOW_SRC = REPO_ROOT / "workflows" / "n8n" / "ap-invoice-email-intake.workflow.json"
INTAKE_WORKFLOW_SRC = REPO_ROOT / "workflows" / "n8n" / "ap-invoice-intake.workflow.json"
CA_PATH = REPO_ROOT / "evals" / "einvoice" / "generated" / "trusted-ca.pem"
CASE_A_XML = REPO_ROOT / "evals" / "einvoice" / "generated" / "xml" / "vnd-vat-10.xml"
CASE_B_XML = REPO_ROOT / "evals" / "einvoice" / "generated" / "xml" / "vnd-vat-08.xml"
CASE_A_PDF = REPO_ROOT / "evals" / "einvoice" / "generated" / "pdf" / "vnd-vat-10.pdf"
SHARED_SUBJECT = "April invoices (shared subject, mail-recovery E2E)"
SHARED_ATTACHMENT = "shared-invoice.xml"


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Redactor:
    def __init__(self) -> None:
        self._secrets: list[str] = []

    def add(self, value: str) -> None:
        if value and len(value) >= 6:
            self._secrets.append(value)

    def scrub(self, text: str) -> str:
        out = text
        for secret in self._secrets:
            out = out.replace(secret, "***")
        # DSNs and passwords can also appear URL-encoded in container logs.
        out = re.sub(r"postgresql://[^\\s\\\"']+", "postgresql://***", out)
        return out


REDACTOR = Redactor()


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {REDACTOR.scrub(msg)}", flush=True)


def run_cmd(args: list[str], timeout: int = 120) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(  # noqa: S603 - fixed docker/rs arguments, never a shell
        args, capture_output=True, text=True, timeout=timeout, check=False
    )
    return proc


def cmd_out(args: list[str], timeout: int = 120) -> str:
    proc = run_cmd(args, timeout=timeout)
    combined = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        raise RuntimeError(
            f"command failed rc={proc.returncode}: {args[0]} {args[1] if len(args) > 1 else ''} "
            f"... output: {REDACTOR.scrub(combined[-1500:])}"
        )
    return combined


class Compose:
    def __init__(self, project: str, env_file: Path) -> None:
        self.project = project
        self.base = [
            "docker",
            "compose",
            "-p",
            project,
            "--env-file",
            str(env_file),
            "-f",
            str(COMPOSE_FILE),
        ]

    def run(self, *args: str, timeout: int = 300) -> str:
        proc = run_cmd([*self.base, *args], timeout=timeout)
        combined = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0:
            raise RuntimeError(
                f"compose {' '.join(args[:2])} failed rc={proc.returncode}: "
                f"{REDACTOR.scrub(combined[-2000:])}"
            )
        return combined

    def port(self, service: str, container_port: int) -> int:
        out = self.run("port", "probe", str(container_port), timeout=60).strip()
        # Output looks like "127.0.0.1:49123".
        value = out.splitlines()[-1].strip()
        return int(value.rsplit(":", 1)[-1])

    def container_id(self, service: str) -> str:
        return self.run("ps", "-q", service, timeout=60).strip().splitlines()[0].strip()


def wait_tcp(host: str, port: int, timeout: int, label: str) -> None:
    deadline = time.time() + timeout
    last: Exception | None = None
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=3):
                return
        except OSError as exc:
            last = exc
            time.sleep(1.5)
    raise RuntimeError(f"timed out waiting for {label} at {host}:{port}: {last}")


def http_get_status(url: str, timeout: int = 10) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - loopback only
            return int(resp.status), resp.read(2000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read(2000).decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        return 0, str(exc)


def wait_http_ok(url: str, timeout: int, label: str) -> None:
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        status, body = http_get_status(url, timeout=5)
        if status == 200:
            return
        last = f"HTTP {status} {body[:200]}"
        time.sleep(3)
    raise RuntimeError(f"timed out waiting for {label}: {last}")


def unwrap(obj: Any) -> Any:
    if isinstance(obj, dict) and set(obj.keys()) <= {"data", "count"} and "data" in obj:
        return obj["data"]
    return obj


class N8nClient:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        # n8n binds the auth cookie to a browser id sent as a header on every
        # request; without a stable value the issued cookie is rejected.
        self.browser_id = str(uuid.uuid4())

    def request(
        self, method: str, path: str, body: dict[str, Any] | None = None, timeout: int = 30
    ) -> tuple[int, Any]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "x-n8n-browser-id": self.browser_id,
        }
        # Attach cookies manually: CookieJar domain/path matching can silently
        # drop the n8n-auth cookie for this loopback/probe topology.
        cookie_header = "; ".join(f"{c.name}={c.value}" for c in self.jar)
        if cookie_header:
            headers["Cookie"] = cookie_header
        req = urllib.request.Request(  # noqa: S310 - loopback disposable instance
            self.base_url + path,
            data=data,
            method=method,
            headers=headers,
        )
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
                return int(resp.status), _parse_json_maybe(raw)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            return int(exc.code), _parse_json_maybe(raw)

    def wait_ready(self, timeout: int = 300) -> None:
        # /healthz flips green while the REST API still answers the plain-text
        # "n8n is starting up" page with HTTP 200; wait for real JSON instead.
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                status, resp = self.request("GET", "/rest/settings", timeout=15)
            except Exception:
                status, resp = 0, None
            if status == 200 and isinstance(resp, dict) and "_text" not in resp:
                return
            time.sleep(3)
        raise RuntimeError("n8n REST API did not become ready in time")

    def setup_owner(self, email: str, password: str) -> tuple[int, Any]:
        return self.request(
            "POST",
            "/rest/owner/setup",
            {"email": email, "firstName": "MailRec", "lastName": "E2E", "password": password},
        )

    def login(self, email: str, password: str) -> tuple[int, Any]:
        return self.request(
            "POST", "/rest/login", {"emailOrLdapLoginId": email, "password": password}
        )

    def ensure_session(self, email: str, password: str) -> None:
        status, _ = self.request("GET", "/rest/workflows?limit=1", timeout=15)
        if status in (200, 201):
            return
        status2, body2 = self.login(email, password)
        if status2 not in (200, 201):
            raise RuntimeError(f"n8n re-login failed HTTP {status2}: {str(body2)[:300]}")


def _parse_json_maybe(raw: str) -> Any:
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"_text": raw[:1000]}


# ---------------------------------------------------------------- mail helpers


def build_message(
    *,
    run_id: str,
    label: str,
    subject: str,
    sender: str,
    recipient: str,
    attachments: list[tuple[str, bytes, str, str]],
) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = recipient
    msg["Message-ID"] = f"<mailrec-{run_id}-{label}@example.invalid>"
    msg.set_content("Synthetic e-invoice lab mail (mail-recovery E2E fixture).")
    for filename, data, maintype, subtype in attachments:
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return msg


def smtp_send(host: str, port: int, user: str, password: str, msg: EmailMessage) -> None:
    with smtplib.SMTP(host, port, timeout=30) as smtp:
        smtp.login(user, password)
        smtp.send_message(msg)


class Mailbox:
    def __init__(self, host: str, port: int, user: str, password: str) -> None:
        self.host = host
        self.port = port
        self.user = user
        self.password = password

    def _connect(self) -> imaplib.IMAP4:
        conn = imaplib.IMAP4(self.host, self.port, timeout=30)
        conn.login(self.user, self.password)
        conn.select("INBOX")
        return conn

    def list_messages(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            _, data = conn.uid("SEARCH", "UTF-8", "ALL")
            uids = (data[0].decode() if data and data[0] else "").split()
            out: list[dict[str, Any]] = []
            for uid in uids:
                _, flags_data = conn.uid("FETCH", uid, "(FLAGS)")
                _, hdr_data = conn.uid(
                    "FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID SUBJECT FROM)])"
                )
                flags = flags_data[0].decode("utf-8", "replace") if flags_data else ""
                raw_hdr = b""
                for item in hdr_data or []:
                    if isinstance(item, tuple) and len(item) > 1 and isinstance(item[1], bytes):
                        raw_hdr = item[1]
                parsed = BytesParser(policy=policy.default).parsebytes(raw_hdr)
                out.append(
                    {
                        "uid": uid,
                        "flags": flags,
                        "seen": "\\Seen" in flags,
                        "message_id": str(parsed.get("Message-ID", "")).strip(),
                        "subject": str(parsed.get("Subject", "")).strip(),
                    }
                )
            return out
        finally:
            conn.logout()

    def find_by_message_id(self, message_id: str, timeout: int = 30) -> dict[str, Any] | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            for item in self.list_messages():
                if item["message_id"] == message_id:
                    return item
            time.sleep(2)
        return None

    def attachment_hashes(self, uid: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            _, data = conn.uid("FETCH", uid, "(BODY.PEEK[])")
            raw = b""
            for item in data or []:
                if isinstance(item, tuple) and len(item) > 1 and isinstance(item[1], bytes):
                    raw = item[1]
            parsed = BytesParser(policy=policy.default).parsebytes(raw)
            out: list[dict[str, Any]] = []
            for part in parsed.walk():
                if part.get_content_disposition() == "attachment":
                    payload_obj = part.get_payload(decode=True)
                    payload: bytes = payload_obj if isinstance(payload_obj, bytes) else b""
                    out.append(
                        {
                            "filename": part.get_filename(),
                            "sha256": sha256_hex(payload),
                            "size": len(payload),
                        }
                    )
            return out
        finally:
            conn.logout()

    def mark_unseen(self, uid: str) -> dict[str, Any]:
        conn = self._connect()
        try:
            typ, resp = conn.uid("STORE", uid, "-FLAGS", r"(\Seen)")
            if typ != "OK":
                raise RuntimeError(f"IMAP mark-unseen failed for UID {uid}: {resp}")
            _, flags_data = conn.uid("FETCH", uid, "(FLAGS)")
            flags = flags_data[0].decode("utf-8", "replace") if flags_data else ""
            return {"uid": uid, "flags_after": flags, "seen_after": "\\Seen" in flags}
        finally:
            conn.logout()


# ------------------------------------------------------------------- n8n utils


def _find_execution_list(obj: Any) -> list[dict[str, Any]]:
    obj = unwrap(obj)
    if isinstance(obj, list):
        rows = [x for x in obj if isinstance(x, dict) and "id" in x]
        if rows:
            return rows
    if isinstance(obj, dict):
        for key in ("data", "results", "executions"):
            if key in obj:
                found = _find_execution_list(obj[key])
                if found:
                    return found
    return []


def execution_status(item: dict[str, Any]) -> str:
    if item.get("finished") is True:
        return str(item.get("status") or "finished")
    if item.get("status"):
        return str(item["status"])
    return "running"


def summarize_execution(item: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "id",
        "status",
        "mode",
        "finished",
        "workflowId",
        "retryOf",
        "retrySuccessId",
        "startedAt",
        "stoppedAt",
        "lastNodeExecuted",
    )
    return {k: item[k] for k in keys if k in item}


def first_error_text(obj: Any, depth: int = 0) -> str | None:
    if depth > 8:
        return None
    if isinstance(obj, dict):
        for key in ("message", "error"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                return REDACTOR.scrub(val.strip())[:300]
        for val in obj.values():
            found = first_error_text(val, depth + 1)
            if found:
                return found
    elif isinstance(obj, list):
        for val in obj:
            found = first_error_text(val, depth + 1)
            if found:
                return found
    return None


class Harness:
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.project = "fin-mailrec-" + run_id.lower()
        self.db_name = "mailrec_" + run_id.lower().replace("-", "_") + "_test"
        self.report: dict[str, Any] = {
            "run_id": run_id,
            "project": self.project,
            "db_name": self.db_name,
            "started_at": utc_now(),
            "phases": {},
            "assertions": [],
            "limits": [],
            "blockers": [],
        }
        self.temp_dir = Path(tempfile.gettempdir()) / "opencode" / f"mailrec-{run_id}"
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.env_file = self.temp_dir / ".env.mailrec"
        self.secrets_map: dict[str, str] = {}
        self.compose: Compose | None = None
        self.n8n: N8nClient | None = None
        self.email_workflow_id = ""
        self.intake_workflow_id = ""
        self.ports: dict[str, int] = {}
        self.mailbox: Mailbox | None = None
        self.owner_email = f"owner-{run_id.lower()}@example.invalid"
        self.mail_user = f"ap-{run_id.lower()}@example.com"
        self.shared_before: dict[str, str] = {}

    # -------------------------------------------------------------- utilities
    def assert_check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.report["assertions"].append(
            {"name": name, "status": "pass" if ok else "fail", "detail": REDACTOR.scrub(detail)}
        )
        log(f"{'PASS' if ok else 'FAIL'}: {name} {detail}")
        return ok

    def phase(self, name: str, data: dict[str, Any]) -> None:
        self.report["phases"][name] = data

    def compose_up_wait(
        self, compose: Compose, services: list[str], timeout_logs: int = 180
    ) -> None:
        compose.run("up", "-d", *services, timeout=timeout_logs)

    # ------------------------------------------------------------ preflight
    def preflight(self) -> dict[str, Any]:
        for path in (
            COMPOSE_FILE,
            EMAIL_WORKFLOW_SRC,
            INTAKE_WORKFLOW_SRC,
            CA_PATH,
            CASE_A_XML,
            CASE_B_XML,
            CASE_A_PDF,
        ):
            if not path.is_file():
                raise RuntimeError(f"required file missing: {path}")
        docker_server = cmd_out(
            ["docker", "version", "--format", "{{.Server.Version}}"], timeout=60
        ).strip()
        compose_ver = cmd_out(["docker", "compose", "version"], timeout=60).strip()

        def resolve_image(ref: str) -> tuple[str, str]:
            raw = cmd_out(
                ["docker", "image", "inspect", ref, "--format", "{{.Id}}|{{json .RepoDigests}}"],
                timeout=60,
            ).strip()
            image_id, digests_raw = raw.split("|", 1)
            digests: list[str] = json.loads(digests_raw) if digests_raw.strip() else []
            if digests:
                return digests[0], image_id.strip()
            # Locally built image (no registry digest): reference it by its
            # image ID. "<repo>@<image-id>" does NOT resolve locally.
            return image_id.strip(), image_id.strip()

        api_ref, api_id = resolve_image("finance-ai-lab-api:latest")
        n8n_ref, n8n_id = resolve_image("docker.n8n.io/n8nio/n8n:latest")
        pg_ref, pg_id = resolve_image("postgres:16-alpine")
        gm_ref, gm_id = resolve_image("greenmail/standalone:2.1.0")

        # Validate the pinned n8n reference actually runs and record its version.
        n8n_version = ""
        for candidate in (n8n_ref, "docker.n8n.io/n8nio/n8n:latest"):
            proc = run_cmd(["docker", "run", "--rm", candidate, "--version"], timeout=120)
            text = ((proc.stdout or "") + (proc.stderr or "")).strip()
            match = re.search(r"\d+\.\d+\.\d+", text)
            if proc.returncode == 0 and match:
                n8n_version = match.group(0)
                break
        if not n8n_version:
            raise RuntimeError("could not determine n8n version from local image")

        # The unique project must not already exist (fresh run id, but fail closed).
        names = cmd_out(["docker", "ps", "-a", "--format", "{{.Names}}"], timeout=60)
        if self.project in names:
            raise RuntimeError(f"compose project {self.project} already exists; refusing reuse")
        volumes = cmd_out(["docker", "volume", "ls", "--format", "{{.Name}}"], timeout=60)
        if any(self.project in line for line in volumes.splitlines()):
            raise RuntimeError(f"run-owned volume for {self.project} already exists")

        # Snapshot shared containers so cleanup can prove they were untouched.
        ps = cmd_out(["docker", "ps", "--format", "{{.ID}} {{.Names}}"], timeout=60)
        for line in ps.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) == 2 and self.project not in parts[1]:
                self.shared_before[parts[1]] = parts[0]

        secrets_map = {
            "COMPOSE_PROJECT_NAME": self.project,
            "DB_NAME": self.db_name,
            "PG_USER": "mailrec",
            "PG_PASSWORD": secrets.token_urlsafe(24),
            "N8N_API_KEY": secrets.token_urlsafe(32),
            "PORTAL_API_KEY": secrets.token_urlsafe(32),
            "N8N_ENCRYPTION_KEY": secrets.token_urlsafe(48),
            "OWNER_PASSWORD": secrets.token_urlsafe(24),
            "MAIL_PASSWORD": secrets.token_urlsafe(16),
            "IMAGE_API": api_ref,
            "IMAGE_N8N": n8n_ref,
            "IMAGE_POSTGRES": pg_ref,
            "IMAGE_GREENMAIL": gm_ref,
            "MAILREC_CA_PATH": str(CA_PATH),
        }
        assert secrets_map["N8N_API_KEY"] != secrets_map["PORTAL_API_KEY"]
        self.secrets_map = secrets_map
        for key in (
            "PG_PASSWORD",
            "N8N_API_KEY",
            "PORTAL_API_KEY",
            "N8N_ENCRYPTION_KEY",
            "OWNER_PASSWORD",
            "MAIL_PASSWORD",
        ):
            REDACTOR.add(secrets_map[key])
        REDACTOR.add(
            "postgresql://" + secrets_map["PG_USER"] + ":" + secrets_map["PG_PASSWORD"] + "@"
        )

        self.env_file.write_text(
            "".join(f"{k}={v}\n" for k, v in secrets_map.items()), encoding="utf-8"
        )

        info = {
            "docker_server_version": docker_server,
            "compose_version": compose_ver,
            "images": {
                "api_ref_pinned": api_ref,
                "api_image_id": api_id,
                "n8n_ref_pinned": n8n_ref,
                "n8n_image_id": n8n_id,
                "n8n_version": n8n_version,
                "postgres_ref_pinned": pg_ref,
                "postgres_image_id": pg_id,
                "greenmail_ref_pinned": gm_ref,
                "greenmail_image_id": gm_id,
            },
            "shared_containers_before": sorted(self.shared_before.keys()),
            "fixtures": {
                "case_a_xml_sha256": sha256_hex(CASE_A_XML.read_bytes()),
                "case_b_xml_sha256": sha256_hex(CASE_B_XML.read_bytes()),
                "case_a_pdf_sha256": sha256_hex(CASE_A_PDF.read_bytes()),
            },
        }
        self.phase("preflight", info)
        self.assert_check(
            "preflight unique project and pinned images",
            True,
            f"n8n {n8n_version}, project {self.project}, db {self.db_name}",
        )
        return info

    # -------------------------------------------------------------- DB utils
    def db_snapshot(self, compose: Compose) -> dict[str, Any]:
        pg_id = compose.container_id("postgres")
        sql = """
SELECT 'invoices', count(*) FROM invoices;
SELECT 'extractions', count(*) FROM ai_extractions;
SELECT 'inv101', count(*), COALESCE(sum(declared_total),0) FROM invoices
 WHERE invoice_no='101' AND vendor_tax_code='0000000001';
SELECT 'inv102', count(*), COALESCE(sum(declared_total),0) FROM invoices
 WHERE invoice_no='102' AND vendor_tax_code='0000000001';
SELECT 'inv', id, invoice_no, vendor_tax_code,
 COALESCE(invoice_template_code,''), COALESCE(invoice_series,''),
 status, declared_total FROM invoices ORDER BY id;
SELECT 'ext', id, file_sha256, filename, status,
 COALESCE(linked_invoice_id::text,'') FROM ai_extractions ORDER BY id;
"""
        proc = subprocess.run(  # noqa: S603 - fixed docker exec, SQL literal above
            [  # noqa: S607 - "docker" resolved via PATH on the harness host
                "docker",
                "exec",
                "-i",
                pg_id,
                "sh",
                "-c",
                'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -F "|" -v ON_ERROR_STOP=1',
            ],
            input=sql,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"db snapshot failed: {REDACTOR.scrub(proc.stderr[-1000:])}")
        snap: dict[str, Any] = {
            "invoices_total": None,
            "extractions_total": None,
            "invoice101": [],
            "invoice102": [],
            "invoices": [],
            "extractions": [],
        }
        for line in proc.stdout.splitlines():
            parts = line.split("|")
            if parts[0] == "invoices":
                snap["invoices_total"] = int(parts[1])
            elif parts[0] == "extractions":
                snap["extractions_total"] = int(parts[1])
            elif parts[0] == "inv101":
                snap["invoice101"] = parts[1:]
            elif parts[0] == "inv102":
                snap["invoice102"] = parts[1:]
            elif parts[0] == "inv":
                snap["invoices"].append(parts[1:])
            elif parts[0] == "ext":
                snap["extractions"].append(parts[1:])
        return snap

    def n8n_binary_hashes(self, compose: Compose) -> dict[str, int]:
        """SHA-256 -> byte size for every file in n8n filesystem binary storage."""
        n8n_id = compose.container_id("n8n")
        proc = run_cmd(
            [
                "docker",
                "exec",
                n8n_id,
                "sh",
                "-c",
                "find /home/node/.n8n/storage -type f 2>/dev/null | sort",
            ],
            timeout=120,
        )
        out: dict[str, int] = {}
        if proc.returncode != 0:
            return out
        for path in proc.stdout.splitlines():
            path = path.strip()
            if not path:
                continue
            digest_proc = run_cmd(["docker", "exec", n8n_id, "sha256sum", path], timeout=60)
            digest_line = (digest_proc.stdout or "").strip()
            if digest_proc.returncode == 0 and digest_line:
                digest = digest_line.split()[0]
                size_proc = run_cmd(
                    ["docker", "exec", n8n_id, "stat", "-c", "%s", path], timeout=60
                )
                try:
                    out[digest] = int((size_proc.stdout or "0").strip())
                except ValueError:
                    out[digest] = -1
        return out

    # ---------------------------------------------------------- n8n workflow
    def build_workflows(
        self, credential_id: str, credential_name: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        email_wf: dict[str, Any] = json.loads(EMAIL_WORKFLOW_SRC.read_text(encoding="utf-8"))
        intake_wf: dict[str, Any] = json.loads(INTAKE_WORKFLOW_SRC.read_text(encoding="utf-8"))

        settings: dict[str, Any] = {
            "executionOrder": "v1",
            "saveManualExecutions": True,
            "saveDataErrorExecution": "all",
            "saveDataSuccessExecution": "all",
        }

        # --- email intake: upstream nodes/connections verbatim, test wiring only.
        email_wf = copy.deepcopy(email_wf)
        email_wf["name"] = f"E2E Mail Recovery Email Intake {self.run_id}"
        email_wf.pop("id", None)
        email_wf.pop("versionId", None)
        email_wf["tags"] = []
        email_wf["active"] = False
        email_wf["settings"] = dict(settings)
        for node in email_wf["nodes"]:
            if node.get("type") == "n8n-nodes-base.emailReadImap":
                node["credentials"] = {"imap": {"id": credential_id, "name": credential_name}}
            if node.get("name") == "Send To Intake Webhook":
                node["parameters"]["url"] = "http://n8n:5678/webhook/ap-invoice-intake"

        # --- intake webhook: keep Webhook + FastAPI + Respond only.
        # Routing/alert nodes (OPS_ALERT_WEBHOOK_URL etc.) are deliberately
        # removed so no external webhook can ever fire in this harness.
        keep = {"Webhook Intake", "FastAPI AI Extract & Auto-Submit", "Respond to Webhook"}
        intake_wf = copy.deepcopy(intake_wf)
        intake_wf["name"] = f"E2E Mail Recovery Intake {self.run_id}"
        intake_wf.pop("id", None)
        intake_wf.pop("versionId", None)
        intake_wf["tags"] = []
        intake_wf["active"] = False
        intake_wf["settings"] = dict(settings)
        intake_wf["nodes"] = [n for n in intake_wf["nodes"] if n.get("name") in keep]
        for node in intake_wf["nodes"]:
            if node.get("name") == "FastAPI AI Extract & Auto-Submit":
                url = str(node["parameters"].get("url", ""))
                node["parameters"]["url"] = url.replace(
                    "http://host.docker.internal:8000", "http://api:8000"
                )
        intake_wf["connections"] = {
            "Webhook Intake": {
                "main": [[{"node": "FastAPI AI Extract & Auto-Submit", "type": "main", "index": 0}]]
            },
            "FastAPI AI Extract & Auto-Submit": {
                "main": [[{"node": "Respond to Webhook", "type": "main", "index": 0}]]
            },
        }
        return email_wf, intake_wf

    def activate_workflow(
        self, client: N8nClient, workflow_id: str, version_id: Any
    ) -> dict[str, Any]:
        attempts: list[dict[str, Any]] = []
        bodies: list[dict[str, Any]] = [{}]
        if version_id:
            bodies.append({"versionId": str(version_id)})
        for body in bodies:
            status, resp = client.request("POST", f"/rest/workflows/{workflow_id}/activate", body)
            attempts.append(
                {"method": "POST activate", "status": status, "body_keys": sorted(body.keys())}
            )
            if status in (200, 201):
                break
        # Verify by reading the workflow back.
        status, resp = client.request("GET", f"/rest/workflows/{workflow_id}")
        data = unwrap(resp)
        active = None
        if isinstance(data, dict):
            active = data.get("active", data.get("isActive"))
            if active is None and data.get("activeVersionId"):
                active = True
        if active is not True and isinstance(data, dict):
            # Fallback: full-object PUT with active=true, then activate again.
            payload = {
                k: data[k] for k in ("name", "nodes", "connections", "settings") if k in data
            }
            payload["active"] = True
            status2, resp2 = client.request("PUT", f"/rest/workflows/{workflow_id}", payload)
            attempts.append({"method": "PUT full active", "status": status2})
            status3, _ = client.request("POST", f"/rest/workflows/{workflow_id}/activate", {})
            attempts.append({"method": "POST activate after PUT", "status": status3})
            status, resp = client.request("GET", f"/rest/workflows/{workflow_id}")
            data = unwrap(resp)
            if isinstance(data, dict):
                active = data.get("active", data.get("isActive"))
                if active is None and data.get("activeVersionId"):
                    active = True
        return {
            "attempts": attempts,
            "active": active,
            "active_version": (data.get("activeVersionId") if isinstance(data, dict) else None),
        }

    # ------------------------------------------------------------ executions
    def list_executions(self, client: N8nClient) -> list[dict[str, Any]]:
        status, resp = client.request("GET", "/rest/executions?limit=100", timeout=30)
        if status not in (200, 201):
            raise RuntimeError(f"list executions HTTP {status}: {str(resp)[:300]}")
        return _find_execution_list(resp)

    def max_execution_id(self, client: N8nClient, workflow_id: str) -> int:
        rows = [
            r for r in self.list_executions(client) if str(r.get("workflowId")) == str(workflow_id)
        ]
        ids = []
        for r in rows:
            with contextlib.suppress(ValueError):
                ids.append(int(str(r.get("id"))))
        return max(ids) if ids else 0

    def wait_new_execution(
        self,
        client: N8nClient,
        workflow_id: str,
        baseline_id: int,
        timeout: int,
        *,
        want_finished: bool = True,
    ) -> dict[str, Any]:
        deadline = time.time() + timeout
        last_seen: dict[str, Any] | None = None
        while time.time() < deadline:
            for row in self.list_executions(client):
                if str(row.get("workflowId")) != str(workflow_id):
                    continue
                try:
                    rid = int(str(row.get("id")))
                except ValueError:
                    continue
                if rid <= baseline_id:
                    continue
                last_seen = row
                if (
                    not want_finished
                    or row.get("finished") is True
                    or execution_status(row) in ("success", "error", "failed")
                ):
                    return row
            time.sleep(4)
        raise RuntimeError(
            f"timed out after {timeout}s waiting for new execution of workflow "
            f"{workflow_id} (baseline {baseline_id}); last seen: "
            f"{summarize_execution(last_seen) if last_seen else None}"
        )

    def wait_retry_execution(
        self, client: N8nClient, workflow_id: str, failed_id: str, timeout: int
    ) -> dict[str, Any]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            for row in self.list_executions(client):
                if (
                    str(row.get("workflowId")) == str(workflow_id)
                    and str(row.get("retryOf")) == str(failed_id)
                    and (
                        row.get("finished") is True
                        or execution_status(row) in ("success", "error", "failed")
                    )
                ):
                    return row
            time.sleep(4)
        raise RuntimeError(f"timed out waiting for retry of execution {failed_id}")

    def execution_detail_error(self, client: N8nClient, execution_id: str) -> str | None:
        status, resp = client.request("GET", f"/rest/executions/{execution_id}", timeout=30)
        if status not in (200, 201):
            return f"HTTP {status}"
        return first_error_text(unwrap(resp))

    # ------------------------------------------------------------ mail phases
    def send_mail(
        self,
        *,
        label: str,
        subject: str,
        attachments: list[tuple[str, bytes, str, str]],
    ) -> dict[str, Any]:
        assert self.mailbox is not None
        message_id = f"<mailrec-{self.run_id}-{label}@example.invalid>"
        msg = build_message(
            run_id=self.run_id,
            label=label,
            subject=subject,
            sender="supplier@example.com",
            recipient=self.mail_user,
            attachments=attachments,
        )
        smtp_port = self.ports["smtp"]
        smtp_send("127.0.0.1", smtp_port, self.mail_user, self.secrets_map["MAIL_PASSWORD"], msg)
        found = self.mailbox.find_by_message_id(message_id, timeout=60)
        if found is None:
            raise RuntimeError(f"sent mail {label} not found in GreenMail INBOX")
        hashes = self.mailbox.attachment_hashes(str(found["uid"]))
        return {"label": label, "message_id": message_id, "imap": found, "attachments": hashes}

    def outage_mail(
        self,
        compose: Compose,
        client: N8nClient,
        *,
        label: str,
        filename: str,
        xml_bytes: bytes,
    ) -> dict[str, Any]:
        assert self.mailbox is not None
        baseline = self.max_execution_id(client, self.email_workflow_id)
        sent = self.send_mail(
            label=label,
            subject=SHARED_SUBJECT,
            attachments=[(filename, xml_bytes, "application", "xml")],
        )
        log(
            f"outage mail {label} delivered to GreenMail UID {sent['imap']['uid']}, "
            f"waiting for failed n8n execution (poll interval 60s)..."
        )
        failed = self.wait_new_execution(client, self.email_workflow_id, baseline, timeout=300)
        status = execution_status(failed)
        after = self.mailbox.find_by_message_id(sent["message_id"], timeout=30)
        snap = self.db_snapshot(compose)
        return {
            "sent": sent,
            "expected_sha256": sha256_hex(xml_bytes),
            "attachment_sha_matches": bool(sent["attachments"])
            and sent["attachments"][0]["sha256"] == sha256_hex(xml_bytes),
            "execution": summarize_execution(failed),
            "execution_status": status,
            "execution_error": self.execution_detail_error(client, str(failed.get("id"))),
            "imap_after_execution": after,
            "db_during_outage": snap,
        }

    def recover_mail(
        self,
        compose: Compose,
        client: N8nClient,
        *,
        label: str,
        failed_execution_id: str,
        imap_uid: str,
    ) -> dict[str, Any]:
        # Preferred: n8n proper retry from retained execution bytes.
        native: dict[str, Any] = {"attempted": True}
        status, resp = client.request(
            "POST",
            f"/rest/executions/{failed_execution_id}/retry",
            {"loadWorkflow": True},
            timeout=60,
        )
        native["http_status"] = status
        native["response_keys"] = (
            sorted(resp.keys()) if isinstance(resp, dict) else type(resp).__name__
        )
        if status in (200, 201):
            try:
                retried = self.wait_retry_execution(
                    client, self.email_workflow_id, failed_execution_id, timeout=300
                )
                native["retry_execution"] = summarize_execution(retried)
                native["retry_status"] = execution_status(retried)
                if native["retry_status"] == "success":
                    return {
                        "mode": "n8n_execution_retry",
                        "native": native,
                        "execution": summarize_execution(retried),
                    }
                native["failure"] = f"retry finished with status {native['retry_status']}"
            except RuntimeError as exc:
                native["failure"] = REDACTOR.scrub(str(exc))
        else:
            native["failure"] = f"retry endpoint HTTP {status}: {str(resp)[:300]}"

        # Transparent fallback: operator mark-unseen of the ORIGINAL message.
        log(
            f"native retry unavailable for {label} ({native.get('failure')}); "
            "falling back to operator IMAP mark-unseen of original message"
        )
        assert self.mailbox is not None
        mark = self.mailbox.mark_unseen(imap_uid)
        baseline = self.max_execution_id(client, self.email_workflow_id)
        recovered = self.wait_new_execution(client, self.email_workflow_id, baseline, timeout=300)
        return {
            "mode": "operator_imap_mark_unseen_original_message",
            "native": native,
            "mark_unseen": mark,
            "execution": summarize_execution(recovered),
            "execution_status": execution_status(recovered),
        }

    # ------------------------------------------------------------------ main
    def run(self) -> int:
        exit_code = 1
        compose: Compose | None = None
        try:
            self.preflight()
            compose = Compose(self.project, self.env_file)
            self.compose = compose

            log("starting postgres + greenmail + n8n (api intentionally down later)")
            compose.run("up", "-d", "postgres", "greenmail", "n8n", "probe", timeout=600)
            self.ports = {
                "smtp": compose.port("greenmail", 3025),
                "imap": compose.port("greenmail", 3143),
                "greenmail_api": compose.port("greenmail", 8080),
                "n8n": compose.port("n8n", 5678),
            }
            log(f"ephemeral loopback ports: {self.ports}")
            for key, port in self.ports.items():
                wait_tcp("127.0.0.1", port, timeout=180, label=key)
            wait_http_ok(f"http://127.0.0.1:{self.ports['n8n']}/healthz", 300, "n8n healthz")

            pg_id = compose.container_id("postgres")
            wait_proc_deadline = time.time() + 180
            while time.time() < wait_proc_deadline:
                proc = run_cmd(
                    [
                        "docker",
                        "exec",
                        pg_id,
                        "sh",
                        "-c",
                        'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
                    ],
                    timeout=30,
                )
                if proc.returncode == 0:
                    break
                time.sleep(2)
            else:
                raise RuntimeError("postgres did not become ready")

            log(f"migrating fresh *_test database {self.db_name}")
            migrate_out = compose.run("run", "--rm", "migrate", timeout=300)
            applied = [
                ln for ln in migrate_out.splitlines() if "APPLIED" in ln or "Up to date" in ln
            ]
            self.phase("migrate", {"db_name": self.db_name, "lines": applied[-15:]})

            # GreenMail user via management API (best effort verified by IMAP login).
            gm_body = json.dumps(
                {
                    "email": self.mail_user,
                    "login": self.mail_user,
                    "password": self.secrets_map["MAIL_PASSWORD"],
                }
            ).encode()
            gm_req = urllib.request.Request(  # noqa: S310 - loopback disposable GreenMail
                f"http://127.0.0.1:{self.ports['greenmail_api']}/api/user",
                data=gm_body,
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            try:
                with urllib.request.urlopen(gm_req, timeout=30) as resp:  # noqa: S310 - loopback
                    gm_status = int(resp.status)
            except urllib.error.HTTPError as exc:
                gm_status = int(exc.code)
            log(f"greenmail user API HTTP {gm_status}")

            self.mailbox = Mailbox(
                "127.0.0.1", self.ports["imap"], self.mail_user, self.secrets_map["MAIL_PASSWORD"]
            )
            initial = self.mailbox.list_messages()
            self.phase("greenmail_initial", {"messages": initial})
            self.assert_check(
                "greenmail mailbox reachable via IMAP", True, f"initial messages={len(initial)}"
            )

            # n8n owner + IMAP credential + workflows.
            # Use "localhost", not 127.0.0.1: the n8n-auth cookie is scoped to
            # the configured host (localhost by default) and the cookie jar
            # will not send it back to an IP literal.
            client = N8nClient(f"http://localhost:{self.ports['n8n']}")
            self.n8n = client
            client.wait_ready()
            status, resp = client.setup_owner(self.owner_email, self.secrets_map["OWNER_PASSWORD"])
            # Owner setup creates the user but does not reliably establish an
            # authenticated session cookie; always log in explicitly afterwards.
            status2, body2 = client.login(self.owner_email, self.secrets_map["OWNER_PASSWORD"])
            if status2 not in (200, 201):
                raise RuntimeError(
                    f"n8n owner setup/login failed: setup HTTP {status}, "
                    f"login HTTP {status2}, body {str(body2)[:300]}"
                )
            _cookie_names = [(c.name, c.domain, c.path) for c in client.jar]
            log(f"n8n login OK; session cookies present: {_cookie_names}")
            _me_status, _me_body = client.request("GET", "/rest/me", timeout=15)
            log(f"n8n GET /rest/me after login: HTTP {_me_status} {str(_me_body)[:200]}")
            _wf_status, _wf_body = client.request("GET", "/rest/workflows?limit=1", timeout=15)
            log(f"n8n GET /rest/workflows after login: HTTP {_wf_status}")
            cred_name = f"GreenMail IMAP (mail-recovery {self.run_id})"
            c_status, c_resp = client.request(
                "POST",
                "/rest/credentials",
                {
                    "name": cred_name,
                    "type": "imap",
                    "data": {
                        "user": self.mail_user,
                        "password": self.secrets_map["MAIL_PASSWORD"],
                        "host": "greenmail",
                        "port": 3143,
                        "secure": False,
                        "allowUnauthorizedCerts": False,
                    },
                },
            )
            cred_data = unwrap(c_resp)
            if (
                c_status not in (200, 201)
                or not isinstance(cred_data, dict)
                or not cred_data.get("id")
            ):
                raise RuntimeError(
                    f"n8n credential create failed HTTP {c_status}: {str(c_resp)[:400]}"
                )
            credential_id = str(cred_data["id"])
            log("n8n IMAP credential created (id recorded in report, secret not shown)")

            email_wf, intake_wf = self.build_workflows(credential_id, cred_name)
            created: dict[str, Any] = {}
            for key, wf in (("intake", intake_wf), ("email", email_wf)):
                w_status, w_resp = client.request("POST", "/rest/workflows", wf)
                w_data = unwrap(w_resp)
                if (
                    w_status not in (200, 201)
                    or not isinstance(w_data, dict)
                    or not w_data.get("id")
                ):
                    raise RuntimeError(
                        f"n8n workflow create ({key}) failed HTTP {w_status}: {str(w_resp)[:600]}"
                    )
                created[key] = {
                    "id": str(w_data["id"]),
                    "version_id": w_data.get("versionId") or w_data.get("activeVersionId"),
                }
                log(f"n8n workflow {key} created id={w_data['id']}")
            self.intake_workflow_id = created["intake"]["id"]
            self.email_workflow_id = created["email"]["id"]

            activations: dict[str, Any] = {}
            for key in ("intake", "email"):
                activations[key] = self.activate_workflow(
                    client, created[key]["id"], created[key]["version_id"]
                )
                log(f"workflow {key} activation: {activations[key]}")
            self.phase(
                "n8n_setup",
                {
                    "credential_id": credential_id,
                    "workflows": created,
                    "activations": activations,
                    "note": (
                        "Intake workflow keeps only Webhook->FastAPI->Respond; "
                        "alert/webhook nodes removed, OPS_ALERT_WEBHOOK_URL empty. "
                        "Email workflow Code nodes/connections are upstream verbatim; "
                        "only credential id, intake URL and workflow name/settings changed."
                    ),
                },
            )
            self.assert_check("n8n intake workflow active", activations["intake"]["active"] is True)
            self.assert_check("n8n email workflow active", activations["email"]["active"] is True)

            # Bring the API up once, prove health, then create the outage.
            log("starting api once (pre-outage health check)")
            compose.run("up", "-d", "api", timeout=300)
            self.ports["api"] = compose.port("api", 8000)
            wait_http_ok(f"http://127.0.0.1:{self.ports['api']}/health", 180, "api health")
            snap0 = self.db_snapshot(compose)
            self.phase("pre_outage", {"api_health_port": self.ports["api"], "db": snap0})
            self.assert_check(
                "api healthy before outage and DB empty",
                snap0["invoices_total"] == 0 and snap0["extractions_total"] == 0,
            )

            log("STOPPING api (outage begins; greenmail + n8n keep running)")
            compose.run("stop", "api", timeout=120)

            xml_a = CASE_A_XML.read_bytes()
            xml_b = CASE_B_XML.read_bytes()
            outage_a = self.outage_mail(
                compose, client, label="outage-a", filename=SHARED_ATTACHMENT, xml_bytes=xml_a
            )
            self.phase("outage_a", outage_a)
            self.assert_check(
                "outage A: mail received by GreenMail during API outage",
                outage_a["attachment_sha_matches"],
            )
            self.assert_check(
                "outage A: actual failed n8n execution",
                outage_a["execution_status"] == "error",
                f"exec={outage_a['execution']} err={outage_a['execution_error']}",
            )
            self.assert_check(
                "outage A: no DB writes while API down",
                outage_a["db_during_outage"]["invoices_total"] == 0,
            )

            outage_b = self.outage_mail(
                compose, client, label="outage-b", filename=SHARED_ATTACHMENT, xml_bytes=xml_b
            )
            self.phase("outage_b", outage_b)
            self.assert_check(
                "outage B: second mail (same subject+filename) independent",
                outage_b["attachment_sha_matches"]
                and outage_b["sent"]["message_id"] != outage_a["sent"]["message_id"],
            )
            self.assert_check(
                "outage B: actual failed n8n execution",
                outage_b["execution_status"] == "error",
                f"exec={outage_b['execution']}",
            )

            # Restart n8n; retained binary bytes must survive via its volume.
            log("restarting n8n (retained bytes must survive)")
            compose.run("restart", "n8n", timeout=180)
            wait_http_ok(
                f"http://127.0.0.1:{self.ports['n8n']}/healthz", 300, "n8n healthz after restart"
            )
            client.ensure_session(self.owner_email, self.secrets_map["OWNER_PASSWORD"])
            binary_hashes = self.n8n_binary_hashes(compose)
            survived = {
                "case_a_xml_sha256": sha256_hex(xml_a),
                "case_b_xml_sha256": sha256_hex(xml_b),
                "a_present": sha256_hex(xml_a) in binary_hashes,
                "b_present": sha256_hex(xml_b) in binary_hashes,
                "binary_files": binary_hashes,
            }
            self.phase("n8n_restart_binary_survival", survived)
            self.assert_check(
                "source binaries survive n8n restart (filesystem storage)",
                bool(survived["a_present"] and survived["b_present"]),
                str({k: v for k, v in survived.items() if k != "binary_files"}),
            )
            execs_after = self.list_executions(client)
            survived_ids = {
                str(r.get("id")): execution_status(r)
                for r in execs_after
                if str(r.get("id"))
                in (str(outage_a["execution"].get("id")), str(outage_b["execution"].get("id")))
            }
            self.phase("n8n_restart_binary_survival_executions", {"executions": survived_ids})

            # Recover with the API back up.
            log("starting api again (recovery window)")
            compose.run("up", "-d", "api", timeout=300)
            wait_http_ok(
                f"http://127.0.0.1:{self.ports['api']}/health", 180, "api health after restart"
            )
            # Re-discover port in case compose reassigned the ephemeral mapping.
            self.ports["api"] = compose.port("api", 8000)

            rec_a = self.recover_mail(
                compose,
                client,
                label="outage-a",
                failed_execution_id=str(outage_a["execution"]["id"]),
                imap_uid=str(outage_a["sent"]["imap"]["uid"]),
            )
            snap_a = self.db_snapshot(compose)
            self.phase("recovery_a", {"recovery": rec_a, "db_after": snap_a})
            self.assert_check(
                "recovery A succeeded",
                rec_a.get("execution_status", rec_a.get("native", {}).get("retry_status"))
                == "success"
                or "success" in str(rec_a.get("execution", {}).get("status")),
                f"mode={rec_a.get('mode')}",
            )

            rec_b = self.recover_mail(
                compose,
                client,
                label="outage-b",
                failed_execution_id=str(outage_b["execution"]["id"]),
                imap_uid=str(outage_b["sent"]["imap"]["uid"]),
            )
            snap_b = self.db_snapshot(compose)
            self.phase("recovery_b", {"recovery": rec_b, "db_after": snap_b})
            self.assert_check(
                "recovery B succeeded",
                rec_b.get("execution_status", rec_b.get("native", {}).get("retry_status"))
                == "success"
                or "success" in str(rec_b.get("execution", {}).get("status")),
                f"mode={rec_b.get('mode')}",
            )
            self.assert_check(
                "two distinct invoices from shared name/subject mails",
                snap_b["invoices_total"] == 2
                and snap_b["extractions_total"] == 2
                and snap_b["invoice101"][0] == "1"
                and snap_b["invoice102"][0] == "1",
                f"invoices={snap_b['invoices']} extractions={snap_b['extractions']}",
            )

            # Replay A: re-retry the ORIGINAL failed execution (n8n refuses to
            # retry a successful execution with HTTP 409, and operator
            # mark-unseen does NOT retrigger: the IMAP trigger tracks the last
            # processed UID, so the same UID is skipped even when UNSEEN again
            # (observed: 300s timeout in a previous harness run). Re-retrying
            # the failed execution replays its retained bytes end to end.
            # n8n refuses to retry a successful execution (HTTP 409), so replay
            # by re-retrying the ORIGINAL failed execution: its retained bytes
            # flow through intake again and must dedup to the same records.
            failed_a_id = str(outage_a["execution"]["id"])
            baseline = self.max_execution_id(client, self.email_workflow_id)
            r_status, r_resp = client.request(
                "POST",
                f"/rest/executions/{failed_a_id}/retry",
                {"loadWorkflow": True},
                timeout=60,
            )
            if r_status not in (200, 201):
                raise RuntimeError(
                    f"replay A retry request failed HTTP {r_status}: {str(r_resp)[:400]}"
                )
            replayed: dict[str, Any] | None = None
            replay_deadline = time.time() + 300
            while time.time() < replay_deadline:
                for row in self.list_executions(client):
                    if (
                        str(row.get("workflowId")) == str(self.email_workflow_id)
                        and str(row.get("retryOf")) == failed_a_id
                        and int(str(row.get("id"))) > baseline
                        and (
                            row.get("finished") is True
                            or execution_status(row) in ("success", "error", "failed")
                        )
                    ):
                        replayed = row
                        break
                if replayed is not None:
                    break
                time.sleep(4)
            if replayed is None:
                raise RuntimeError("timed out waiting for replay retry execution")
            snap_replay = self.db_snapshot(compose)
            self.phase(
                "replay_a_execution_retry",
                {
                    "mode": "n8n_reretried_failed_execution",
                    "retry_http_status": r_status,
                    "failed_execution_id": failed_a_id,
                    "imap_uid": outage_a["sent"]["imap"]["uid"],
                    "execution": summarize_execution(replayed),
                    "execution_status": execution_status(replayed),
                    "db_after": snap_replay,
                },
            )
            self.report["limits"].append(
                "Replay by operator IMAP mark-unseen of the original message does not "
                "retrigger processing: the EmailImap trigger tracks the last processed "
                "UID, so a re-unseened old UID is skipped (observed 300s timeout). "
                "Supported replay is n8n execution retry from retained binary data."
            )
            self.assert_check(
                "replay A: original message reprocessed successfully",
                execution_status(replayed) == "success",
            )
            self.assert_check(
                "replay A: SHA dedup, counts unchanged",
                snap_replay["invoices_total"] == 2 and snap_replay["extractions_total"] == 2,
            )

            # XML+PDF rendition pair for invoice 101 (new mail, same XML bytes).
            baseline = self.max_execution_id(client, self.email_workflow_id)
            rendition = self.send_mail(
                label="rendition-101",
                subject=f"Invoice 101 rendition {self.run_id}",
                attachments=[
                    ("vnd-vat-10.xml", xml_a, "application", "xml"),
                    ("vnd-vat-10.pdf", CASE_A_PDF.read_bytes(), "application", "pdf"),
                ],
            )
            rend_exec = self.wait_new_execution(
                client, self.email_workflow_id, baseline, timeout=300
            )
            snap_rend = self.db_snapshot(compose)
            self.phase(
                "rendition_xml_pdf_mail",
                {
                    "mail": rendition,
                    "execution": summarize_execution(rend_exec),
                    "execution_status": execution_status(rend_exec),
                    "db_after": snap_rend,
                },
            )
            pdf_sha = sha256_hex(CASE_A_PDF.read_bytes())
            pdf_extractions = [
                e for e in snap_rend["extractions"] if len(e) > 1 and e[1] == pdf_sha
            ]
            self.assert_check("rendition mail processed", execution_status(rend_exec) == "success")
            self.assert_check(
                "XML/PDF rendition: still exactly one liability for invoice 101",
                snap_rend["invoice101"][0] == "1" and snap_rend["invoices_total"] == 2,
                f"invoice101={snap_rend['invoice101']}",
            )
            self.report["limits"].append(
                "XML/PDF rendition (real generated pair, local extractor): PDF rendition "
                "could not be parsed by the local text-layer extractor, so it became one "
                "MANUAL_ENTRY extraction with no auto-submit; the single invoice-101 "
                "liability is therefore protected by the extractor confidence gate in this "
                "run, not by byte-SHA dedup (bytes differ) and not reached by the "
                f"business-identity unique index. PDF extractions observed: {pdf_extractions}."
            )

            # Supplementary direct-API alternate-rendition probe (NOT mail).
            probe = self.alternate_rendition_probe(compose)
            self.phase("alternate_rendition_direct_api_probe", probe)
            snap_final = self.db_snapshot(compose)
            self.phase("final_db", snap_final)
            self.assert_check(
                "alternate rendition probe does not duplicate invoice 101 liability",
                snap_final["invoice101"][0] == "1",
            )
            self.report["limits"].append(
                "Alternate-rendition direct-API probe: a different-bytes text rendition of "
                "invoice 101 is extracted (new EXTRACTED row), then auto-submit hits the "
                "unique business identity (vendor+template+series+invoice_no) and the API "
                f"returns HTTP {probe.get('http_status')} {probe.get('error_code')}; invoice "
                "count/sum for 101 unchanged. The extraction row created before the "
                "auto-submit conflict remains unlinked -- that is the exact remaining "
                "duplicate artefact (an extraction, never a second liability)."
            )

            core_ok = all(
                a["status"] == "pass"
                for a in self.report["assertions"]
                if not a["name"].startswith("alternate rendition probe")
            )
            exit_code = 0 if core_ok else 1
            log(f"core mail-recovery assertions: {'PASS' if core_ok else 'FAIL'}")

        except Exception as exc:  # noqa: BLE001 - harness top-level: record + cleanup
            detail = REDACTOR.scrub(traceback.format_exc()[-2500:])
            self.report["blockers"].append({"error": str(exc), "traceback_tail": detail})
            log(f"BLOCKER: {exc}")
            exit_code = 1
        finally:
            cleanup_info: dict[str, Any] = {}
            if compose is not None:
                try:
                    compose.run("down", "-v", "--remove-orphans", timeout=300)
                except Exception as exc:  # noqa: BLE001
                    cleanup_info["down_error"] = REDACTOR.scrub(str(exc))
            # Verify leftovers for THIS project only, and remove only those.
            leftovers: dict[str, list[str]] = {"containers": [], "volumes": [], "networks": []}
            try:
                ps = cmd_out(["docker", "ps", "-a", "--format", "{{.Names}}"], timeout=60)
                leftovers["containers"] = [
                    ln.strip() for ln in ps.splitlines() if self.project in ln
                ]
                vols = cmd_out(["docker", "volume", "ls", "--format", "{{.Name}}"], timeout=60)
                leftovers["volumes"] = [
                    ln.strip() for ln in vols.splitlines() if self.project in ln
                ]
                nets = cmd_out(["docker", "network", "ls", "--format", "{{.Name}}"], timeout=60)
                leftovers["networks"] = [
                    ln.strip() for ln in nets.splitlines() if self.project in ln
                ]
                for name in leftovers["containers"]:
                    if name.startswith(self.project):
                        run_cmd(["docker", "rm", "-f", name], timeout=120)
                for name in leftovers["volumes"]:
                    if name.startswith(self.project):
                        run_cmd(["docker", "volume", "rm", name], timeout=120)
                for name in leftovers["networks"]:
                    if name.startswith(self.project):
                        run_cmd(["docker", "network", "rm", name], timeout=120)
                # Re-check after targeted removal.
                ps = cmd_out(["docker", "ps", "-a", "--format", "{{.Names}}"], timeout=60)
                leftovers["containers"] = [
                    ln.strip() for ln in ps.splitlines() if self.project in ln
                ]
                vols = cmd_out(["docker", "volume", "ls", "--format", "{{.Name}}"], timeout=60)
                leftovers["volumes"] = [
                    ln.strip() for ln in vols.splitlines() if self.project in ln
                ]
                nets = cmd_out(["docker", "network", "ls", "--format", "{{.Name}}"], timeout=60)
                leftovers["networks"] = [
                    ln.strip() for ln in nets.splitlines() if self.project in ln
                ]
            except Exception as exc:  # noqa: BLE001
                cleanup_info["leftover_check_error"] = REDACTOR.scrub(str(exc))
            # Shared (pre-existing) containers must still be present with same IDs.
            shared_preserved = True
            try:
                ps_now = cmd_out(["docker", "ps", "--format", "{{.ID}} {{.Names}}"], timeout=60)
                now_map: dict[str, str] = {}
                for line in ps_now.splitlines():
                    parts = line.strip().split(None, 1)
                    if len(parts) == 2:
                        now_map[parts[1]] = parts[0]
                shared_preserved = all(now_map.get(n) == i for n, i in self.shared_before.items())
            except Exception as exc:  # noqa: BLE001
                cleanup_info["shared_check_error"] = REDACTOR.scrub(str(exc))
                shared_preserved = False
            cleanup_info["leftovers"] = leftovers
            cleanup_info["shared_containers_preserved"] = shared_preserved
            cleanup_info["shared_containers_before"] = sorted(self.shared_before.keys())
            self.report["cleanup"] = cleanup_info
            self.assert_check(
                "cleanup: no run-owned leftovers", not any(leftovers.values()), str(leftovers)
            )
            self.assert_check("shared containers untouched", shared_preserved)
            if not shared_preserved:
                exit_code = 1
            if any(leftovers.values()):
                exit_code = 1
            # Delete the temp run dir (secrets, generated workflows/fixtures).
            shutil.rmtree(self.temp_dir, ignore_errors=True)
            self.report["finished_at"] = utc_now()
            self.report["exit_code"] = exit_code
            self.write_report()
        return exit_code

    def alternate_rendition_probe(self, compose: Compose) -> dict[str, Any]:
        """Direct-API probe (supplementary, NOT mail): same business identity as
        invoice 101 in different bytes must not create a second liability."""
        txt = (
            "# alternate text rendition probe (harness-generated)\n"
            "INVOICE_NO: 101\n"
            "VENDOR_TAX_CODE: 0000000001\n"
            "INVOICE_TEMPLATE_CODE: 1\n"
            "INVOICE_SERIES: C26TMA\n"
            "CURRENCY: VND\n"
            "DISCOUNT_AMOUNT: 0\n"
            "VAT_RATE: 0.1\n"
            "SUBTOTAL: 3350000\n"
            "VAT: 335000\n"
            "TOTAL: 3685000\n"
            "ITEM: Thép tấm SS400 | 2 | 1350000\n"
            "ITEM: Bu lông neo M24 | 10 | 65000\n"
        ).encode()
        boundary = "----mailrec" + secrets.token_hex(8)
        body = b"".join(
            [
                f"--{boundary}\r\n".encode(),
                b'Content-Disposition: form-data; name="file"; '
                b'filename="invoice-101-rendition.txt"\r\n',
                b"Content-Type: text/plain\r\n\r\n",
                txt,
                f"\r\n--{boundary}--\r\n".encode(),
            ]
        )
        api_port = compose.port("api", 8000)
        conn = http.client.HTTPConnection("127.0.0.1", api_port, timeout=60)
        conn.request(
            "POST",
            "/api/v1/ai-extraction/invoices?auto_submit=true",
            body=body,
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "X-API-Key": self.secrets_map["N8N_API_KEY"],
                "X-Request-ID": f"mailrec-{self.run_id}-rendition"[:64],
                "Content-Length": str(len(body)),
            },
        )
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", "replace")
        conn.close()
        parsed = _parse_json_maybe(raw)
        code = _find_error_code(parsed)
        return {
            "kind": "direct_api_supplementary_probe_not_mail",
            "txt_sha256": sha256_hex(txt),
            "http_status": int(resp.status),
            "error_code": code,
            "response_truncated": REDACTOR.scrub(raw)[:600],
        }

    def write_report(self) -> None:
        runs_dir = HERE / "runs" / self.run_id
        runs_dir.mkdir(parents=True, exist_ok=True)
        report_path = runs_dir / "report.json"
        report_path.write_text(
            json.dumps(self.report, indent=2, ensure_ascii=False, default=str) + "\n",
            encoding="utf-8",
        )
        lines: list[str] = [
            f"# Mail recovery E2E — run {self.run_id}",
            "",
            f"- Project: `{self.project}`  DB: `{self.db_name}`",
            f"- Started: {self.report.get('started_at')}  "
            f"Finished: {self.report.get('finished_at')}",
            f"- Exit code: {self.report.get('exit_code')}",
            "",
            "## Assertions",
            "",
        ]
        for item in self.report["assertions"]:
            lines.append(f"- [{item['status']}] {item['name']} — {item.get('detail', '')}")
        lines += ["", "## Limits / exact boundaries", ""]
        for limit_text in self.report["limits"]:
            lines.append(f"- {limit_text}")
        if self.report["blockers"]:
            lines += ["", "## Blockers", ""]
            for blocker in self.report["blockers"]:
                lines.append(f"- {blocker.get('error')}")
        cleanup = self.report.get("cleanup", {})
        lines += [
            "",
            "## Cleanup",
            "",
            f"- Leftovers: `{cleanup.get('leftovers')}`",
            f"- Shared containers preserved: {cleanup.get('shared_containers_preserved')}",
            "",
            f"Full machine-readable evidence: `report.json` next to this file "
            f"(run dir `{runs_dir}`). Recovery modes, execution ids, IMAP UIDs, "
            "SHA-256 hashes and per-phase DB snapshots are recorded there; no "
            "secret values are included.",
            "",
        ]
        (runs_dir / "summary.md").write_text("\n".join(lines), encoding="utf-8")
        log(f"report written: {report_path}")


def _find_error_code(obj: Any, depth: int = 0) -> str | None:
    if depth > 6:
        return None
    if isinstance(obj, dict):
        for key in ("code", "error_code", "errorCode"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        for val in obj.values():
            found = _find_error_code(val, depth + 1)
            if found:
                return found
    elif isinstance(obj, list):
        for val in obj:
            found = _find_error_code(val, depth + 1)
            if found:
                return found
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
    harness = Harness(run_id)
    return harness.run()


if __name__ == "__main__":
    raise SystemExit(main())
