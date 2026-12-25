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

## What is not on GitHub

These files stay on the Check In PC only:

- `settings.ini` holds the Club Automation secret. Copy `settings.example.ini` to make it.
- `data\` holds the member list and the waiting check-ins.
- `logs\` holds every tap and check-in.
- `watchdog_settings.ini` holds the phone alert topic.

The `.gitignore` file blocks all of them from being uploaded.

## Install

See [Read Me.md](Read%20Me.md) for the install steps, everyday use and troubleshooting.
