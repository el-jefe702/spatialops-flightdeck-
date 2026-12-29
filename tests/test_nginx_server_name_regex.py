"""Unit tests validating the quoted wildcard server_name regex in nginx.conf."""

from __future__ import annotations

import re
from pathlib import Path

NGINX_CONF = Path(__file__).resolve().parent.parent / "nginx.conf"


def _extract_quoted_tenant_server_name(conf_text: str) -> str:
    """Return the quoted regex argument of the wildcard tenant server_name directive."""
    matches = re.findall(
        r'^\s*server_name\s+"(~[^"]*tenant_slug[^"]*)"\s*;',
        conf_text,
        flags=re.MULTILINE,
    )
    assert len(matches) == 1, (
        f"Expected exactly 1 quoted tenant_slug server_name regex directive in "
        f"{NGINX_CONF.name}, found {len(matches)}"
    )
    return matches[0]


def test_wildcard_server_name_regex_is_quoted() -> None:
    conf_text = NGINX_CONF.read_text(encoding="utf-8")
    # Ensure no unquoted regex server_name with braces slipped in.
    unquoted = re.findall(
        r"^\s*server_name\s+~[^\s;\"]*\{",
        conf_text,
        flags=re.MULTILINE,
    )
    assert not unquoted, (
        f"Found unquoted server_name regex containing braces: {unquoted}"
    )

    directive = _extract_quoted_tenant_server_name(conf_text)
    assert directive.startswith("~^"), f"Expected anchored regex starting with '~^', got {directive!r}"
    assert directive.endswith("$"), f"Expected anchored regex ending with '$', got {directive!r}"


def test_wildcard_server_name_regex_matches_valid_and_rejects_invalid() -> None:
    conf_text = NGINX_CONF.read_text(encoding="utf-8")
    directive = _extract_quoted_tenant_server_name(conf_text)
    # Strip leading nginx '~' regex flag and convert PCRE named group to Python syntax.
    py_pattern = directive[1:].replace("(?<tenant_slug>", "(?P<tenant_slug>")
    compiled = re.compile(py_pattern)

    valid_hosts = [
        ("a.fieldit.app", "a"),
        ("acme.fieldit.app", "acme"),
        ("field-ops-01.fieldit.app", "field-ops-01"),
        (f"{'a' * 63}.fieldit.app", "a" * 63),
    ]
    for host, expected_slug in valid_hosts:
        match = compiled.match(host)
        assert match is not None, f"Expected valid host {host!r} to match {directive!r}"
        assert match.group("tenant_slug") == expected_slug

    invalid_hosts = [
        "fieldit.app",
        "-bad.fieldit.app",
        "bad-.fieldit.app",
        "sub.nested.fieldit.app",
        f"{'a' * 64}.fieldit.app",
        "UPPER.fieldit.app",
        "acme.fieldit.app.evil.com",
    ]
    for host in invalid_hosts:
        assert compiled.match(host) is None, (
            f"Expected invalid host {host!r} to be rejected by {directive!r}"
        )
