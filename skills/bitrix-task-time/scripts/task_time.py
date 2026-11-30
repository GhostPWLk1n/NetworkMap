"""List or add a personal time entry in a Bitrix24 task."""

import argparse
import json
import re
import ssl
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def call(opener, base, method, params):
    req = urllib.request.Request(
        f"{base}/task.elapseditem.{method}.json",
        data=json.dumps(params, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with opener.open(req, timeout=25) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"{method}: HTTP {error.code}") from None
    except (OSError, ValueError):
        raise RuntimeError(f"{method}: connection or response failed") from None
    if payload.get("error") or "result" not in payload:
        raise RuntimeError(f"{method}: Bitrix rejected the request")
    return payload["result"]


def entries(opener, base, task, owner, when):
    start = when.replace(hour=0, minute=0, second=0, microsecond=0)
    stop = start + timedelta(days=1)
    fields = ["ID", "TASK_ID", "USER_ID", "COMMENT_TEXT", "SECONDS",
              "CREATED_DATE", "DATE_START", "DATE_STOP"]
    for page in range(1, 101):
        batch = call(opener, base, "getlist", [
            task, {"ID": "asc"},
            {"USER_ID": owner, ">=CREATED_DATE": start.isoformat(), "<CREATED_DATE": stop.isoformat()},
            fields, {"NAV_PARAMS": {"nPageSize": 50, "iNumPage": page}},
        ])
        yield from batch
        if len(batch) < 50:
            return
    raise RuntimeError("Too many records to verify safely")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--webhook-file", type=Path, required=True)
    parser.add_argument("--ca-file", type=Path)
    parser.add_argument("action", choices=["list", "add"])
    parser.add_argument("task_id", type=int)
    parser.add_argument("start", type=datetime.fromisoformat)
    parser.add_argument("--minutes", type=int)
    parser.add_argument("--comment")
    args = parser.parse_args()
    if args.start.tzinfo is None or args.task_id <= 0:
        parser.error("Provide a valid task ID and start time with UTC offset")
    if args.action == "add" and (not args.minutes or args.minutes < 0 or not args.comment):
        parser.error("Adding time requires positive --minutes and a --comment")

    try:
        base = args.webhook_file.read_text(encoding="utf-8-sig").strip().rstrip("/")
        match = re.fullmatch(r"https://[a-zA-Z0-9][a-zA-Z0-9.-]*(?::[0-9]+)?/rest/([1-9][0-9]*)/[a-zA-Z0-9]+", base)
        if not match:
            raise ValueError("Expected an HTTPS Bitrix24 webhook URL")
        owner = int(match.group(1))
        ctx = ssl.create_default_context(cafile=args.ca_file)
        opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=ctx))
        records = list(entries(opener, base, args.task_id, owner, args.start))
        if args.action == "list":
            print(json.dumps(records, ensure_ascii=False))
            return
        matches = [
            row for row in records
            if int(row["SECONDS"]) == args.minutes * 60
            and row["COMMENT_TEXT"] == args.comment
            and datetime.fromisoformat(row["CREATED_DATE"]) == args.start
        ]
        if len(matches) > 1:
            raise RuntimeError("Multiple matching records already exist")
        if matches:
            print(json.dumps({"existing_id": matches[0]["ID"]}))
            return
        stop = args.start + timedelta(minutes=args.minutes)
        timestamp = args.start.isoformat()
        added = call(opener, base, "add", {"TASKID": args.task_id, "ARFIELDS": {
            "SECONDS": args.minutes * 60, "COMMENT_TEXT": args.comment, "USER_ID": owner,
            "CREATED_DATE": timestamp, "DATE_START": timestamp, "DATE_STOP": stop.isoformat(),
        }})
        after = list(entries(opener, base, args.task_id, owner, args.start))
        if not any(str(row["ID"]) == str(added) and int(row["SECONDS"]) == args.minutes * 60
                   and row["COMMENT_TEXT"] == args.comment
                   and datetime.fromisoformat(row["CREATED_DATE"]) == args.start for row in after):
            raise RuntimeError("Record could not be verified. Read the day before retrying.")
        print(json.dumps({"added_id": added}))
    except (OSError, ValueError, RuntimeError) as error:
        message = str(error) if isinstance(error, RuntimeError) else "Invalid date or local configuration"
        parser.exit(1, f"{message}\n")


if __name__ == "__main__":
    main()
