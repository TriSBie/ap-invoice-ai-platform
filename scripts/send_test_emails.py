"""Send the 5 PRD-002 email-intake scenarios to the local GreenMail lab (T-209).

SMTP (stdlib only) to 127.0.0.1:3025 by default. Attachments come from the
synthetic dataset in ``evals/einvoice/generated`` (generate it first with
``scripts/generate_einvoice_dataset.py``). Scenarios, mirroring PRD-002 E3:
XML+PDF, PDF only, ZIP archive, PDF + tiny signature logo, and a resend of
the first mail (downstream dedup is by file SHA-256, so identical bytes).
"""

import argparse
import base64
import io
import json
import os
import smtplib
import sys
import time
import urllib.request
import zipfile
from email.message import EmailMessage
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 1x1 transparent PNG, well under the ~10 KB logo filter threshold.
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII="
)


def _ensure_greenmail_user(api_base: str, user: str, password: str) -> None:
    """Best-effort user provisioning via the GreenMail management API."""
    body = json.dumps({"email": user, "login": user, "password": password}).encode()
    request = urllib.request.Request(
        f"{api_base}/api/user",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            print(f"greenmail user API: HTTP {response.status}")
    except Exception as exc:  # already exists or API unavailable; SMTP may still work
        print(f"greenmail user API skipped: {type(exc).__name__}")


def _connect_smtp(host: str, port: int, user: str, password: str) -> smtplib.SMTP:
    deadline = time.time() + 60
    last_exc: Exception | None = None
    while time.time() < deadline:
        try:
            smtp = smtplib.SMTP(host, port, timeout=15)
            try:
                smtp.login(user, password)
            except smtplib.SMTPException:
                # GreenMail auto-provisions on first auth in most setups; if
                # login is rejected we still try an unauthenticated send and
                # let the IMAP check surface any problem.
                pass
            return smtp
        except (OSError, smtplib.SMTPException) as exc:
            last_exc = exc
            time.sleep(2)
    raise RuntimeError(f"SMTP not reachable at {host}:{port}: {last_exc}")


def _message(
    subject: str,
    sender: str,
    recipient: str,
    attachments: list[tuple[str, bytes, str, str]],
) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = recipient
    msg.set_content("Synthetic e-invoice lab mail (PRD-002 T-209). Attachments are fixtures.")
    for filename, data, maintype, subtype in attachments:
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return msg


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.environ.get("MAIL_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("MAIL_PORT", "3025")))
    parser.add_argument("--api-port", type=int, default=8080)
    parser.add_argument("--user", default=os.environ.get("MAIL_USER", "ap-lab@example.com"))
    parser.add_argument("--password", default=os.environ.get("MAIL_PASSWORD", "ap-lab-pass-123"))
    parser.add_argument("--from-addr", default="supplier@example.com")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=ROOT / "evals" / "einvoice" / "generated",
        help="Generated synthetic dataset dir (xml/ and pdf/ subdirs)",
    )
    parser.add_argument("--case", default="vnd-vat-10", help="Dataset case id to attach")
    args = parser.parse_args()

    xml_path = args.data_dir / "xml" / f"{args.case}.xml"
    pdf_path = args.data_dir / "pdf" / f"{args.case}.pdf"
    for required in (xml_path, pdf_path):
        if not required.exists():
            sys.exit(
                f"ERROR: {required} missing. Generate the dataset first:\n"
                "  python scripts/generate_einvoice_dataset.py --font <Vietnamese.ttf> "
                "--scan-backend pillow"
            )
    xml_bytes = xml_path.read_bytes()
    pdf_bytes = pdf_path.read_bytes()

    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(xml_path.name, xml_bytes)
        archive.writestr(pdf_path.name, pdf_bytes)
    zip_bytes = zip_buffer.getvalue()

    prefix = "[einvoice-eval]"
    scenarios: list[EmailMessage] = [
        _message(
            f"{prefix} 1 xml+pdf {args.case}",
            args.from_addr,
            args.user,
            [
                (xml_path.name, xml_bytes, "application", "xml"),
                (pdf_path.name, pdf_bytes, "application", "pdf"),
            ],
        ),
        _message(
            f"{prefix} 2 pdf-only {args.case}",
            args.from_addr,
            args.user,
            [(pdf_path.name, pdf_bytes, "application", "pdf")],
        ),
        _message(
            f"{prefix} 3 zip {args.case}",
            args.from_addr,
            args.user,
            [(f"{args.case}.zip", zip_bytes, "application", "zip")],
        ),
        _message(
            f"{prefix} 4 pdf+logo {args.case}",
            args.from_addr,
            args.user,
            [
                (pdf_path.name, pdf_bytes, "application", "pdf"),
                ("logo.png", TINY_PNG, "image", "png"),
            ],
        ),
    ]
    # Scenario 5: exact resend of scenario 1 (same subject and bytes).
    scenarios.append(
        _message(
            f"{prefix} 1 xml+pdf {args.case}",
            args.from_addr,
            args.user,
            [
                (xml_path.name, xml_bytes, "application", "xml"),
                (pdf_path.name, pdf_bytes, "application", "pdf"),
            ],
        )
    )

    _ensure_greenmail_user(f"http://{args.host}:{args.api_port}", args.user, args.password)
    smtp = _connect_smtp(args.host, args.port, args.user, args.password)
    try:
        for msg in scenarios:
            smtp.send_message(msg)
            print(f"sent: {msg['Subject']}")
    finally:
        smtp.quit()
    print(f"done: {len(scenarios)} messages to {args.user} via {args.host}:{args.port}")


if __name__ == "__main__":
    main()
