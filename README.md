# Windows Power Tool

[![License: PolyForm Noncommercial](https://img.shields.io/badge/license-PolyForm%20Noncommercial-blue)](LICENSE)

A portable Windows admin toolbox that always runs elevated. Python and tkinter, one exe, fifteen tools, no runtime dependencies.

![Windows Power Tool with the Space Analyzer open](assets/screenshots/dark-space-analyzer.png)

## Download

Get **WindowsPowerTool.exe** from the [latest release](https://github.com/agentTequila/windows-power-tool/releases/latest) and run it. Windows asks for Administrator rights through UAC, which is expected: the tool needs them.

> **SmartScreen:** the exe is unsigned, so Windows may show "Windows protected your PC". Click **More info → Run anyway**.

## What's new in 1.5.0

**Space Analyzer** is the new one: a deep scan of a whole drive that shows you where the space actually went. You get a folder tree ranked by size and the biggest individual files, with progress ticking on screen the entire time (bytes done, folders walked, path, ETA). Tick what you want gone and it deletes only that, after listing every path and saying plainly that there's no undo. Files that are locked get skipped and reported, never force-deleted.

It also refuses to touch Windows, Program Files, ProgramData and the drive root, with a few exceptions for the usual cleanup spots (`Windows\Temp`, the update download cache, Prefetch, `Windows.old`).

## What's new in 1.4.x

**1.4.2** accepts a trailing dot on IPs and hostnames in the port scanner, and keeps every button label — including disabled ones — full black in the light theme and full white in the dark theme.

- **IP Scanner** — sweep a block, see every host with its name, MAC and ping time, get the addresses that are still free, and port-scan a single machine.
- **Add User** — create a local account from Users & Groups, with the exact commands shown before anything runs and the password kept out of the preview.

## Tools

### Core

| Tool | What it does |
|---|---|
| **USB Guard** | Blocks USB storage through the Windows Removable Disks policy (read and write). A blocked drive still shows up in This PC, but opening it gives Access Denied. Keyboards, mice and printers are never touched. Reconnect the drive after a change; some builds need a restart. |
| **Windows Speedup** | Clears `%TEMP%`, `Windows\Temp`, Recent and Prefetch. Optionally wipes browser cache and cookies (Chrome, Edge, Firefox) and opens the browser again after. Pick clean-only or clean-and-reboot, the reboot coming with a 10-second countdown you can cancel. |
| **Log Collector** | Grabs Application/System/Security/Setup event logs from the last N minutes, filtered by level. Saves as `.txt`, `.csv`, or native `.evtx`. |
| **System Info** | Hostname, OS, IPs and MAC addresses, local users and groups, hardware, storage (removable included), uptime. Copy it or save to a text file. |

### Admin

| Tool | What it does |
|---|---|
| **Network** | Flush the DNS cache, release or renew the IP, run a paced live ping, or switch an adapter between DHCP and a static address. Command output lands underneath. |
| **IP Scanner** | Sweep a block like `192.168.1.0/24` to see which addresses answer, with hostname, MAC and ping time. Free addresses are listed separately, and a stop only reports what was actually checked. The port scanner probes one host for open TCP services. Read-only: ping, ARP lookup and TCP connects. |
| **Console** | A one-shot PowerShell or CMD box inside the app. Output streams live, Stop kills the command tree, Up/Down recalls earlier commands, and the buttons open a real console in your profile. |
| **Installed Apps** | Everything sitting in the Windows uninstall hives, with search as you type. Export to CSV, or hit Uninstall, which runs the program's own uninstaller after asking you first. A leftover scan can then find folders and registry keys it left behind. |
| **Users & Groups** | Local accounts: add, group membership, password reset, enable, disable, delete. Add User asks for a name and password, shows the commands with the password masked, then creates the account. Anything destructive asks first. |
| **Processes** | Live table of running processes with search. Ending a task always confirms. |
| **Services** | The same treatment for services: search, start, stop, restart and change startup type, every one of them confirmed before it runs. |

### System

| Tool | What it does |
|---|---|
| **Disk & Cleanup** | Fixed and removable drives with size, free space and file system. A button opens Windows' own Disk Cleanup, so you choose what gets deleted. |
| **Space Analyzer** | Deep-scans a drive and ranks folders and the biggest files by size, with live progress. Pick what to delete; protected system paths are refused and locked files are skipped. |
| **Restore Point** | Shows the existing restore points and lets you create a new one, with confirmation. |
| **License Info** | Windows edition, product key (from the registry, or the OEM source when that's what's available) and activation status. If Office is installed, its license status shows up too. Copy the block or open Windows activation settings. |

## Requirements

- Windows 10 or 11
- Python 3.13 or newer, only if you run from source (the exe needs nothing)
- Administrator rights (the exe asks through UAC on launch)

## Run from source

```powershell
python run.py
```

## Tests

```powershell
python -m unittest
```

The suite covers the pure logic and the UI wiring. Registry reads, PowerShell, services and network calls are mocked, so the tests do not touch the machine they run on.

## Build the portable exe

```powershell
pip install -r requirements.txt
pyinstaller --noconfirm build.spec
```

Output lands in `dist\WindowsPowerTool.exe` (onefile, no console, asks for admin on launch). To regenerate the app icon, run `python assets/generate_icon.py`, which needs Pillow. The sidebar icons live in `assets/icons/` and are rebuilt by `python assets/generate_icons.py`. The README screenshot is captured with `python assets/make_screenshot.py space_analyzer dark-space-analyzer.png` (also needs Pillow; swap the tool name for whatever was added last).

## Notes

- Nothing gets written next to the exe. Your theme choice lives in `%LOCALAPPDATA%\WindowsPowerTool\settings.json`.
- Locked or in-use files are always skipped. Nothing is ever force-deleted.
- Service control, account changes, uninstall, leftover removal and restore points: all confirm first. Reads, refreshes and scans never prompt.
- USB Guard writes the Removable Disks policy. Reconnect the drive after blocking or allowing; if Windows still enforces the old state, restart. It works on Pro, Enterprise and Education; Windows Home does not expose that policy.
- The IP Scanner only reads: one ping per address, the local ARP table, and TCP connection attempts. It never changes a host.

## Audit log

Anything that changes the machine gets written down: one JSON line per action in `%LOCALAPPDATA%\WindowsPowerTool\logs\audit.log` with the time, the user, what ran, what it touched and whether it worked. Read-only work never appears there, so a scan or a ping leaves no trace. The file rotates at 5 MB and keeps two older copies. Logging failures are ignored on purpose: a full disk must never stop a cleanup halfway.

## Scope

This is a hands-on toolbox for one machine at a time, not fleet management. It has no agent, no central server, no remote deployment, and no policies of its own — for managing many PCs, pair it with Group Policy, Intune or an RMM instead. It also doesn't try to replace Windows' own tools: where Windows already does a job well (Disk Cleanup, Restore Point, activation), it opens or reports on the official thing rather than reimplementing it.

Some tools depend on the Windows edition. USB Guard needs the Removable Disks policy, which Home doesn't expose. Everything else runs on Home, Pro, Enterprise and Education alike.

## License

PolyForm Noncommercial 1.0.0: free to use, modify and share for noncommercial purposes, but selling the software or derived versions isn't permitted. Full text in [LICENSE](LICENSE).

What that means in practice: personal use, labs, research, hobby projects and other noncommercial work are covered. If a company or MSP wants to use it internally, that use has to be checked against the license terms first, because "internal business use" can still count as commercial. When in doubt, read the license or ask the author before deploying it at work.
