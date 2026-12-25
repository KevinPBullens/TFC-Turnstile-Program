# TFC Turnstile

This program opens the front door turnstile at The Tennis and Fitness Centre.
A member taps their NFC tag on the reader at the Check In PC.
The program checks the tag's code against the member list from Club Automation.
If the member is allowed, the program clicks the relay, and the turnstile opens.
The program then records the check-in in Club Automation.

The code was written with Claude Opus, an AI model from Anthropic.

## Versions

| Version | Date | Notes |
|---|---|---|
| [v2](../../tree/1e74ac1d4a65558b3609da39498a94ef966403ba) | Dec 24, 2026 | Runs as SYSTEM from a locked folder. Status page, API page and ACR122U support removed. |
| [v1](../../tree/fbd1671de6b500c2bf5991a7d17522643051c3d8) | Nov 25, 2026 | Ran from the Check In desktop folder. |

## What's in here

### Top level

| Item | What it does |
|---|---|
| `TFC Turnstile\` | The turnstile program. The installer copies this folder to `C:\TFC Turnstile` on the Check In PC. |
| `setup\` | The install and uninstall scripts. The two .bat files below run them. |
| `Watchdog update\` | The new watchdog files. The watchdog now checks the turnstile's scheduled task. |
| `Install Turnstile v2.bat` | Installs or updates the turnstile. Double-click it from an admin account. |
| `Uninstall Turnstile v2.bat` | Removes the scheduled task and the desktop shortcuts. Keeps the folder and its data. |
| `Read Me.md` | The full guide: install steps, everyday use and troubleshooting. |
| `README.md` | This page. |
| `.gitignore` | Stops private files, like `settings.ini`, from being uploaded to GitHub. |
| `.gitattributes` | Gives the Windows files Windows line endings when you download them. |

### Inside `TFC Turnstile\`

| Item | What it does |
|---|---|
| `settings.example.ini` | A blank copy of the settings. The installer turns it into `settings.ini`, then you add the API secret. |
| `program\turnstile.py` | The main program. It reads tags, checks members, clicks the relay and writes the logs. |
| `program\daxko.py` | Talks to Club Automation. It downloads the member list and sends check-ins. |
| `program\daxko_test.py` | Code for the "Test Daxko connection" tool. |
| `program\checkin_test.py` | Code for the "Test check-in" tool. |
| `viewer\Start Turnstile.bat` | Starts the turnstile and opens the live feed. The "Start Turnstile" desktop shortcut runs it. |
| `viewer\Restart Turnstile.bat` | Stops and starts the turnstile, then opens the live feed. The "Restart Turnstile" shortcut runs it. |
| `viewer\viewer.py` | The live feed window. It shows each tap, denial and check-in as it happens. |
| `tools\Test Daxko connection.bat` | Checks the Club Automation login and the member report. |
| `tools\Test check-in.bat` | Sends one real test check-in to Club Automation. |
| `tools\Why did it stop.bat` | Shows why the turnstile last stopped, from Windows records and the logs. |
| `tools\Enable reader beeps.bat` | Turns the reader's beep on. `enable_reader_beeps.ps1` does the work. |

### Inside `setup\` and `Watchdog update\`

| Item | What it does |
|---|---|
| `setup\install.ps1` | Copies the program, locks the folder, creates the scheduled task and adds the shortcuts. |
| `setup\uninstall.ps1` | Removes the scheduled task and the shortcuts. |
| `Watchdog update\Program\watchdog.py` | The watchdog program, with the new scheduled task check. |
| `Watchdog update\watchdog_settings.example.ini` | A blank copy of the watchdog settings, without the alert topic. |

## What is not on GitHub

These files stay on the Check In PC only:

- `settings.ini` holds the Club Automation secret. Copy `settings.example.ini` to make it.
- `data\` holds the member list and the waiting check-ins.
- `logs\` holds every tap and check-in.
- `watchdog_settings.ini` holds the phone alert topic.

The `.gitignore` file blocks all of them from being uploaded.

## Install

See [Read Me.md](Read%20Me.md) for the install steps, everyday use and troubleshooting.
