"""Multi-turn AI onboarding assistant with opt-in Gemini and SSRF-hardened URL scraping.

Strict guardrails:
- Uses Python stdlib only (urllib.request, html.parser, ipaddress, socket).
- CLIENT-ISOLATED tenants NEVER trigger outbound Gemini API calls or external HTTP scrapes.
- Every scraped value and LLM diff field is filtered through branding.contains_parent_brand()
  and extended parent-brand checks before returning.
- Never mutates tenant brand files automatically; returns a reviewable per-field diff.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import os
import re
import socket
import ssl
import time
import urllib.parse
import urllib.request
from collections import Counter
from html.parser import HTMLParser
from typing import Any

try:
    import branding
    import colab_cad_client
    import gemini_breaker
    import integrations
    import ollama_helpers
    from whitelabel import asset_generator as ag
    from whitelabel import engine as tb
except ImportError:
    from backend import branding  # type: ignore[no-redef]
    from backend import colab_cad_client  # type: ignore[no-redef]
    from backend import gemini_breaker  # type: ignore[no-redef]
    from backend import integrations  # type: ignore[no-redef]
    from backend import ollama_helpers  # type: ignore[no-redef]
    from backend.whitelabel import asset_generator as ag  # type: ignore[no-redef]
    from backend.whitelabel import engine as tb  # type: ignore[no-redef]


logger = logging.getLogger(__name__)

MAX_SCRAPE_BYTES = 512 * 1024  # 512 KiB
MAX_SCRAPE_REDIRECTS = 3
SCRAPE_TIMEOUT_SECONDS = 8.0
SCRAPE_HARD_MAX_TIMEOUT_SECONDS = 15.0
GEMINI_TIMEOUT_SECONDS = 15.0
MAX_GEMINI_RESPONSE_BYTES = 1024 * 1024  # 1 MiB
MAX_HISTORY_TURNS = 12
MAX_TURN_CHARS = 2000
MAX_SCRAPED_TEXT_CHARS = 4000

_EXTENDED_PARENT_BRAND_RE = re.compile(
    r"SpatialOps(?:\s*,?\s*LLC)?|SLCreations(?:\s*,?\s*LLC)?|Defiant[\s_-]*Fungi|FlightDeck|FieldIT",
    re.IGNORECASE,
)

_HEX_COLOR_FIND_RE = re.compile(r"#(?:[0-9A-Fa-f]{6}|[0-9A-Fa-f]{3})\b")
_FONT_FAMILY_RE = re.compile(r"font-family\s*:\s*([^;}{]+)", re.IGNORECASE)
_GOOGLE_FONTS_RE = re.compile(r"fonts\.googleapis\.com/css2?\?([^\"'\s>]+)", re.IGNORECASE)
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_METADATA_IP = ipaddress.ip_address("169.254.169.254")

# Field metadata for structured diff generation: field_key -> (section, human_label, max_len)
PROPOSABLE_FIELDS: dict[str, tuple[str, str, int]] = {
    "brand_name": ("identity", "Brand / Company Name", 80),
    "workspace_title": ("identity", "Workspace Title", 64),
    "tagline": ("identity", "Workspace Tagline", 140),
    "domain": ("identity", "Custom Domain", 100),
    "footer_label": ("identity", "Footer Label", 120),
    "support_label": ("identity", "Support Contact / Label", 120),
    "legal_entity": ("dossier", "Legal Entity Name", 120),
    "industry": ("dossier", "Industry / Vertical", 80),
    "phone": ("dossier", "Support / Office Phone", 40),
    "address": ("dossier", "Business Address", 200),
    "services": ("dossier", "Core Services / Capabilities", 500),
    "brand_tone": ("dossier", "Brand Voice / Tone", 60),
    "primary": ("theme", "Primary Accent", 7),
    "secondary": ("theme", "Secondary Accent", 7),
    "canvas": ("theme", "Canvas Background", 7),
    "surface": ("theme", "Panel Surface", 7),
    "font_display": ("theme", "Display Typography", 40),
    "font_body": ("theme", "Body Typography", 40),
    "font_mono": ("theme", "Monospace Typography", 40),
    "website_url": ("schemas", "Public Website URL", 200),
    "doc_issuer": ("schemas", "Document Issuer Line", 140),
    "doc_footer_note": ("schemas", "Document Footer Notice", 200),
    "site_cta": ("schemas", "Website Primary CTA", 80),
}

_COLOR_FIELDS = frozenset({"primary", "secondary", "canvas", "surface"})
_FONT_FIELD_GROUPS = {
    "font_display": "display",
    "font_body": "body",
    "font_mono": "mono",
}


class SSRFBlockedError(ValueError):
    """Raised when a URL fails SSRF or egress validation."""


class IsolationBlockedError(PermissionError):
    """Raised when a CLIENT-ISOLATED tenant requests external cloud or scrape egress."""


def has_parent_brand(value: Any) -> bool:
    """Return True if value contains any parent brand mark via branding.contains_parent_brand or extended check."""
    text = str(value or "")
    if not text:
        return False
    return branding.contains_parent_brand(text) or bool(_EXTENDED_PARENT_BRAND_RE.search(text))


def scrub_text_of_parent_brands(text: str) -> str:
    """Remove any parent brand tokens from free-form text."""
    if not text:
        return ""
    cleaned = branding.scrub_parent_brands(text)
    cleaned = _EXTENDED_PARENT_BRAND_RE.sub("", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.strip()


def _record_signals_isolation(record: dict[str, Any]) -> bool:
    """Return True if a brand record or request payload signals CLIENT-ISOLATED."""
    if integrations.is_isolated_classification(record):
        return True
    raw_mode = record.get("isolation_mode")
    if raw_mode is not None:
        mode_text = str(raw_mode).strip()
        if mode_text:
            norm_mode = re.sub(r"^\[+|\]+$", "", mode_text).strip().upper()
            norm_mode = re.sub(r"[\s_-]+", "-", norm_mode)
            if norm_mode not in ("STANDARD", "INTERNAL"):
                if integrations.normalize_isolation_classification(mode_text) != "INTERNAL":
                    return True
    return False


def resolve_tenant_isolation(slug: str, body: dict[str, Any]) -> bool:
    """Determine if a tenant is CLIENT-ISOLATED (fail-closed: missing/unreadable or persisted policy cannot be downgraded)."""
    if tb.resolve_persisted_tenant_isolation(slug):
        return True

    if isinstance(body, dict) and _record_signals_isolation(body):
        return True

    return False


def _is_ip_public(ip_str: str) -> bool:
    """Return True only if ip_str is a globally routable public IP address."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if ip == _METADATA_IP:
        return False
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET:
        return False
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        return False
    return True


def validate_public_https_url(raw_url: str) -> tuple[str, str, list[str]]:
    """Validate an HTTPS public URL and resolve DNS fail-closed before connecting.

    Returns (normalized_url, hostname, verified_public_ips).
    """
    url = str(raw_url or "").strip()
    if not url:
        raise SSRFBlockedError("A public https:// URL is required.")
    if len(url) > 2048:
        raise SSRFBlockedError("URL exceeds maximum allowed length.")

    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "https":
        raise SSRFBlockedError("Only https:// URLs are permitted for public website scraping.")
    if parsed.username or parsed.password:
        raise SSRFBlockedError("URLs with embedded credentials are not permitted.")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise SSRFBlockedError("URL must include a valid public hostname.")
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith((".local", ".internal", ".localhost")):
        raise SSRFBlockedError(f"Host '{hostname}' is not a public host.")

    port = parsed.port
    if port is not None and port != 443:
        raise SSRFBlockedError("Only standard HTTPS port 443 is permitted.")

    # Direct IP literal check before DNS lookup
    try:
        ipaddress.ip_address(hostname)
        if not _is_ip_public(hostname):
            raise SSRFBlockedError(f"Blocked non-public IP address: {hostname}")
    except ValueError:
        pass

    try:
        addr_infos = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFBlockedError(f"DNS resolution failed for '{hostname}': {exc}") from exc

    resolved_ips: list[str] = []
    for info in addr_infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0])
        if not _is_ip_public(ip_str):
            raise SSRFBlockedError(f"Blocked non-public resolved IP '{ip_str}' for host '{hostname}'.")
        if ip_str not in resolved_ips:
            resolved_ips.append(ip_str)

    if not resolved_ips:
        raise SSRFBlockedError(f"No public IP addresses resolved for host '{hostname}'.")

    return url, hostname, resolved_ips


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection that connects directly to a pre-validated IP while keeping TLS SNI/cert validation on hostname."""

    def __init__(
        self,
        hostname: str,
        pinned_ip: str,
        *,
        port: int = 443,
        timeout: float = SCRAPE_TIMEOUT_SECONDS,
        context: ssl.SSLContext | None = None,
    ) -> None:
        self._pinned_ip = pinned_ip
        self._sni_hostname = hostname
        self._ssl_context = context or ssl.create_default_context()
        super().__init__(
            hostname,
            port=port,
            timeout=timeout,
            context=self._ssl_context,
        )

    def connect(self) -> None:
        ip_obj = ipaddress.ip_address(self._pinned_ip)
        family = socket.AF_INET6 if isinstance(ip_obj, ipaddress.IPv6Address) else socket.AF_INET
        sockaddr: tuple[Any, ...] = (
            (ip_obj.compressed, self.port, 0, 0)
            if family == socket.AF_INET6
            else (ip_obj.compressed, self.port)
        )
        raw_sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            if self.timeout is not None:
                raw_sock.settimeout(self.timeout)
            raw_sock.connect(sockaddr)
            self.sock = self._ssl_context.wrap_socket(raw_sock, server_hostname=self._sni_hostname)
        except Exception:
            raw_sock.close()
            raise


def _fetch_pinned_https(
    validated_url: str,
    hostname: str,
    resolved_ips: list[str],
    *,
    timeout: float = SCRAPE_TIMEOUT_SECONDS,
    deadline: float | None = None,
) -> tuple[int, Any, bytes]:
    """Perform a single HTTPS GET directly against validated public IPs with SNI/Host bound to hostname."""
    parsed = urllib.parse.urlparse(validated_url)
    target_path = parsed.path or "/"
    if parsed.query:
        target_path = f"{target_path}?{parsed.query}"
    host_header = f"[{hostname}]" if ":" in hostname else hostname
    req_headers = {
        "Host": host_header,
        "User-Agent": "WhiteLabelOnboardingScraper/1.0 (+public-metadata)",
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.8",
        "Connection": "close",
    }
    ssl_ctx = ssl.create_default_context()
    last_exc: Exception | None = None
    bounded_timeout = ollama_helpers.clamp_timeout_value(
        timeout,
        SCRAPE_TIMEOUT_SECONDS,
        min_value=0.05,
        max_value=SCRAPE_HARD_MAX_TIMEOUT_SECONDS,
    )
    effective_deadline = deadline if deadline is not None else (time.monotonic() + bounded_timeout)

    for pinned_ip in resolved_ips:
        remaining = effective_deadline - time.monotonic()
        if remaining <= 0.0:
            if last_exc is not None:
                raise ValueError(f"Public site scrape timed out across resolved IPs: {last_exc}") from last_exc
            raise ValueError("Public site scrape timed out.")
        attempt_timeout = min(remaining, SCRAPE_HARD_MAX_TIMEOUT_SECONDS)
        conn = _PinnedHTTPSConnection(
            hostname,
            pinned_ip,
            port=443,
            timeout=attempt_timeout,
            context=ssl_ctx,
        )
        try:
            conn.request("GET", target_path, headers=req_headers)
            resp = conn.getresponse()
            status = int(resp.status)
            headers = resp.headers
            if status in (301, 302, 303, 307, 308):
                return status, headers, b""
            if status >= 400:
                raise ValueError(f"Public site returned HTTP {status}.")
            content_type = str(headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if content_type and content_type not in ("text/html", "application/xhtml+xml", "text/plain"):
                raise ValueError(f"Unsupported scraped Content-Type: {content_type!r}")
            body = resp.read(MAX_SCRAPE_BYTES + 1)
            return status, headers, body
        except ssl.SSLError as exc:
            raise ValueError(f"TLS verification failed for public site: {exc}") from exc
        except (OSError, http.client.HTTPException) as exc:
            last_exc = exc
            continue
        finally:
            conn.close()

    raise ValueError(f"Unable to fetch public site: {last_exc}") from last_exc


def _normalize_hex_token(raw: str) -> str | None:
    s = raw.strip().upper()
    if re.fullmatch(r"#[0-9A-F]{6}", s):
        return s
    if re.fullmatch(r"#[0-9A-F]{3}", s):
        return f"#{s[1]*2}{s[2]*2}{s[3]*2}"
    return None


def _map_font_hint(raw_font: str, group: str) -> str | None:
    lowered = raw_font.lower()
    for allowed in tb.ALLOWED_FONTS.get(group, ()):
        if allowed.lower() in lowered:
            return allowed
    if group == "display":
        if any(k in lowered for k in ("grotesk", "space", "syne", "outfit", "sora")):
            return "Space Grotesk"
        if any(k in lowered for k in ("serif", "lora", "merriweather", "playfair", "georgia")):
            return "Lora"
        if any(k in lowered for k in ("barlow", "condensed", "oswald", "roboto condensed")):
            return "Barlow"
        if any(k in lowered for k in ("inter", "sans", "helvetica", "arial", "system-ui", "roboto")):
            return "Inter"
    elif group == "body":
        if any(k in lowered for k in ("serif", "lora", "merriweather", "georgia")):
            return "Lora"
        if any(k in lowered for k in ("barlow", "condensed")):
            return "Barlow"
        if any(k in lowered for k in ("inter", "sans", "helvetica", "arial", "roboto", "open sans")):
            return "Inter"
    elif group == "mono":
        if "ibm plex" in lowered:
            return "IBM Plex Mono"
        if "fira" in lowered:
            return "Fira Code"
        if "roboto mono" in lowered:
            return "Roboto Mono"
        if any(k in lowered for k in ("jetbrains", "mono", "code", "consolas", "courier")):
            return "JetBrains Mono"
    return None


class _BrandHTMLParser(HTMLParser):
    """Stdlib HTMLParser extracting brand metadata, colors, font hints, and clean text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.meta_description: str = ""
        self.og_title: str = ""
        self.og_site_name: str = ""
        self.og_description: str = ""
        self.theme_color: str = ""
        self.hex_counter: Counter[str] = Counter()
        self.font_hints: list[str] = []
        self.text_parts: list[str] = []
        self._in_title = False
        self._in_style = False
        self._skip_depth = 0
        self._style_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs if k}

        if t == "title":
            self._in_title = True
        elif t == "style":
            self._in_style = True
            self._skip_depth += 1
        elif t in ("script", "noscript", "svg", "template"):
            self._skip_depth += 1

        if t == "meta":
            name = attr_map.get("name", "").lower()
            prop = attr_map.get("property", "").lower()
            content = attr_map.get("content", "")
            if content:
                if name == "description" and not self.meta_description:
                    self.meta_description = content
                elif name == "theme-color" and not self.theme_color:
                    norm = _normalize_hex_token(content)
                    if norm:
                        self.theme_color = norm
                        self.hex_counter[norm] += 5
                elif prop == "og:title" and not self.og_title:
                    self.og_title = content
                elif prop == "og:site_name" and not self.og_site_name:
                    self.og_site_name = content
                elif prop == "og:description" and not self.og_description:
                    self.og_description = content

        if t == "link":
            href = attr_map.get("href", "")
            m = _GOOGLE_FONTS_RE.search(href)
            if m:
                qs = urllib.parse.parse_qs(m.group(1))
                for fam in qs.get("family", []):
                    fam_name = fam.split(":", 1)[0].replace("+", " ").strip()
                    if fam_name and fam_name not in self.font_hints:
                        self.font_hints.append(fam_name)

        inline_style = attr_map.get("style", "")
        if inline_style:
            self._extract_css_tokens(inline_style)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False
        elif t == "style":
            if self._style_chunks:
                self._extract_css_tokens("\n".join(self._style_chunks))
                self._style_chunks.clear()
            self._in_style = False
            self._skip_depth = max(0, self._skip_depth - 1)
        elif t in ("script", "noscript", "svg", "template"):
            self._skip_depth = max(0, self._skip_depth - 1)

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self._in_title:
            self.title_parts.append(data)
        if self._in_style:
            self._style_chunks.append(data)
            return
        if self._skip_depth > 0:
            return
        cleaned = " ".join(data.split())
        if cleaned:
            self.text_parts.append(cleaned)

    def _extract_css_tokens(self, css_text: str) -> None:
        for match in _HEX_COLOR_FIND_RE.findall(css_text):
            norm = _normalize_hex_token(match)
            if norm:
                self.hex_counter[norm] += 1
        for m in _FONT_FAMILY_RE.findall(css_text):
            for part in m.split(","):
                cleaned = part.strip().strip("\"'")
                if cleaned and cleaned not in self.font_hints and len(self.font_hints) < 16:
                    self.font_hints.append(cleaned)


def scrape_public_website(raw_url: str, *, timeout: float | None = None) -> dict[str, Any]:
    """Fetch a public HTTPS page with strict SSRF protections and extract sanitized brand tokens."""
    current_url = str(raw_url or "").strip()
    raw_bytes = b""
    final_url = current_url
    final_host = ""
    requested_budget = SCRAPE_TIMEOUT_SECONDS if timeout is None else timeout
    total_budget = ollama_helpers.clamp_timeout_value(
        requested_budget,
        SCRAPE_TIMEOUT_SECONDS,
        min_value=0.5,
        max_value=SCRAPE_HARD_MAX_TIMEOUT_SECONDS,
    )
    deadline = time.monotonic() + total_budget

    for hop in range(MAX_SCRAPE_REDIRECTS + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            raise ValueError("Public site scrape timed out.")
        validated_url, hostname, resolved_ips = validate_public_https_url(current_url)
        final_url = validated_url
        final_host = hostname

        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            raise ValueError("Public site scrape timed out.")
        status, headers, body = _fetch_pinned_https(
            validated_url,
            hostname,
            resolved_ips,
            timeout=remaining,
        )
        if status in (301, 302, 303, 307, 308):
            location = str(headers.get("Location") or "").strip()
            if not location or hop >= MAX_SCRAPE_REDIRECTS:
                raise SSRFBlockedError("Too many redirects or missing redirect Location.")
            current_url = urllib.parse.urljoin(validated_url, location)
            continue
        raw_bytes = body
        break

    if len(raw_bytes) > MAX_SCRAPE_BYTES:
        raw_bytes = raw_bytes[:MAX_SCRAPE_BYTES]

    html_text = raw_bytes.decode("utf-8", errors="replace")
    parser = _BrandHTMLParser()
    parser.feed(html_text)
    parser.close()

    raw_title = " ".join(" ".join(parser.title_parts).split()).strip()
    raw_site_name = parser.og_site_name or parser.og_title or raw_title
    raw_desc = parser.meta_description or parser.og_description

    # Filter all extracted text through parent-brand check (Requirement 6)
    title = "" if has_parent_brand(raw_title) else raw_title[:120]
    site_name = "" if has_parent_brand(raw_site_name) else raw_site_name[:80]
    description = "" if has_parent_brand(raw_desc) else raw_desc[:240]
    excerpt_raw = " ".join(parser.text_parts)[:MAX_SCRAPED_TEXT_CHARS]
    text_excerpt = scrub_text_of_parent_brands(excerpt_raw)

    # Rank hex palette candidates (prefer non-pure-black/white for accents)
    ranked_hex = [c for c, _ in parser.hex_counter.most_common(12)]
    accent_candidates = [c for c in ranked_hex if c not in ("#000000", "#FFFFFF")]
    if not accent_candidates:
        accent_candidates = ranked_hex

    font_hints_clean = [f for f in parser.font_hints if not has_parent_brand(f)][:10]
    mapped_fonts: dict[str, str] = {}
    for hint in font_hints_clean:
        for field_key, group in _FONT_FIELD_GROUPS.items():
            if field_key not in mapped_fonts:
                mapped = _map_font_hint(hint, group)
                if mapped:
                    mapped_fonts[field_key] = mapped

    return {
        "url": final_url,
        "domain": final_host,
        "title": title,
        "site_name": site_name,
        "meta_description": description,
        "theme_color": parser.theme_color,
        "palette_candidates": accent_candidates[:6],
        "font_hints": font_hints_clean,
        "mapped_fonts": mapped_fonts,
        "text_excerpt": text_excerpt,
        "bytes_read": len(raw_bytes),
    }


_ORIG_SCRAPE_PUBLIC_WEBSITE = scrape_public_website


def _read_bounded_response(resp: Any, max_bytes: int) -> bytes:
    """Read an HTTP response body enforcing a hard byte cap."""
    try:
        raw = resp.read(max_bytes + 1)
    except TypeError:
        raw = resp.read()
    if not isinstance(raw, (bytes, bytearray)):
        raw = str(raw).encode("utf-8")
    if len(raw) > max_bytes:
        raise ValueError(f"Gemini response exceeded {max_bytes} byte limit.")
    return bytes(raw)


def _call_gemini_json(
    system_prompt: str,
    messages: list[dict[str, str]],
    *,
    model: str = "gemini-2.5-flash",
    timeout: float = GEMINI_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Call Gemini generateContent REST API using Python stdlib urllib.request."""
    api_key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if not api_key:
        return {
            "ok": False,
            "error": "gemini_not_configured",
            "message": "Server GEMINI_API_KEY is not configured.",
            "model": model,
            "content": "",
        }
    allowed, is_probe = gemini_breaker.acquire_gemini_breaker_slot()
    if not allowed:
        return {
            "ok": False,
            "error": "gemini_circuit_open",
            "message": "Gemini circuit breaker open (cooldown active).",
            "model": model,
            "content": "",
        }

    succeeded = False
    tripped = False
    try:
        effective_timeout = ollama_helpers.clamp_timeout_value(
            timeout,
            GEMINI_TIMEOUT_SECONDS,
            min_value=0.5,
            max_value=GEMINI_TIMEOUT_SECONDS,
        )
        scrubbed_system = ag.strip_pii(system_prompt)
        contents: list[dict[str, Any]] = []
        for msg in messages:
            role = "model" if msg.get("role") == "assistant" else "user"
            text = ag.strip_pii(str(msg.get("content") or "")).strip()
            if text:
                contents.append({"role": role, "parts": [{"text": text}]})

        if not contents:
            contents.append({"role": "user", "parts": [{"text": "Propose onboarding brand fields."}]})

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(model, safe='')}:generateContent"
        payload = {
            "systemInstruction": {"parts": [{"text": scrubbed_system}]},
            "contents": contents,
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": 1024,
                "responseMimeType": "application/json",
            },
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
            method="POST",
        )
        with colab_cad_client.open_no_redirects(req, timeout=effective_timeout) as resp:
            raw_bytes = _read_bounded_response(resp, MAX_GEMINI_RESPONSE_BYTES)
        data = json.loads(raw_bytes.decode("utf-8"))
        candidates = data.get("candidates") if isinstance(data, dict) else None
        if not isinstance(candidates, list) or not candidates:
            return {
                "ok": False,
                "error": "gemini_empty_response",
                "message": "Gemini response contained no candidates.",
                "model": model,
                "content": "",
            }
        first: dict[str, Any] = candidates[0] if isinstance(candidates[0], dict) else {}
        raw_content = first.get("content")
        content_obj: dict[str, Any] = raw_content if isinstance(raw_content, dict) else {}
        raw_parts = content_obj.get("parts")
        parts: list[Any] = raw_parts if isinstance(raw_parts, list) else []
        text = ""
        for part in parts:
            if isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"].strip():
                text = part["text"]
                break
        gemini_breaker.record_gemini_breaker_success(is_probe)
        succeeded = True
        return {
            "ok": True,
            "model": model,
            "content": str(text or "").strip(),
        }
    except Exception as exc:
        if gemini_breaker.is_transient_gemini_error(exc):
            gemini_breaker.trip_gemini_circuit_breaker(
                exc,
                source="onboarding_assist gemini",
                primary_env="GEMINI_CAD_CIRCUIT_COOLDOWN",
            )
            tripped = True
        safe_err = colab_cad_client.sanitize_error_text(exc, secrets=[api_key])
        logger.warning("Gemini onboarding assist request failed: %s", safe_err)
        return {
            "ok": False,
            "error": "gemini_request_failed",
            "message": f"Gemini request failed: {safe_err}",
            "model": model,
            "content": "",
        }
    finally:
        if is_probe and not succeeded and not tripped:
            gemini_breaker.release_gemini_probe_slot(
                reopen=True,
                primary_env="GEMINI_CAD_CIRCUIT_COOLDOWN",
                reason="onboarding_assist gemini probe did not complete",
            )


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse a JSON object from an LLM response (tolerating markdown fences)."""
    text = str(raw_text or "").strip()
    if not text:
        return {}
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return {}


def _flatten_current_state(current_state: Any) -> dict[str, str]:
    """Flatten nested wizard state into field_key -> str map for diff comparison."""
    out: dict[str, str] = {}
    if not isinstance(current_state, dict):
        return out
    for section in ("identity", "dossier", "theme", "schemas"):
        sub = current_state.get(section)
        if isinstance(sub, dict):
            for k, v in sub.items():
                if k in PROPOSABLE_FIELDS and v is not None:
                    out[k] = str(v).strip()
    for k, v in current_state.items():
        if k in PROPOSABLE_FIELDS and v is not None and k not in out:
            out[k] = str(v).strip()
    return out


def _deterministic_proposals_from_scrape(scraped: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """Build deterministic fallback proposals from scraped HTML/CSS metadata."""
    proposed: dict[str, str] = {}
    reasons: dict[str, str] = {}

    if scraped.get("site_name"):
        proposed["brand_name"] = str(scraped["site_name"])[:80]
        reasons["brand_name"] = "Extracted from public website title / OpenGraph site name"
    if scraped.get("meta_description"):
        proposed["tagline"] = str(scraped["meta_description"])[:140]
        reasons["tagline"] = "Extracted from public website meta description"
    if scraped.get("domain"):
        proposed["domain"] = str(scraped["domain"])[:100]
        reasons["domain"] = "Extracted from verified public HTTPS hostname"
    if scraped.get("url"):
        proposed["website_url"] = str(scraped["url"])[:200]
        reasons["website_url"] = "Verified public website URL"

    theme_color = scraped.get("theme_color")
    palette = scraped.get("palette_candidates") or []
    if theme_color:
        proposed["primary"] = str(theme_color)
        reasons["primary"] = "Extracted from HTML <meta name=\"theme-color\">"
    elif palette:
        proposed["primary"] = str(palette[0])
        reasons["primary"] = "Top CSS hex palette candidate on public site"

    secondary_candidates = [c for c in palette if c != proposed.get("primary")]
    if secondary_candidates:
        proposed["secondary"] = str(secondary_candidates[0])
        reasons["secondary"] = "Secondary CSS hex palette candidate on public site"

    mapped_fonts = scraped.get("mapped_fonts") or {}
    for fkey in ("font_display", "font_body", "font_mono"):
        if mapped_fonts.get(fkey):
            proposed[fkey] = str(mapped_fonts[fkey])
            reasons[fkey] = "Matched from website CSS / Google Fonts hints"

    return proposed, reasons


def _sanitize_and_build_diff(
    raw_proposed: dict[str, Any],
    raw_reasons: dict[str, Any],
    current_flat: dict[str, str],
) -> tuple[list[dict[str, str]], int]:
    """Validate, parent-brand filter, and convert proposed fields into a structured diff list."""
    diff: list[dict[str, str]] = []
    filtered_parent_count = 0

    for field, meta in PROPOSABLE_FIELDS.items():
        if field not in raw_proposed:
            continue
        val = raw_proposed.get(field)
        if val is None:
            continue
        val_str = str(val).strip()
        if not val_str:
            continue

        section, label, max_len = meta
        val_str = val_str[:max_len]

        # Requirement 6: Filter every proposed field through contains_parent_brand()
        if has_parent_brand(val_str):
            filtered_parent_count += 1
            continue

        if field in _COLOR_FIELDS:
            norm_hex = _normalize_hex_token(val_str)
            if not norm_hex:
                continue
            val_str = norm_hex
        elif field in _FONT_FIELD_GROUPS:
            group = _FONT_FIELD_GROUPS[field]
            if val_str not in tb.ALLOWED_FONTS[group]:
                mapped = _map_font_hint(val_str, group)
                if not mapped:
                    continue
                val_str = mapped
        elif field == "domain":
            val_str = val_str.lower()
            if not tb.DOMAIN_RE.fullmatch(val_str):
                continue

        cur_val = current_flat.get(field, "")
        if val_str == cur_val:
            continue

        raw_reason = str(raw_reasons.get(field) or "Proposed by onboarding assistant").strip()
        reason = scrub_text_of_parent_brands(raw_reason)[:160] or "Proposed by onboarding assistant"

        diff.append({
            "field": field,
            "section": section,
            "label": label,
            "current_value": cur_val,
            "proposed_value": val_str,
            "reason": reason,
        })

    return diff, filtered_parent_count


def _build_system_prompt() -> str:
    allowed_fields = ", ".join(sorted(PROPOSABLE_FIELDS.keys()))
    fonts_desc = json.dumps({k: list(v) for k, v in tb.ALLOWED_FONTS.items()})
    return (
        "You are a white-label brand onboarding assistant. Help the operator populate their independent "
        "business profile, brand theme colors, typography, and document copy.\n"
        "RULES:\n"
        "1. NEVER mention or output any parent platform brand names.\n"
        "2. Respond ONLY with a valid JSON object matching:\n"
        '   {"reply": "<concise helpful message>", "proposed_fields": {<field>: <value>}, "field_reasons": {<field>: "<short reason>"}}\n'
        f"3. Allowed keys in proposed_fields: {allowed_fields}.\n"
        "4. Colors (primary, secondary, canvas, surface) MUST be #RRGGBB hex strings.\n"
        f"5. Fonts MUST be chosen from: {fonts_desc}.\n"
        "6. Only include fields you recommend changing or populating."
    )


def _normalize_history(raw_messages: Any) -> list[dict[str, str]]:
    if not isinstance(raw_messages, list):
        return []
    out: list[dict[str, str]] = []
    for item in raw_messages[-MAX_HISTORY_TURNS:]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip().lower()
        if role not in ("user", "assistant"):
            continue
        content = scrub_text_of_parent_brands(str(item.get("content") or ""))[:MAX_TURN_CHARS]
        if content:
            out.append({"role": role, "content": content})
    return out


def run_onboarding_assist(
    slug: str,
    body: dict[str, Any],
    *,
    timeout: float | None = None,
) -> tuple[int, dict[str, Any]]:
    """Handle POST /api/tenants/<slug>/onboarding/assist and /onboarding/scrape."""
    clean_slug = tb.validate_tenant_slug(slug)
    persisted, persisted_isolated = tb.resolve_persisted_tenant_isolation_state(clean_slug)
    body_isolated = isinstance(body, dict) and _record_signals_isolation(body)
    isolated = persisted_isolated or body_isolated

    use_gemini = bool(
        body.get("use_gemini")
        or body.get("gemini_opt_in")
        or str(body.get("provider") or "").strip().lower() == "gemini"
    )
    scrape_url = str(body.get("url") or body.get("scrape_url") or "").strip()

    # Strict isolation boundary: CLIENT-ISOLATED tenants NEVER egress to Gemini or external URLs
    if isolated and (use_gemini or scrape_url):
        return 403, {
            "ok": False,
            "error": "CLIENT_ISOLATED_EGRESS_BLOCKED",
            "message": "CLIENT-ISOLATED tenants are locked to local Ollama; Gemini cloud inference and external URL scraping are forbidden.",
            "isolated": True,
            "isolation_mode": "CLIENT-ISOLATED",
        }

    # Unsaved non-isolated tenants must be saved in Step 1 before cloud inference or external scraping;
    # local Ollama prompt-only assistance continues to work without saving first.
    if not persisted and (use_gemini or scrape_url):
        return 409, {
            "ok": False,
            "error": "TENANT_NOT_SAVED",
            "message": (
                f"Save tenant '{clean_slug}' in Step 1 before using Gemini cloud inference or "
                "external URL scraping. Local Ollama prompt-only assistance remains available."
            ),
            "persisted": False,
            "isolated": False,
            "isolation_mode": "UNSAVED",
        }

    # Explicit persisted admin cloud-egress consent is required before any Gemini call or external scrape
    if use_gemini or scrape_url:
        consent = ag.get_tenant_egress_consent(clean_slug)
        if consent.get("cloud_egress_consent") is not True:
            return 403, {
                "ok": False,
                "error": "cloud_egress_consent_required",
                "message": (
                    f"Cloud egress consent is required for tenant '{clean_slug}' before using "
                    "Gemini cloud inference or external URL scraping."
                ),
                "isolated": isolated,
                "cloud_egress_consent": False,
            }

    total_budget = (
        ollama_helpers.clamp_timeout_value(
            timeout,
            ollama_helpers.OUTBOUND_HTTP_MAX_TIMEOUT,
            min_value=0.5,
            max_value=ollama_helpers.OUTBOUND_HTTP_MAX_TIMEOUT,
        )
        if timeout is not None
        else ollama_helpers.parse_timeout_env(
            "ONBOARDING_ASSIST_TIMEOUT",
            ollama_helpers.OUTBOUND_HTTP_MAX_TIMEOUT,
            min_value=0.5,
            max_value=ollama_helpers.OUTBOUND_HTTP_MAX_TIMEOUT,
        )
    )
    deadline = time.monotonic() + total_budget
    min_stage_budget = 0.5

    scraped: dict[str, Any] | None = None
    if scrape_url:
        remaining_scrape = deadline - time.monotonic()
        if remaining_scrape < min_stage_budget:
            return 422, {
                "ok": False,
                "error": "scrape_failed",
                "message": "Public site scrape timed out.",
                "isolated": isolated,
            }
        scrape_timeout = min(SCRAPE_TIMEOUT_SECONDS, remaining_scrape)
        try:
            if scrape_public_website is _ORIG_SCRAPE_PUBLIC_WEBSITE:
                scraped = scrape_public_website(scrape_url, timeout=scrape_timeout)
            else:
                try:
                    scraped = scrape_public_website(scrape_url, timeout=scrape_timeout)
                except TypeError:
                    scraped = scrape_public_website(scrape_url)
        except SSRFBlockedError as exc:
            return 400, {
                "ok": False,
                "error": "ssrf_blocked",
                "message": str(exc),
                "isolated": isolated,
            }
        except ValueError as exc:
            return 422, {
                "ok": False,
                "error": "scrape_failed",
                "message": str(exc),
                "isolated": isolated,
            }

    prompt = str(body.get("prompt") or body.get("message") or "").strip()[:MAX_TURN_CHARS]
    if not prompt and scraped is not None:
        prompt = f"Extract brand identity, colors, typography, and business profile fields from {scraped['url']}."
    if not prompt:
        return 400, {
            "ok": False,
            "error": "missing_prompt",
            "message": "Provide a non-empty 'prompt' or a public 'url' to analyze.",
        }

    current_flat = _flatten_current_state(body.get("current_state"))
    history = _normalize_history(body.get("messages"))
    system_prompt = _build_system_prompt()

    user_context_parts = [f"Operator request: {scrub_text_of_parent_brands(prompt)}"]
    if current_flat:
        safe_current = {k: v for k, v in current_flat.items() if not has_parent_brand(v)}
        user_context_parts.append(f"Current wizard fields: {json.dumps(safe_current)}")
    if scraped is not None:
        scrape_summary = {
            "url": scraped["url"],
            "domain": scraped["domain"],
            "title": scraped["title"],
            "site_name": scraped["site_name"],
            "meta_description": scraped["meta_description"],
            "theme_color": scraped["theme_color"],
            "palette_candidates": scraped["palette_candidates"],
            "font_hints": scraped["font_hints"],
            "mapped_fonts": scraped["mapped_fonts"],
            "text_excerpt": scraped["text_excerpt"][:2000],
        }
        user_context_parts.append(f"Scraped public website metadata: {json.dumps(scrape_summary)}")

    turn_content = "\n\n".join(user_context_parts)
    llm_messages = list(history) + [{"role": "user", "content": turn_content}]

    provider_used = "ollama"
    model_used = ""
    degraded = False
    raw_llm_text = ""

    remaining_llm = deadline - time.monotonic()
    if not isolated and use_gemini:
        provider_used = "gemini"
        gemini_model = os.environ.get("GEMINI_ONBOARDING_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
        if remaining_llm < min_stage_budget:
            model_used = gemini_model
            if scraped is None:
                return 504, {
                    "ok": False,
                    "error": "gemini_timeout",
                    "message": "Onboarding assistant request deadline exceeded before Gemini inference.",
                    "provider": "gemini",
                    "model": model_used,
                    "isolated": False,
                }
            degraded = True
        else:
            gemini_timeout = min(GEMINI_TIMEOUT_SECONDS, remaining_llm)
            gemini_res = _call_gemini_json(
                system_prompt,
                llm_messages,
                model=gemini_model,
                timeout=gemini_timeout,
            )
            model_used = str(gemini_res.get("model") or gemini_model)
            if not gemini_res.get("ok"):
                if scraped is None:
                    status_code = 503 if gemini_res.get("error") == "gemini_not_configured" else 502
                    return status_code, {
                        "ok": False,
                        "error": gemini_res.get("error") or "gemini_unavailable",
                        "message": str(gemini_res.get("message") or "Gemini inference unavailable."),
                        "provider": "gemini",
                        "model": model_used,
                        "isolated": False,
                    }
                degraded = True
            else:
                raw_llm_text = str(gemini_res.get("content") or "")
    else:
        provider_used = "ollama"
        default_ollama_model = os.environ.get("OLLAMA_MODEL", "qwen2.5:3b-instruct")
        if remaining_llm < min_stage_budget:
            model_used = default_ollama_model
            degraded = True
            if scraped is None:
                return 503, {
                    "ok": False,
                    "degraded": True,
                    "error": "ollama_timeout",
                    "message": "Onboarding assistant request deadline exceeded before local Ollama inference.",
                    "provider": "ollama",
                    "model": model_used,
                    "isolated": isolated,
                }
        else:
            ollama_messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
            ollama_messages.extend(llm_messages)
            ollama_timeout = min(8.0, remaining_llm)
            ollama_res = ollama_helpers.ollama_chat(
                ollama_messages,
                temperature=0.2,
                num_predict=1024,
                timeout=ollama_timeout,
                format_mode="json",
                source="onboarding_assist",
            )
            model_used = str(ollama_res.get("model") or default_ollama_model)
            if not ollama_res.get("ok"):
                degraded = True
                if scraped is None:
                    return 503, {
                        "ok": False,
                        "degraded": True,
                        "error": str(ollama_res.get("error") or "ollama_unavailable"),
                        "message": str(ollama_res.get("message") or "Local Ollama assistant is currently unavailable."),
                        "provider": "ollama",
                        "model": model_used,
                        "isolated": isolated,
                    }
            else:
                raw_llm_text = str(ollama_res.get("content") or "")

    parsed_llm = _extract_json_object(raw_llm_text)
    raw_proposed: dict[str, Any] = {}
    raw_reasons: dict[str, Any] = {}

    # Seed with deterministic scrape proposals first, then let LLM proposals refine/add
    if scraped is not None:
        det_props, det_reasons = _deterministic_proposals_from_scrape(scraped)
        raw_proposed.update(det_props)
        raw_reasons.update(det_reasons)

    if isinstance(parsed_llm.get("proposed_fields"), dict):
        for k, v in parsed_llm["proposed_fields"].items():
            if v is not None and str(v).strip():
                raw_proposed[k] = v
    if isinstance(parsed_llm.get("field_reasons"), dict):
        for k, v in parsed_llm["field_reasons"].items():
            if v is not None and str(v).strip():
                raw_reasons[k] = v

    proposed_diff, filtered_count = _sanitize_and_build_diff(raw_proposed, raw_reasons, current_flat)

    raw_reply = str(parsed_llm.get("reply") or "").strip()
    if not raw_reply:
        if scraped is not None and degraded:
            raw_reply = (
                f"Scraped public metadata from {scraped['domain']} and prepared {len(proposed_diff)} "
                "reviewable field proposals (local LLM offline fallback)."
            )
        elif proposed_diff:
            raw_reply = f"Prepared {len(proposed_diff)} proposed field update(s). Review and accept or reject each field below."
        else:
            raw_reply = "No field changes proposed for this turn."
    reply = scrub_text_of_parent_brands(raw_reply)

    response_payload: dict[str, Any] = {
        "ok": True,
        "slug": clean_slug,
        "isolated": isolated,
        "isolation_mode": "CLIENT-ISOLATED" if isolated else "STANDARD",
        "provider": provider_used,
        "model": model_used,
        "degraded": degraded,
        "reply": reply,
        "proposed_diff": proposed_diff,
        "filtered_parent_brand_count": filtered_count,
    }
    if scraped is not None:
        response_payload["scraped"] = {
            "url": scraped["url"],
            "domain": scraped["domain"],
            "title": scraped["title"],
            "meta_description": scraped["meta_description"],
            "theme_color": scraped["theme_color"],
            "palette_candidates": scraped["palette_candidates"],
            "font_hints": scraped["font_hints"],
            "bytes_read": scraped["bytes_read"],
        }

    return 200, response_payload
