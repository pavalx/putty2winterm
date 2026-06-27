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

    python putty2winterm.py                   # detect + write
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
