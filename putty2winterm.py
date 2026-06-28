#!/usr/bin/env python3
"""
putty2winterm.py
=============================

Copies saved PuTTY session data out of the Windows Registry and turns each
one into an SSH profile in Windows Terminal's settings.json, using the
profile format from Microsoft's own tutorial:

    https://learn.microsoft.com/en-us/windows/terminal/tutorials/ssh

That tutorial shows a Windows Terminal profile only needs a "name" and a
"commandline" to launch an SSH session on startup:

    {
      "name": "user@machine ssh profile",
      "commandline": "ssh user@machine"
    }

This script enumerates every session under:

    HKEY_CURRENT_USER\\Software\\SimonTatham\\PuTTY\\Sessions

and writes one such profile per saved SSH session into
profiles.list in your Windows Terminal settings.json
(location per https://learn.microsoft.com/en-us/windows/terminal/install#settings-json-file).

Usage (run on Windows, in a normal PowerShell / cmd prompt):

    python putty2winterm.py                  # detect + write
    python putty2winterm.py --dry-run         # preview only
    python putty2winterm.py --overwrite       # update previously-migrated profiles
    python putty2winterm.py --settings-path "C:\\path\\to\\settings.json"

Notes / known limitations
--------------------------
* Only sessions with Protocol == "ssh" are converted by default. Pass
  --include-non-ssh to also emit best-effort profiles for telnet/rlogin
  sessions. Raw/serial sessions are always skipped -- they have no SSH
  equivalent.
* PuTTY's registry value is (confusingly) named "PublicKeyFile" but it
  actually stores the path to your *private* key (a .ppk file). OpenSSH's
  ssh.exe -- the client Windows Terminal shells out to -- cannot read .ppk
  files directly. This script still carries the path over via -i so the
  data isn't silently dropped, but the profile will not work until you
  convert the key with PuTTYgen (Conversions > Export OpenSSH key) and
  point -i at the converted file. The script prints a warning listing
  every session this affects.
* PuTTY proxy/jump-host settings are not migrated. If a session used a
  proxy, set up the equivalent manually (e.g. ssh -J jumphost, or a
  ProxyJump/ProxyCommand entry in your OpenSSH config).
* Profile GUIDs are derived deterministically from the PuTTY session name,
  so re-running the script is idempotent: it recognizes a previously
  migrated session and skips it (or updates it with --overwrite) instead
  of creating a duplicate.
* A timestamped backup of settings.json is written before any change
  (disable with --no-backup).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import unquote

if sys.platform != "win32":
    sys.exit(
        "This script reads the Windows Registry and Windows Terminal's "
        "settings.json, so it has to be run on Windows."
    )

import winreg  # noqa: E402  (import only after the platform check above)

PUTTY_SESSIONS_KEY = r"Software\SimonTatham\PuTTY\Sessions"

# Stable namespace used to derive deterministic profile GUIDs from PuTTY
# session names, so re-runs update existing profiles instead of duplicating.
GUID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "putty-to-windows-terminal")

# Per https://learn.microsoft.com/en-us/windows/terminal/install#settings-json-file
SETTINGS_CANDIDATES = [
    r"%LOCALAPPDATA%\Packages\Microsoft.WindowsTerminal_8wekyb3d8bbwe\LocalState\settings.json",
    r"%LOCALAPPDATA%\Packages\Microsoft.WindowsTerminalPreview_8wekyb3d8bbwe\LocalState\settings.json",
    r"%LOCALAPPDATA%\Microsoft\Windows Terminal\settings.json",
]


@dataclass
class PuttySession:
    name: str
    hostname: str = ""
    username: str = ""
    port: int = 22
    protocol: str = "ssh"
    private_key: str = ""  # path PuTTY stores under the "PublicKeyFile" value

    def commandline(self) -> Optional[str]:
        """Build the ssh.exe command line Windows Terminal should run."""
        host = self.hostname.strip()
        if not host:
            return None
        user = self.username.strip()
        # PuTTY sometimes stores "user@host" directly in HostName.
        if "@" in host and not user:
            user, host = host.split("@", 1)

        parts = ["ssh"]
        if self.port and self.port != 22:
            parts += ["-p", str(self.port)]
        if self.private_key:
            parts += ["-i", _quote(self.private_key)]
        target = f"{user}@{host}" if user else host
        parts.append(target)
        return " ".join(parts)


def _quote(value: str) -> str:
    return f'"{value}"' if any(c.isspace() for c in value) else value


def decode_session_name(raw: str) -> str:
    """PuTTY percent-encodes session names before storing them as registry
    key names (e.g. 'Default%20Settings' -> 'Default Settings')."""
    try:
        return unquote(raw)
    except Exception:
        return raw


def read_putty_sessions() -> list[PuttySession]:
    sessions: list[PuttySession] = []
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, PUTTY_SESSIONS_KEY)
    except FileNotFoundError:
        sys.exit(
            "No PuTTY sessions found at "
            f"HKEY_CURRENT_USER\\{PUTTY_SESSIONS_KEY}. "
            "Is PuTTY installed, and do you have saved sessions?"
        )

    with root:
        index = 0
        while True:
            try:
                subkey_name = winreg.EnumKey(root, index)
            except OSError:
                break
            index += 1

            name = decode_session_name(subkey_name)
            if name == "Default Settings":
                continue  # PuTTY's built-in template, not a real connection

            with winreg.OpenKey(root, subkey_name) as key:

                def get(value_name, default=""):
                    try:
                        data, _ = winreg.QueryValueEx(key, value_name)
                        return data
                    except FileNotFoundError:
                        return default

                sessions.append(
                    PuttySession(
                        name=name,
                        hostname=str(get("HostName", "")),
                        username=str(get("UserName", "")),
                        port=int(get("PortNumber", 22) or 22),
                        protocol=str(get("Protocol", "ssh") or "ssh"),
                        private_key=str(get("PublicKeyFile", "")),
                    )
                )
    return sessions


def find_settings_path() -> Optional[Path]:
    for template in SETTINGS_CANDIDATES:
        candidate = Path(os.path.expandvars(template))
        if candidate.exists():
            return candidate
    return None


def load_settings(path: Path) -> dict:
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        sys.exit(
            f"settings.json not found at {path}. Launch Windows Terminal at "
            "least once so it can generate a default settings.json, then "
            "re-run this script."
        )
    except json.JSONDecodeError as exc:
        sys.exit(f"Could not parse {path} as JSON: {exc}")


def backup_settings(path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = path.with_name(f"{path.stem}.backup-{stamp}{path.suffix}")
    shutil.copy2(path, backup_path)
    return backup_path


def profile_guid(session_name: str) -> str:
    return "{" + str(uuid.uuid5(GUID_NAMESPACE, session_name)) + "}"


def build_profile(session: PuttySession) -> dict:
    return {
        "name": f"{session.name} (PuTTY import)",
        "guid": profile_guid(session.name),
        "commandline": session.commandline(),
        "hidden": False,
        "icon": "\ue703",
    }


def get_profile_list(settings: dict) -> list:
    profiles = settings.setdefault("profiles", {"defaults": {}, "list": []})
    if isinstance(profiles, list):
        # Very old schema where "profiles" itself was the list.
        return profiles
    return profiles.setdefault("list", [])


def merge_profiles(settings: dict, new_profiles: list[dict], overwrite: bool):
    profile_list = get_profile_list(settings)
    existing_by_guid = {p.get("guid"): p for p in profile_list if "guid" in p}

    added, updated, skipped = [], [], []
    for profile in new_profiles:
        guid = profile["guid"]
        if guid in existing_by_guid:
            if overwrite:
                existing_by_guid[guid].update(profile)
                updated.append(profile["name"])
            else:
                skipped.append(profile["name"])
        else:
            profile_list.append(profile)
            added.append(profile["name"])
    return added, updated, skipped


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--settings-path",
        type=Path,
        default=None,
        help="Path to Windows Terminal's settings.json (auto-detected if omitted)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Show what would change without writing anything"
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Update profiles that were already migrated, instead of skipping them",
    )
    parser.add_argument(
        "--include-non-ssh",
        action="store_true",
        help="Also convert telnet/rlogin PuTTY sessions (best effort)",
    )
    parser.add_argument(
        "--no-backup", action="store_true", help="Skip writing a timestamped backup of settings.json"
    )
    args = parser.parse_args()

    sessions = read_putty_sessions()
    allowed_protocols = {"ssh"} | ({"telnet", "rlogin"} if args.include_non_ssh else set())
    relevant = [s for s in sessions if s.protocol.lower() in allowed_protocols]
    skipped_protocol = [s for s in sessions if s.protocol.lower() not in allowed_protocols]

    if not relevant:
        print("No matching PuTTY sessions found to convert.")
        if skipped_protocol:
            print(f"  ({len(skipped_protocol)} session(s) skipped: not ssh/telnet/rlogin)")
        return

    profiles = []
    key_warnings = []
    for s in relevant:
        cmd = s.commandline()
        if cmd is None:
            print(f"  Skipping '{s.name}': no HostName recorded.")
            continue
        profiles.append(build_profile(s))
        if s.private_key:
            key_warnings.append(s.name)

    settings_path = args.settings_path or find_settings_path()
    if settings_path is None:
        sys.exit(
            "Could not auto-detect Windows Terminal's settings.json. "
            "Pass --settings-path explicitly. Common locations:\n  "
            + "\n  ".join(SETTINGS_CANDIDATES)
        )

    settings = load_settings(settings_path)
    added, updated, skipped = merge_profiles(settings, profiles, args.overwrite)

    print(f"Settings file: {settings_path}")
    print(f"PuTTY sessions found: {len(sessions)}  |  converted: {len(profiles)}")
    if added:
        print(f"  + added:   {', '.join(added)}")
    if updated:
        print(f"  ~ updated: {', '.join(updated)}")
    if skipped:
        print(f"  = skipped (already present; use --overwrite to update): {', '.join(skipped)}")
    if key_warnings:
        print(
            "\nWARNING: these sessions had a PuTTY private key on file. "
            "OpenSSH's ssh.exe cannot read .ppk files directly -- convert "
            "the key with PuTTYgen (Conversions > Export OpenSSH key) and "
            "update the -i path in the generated profile:\n  "
            + "\n  ".join(key_warnings)
        )

    if args.dry_run:
        print("\n--dry-run set: no files were modified.")
        return

    if not args.no_backup:
        backup_path = backup_settings(settings_path)
        print(f"\nBackup written to: {backup_path}")

    with settings_path.open("w", encoding="utf-8") as f:
        json.dump(settings, f, indent=4, ensure_ascii=False)
        f.write("\n")
    print(f"settings.json updated ({len(added) + len(updated)} profile(s) written).")


if __name__ == "__main__":
    main()
