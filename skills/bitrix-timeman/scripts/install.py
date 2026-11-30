"""Register the Bitrix24 workday tasks using Windows Task Scheduler."""

import argparse
import csv
import getpass
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as xml
from datetime import datetime, time, timedelta
from pathlib import Path

from timeman import HOUR, WEBHOOK


def task_xml(action, sid, script, key_file, ca_file):
    task = xml.Element("Task", {"version": "1.2", "xmlns": "http://schemas.microsoft.com/windows/2004/02/mit/task"})

    trigger = xml.SubElement(xml.SubElement(task, "Triggers"), "CalendarTrigger")
    now = datetime.now()
    start = datetime.combine(now.date(), time(HOUR[action]))
    if start <= now:
        start += timedelta(days=1)
    xml.SubElement(trigger, "StartBoundary").text = start.isoformat(timespec="seconds")
    xml.SubElement(trigger, "Enabled").text = "true"
    daily = xml.SubElement(trigger, "ScheduleByDay")
    xml.SubElement(daily, "DaysInterval").text = "1"

    principal = xml.SubElement(xml.SubElement(task, "Principals"), "Principal", {"id": "CurrentUser"})
    xml.SubElement(principal, "UserId").text = sid
    xml.SubElement(principal, "LogonType").text = "InteractiveToken"
    xml.SubElement(principal, "RunLevel").text = "LeastPrivilege"

    settings = xml.SubElement(task, "Settings")
    for tag, value in {
        "MultipleInstancesPolicy": "IgnoreNew",
        "DisallowStartIfOnBatteries": "false",
        "StopIfGoingOnBatteries": "false",
        "StartWhenAvailable": "false",
        "AllowStartOnDemand": "false",
        "ExecutionTimeLimit": "PT2M",
    }.items():
        xml.SubElement(settings, tag).text = value

    command = xml.SubElement(xml.SubElement(task, "Actions", {"Context": "CurrentUser"}), "Exec")
    xml.SubElement(command, "Command").text = sys.executable
    arguments = ["-X", "utf8", str(script), action, "--webhook-file", str(key_file)]
    if ca_file:
        arguments += ["--ca-file", str(ca_file)]
    xml.SubElement(command, "Arguments").text = subprocess.list2cmdline(arguments)
    xml.SubElement(command, "WorkingDirectory").text = str(script.parent)
    return xml.ElementTree(task)


def scheduler(*args, **kwargs):
    return subprocess.run(["schtasks.exe", *args], stdin=subprocess.DEVNULL, **kwargs)


def main():
    default_key = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "BitrixTimeman" / "webhook.txt"
    script = Path(__file__).resolve().with_name("timeman.py")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--webhook-file", type=Path, default=default_key)
    parser.add_argument("--ca-file", type=Path)
    parser.add_argument("--dry-run", action="store_true", help="Check setup without saving a key or registering tasks")
    args = parser.parse_args()
    key_file = args.webhook_file.expanduser().resolve()
    ca_file = args.ca_file.expanduser().resolve(strict=True) if args.ca_file else None

    zone = subprocess.check_output(["tzutil.exe", "/g"], text=True).strip()
    if zone != "Russian Standard Time":
        parser.error("Windows time zone must be Moscow (Russian Standard Time)")
    identity = subprocess.check_output(["whoami.exe", "/user", "/fo", "csv", "/nh"], text=True)
    account, sid = next(csv.reader(identity.splitlines()[:1]))
    tasks = {"open": "Bitrix24 Workday Open", "close": "Bitrix24 Workday Close"}
    if args.dry_run:
        for action, name in tasks.items():
            definition = task_xml(action, sid, script, key_file, ca_file)
            xml.fromstring(xml.tostring(definition.getroot()))
            print(f"{name}: {HOUR[action]:02}:00 Moscow time")
        print(f"Webhook file present: {key_file.is_file()}")
        return

    if account.casefold().endswith(("\\codexsandboxoffline", "\\codexsandboxonline")):
        parser.error("Run the installer in your normal Windows session")
    for name in tasks.values():
        if scheduler("/Query", "/TN", name, capture_output=True).returncode == 0:
            parser.error(f"Task already exists: {name}")

    if key_file.is_file():
        key = key_file.read_text(encoding="utf-8-sig").strip()
    else:
        if not sys.stdin.isatty():
            parser.error("Webhook file missing. Run interactively to enter it.")
        key = getpass.getpass("Paste the Bitrix24 timeman webhook URL (hidden): ").strip()
    if not WEBHOOK.fullmatch(key):
        parser.error("Expected an HTTPS Bitrix24 webhook URL")
    if not key_file.exists():
        key_file.parent.mkdir(parents=True, exist_ok=True)
        with key_file.open("x", encoding="utf-8") as stream:
            stream.write(key)

    registered = []
    with tempfile.TemporaryDirectory(prefix="bitrix-timeman-") as folder:
        for action, name in tasks.items():
            path = Path(folder) / f"{action}.xml"
            task_xml(action, sid, script, key_file, ca_file).write(
                path, encoding="utf-16", xml_declaration=True
            )
            if scheduler("/Create", "/TN", name, "/XML", str(path)).returncode != 0:
                if registered:
                    print("Already registered: " + ", ".join(registered), file=sys.stderr)
                raise SystemExit(1)
            registered.append(name)
    for name in registered:
        scheduler("/Query", "/TN", name, check=True)


if __name__ == "__main__":
    main()
