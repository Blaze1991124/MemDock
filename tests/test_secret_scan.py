"""Unit tests for pure-stdlib secret scanner (MemDock V1.6 F1).

All synthetic credential fixtures are assembled dynamically at runtime so no
literal secret-like tokens appear in repository source files.
"""

from __future__ import annotations

import base64

from memdock.secret_scan import (
    format_findings,
    redact_text,
    scan_card_text,
    scan_text,
)


def _samples() -> dict[str, str]:
    """Assemble synthetic credential samples dynamically at runtime."""
    basic_raw = base64.b64encode(b"deploy_user:SuperReal99Pass!").decode("ascii")
    pem_body = "MIIE" + ("A1b2C3d4" * 7)
    return {
        "aws_access_key_id": "AKIA" + "9Z8Y7X6W5V4U3T2S",
        "github_token": "ghp_" + ("Ab12Cd34Ef56" * 3),
        "gitlab_token": "glpat-" + ("Xy98Zw76Vu54" * 2),
        "anthropic_api_key": "sk-ant-api03-" + ("Mn45Op67Qr89St01Uv23" * 2),
        "openai_api_key": "sk-proj-" + ("Jk12Lm34No56Pq78Rs90Tu12Vw34Xy56"),
        "google_api_key": "AIza" + ("SyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q"),
        "slack_token": "xoxb-" + "1234567890-abcdef123456",
        "stripe_live_key": "sk_live_" + ("1a2B3c4D5e6F7g8H9i0J1k2L"),
        "http_auth_credential": "Bearer " + ("eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ912345"),
        "http_auth_basic": "Basic " + basic_raw,
        "db_uri_password": "postgresql://appuser:" + "R3alS3cret!9" + "@db.internal:5432/prod",
        "private_key_block": (
            "-----BEGIN RSA " + "PRIVATE KEY-----\n"
            f"{pem_body}\n"
            "-----END RSA " + "PRIVATE KEY-----"
        ),
    }


def test_all_rules_detect_positive_samples_without_echo() -> None:
    samples = _samples()
    expected_rule = {
        "aws_access_key_id": "aws_access_key_id",
        "github_token": "github_token",
        "gitlab_token": "gitlab_token",
        "anthropic_api_key": "anthropic_api_key",
        "openai_api_key": "openai_api_key",
        "google_api_key": "google_api_key",
        "slack_token": "slack_token",
        "stripe_live_key": "stripe_live_key",
        "http_auth_credential": "http_auth_credential",
        "http_auth_basic": "http_auth_credential",
        "db_uri_password": "db_uri_password",
        "private_key_block": "private_key_block",
    }

    for name, sample in samples.items():
        findings = scan_text(f"line1\n{sample}\nline3\n", region="body")
        rules = [f.rule_id for f in findings]
        assert expected_rule[name] in rules, f"{name} missed: got {rules}"
        assert findings[0].line == 2
        assert findings[0].region == "body"

        formatted = format_findings(findings)
        assert sample not in formatted
        prefix = sample.splitlines()[0][:8]
        if len(prefix) >= 8 and prefix not in ("-----BEG", "postgres"):
            assert prefix not in formatted


def test_anthropic_key_does_not_double_report_as_openai() -> None:
    sample = _samples()["anthropic_api_key"]
    findings = scan_text(sample, region="body")
    assert [f.rule_id for f in findings] == ["anthropic_api_key"]


def test_false_positive_exclusions_and_placeholders() -> None:
    basic_placeholder = base64.b64encode(b"admin:changeme").decode("ascii")
    benign_lines = [
        # Official AWS example key ending in EXAMPLE
        "AWS_ACCESS_KEY_ID=" + "AKIA" + "IOSFODNN7EXAMPLE",
        # Short / non-matching prefixes
        "ghp_tooshort123",
        "glpat-short",
        "AIzaShortKey",
        # Stripe test key intentionally ignored
        "sk_test_" + ("1a2B3c4D5e6F7g8H9i0J1k2L"),
        # OpenAI hyphenated identifier (triple hyphen or letters-only)
        "sk-this---is---not---a---real---openai---secret---key",
        "sk-" + ("abcdefghijklmnopqrstuvwxyzabcdef"),
        # Mentioning PEM header in documentation without base64 body
        "Do not commit -----BEGIN PRIVATE KEY----- headers to git.",
        "-----BEGIN PRIVATE KEY-----\n(your key goes here)\n-----END PRIVATE KEY-----",
        # Placeholder DB URIs
        "postgresql://user:${DB_PASS}@localhost:5432/app",
        "mysql://root:<password>@127.0.0.1:3306/db",
        "redis://default:changeme@cache:6379/0",
        "mongodb+srv://user:****@cluster.example.com/db",
        "postgres://user:{{secret_pass}}@host/db",
        "postgres://user:$PGPASSWORD@host/db",
        "postgres://user:%DB_PASS%@host/db",
        "postgres://user:your_password_here@host/db",
        # Placeholder Bearer / Basic
        "Authorization: Bearer <token>",
        "Authorization: Bearer YOUR_TOKEN_HERE_1234567890",
        "Authorization: Bearer abcdefghijklmnopqrstuvwx",  # letters only
        f"Authorization: Basic {basic_placeholder}",
        "Authorization: Basic not_valid_base64_at_all_12345",
    ]
    for text in benign_lines:
        findings = scan_text(text, region="body")
        assert findings == [], f"Unexpected false positive for {text!r}: {findings}"


def test_scan_card_text_separates_frontmatter_and_body_and_handles_crlf() -> None:
    gh = _samples()["github_token"]
    db = _samples()["db_uri_password"]
    card_lf = (
        "---\n"
        "id: m_12345678\n"
        f"note: {db}\n"
        "---\n"
        "clean line 1\n"
        "```bash\n"
        f"export TOKEN={gh}\n"
        "```\n"
    )
    card_crlf = card_lf.replace("\n", "\r\n")

    for text in (card_lf, card_crlf):
        findings = scan_card_text(text)
        assert [(f.region, f.line, f.rule_id) for f in findings] == [
            ("frontmatter", 2, "db_uri_password"),
            ("body", 3, "github_token"),
        ]


def test_redact_text_removes_inline_and_pem_secrets() -> None:
    samples = _samples()
    text = (
        f"Use token {samples['github_token']} carefully.\n"
        f"{samples['private_key_block']}\n"
        "Safe trailing line.\n"
    )
    redacted = redact_text(text)
    assert samples["github_token"] not in redacted
    assert "MIIE" not in redacted
    assert "[redacted]" in redacted
    assert "Safe trailing line." in redacted
