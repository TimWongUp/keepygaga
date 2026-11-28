from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from keepygaga.config import KeepygagaConfig, load_config
from keepygaga.host_common import HostSetupError
from keepygaga.pages import check_memory

DOCTOR_SCHEMA = "keepygaga-doctor-v9"


def _check(
    check_id: str, status: str, message: str, **details: object
) -> dict[str, object]:
    return {"id": check_id, "status": status, "message": message, "details": details}


def _memory_check(config: KeepygagaConfig) -> dict[str, object]:
    if not config.memory.root.strip():
        return _check("memory_tree", "warning", "memory.root is not configured")
    root = Path(config.memory.root).expanduser().resolve()
    if not root.is_dir():
        return _check(
            "memory_tree",
            "warning",
            "Memory Root is not initialized",
            root=str(root),
            source_status="not_initialized",
        )
    report = check_memory(root)
    status = "ok" if report["status"] == "ok" else "warning"
    message = (
        "memory format is valid"
        if status == "ok"
        else "memory has format issues; run keepygaga check"
    )
    return _check(
        "memory_tree",
        status,
        message,
        root=str(root),
        pages_checked=report.get("pages_checked", 0),
        pages=report.get("pages", {}),
    )


def _delivery_checks(
    config_path: Path, config: KeepygagaConfig
) -> list[dict[str, object]]:
    from keepygaga import watcher
    from keepygaga.host_adapters import host_rules_path
    from keepygaga.installer import recorded_hosts
    from keepygaga.sync import (
        NOTICE_PREFIX,
        block_status,
        render_block,
        rendering_summary,
    )

    root = Path(config.memory.root).expanduser().resolve()
    rendering = render_block(config)
    checks = [
        _check(
            "block",
            "ok" if rendering.block is not None else "warning",
            "managed block fits the limit"
            if rendering.block is not None
            else f"{NOTICE_PREFIX} {rendering.overflow_text}",
            **rendering_summary(rendering),
        )
    ]
    hosts = recorded_hosts(config_path)
    blocks: dict[str, str] = {}
    for host in hosts:
        try:
            path = host_rules_path(host)
        except (HostSetupError, OSError):
            # One unreadable host home must not hide the others.
            blocks[host] = "conflict"
            continue
        blocks[host] = (
            "missing" if path is None else block_status(path, rendering, root=root)
        )
    stale = sorted(host for host, value in blocks.items() if value != "current")
    checks.append(
        _check(
            "host_blocks",
            "warning" if stale else "ok",
            f"run keepygaga sync; not current: {', '.join(stale)}"
            if stale
            else "every recorded host block is current",
            hosts=blocks,
        )
    )
    if hosts and watcher.supported():
        state = watcher.status(config_path, root)
        checks.append(
            _check(
                "watcher",
                "ok" if state == "current" else "warning",
                "background sync is installed"
                if state == "current"
                else f"background sync LaunchAgent is {state}; run keepygaga repair --yes",
                state=state,
                log=str(watcher.log_path()),
            )
        )
    return checks


def run_doctor(config_path: Path) -> dict[str, object]:
    try:
        config = load_config(config_path)
    except Exception as exc:
        checks = [_check("config", "error", f"{type(exc).__name__}: {exc}")]
    else:
        memory = _memory_check(config)
        checks = [
            _check(
                "config",
                "ok",
                "configuration loaded",
                path=str(config_path),
                memory_limits=config.memory.limits.as_dict(),
                limits_source=config.limits_source,
            ),
            memory,
        ]
        details = memory["details"]
        initialized = isinstance(details, dict) and "pages_checked" in details
        if initialized:
            try:
                checks.extend(_delivery_checks(config_path, config))
            except Exception as exc:
                checks.append(
                    _check("delivery", "error", f"{type(exc).__name__}: {exc}")
                )
    statuses = {str(item["status"]) for item in checks}
    overall = (
        "error" if "error" in statuses else "warning" if "warning" in statuses else "ok"
    )
    return {
        "schema": DOCTOR_SCHEMA,
        "generated_at": datetime.now(UTC).isoformat(),
        "status": overall,
        "checks": checks,
    }
