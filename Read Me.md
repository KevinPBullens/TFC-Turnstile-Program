# TFC Turnstile, version 2

The turnstile reads member tags, checks them against the Club Automation member list, and clicks the relay to open the gate. Each entry is also sent to Club Automation as a check-in.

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

## Install (one time, about 5 minutes)

Before you start:

- Python 3.13 must be installed **for all users**. The installer checks this and stops if it isn't. To fix it, run the Python installer from python.org, choose **Customize installation**, and tick **Install Python for all users**.
- Close the old turnstile's black window.

Steps:

1. Copy the `Turnstile v2` folder to the Check In PC, for example to your admin account's Desktop.
2. Double-click **Install Turnstile v2.bat**. Click **Yes** when Windows asks for admin permission.
3. Wait for "Done. Version 2 is installed."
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

   Or replace the whole file with the one in `Watchdog update`. It has your current ntfy topic.
4. Double-click **Test watchdog now.bat**. It should say "Turnstile: running".

## Go back to version 1

1. Double-click **Uninstall Turnstile v2.bat**. It removes the task and the shortcuts. It keeps `C:\TFC Turnstile` and its data.
2. Start the old turnstile with `Desktop\API\turnstile\Start Turnstile.bat`.

## Troubleshooting

- **The feed says "Reader software missing":** run the installer again.
- **"No reader found":** check the USB cable. In Windows Services, make sure **Smart Card** is running.
- **"Could not reach the relay":** check the relay's IP and port in `settings.ini`, and that the relay's network lights are on.
- **"Missing from settings.ini":** add the setting it names, then click Restart Turnstile.
- **Start Turnstile says the task is missing or blocked:** run the installer again.
- **"Member download failed":** the turnstile keeps using its saved list. Check the internet connection. The feed says when downloads work again.
- **"Check-ins waiting":** Club Automation can't be reached. The check-ins are saved and are sent when it's back.
