"""Discover native interview links without evaluating authored text again."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from docassemble_simulator._diagnostics import record_diagnostic
from docassemble_simulator._runtime import ACTION_PRE_PREFIX


class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self.href: str | None = None
        self.label: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.label = []

    def handle_data(self, data):
        if self.href is not None:
            self.label.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href is not None:
            self.links.append((self.href, " ".join("".join(self.label).split())))
            self.href = None


def _server_redis():
    """Return docassemble's server Redis handle when available."""
    try:
        from docassemble.base import functions as da_functions
    except ImportError:
        return None
    get_redis = getattr(da_functions, "get_server_redis", None)
    if get_redis is None:
        return None
    try:
        return get_redis()
    except Exception:  # noqa: BLE001 - treat broken redis stub as unavailable
        return None


def _restricted_checker():
    """Return docassemble's ``action_is_restricted`` hook on 1.10.25+ runtimes."""
    try:
        from docassemble.base import functions as da_functions
    except ImportError:
        return None
    if getattr(da_functions, "stash_action", None) is None:
        return None
    return getattr(da_functions, "action_is_restricted", None)


def _valid_action_shape(payload) -> bool:
    return (
        isinstance(payload, dict)
        and isinstance(payload.get("action"), str)
        and bool(payload["action"].strip())
        and isinstance(payload.get("arguments"), dict)
    )


def _resolve_stashed_action(code) -> dict | None:
    if not isinstance(code, str) or not code:
        return None
    redis = _server_redis()
    if redis is None:
        return None
    try:
        raw = redis.get(ACTION_PRE_PREFIX + code)
    except Exception:  # noqa: BLE001 - treat broken redis stub as unresolved
        return None
    if raw is None:
        return None
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(raw, str):
        return None
    try:
        resolved = json.loads(raw)
    except ValueError:
        return None
    if not _valid_action_shape(resolved) or resolved["action"] == "_da_pre":
        return None
    return resolved


def _reject_legacy_restricted(action: str) -> tuple[None, str]:
    message = (
        f"un-stashed restricted action {action!r} is not supported; "
        "docassemble 1.10.25+ rejects direct restricted action URLs "
        "(generate action links with url_action() or url_ask() instead)"
    )
    record_diagnostic("legacy-action", message, {"action": action})
    return None, message


def _resolve_payload(payload: dict, is_restricted) -> tuple[dict | None, str | None]:
    if not _valid_action_shape(payload):
        return None, "malformed native action payload"
    action = payload["action"]
    arguments = payload["arguments"]
    if action == "_da_pre":
        resolved = _resolve_stashed_action(arguments.get("code"))
        if resolved is None:
            return (
                None,
                "stashed action could not be resolved; it may be invalid or expired",
            )
        return resolved, None

    if is_restricted is None:
        return payload, None

    if action == "_da_priority_action" and "_action" in arguments:
        inner_action = arguments.get("_action")
        inner_arguments = arguments.get("_arguments", {})
        if not isinstance(inner_action, str) or not isinstance(inner_arguments, dict):
            return None, "malformed native action payload"
        if inner_action == "_da_priority_action":
            return _reject_legacy_restricted(inner_action)
        inner, reason = _resolve_payload(
            {"action": inner_action, "arguments": inner_arguments},
            is_restricted,
        )
        if reason is not None or inner is None:
            return None, reason
        if inner["action"] == "_da_priority_action":
            return inner, None
        return (
            {
                "action": "_da_priority_action",
                "arguments": {
                    "_action": inner["action"],
                    "_arguments": inner.get("arguments", {}),
                },
            },
            None,
        )

    if is_restricted(action):
        return _reject_legacy_restricted(action)
    return payload, None


def resolve_action_payload(payload: dict) -> tuple[dict | None, str | None]:
    """Validate and unwrap a decoded action payload.

    In docassemble 1.10.25+, server-generated action links are stashed in Redis
    under ``da:action_pre:<code>`` and encoded as ``_da_pre`` wrappers, while
    un-stashed restricted actions (``_da_*`` and ``need``) are rejected by the
    server. On older 1.10.x runtimes without ``stash_action``, raw payloads
    remain accepted.
    """
    return _resolve_payload(payload, _restricted_checker())


def _decode(
    href: str, interview: str | None, is_restricted
) -> tuple[dict | None, str | None]:
    try:
        url = urlsplit(href)
        if url.scheme or url.netloc:
            return None, "JavaScript and external links are not supported"
        if url.path not in ("", "/interview", "/dasimulator/flex_interview"):
            return None, "not a supported interview action URL"
        query = parse_qs(url.query, keep_blank_values=True)
        if query.keys() - {"action", "i"} or url.fragment:
            return None, "additional URL navigation parameters are not supported"
        if "i" in query and (len(query["i"]) != 1 or query["i"][0] != interview):
            return None, "action links to a different interview are not supported"
        values = query.get("action", [])
        if len(values) != 1:
            return None, "link must contain one native action payload"
        encoded = values[0]
        payload = json.loads(
            base64.b64decode(encoded + "=" * (-len(encoded) % 4), validate=True)
        )
        return _resolve_payload(payload, is_restricted)
    except (ValueError, TypeError, binascii.Error, UnicodeDecodeError):
        return None, "malformed native action URL"


def _markdown_html(text: str) -> str:
    """Use docassemble's configured Markdown engine, not another render pipeline.

    Pure description callers without a loaded runtime can still inspect HTML.
    Execution captures the resulting controls while its native context is live.
    """
    try:
        from docassemble.base.functions import this_thread
    except ImportError:
        return text
    markdown = getattr(this_thread, "markdown", None)
    return markdown.reset().convert(text) if markdown is not None else text


def action_id(
    screen: dict,
    source: str,
    index: int,
    payload_or_href,
) -> str:
    """Compute the deterministic 20-character identifier for one screen action."""
    identity = json.dumps(
        [
            screen.get("question_name"),
            screen.get("sought"),
            screen.get("orig_sought"),
            screen.get("interview"),
            source,
            index,
            payload_or_href,
        ],
        sort_keys=True,
    )
    return hashlib.sha256(identity.encode()).hexdigest()[:20]


def canonical_action_id(screen: dict | None, recorded_id: str) -> str | None:
    """Recompute the payload-hashed action ID for a recorded screen action.

    Traces recorded with simulator <= 26.12.2 hashed each link's raw ``href``,
    while docassemble 1.10.25+ stashed-action support hashes the unwrapped
    ``payload``. Because ``screen["actions"]`` preserves per-source link order
    and decoded payloads, replay can compute the canonical ID without weakening
    screen, source, index, or payload checks. Returns ``None`` if
    ``recorded_id`` does not name a supported action on ``screen``.
    """
    if not isinstance(screen, dict):
        return None
    actions = screen.get("actions")
    if not isinstance(actions, list):
        return None
    source_counts: dict[str, int] = {}
    for action in actions:
        if not isinstance(action, dict):
            continue
        source = action.get("source")
        if not isinstance(source, str):
            continue
        index = source_counts.get(source, 0)
        source_counts[source] = index + 1
        if action.get("id") != recorded_id:
            continue
        payload = action.get("payload")
        if not _valid_action_shape(payload):
            return None
        return action_id(screen, source, index, payload)
    return None


def screen_actions(screen: dict) -> list[dict]:
    """Return screen-local controls, preserving native wrappers and arguments."""
    sources = [(key, screen.get(key)) for key in ("question_text", "subquestion_text")]
    sources.extend(
        (field["source"], field["content"])
        for field in screen.get("fields", [])
        if field.get("visible") is True and "content" in field
    )
    is_restricted = _restricted_checker()
    actions = []
    for source, text in sources:
        parser = _Links()
        text = str(text or "")
        if source in ("question_text", "subquestion_text") or source.endswith(":note"):
            text = _markdown_html(text)
        parser.feed(text)
        for index, (href, label) in enumerate(parser.links):
            payload, reason = _decode(href, screen.get("interview"), is_restricted)
            action = {
                "id": action_id(
                    screen,
                    source,
                    index,
                    payload if payload is not None else href,
                ),
                "label": label,
                "source": source,
            }
            if reason:
                action["unsupported"] = reason
            else:
                action["payload"] = payload
            actions.append(action)
    return actions
