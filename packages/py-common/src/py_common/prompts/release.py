"""Publish, promote and guard prompt versions in Langfuse (architecture section 14; SPEC-22).

- `publish`: each changed source becomes a new Langfuse version labelled `staging`. A source
  whose hash matches the latest version's `source_sha256` creates nothing, so running it on
  every merge is safe. `production` never moves here.
- `promote` (CI only, after the evaluation gate): records the version in `prompt_releases` with
  the evaluation run ID, writes the audit rows, then moves `production` to it. Only CI holds the
  `lanyard_prompts` database role, so only CI can make a version approved.
- `check_labels` (the watchdog, every minute): compares each live `production` label with the
  latest approved release. A label moved by hand is moved back and counted in
  `lanyard_prompt_watchdog_mismatches`, which raises the SPEC-21 alert. Protected labels are an
  Enterprise feature on self-hosted Langfuse; this is the replacement.
- `bundle_prompts`: the copy built into each image, used only when Langfuse is unreachable.

The Langfuse client is the SDK's (`create_prompt`, `update_prompt`, `get_prompt`, and
`api.prompts.list`); tests pass a fake with the same methods.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from py_common.prompts.loader import Prompt, from_source
from py_common.prompts.sources import HASH_KEY, PromptError, PromptSource

log = logging.getLogger(__name__)

STAGING = "staging"
PRODUCTION = "production"
LATEST = "latest"


def _is_not_found(error: BaseException) -> bool:
    if type(error).__name__ == "NotFoundError":
        return True
    return getattr(error, "status_code", None) == 404


def _get(client: Any, name: str, **kwargs: Any) -> Any | None:
    """One version straight from the server (no cache), or None when there is none."""
    try:
        return client.get_prompt(name, type="text", cache_ttl_seconds=0, **kwargs)
    except Exception as error:
        if _is_not_found(error):
            return None
        raise


# ------------------------------------------------------------------------------ publish


@dataclass(frozen=True)
class Published:
    name: str
    version: int
    created: bool


def publish(
    client: Any,
    sources: Mapping[str, PromptSource],
    *,
    label: str = STAGING,
    message: str | None = None,
) -> list[Published]:
    """A new `label` version for each source that changed since the latest version."""
    if label == PRODUCTION:
        raise PromptError("publish never moves production; use promote")
    results = []
    for name, source in sorted(sources.items()):
        latest = _get(client, name, label=LATEST)
        config = latest.config if latest is not None and isinstance(latest.config, dict) else {}
        if latest is not None and config.get(HASH_KEY) == source.sha256:
            results.append(Published(name, int(latest.version), created=False))
            continue
        created = client.create_prompt(
            name=name,
            prompt=source.text,
            type="text",
            labels=[label],
            config=source.published_config(),
            commit_message=message or f"{source.path} {source.sha256[:12]}",
        )
        log.info(
            "prompt version published",
            extra={"prompt_name": name, "prompt_version": created.version, "label": label},
        )
        results.append(Published(name, int(created.version), created=True))
    return results


# ------------------------------------------------------------------------------ promote

_RELEASE = (
    "INSERT INTO prompt_releases (name, version, label, eval_run_id, released_by) "
    "VALUES (:name, :version, :label, :eval_run_id, :released_by) "
    "ON CONFLICT (name, version, label) DO NOTHING"
)
_AUDIT = (
    "INSERT INTO audit_log (tenant_id, actor, action, target, details) "
    "VALUES (:tenant, :actor, :action, :target, CAST(:details AS jsonb))"
)
LATEST_RELEASES = (
    "SELECT DISTINCT ON (name) name, version FROM prompt_releases WHERE label = :label "
    "ORDER BY name, released_at DESC, id DESC"
)


@dataclass(frozen=True)
class Release:
    name: str
    version: int
    eval_run_id: str
    released_by: str
    label: str = PRODUCTION


def check_release(client: Any, release: Release) -> None:
    """The version exists in Langfuse; raises PromptError otherwise."""
    if release.version < 1:
        raise PromptError("only a published version (1 or more) can be promoted")
    if not release.eval_run_id.strip():
        raise PromptError("a promotion needs the evaluation run that passed the gate")
    if _get(client, release.name, version=release.version) is None:
        raise PromptError(f"{release.name} has no version {release.version} in Langfuse")


def release_statements(
    release: Release, tenants: Iterable[str]
) -> list[tuple[str, dict[str, Any]]]:
    """The SQL that records one promotion: the release row and one audit row per tenant."""
    import json

    target = f"{release.name}@{release.version}"
    details = json.dumps({"label": release.label, "eval_run_id": release.eval_run_id})
    out: list[tuple[str, dict[str, Any]]] = [
        (
            _RELEASE,
            {
                "name": release.name,
                "version": release.version,
                "label": release.label,
                "eval_run_id": release.eval_run_id,
                "released_by": release.released_by,
            },
        )
    ]
    for tenant in tenants:
        out.append(
            (
                _AUDIT,
                {
                    "tenant": tenant,
                    "actor": release.released_by,
                    "action": "prompt.promote",
                    "target": target,
                    "details": details,
                },
            )
        )
    return out


def move_label(client: Any, name: str, version: int, label: str = PRODUCTION) -> None:
    client.update_prompt(name=name, version=version, new_labels=[label])


# ------------------------------------------------------------------------------ watchdog


@dataclass(frozen=True)
class LabelCheck:
    name: str
    approved: int | None
    live: int | None
    result: Literal["ok", "reverted", "unapproved", "missing", "error"]


def production_names(client: Any, label: str = PRODUCTION) -> set[str]:
    """Every prompt that has `label` on some version, from the paged list API."""
    names: set[str] = set()
    page = 1
    while True:
        response = client.api.prompts.list(label=label, page=page, limit=100)
        names.update(meta.name for meta in response.data)
        total_pages = getattr(getattr(response, "meta", None), "total_pages", 1) or 1
        if page >= total_pages:
            return names
        page += 1


def check_labels(
    client: Any, approved: Mapping[str, int], *, label: str = PRODUCTION, fix: bool = True
) -> list[LabelCheck]:
    """Compare every live `label` with the approved releases; move mismatches back."""
    checks: list[LabelCheck] = []
    try:
        labelled = production_names(client, label)
    except Exception as error:
        log.error("prompt watchdog could not list prompts", extra={"error": type(error).__name__})
        return [LabelCheck("*", None, None, "error")]
    for name in sorted(set(approved) | labelled):
        want = approved.get(name)
        try:
            live_prompt = _get(client, name, label=label, max_retries=0)
        except Exception as error:
            log.error(
                "prompt watchdog could not read a label",
                extra={"prompt_name": name, "error": type(error).__name__},
            )
            checks.append(LabelCheck(name, want, None, "error"))
            continue
        live = int(live_prompt.version) if live_prompt is not None else None
        if want is None:
            # A production label with no approved release: nothing to move it back to.
            checks.append(LabelCheck(name, None, live, "unapproved"))
        elif live == want:
            checks.append(LabelCheck(name, want, live, "ok"))
        else:
            if fix:
                move_label(client, name, want, label)
            checks.append(LabelCheck(name, want, live, "reverted" if live else "missing"))
    return checks


# ------------------------------------------------------------------------------ bundle


def bundle_prompts(
    sources: Mapping[str, PromptSource], *, client: Any = None, label: str = PRODUCTION
) -> dict[str, Prompt]:
    """The bundled copy: each prompt's `label` version from Langfuse, or the git sources
    (version 0) without a client."""
    if client is None:
        return {name: from_source(source) for name, source in sources.items()}
    out: dict[str, Prompt] = {}
    missing = []
    for name in sorted(sources):
        fetched = _get(client, name, label=label)
        if fetched is None:
            missing.append(name)
            continue
        config = dict(fetched.config) if isinstance(fetched.config, dict) else {}
        variants = config.get("variants") if isinstance(config.get("variants"), dict) else {}
        out[name] = Prompt(
            name=name,
            version=int(fetched.version),
            text=str(fetched.prompt),
            variants=dict(variants or {}),
            config=config,
            origin="langfuse",
        )
    if missing:
        raise PromptError(f"no {label} version in Langfuse for: {', '.join(missing)}")
    return out
