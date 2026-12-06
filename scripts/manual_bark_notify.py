#!/usr/bin/env python3
"""Prepare downloadable manual summaries, then send bounded Bark notifications."""

import argparse
import json
import os
import re
from pathlib import Path
from typing import Dict, List, Mapping, Sequence
from urllib.parse import urlsplit

import requests

try:
    from scripts.manual_version_monitor import configured_targets, load_state, required_env, send_bark
except ModuleNotFoundError:
    from manual_version_monitor import configured_targets, load_state, required_env, send_bark


VERSION = (Path(__file__).resolve().parents[1] / "VERSION").read_text().strip()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def validate_events(events) -> List[Dict[str, str]]:
    if not isinstance(events, list) or len(events) > 4:
        raise ValueError("Notification list must contain at most four regional targets")
    seen = set()
    for event in events:
        if not isinstance(event, Mapping):
            raise ValueError("Notification must be an object")
        for key in ("target_key", "title", "body", "description", "pdf_url", "version"):
            if not isinstance(event.get(key), str) or not event[key].strip():
                raise ValueError(f"Notification {key} must be a non-empty string")
        key = event["target_key"]
        if not re.fullmatch(r"[a-z0-9_]{1,64}", key) or key in seen:
            raise ValueError("Notification target name is unsafe or duplicated")
        parsed = urlsplit(event["pdf_url"])
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("Notification PDF URL must be an absolute HTTP URL")
        seen.add(key)
    return [dict(event) for event in events]


def notifications_from_state(state, targets, title_prefix: str):
    """Replay only the most recent source run, without changing any state."""
    records = []
    for target in targets:
        previous = state["targets"].get(target.key)
        if not isinstance(previous, Mapping) or not previous.get("rss_description"):
            continue
        source = previous.get("source_run")
        if not isinstance(source, Mapping):
            continue
        order = tuple(source.get(key) for key in ("number", "attempt", "id"))
        if any(isinstance(v, bool) or not isinstance(v, int) or v <= 0 for v in order):
            raise ValueError("Release summary has invalid source run metadata")
        records.append((order, target, previous))
    if not records:
        raise ValueError("No Release summaries have source run metadata to resend")
    latest = max(order for order, _, _ in records)
    events = []
    for order, target, previous in records:
        if order != latest:
            continue
        version = previous["version"]
        events.append({
            "target_key": target.key,
            "title": f"{title_prefix} - {target.display_name} {version}",
            "version": version,
            "pdf_url": previous["pdf_url"],
            "description": previous["rss_description"],
            "body": previous["rss_description"],
        })
    print(f"Preparing manual resend for source run {latest[2]}: {len(events)} target(s)")
    return validate_events(events)


def prepare_bundle(events, output_dir: Path) -> None:
    events = validate_events(events)
    output_dir.mkdir(parents=True, exist_ok=True)
    index = ["# 车主手册更新详情", "", f"通知组件版本：{VERSION}", ""]
    for event in events:
        name = f"{event['target_key']}.md"
        index.append(f"- [{event['title']}]({name})")
        detail = (
            f"# {event['title']}\n\n{event['description']}\n\n"
            f"[下载对应版本 PDF]({event['pdf_url']})\n"
        )
        (output_dir / name).write_text(detail, encoding="utf-8")
    (output_dir / "README.md").write_text("\n".join(index) + "\n", encoding="utf-8")
    write_json(output_dir / "notifications.json", {
        "schema_version": 1, "version": VERSION, "notifications": events,
    })


def send_notifications(events, session, base_url, token, group, artifact_url,
                       timeout, max_payload_bytes, dry_run=False):
    events = validate_events(events)
    parsed = urlsplit(artifact_url)
    if (parsed.scheme != "https" or parsed.hostname != "github.com"
            or not re.fullmatch(r"/[^/]+/[^/]+/actions/runs/\d+/artifacts/\d+", parsed.path)
            or parsed.query or parsed.fragment):
        raise ValueError("Details must use the uploaded GitHub Actions Artifact URL")
    results = {}
    for event in events:
        key = event["target_key"]
        if dry_run:
            results[key] = "dry_run"
            print(f"{key}: dry run; no notification sent")
            continue
        try:
            mode = send_bark(session, base_url, token, event["title"], event["body"],
                             artifact_url, group, timeout, max_payload_bytes)
            results[key] = f"sent_{mode}"
            print(f"{key}: Bark notification sent; mode={mode}")
        except RuntimeError as error:
            results[key] = "failed"
            print(f"::warning::{key}: {error}; no retry")
    return results


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=VERSION)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", description="Prepare Artifact files without sending notifications.",
        epilog="Examples: manual_bark_notify.py prepare --monitor-result result.json --output-dir details\n"
               "manual_bark_notify.py prepare --state-file manual-version-state.json --output-dir details")
    source = prepare.add_mutually_exclusive_group(required=True)
    source.add_argument("--monitor-result", type=Path)
    source.add_argument("--state-file", type=Path, help="Explicitly resend the latest recorded source run.")
    prepare.add_argument("--output-dir", type=Path, required=True)
    send = commands.add_parser("send", description="Send each prepared notification once; never update baselines.",
        epilog="Example: manual_bark_notify.py send --notifications-file details/notifications.json "
               "--artifact-url https://github.com/owner/repo/actions/runs/1/artifacts/2 --result-file sent.json")
    send.add_argument("--notifications-file", type=Path, required=True)
    send.add_argument("--artifact-url", required=True)
    send.add_argument("--result-file", type=Path, required=True)
    send.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    print(f"Manual notification component {VERSION}")
    try:
        if args.command == "prepare":
            if args.state_file:
                events = notifications_from_state(load_state(args.state_file), configured_targets(),
                                                  required_env("MANUAL_BARK_TITLE"))
            else:
                result = read_json(args.monitor_result)
                if result.get("state_saved") is not True:
                    raise ValueError("Monitor state was not saved; refusing to prepare notifications")
                events = result.get("notifications")
            prepare_bundle(events, args.output_dir)
            print(f"Prepared {len(events)} notification(s); no Bark requests made")
            return 0
        bundle = read_json(args.notifications_file)
        if bundle.get("schema_version") != 1:
            raise ValueError("Unsupported notification bundle schema")
        timeout = int(os.environ.get("MANUAL_REQUEST_TIMEOUT_SECONDS", "120"))
        budget = int(os.environ.get("MANUAL_BARK_MAX_PAYLOAD_BYTES", "2048"))
        if timeout <= 0 or not 512 <= budget <= 3072:
            raise ValueError("Invalid notification timeout or payload budget")
        with requests.Session() as session:
            results = send_notifications(bundle.get("notifications"), session,
                required_env("BARK_BASE_URL"), os.environ.get("BARK_TOKEN", "").strip(),
                required_env("MANUAL_BARK_GROUP"), args.artifact_url,
                timeout, budget, args.dry_run)
        write_json(args.result_file, {"version": VERSION, "results": results})
        return 0  # Delivery failures are warning-only and are never retried.
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
        print(f"::error::{type(error).__name__}: {error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
