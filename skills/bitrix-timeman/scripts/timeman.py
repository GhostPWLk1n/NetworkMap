"""Open or close the current Bitrix24 workday at the scheduled Moscow time."""

import argparse
import json
import os
import re
import ssl
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path


MOSCOW = timezone(timedelta(hours=3))
HOUR = {"open": 9, "close": 18}
OFF_DAYS = {
    2026: {"01-09", "03-09", "05-11", "12-31"},
    2027: {"02-22", "05-03", "05-10", "06-14", "11-05", "12-31"},
}
WORKING_WEEKENDS = {date(2027, 2, 20)}
HOLIDAYS = {f"01-{day:02}" for day in range(1, 9)} | {
    "02-23", "03-08", "05-01", "05-09", "06-12", "11-04",
}
WEBHOOK = re.compile(r"https://[a-z0-9][a-z0-9.-]*(?::[0-9]+)?/rest/[1-9][0-9]*/[a-z0-9]+/?", re.I)


def is_workday(day):
    if day.year not in OFF_DAYS:
        raise ValueError(f"No production calendar for {day.year}")
    if day in WORKING_WEEKENDS:
        return True
    month_day = day.strftime("%m-%d")
    return day.weekday() < 5 and month_day not in HOLIDAYS | OFF_DAYS[day.year]


def read_skip_dates(path):
    if not path.exists():
        return set()
    return {
        date.fromisoformat(line.split("#", 1)[0].strip())
        for line in path.read_text(encoding="utf-8-sig").splitlines()
        if line.split("#", 1)[0].strip()
    }


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def call(opener, base, method):
    request = urllib.request.Request(
        f"{base}/timeman.{method}.json",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with opener.open(request, timeout=15) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"timeman.{method}: HTTP {error.code}") from None
    except (OSError, ValueError):
        raise RuntimeError(f"timeman.{method}: connection or response failed") from None
    result = payload.get("result")
    if not isinstance(result, dict) or "STATUS" not in result:
        code = str(payload.get("error", "unknown"))
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+", code):
            code = "unknown"
        raise RuntimeError(f"timeman.{method}: {code}")
    return result


def started_on(result, day):
    start = result.get("TIME_START")
    if not start:
        return False
    stamp = datetime.fromisoformat(start)
    if stamp.tzinfo is None:
        raise ValueError("Bitrix start time has no UTC offset")
    return stamp.astimezone(MOSCOW).date() == day


def should_change(action, result, day):
    state = result["STATUS"]
    if state == "EXPIRED":
        raise RuntimeError("A previous workday is still open")
    if state not in {"CLOSED", "OPENED", "PAUSED"}:
        raise RuntimeError("Unexpected workday status")
    today = started_on(result, day)
    if action == "open":
        return state == "CLOSED" and not today
    if state in {"OPENED", "PAUSED"} and not today:
        raise RuntimeError("Open workday does not belong to today's date")
    return state in {"OPENED", "PAUSED"}


def main():
    local_dir = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "BitrixTimeman"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=HOUR)
    parser.add_argument("--webhook-file", type=Path, default=local_dir / "webhook.txt")
    parser.add_argument("--ca-file", type=Path)
    parser.add_argument("--skip-dates", type=Path, default=local_dir / "skip-dates.txt")
    parser.add_argument("--dry-run", action="store_true", help="Check schedule without contacting Bitrix")
    parser.add_argument("--at", help="ISO 8601 date/time for dry-run only; assumed Moscow time without an offset")
    args = parser.parse_args()
    if args.at and not args.dry_run:
        parser.error("--at requires --dry-run")
    try:
        now = datetime.fromisoformat(args.at) if args.at else datetime.now(MOSCOW)
        now = now.replace(tzinfo=now.tzinfo or MOSCOW).astimezone(MOSCOW)
        day = now.date()
        if not is_workday(day) or day in read_skip_dates(args.skip_dates):
            print(f"{day}: day off")
            return
        if now.hour != HOUR[args.action] or now.minute >= 5:
            print(f"{now.isoformat()}: outside scheduled window")
            return
        if args.dry_run:
            print(f"{now.isoformat()}: would call timeman.{args.action} if status permits")
            return
        base = args.webhook_file.read_text(encoding="utf-8-sig").strip()
        if not WEBHOOK.fullmatch(base):
            raise ValueError("Expected an HTTPS Bitrix24 webhook URL")
        base = base.rstrip("/")
        context = ssl.create_default_context(cafile=str(args.ca_file) if args.ca_file else None)
        opener = urllib.request.build_opener(
            NoRedirect(), urllib.request.HTTPSHandler(context=context)
        )
        before = call(opener, base, "status")
        if not should_change(args.action, before, day):
            print(f"{day}: no change needed ({before['STATUS']})")
            return
        # Do not send a delayed mutation even if the initial status request took time.
        if datetime.now(MOSCOW).date() != day or datetime.now(MOSCOW) >= now.replace(
            hour=HOUR[args.action], minute=5, second=0, microsecond=0
        ):
            raise RuntimeError("Scheduled window expired")
        try:
            call(opener, base, args.action)
        except RuntimeError as error:
            print(f"Mutation response: {error}. Checking actual status.")
        after = call(opener, base, "status")
        expected = "OPENED" if args.action == "open" else "CLOSED"
        if after["STATUS"] != expected or not started_on(after, day):
            raise RuntimeError("Bitrix did not confirm the requested workday change")
        print(f"{day}: {expected}")
    except (OSError, ValueError, RuntimeError) as error:
        if isinstance(error, OSError):
            parser.exit(1, "Cannot read local configuration or trusted certificates.\n")
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
