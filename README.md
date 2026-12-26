# TFC Turnstile

This program opens the front door turnstile at The Tennis and Fitness Centre.
A member taps their NFC tag on the reader at the Check In PC.
The program checks the tag's code against the member list from Club Automation.
If the member is allowed, the program clicks the relay, and the turnstile opens.
The program then records the check-in in Club Automation.

The code was written with Claude Opus, an AI model from Anthropic.

## Install (one time, about 5 minutes)

Before you start:

- Python 3.13 must be installed **for all users**. The installer checks this and stops if it isn't. To fix it, run the Python installer from python.org, choose **Customize installation**, and tick **Install Python for all users**.
- Close the old turnstile's black window.

Steps:

1. On this page, click **Code**, then **Download ZIP**. Unzip it on the Check In PC, for example on your admin account's Desktop.
2. Double-click **Install Turnstile v2.bat**. Click **Yes** when Windows asks for admin permission.
3. Wait for "Done. Version 2 is installed."
   On the first install, the installer makes `settings.ini` from `settings.example.ini`. Open `C:\TFC Turnstile\settings.ini` in Notepad as an administrator. Paste the API secret after `client_secret =`. Paste your ntfy topic after `topic =` under `[alerts]`, the same topic the watchdog uses. Then save.
4. Sign in as Check In. Delete the **old** Start Turnstile shortcut, the one that points to `Desktop\API\turnstile`.
5. Double-click the new **Start Turnstile** shortcut. The live feed opens and shows "Turnstile is running."
6. Test with a member tag and a staff tag. Check that the gate opens and the check-ins show in Club Automation.
7. Update the watchdog (below).

The installer brings over the member list, any waiting check-ins and the logs from `C:\Users\Check In\Desktop\API\turnstile`. It does not change or delete that old folder. Delete it yourself after a few days of good running.

Running the installer again later updates the program. It keeps `settings.ini`, the data and the logs.

## Every day

| Shortcut | What it does |
| --- | --- |
| **Start Turnstile** | Starts the turnstile if it isn't running, then opens the live feed. |
| **Restart Turnstile** | Stops the turnstile, starts it again, then opens the live feed. Use it if the turnstile acts up, or after changing `settings.ini`. |

After a PC restart, sign in as Check In and double-click **Start Turnstile**.

## Phone alerts

The turnstile sends alerts to your phone through the free ntfy app, the same app the watchdog uses. Each problem sends one alert when it starts and one "Turnstile OK" alert when it's fixed.

| Problem | When the alert comes |
| --- | --- |
| The relay doesn't click for an allowed member | Right away |
| The reader is unplugged, missing or has an error | After 1 minute, so a quick replug doesn't alert |
| Member downloads from Club Automation keep failing | After 10 minutes |
| Check-ins can't reach Club Automation | After 10 minutes |
| A part of the program crashes, or the program stops on an error | Right away |
| settings.ini is missing a required setting | Right away, if the topic is set |
| The turnstile starts | Right away, as a quiet alert. Turn it off with `send_start_alert = no`. |

The watchdog still covers the one case the program can't report: the program is not running at all.

## What is in C:\TFC Turnstile

| Item | What it is |
| --- | --- |
| `settings.ini` | All settings, including the API key. Edit as an administrator, save, then click Restart Turnstile. |
| `program\` | The program code. |
| `data\` | The saved member list, waiting check-ins and `problems.csv` (records to fix in Club Automation). |
| `logs\program\` | Everything the live feed showed, one file per day. |
| `logs\taps\` | Every tap with the full code, one file per day. |
| `logs\checkins\` | Check-ins sent to Club Automation, and any that failed. |
| `logs\api\` | Every Club Automation API call. |
| `tools\` | Tests and setup. Run them from an administrator account. |
| `viewer\` | The live feed (`feed.txt`) and the Start and Restart files. |

Only Administrators and SYSTEM can open `C:\TFC Turnstile`. The one exception is `viewer\`: other users can read it, so the shortcuts work for Check In. They still cannot open the rest of the folder. The feed shows names and results, but only the last 2 digits of unknown codes.

## Tools (run as administrator)

- `Test Daxko connection.bat`: checks the Club Automation login and member report.
- `Test check-in.bat`: sends one test check-in.
- `Enable reader beeps.bat`: lets the program beep the reader after the tag has left. Already done on this PC.
- `Why did it stop.bat`: reads Windows' records, the task's state and the program log.

## Watchdog update

The watchdog used to check the status page on port 8080, which no longer exists. It now checks that the TFC Turnstile task is running.

1. Open your `TFC Watchdog` folder on the Check In PC.
2. Replace `Program\watchdog.py` with the one in `Watchdog update\Program`.
3. In `watchdog_settings.ini`, replace the `[program:Turnstile]` section with:

   ```
   [program:Turnstile]
   check_task = TFC Turnstile
   restart = no
   ```

   Keep your own `[ntfy]` topic. The example file in `Watchdog update` has a blank topic.
4. Double-click **Test watchdog now.bat**. It should say "Turnstile: running".

## Troubleshooting

- **The feed says "Reader software missing":** run the installer again.
- **"No reader found":** check the USB cable. In Windows Services, make sure **Smart Card** is running.
- **"Could not reach the relay":** check the relay's IP and port in `settings.ini`, and that the relay's network lights are on.
- **"Missing from settings.ini":** add the setting it names, then click Restart Turnstile.
- **Start Turnstile says the task is missing or blocked:** run the installer again.
- **"Member download failed":** the turnstile keeps using its saved list. Check the internet connection. The feed says when downloads work again.
- **"Check-ins waiting":** Club Automation can't be reached. The check-ins are saved and are sent when it's back.
- **"Phone alerts are off":** add your ntfy topic under `[alerts]` in `settings.ini`, then click Restart Turnstile.
- **"Could not send a phone alert":** the PC can't reach ntfy.sh. Check the internet connection. The feed says when alerts work again.

## Go back to version 1

1. Double-click **Uninstall Turnstile v2.bat**. It removes the task and the shortcuts. It keeps `C:\TFC Turnstile` and its data.
2. Start the old turnstile with `Desktop\API\turnstile\Start Turnstile.bat`.

## What changed from version 1

- The program lives in `C:\TFC Turnstile`. Only Administrators and SYSTEM can open that folder, so the API key and member data are locked away from the Check In account.
- It runs as SYSTEM through the **TFC Turnstile** scheduled task. The task does not start at boot. It only runs when someone starts it.
- The front desk starts it with the **Start Turnstile** shortcut. A live feed window shows every tap, the reason for each denial, check-ins and problems. Closing that window does not stop the turnstile.
- The status page, the API counter page and support for the old ACR122U reader are gone.
- An error can no longer stop the member download or the check-ins for good. Every error is logged, and the program tries again.
- The member list copy and `problems.csv` are only rewritten when the list changes, not every minute.
- Logs older than 90 days are deleted once a day.
- A second copy of the program can't run at the same time, so a tap can't open the gate or send a check-in twice.
- Denials for payment now say "Payment method not allowed (method)".
- The program sends its own phone alerts through ntfy for reader, relay, download, check-in and crash problems.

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
