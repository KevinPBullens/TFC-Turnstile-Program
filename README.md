# TFC Turnstile

This program opens the front door turnstile at The Tennis and Fitness Centre.
A member taps their NFC tag on the reader at the Check In PC.
The program checks the tag's code against the member list from Club Automation.
If the member is allowed, the program clicks the relay, and the turnstile opens.
The program then records the check-in in Club Automation.

The code was written with Claude Opus, an AI model from Anthropic.

## Install (one time, about 5 minutes)

Before you start:

- Python 3.10 or newer must be installed **for all users**. The installer checks this and stops if it isn't. To fix it, run the Python installer from python.org, choose **Customize installation**, and tick **Install Python for all users**. Leave **tcl/tk** ticked too, because the payment popup needs it.
- Close the old turnstile's black window.

Steps:

1. On this page, click **Code**, then **Download ZIP**. Unzip it on the Check In PC, for example on your admin account's Desktop.
2. Double-click **Install Turnstile v2.bat**. Click **Yes** when Windows asks for admin permission.
3. Wait for "Done. Version 2.3 is installed."
   On the first install, the installer makes `settings.ini` from `settings.example.ini`. Open `C:\TFC Turnstile\settings.ini` in Notepad as an administrator. Paste the API secret after `client_secret =`, then save.
4. Sign in as Check In. Delete the **old** Start Turnstile shortcut, the one that points to `Desktop\API\turnstile`.
5. Double-click the new **Start Turnstile** shortcut. The live feed opens and shows "Turnstile is running."
6. Test with a member tag and a staff tag. Check that the gate opens and the check-ins show in Club Automation.
7. Set up the watchdog alerts (below).

The installer brings over the member list, any waiting check-ins and the logs from `C:\Users\Check In\Desktop\API\turnstile`. It does not change or delete that old folder. Delete it yourself after a few days of good running.

Running the installer again later updates the program. It keeps `settings.ini`, the data and the logs.

## Every day

| Shortcut | What it does |
| --- | --- |
| **Start Turnstile** | Starts the turnstile if it isn't running, then opens the live feed. |
| **Restart Turnstile** | Stops the turnstile, starts it again, then opens the live feed. Use it if the turnstile acts up, or after changing `settings.ini`. |

The title of the live feed window says **Turnstile: RUNNING** or **Turnstile: STOPPED**. If the turnstile stops, a red line also appears within about 15 seconds. Closing the window does not stop the turnstile.

After a PC restart, sign in as Check In and double-click **Start Turnstile**.

## What is in C:\TFC Turnstile

| Item | What it is |
| --- | --- |
| `settings.ini` | All settings, including the API key. Edit as an administrator, save, then click Restart Turnstile. |
| `program\` | The program code. |
| `data\` | The saved member list and waiting check-ins. |
| `logs\program\` | Everything the live feed showed, one file per day. |
| `logs\taps\` | Every tap with the full code, one file per day. |
| `logs\checkins\` | Check-ins sent to Club Automation, and any that failed. |
| `logs\api\` | Every Club Automation API call. |
| `logs\watchdog\` | What the watchdog found, and every alert it sent. |
| `watchdog\` | The watchdog and its settings, including the ntfy topic. |
| `tools\` | Tests and setup. Run them from an administrator account. |
| `viewer\` | The live feed (`feed.txt`), the payment popup, and the Start and Restart files. |

Only Administrators and SYSTEM can open `C:\TFC Turnstile`. The one exception is `viewer\`: other users can read it, so the shortcuts work for Check In. They still cannot open the rest of the folder. The feed shows names, results and unknown codes.

## Payment popup

When a tag is denied because of the payment method, a red box shows in the bottom right corner of the Check In PC. It shows on top of Chrome, and says **NAME DOES NOT HAVE MOP**, with the member's name. A short sound plays. The live feed shows the exact reason. The box goes away after 20 seconds, or when someone clicks the X.

- **Start Turnstile** starts the popup. It keeps running if the live feed window is closed, until the account signs out.
- It only covers tag taps at the turnstile, not people checked in by hand in Club Automation.
- To see an example box, run this in Command Prompt:

  ```
  py -3 "C:\TFC Turnstile\viewer\popup.pyw" --test
  ```

## Who gets in

- The code on the tag must match the person's whole **Access Card Number** in Club Automation. This is the same for members and Staff. If the field has notes in it, a normal tag will not work.
- The member status must be Active or Staff.
- Members need an allowed payment method: credit card, bank account, mail bill or trade. Staff skip this rule.
- After a tag is let in, the same tag is ignored for 2 seconds.

## Backup reader

The ACR1252U is the main reader. An ACR122U works as a backup:

1. Unplug the ACR1252U and plug in the ACR122U.
2. The live feed says "Backup reader ready."

The program does not control the lights or beeps on the ACR122U, so watch the live feed for denials. If both readers are plugged in when the turnstile starts, it uses the ACR1252U.

## Tools (run as administrator)

- `Test Daxko connection.bat`: checks the Club Automation login and member report.
- `Test check-in.bat`: sends one test check-in.
- `Enable reader beeps.bat`: lets the program beep the reader after the tag has left. Already done on this PC.
- `Test watchdog now.bat`: checks the turnstile once and sends a test phone alert.
- `Why did it stop.bat`: reads Windows' records, the task's state and the program log.

## Watchdog

The watchdog sends a phone alert if the turnstile program stops. It watches only the turnstile. The installer sets it up as the **TFC Turnstile Watchdog** task.

- It checks every 5 minutes, even when nobody is signed in.
- It sends one alert when the turnstile stops, and one when it is running again.
- After a PC restart, it sends a down alert until someone double-clicks **Start Turnstile**.
- It can't alert you if the PC is off or has no internet.

Set up the alerts one time:

1. Open Command Prompt as an administrator and run `notepad "C:\TFC Turnstile\watchdog\watchdog_settings.ini"`.
2. Type the ntfy topic after `topic =`, then save. Subscribe to the same topic in the ntfy app on each phone.
3. Run `C:\TFC Turnstile\tools\Test watchdog now.bat`. It should say "Turnstile: running" and send a test alert.

To pause it before planned work, run the first line in Command Prompt as an administrator. Run the second line to turn it back on.

```
schtasks /change /tn "TFC Turnstile Watchdog" /disable
schtasks /change /tn "TFC Turnstile Watchdog" /enable
```

If the older shared **TFC Watchdog** also checks the turnstile, delete the `[program:Turnstile]` section from its `watchdog_settings.ini`. Otherwise you get each alert twice.

## Troubleshooting

- **The feed says "Reader software missing":** run the installer again.
- **The window title says STOPPED:** double-click **Start Turnstile**. If it stops again, run `Why did it stop.bat` in `tools`.
- **No payment popup:** double-click **Start Turnstile** while signed in as Check In. If the live feed says payment popups are OFF, repair Python with **tcl/tk** ticked.
- **"No reader found":** check the USB cable. In Windows Services, make sure **Smart Card** is running.
- **"Could not reach the relay":** check the relay's IP and port in `settings.ini`, and that the relay's network lights are on.
- **"Missing from settings.ini":** add the setting it names, then click Restart Turnstile.
- **Start Turnstile says the task is missing or blocked:** run the installer again.
- **"Member download failed":** the turnstile keeps using its saved list. Check the internet connection. The feed says when downloads work again.
- **"Check-ins waiting":** Club Automation can't be reached. The check-ins are saved and are sent when it's back.

## Go back to version 1

1. Open PowerShell as an administrator and run these two lines. They stop the turnstile and remove its task:

   ```
   Stop-ScheduledTask -TaskName "TFC Turnstile"
   Unregister-ScheduledTask -TaskName "TFC Turnstile"
   ```

   Unregister the watchdog task the same way: `Unregister-ScheduledTask -TaskName "TFC Turnstile Watchdog"`.

2. Delete the **Start Turnstile** and **Restart Turnstile** shortcuts from the desktop.
3. Start the old turnstile with `Desktop\API\turnstile\Start Turnstile.bat`.

## What changed in version 2.3

- The turnstile has its own watchdog. The installer sets it up, and it watches only the turnstile.

## What changed in version 2.2

- A red box in the corner of the screen tells front desk when a tag is denied for its payment method.

## What changed in version 2.1

- The ACR122U works as a backup reader again.
- The live feed window shows if the turnstile is RUNNING or STOPPED.
- The same tag is ignored for 2 seconds, not 10.
- Logs are kept for 14 days, not 90.
- A Staff code inside a field with notes no longer works. The field must hold only the code.
- The feed shows unknown codes in full.
- Practice mode, `problems.csv` and the uninstaller are gone.

If you update from version 2, the installer keeps your `settings.ini`. Change `repeat_tap_seconds` to 2 and `keep_days` to 14 yourself. A `practice_mode` line does nothing now, so you can delete it.

## What changed from version 1 to version 2

- The program lives in `C:\TFC Turnstile`. Only Administrators and SYSTEM can open that folder, so the API key and member data are locked away from the Check In account.
- It runs as SYSTEM through the **TFC Turnstile** scheduled task. The task does not start at boot. It only runs when someone starts it.
- The front desk starts it with the **Start Turnstile** shortcut. A live feed window shows every tap, the reason for each denial, check-ins and problems. Closing that window does not stop the turnstile.
- The status page and the API counter page are gone.
- An error can no longer stop the member download or the check-ins for good. Every error is logged, and the program tries again.
- The member list copy is only rewritten when the list changes, not every minute.
- Old logs are deleted once a day.
- A second copy of the program can't run at the same time, so a tap can't open the gate or send a check-in twice.
- Denials for payment now say "Payment method not allowed (method)".

## Versions

| Version | Date | Notes |
|---|---|---|
| v2.3 (this page) | Dec 29, 2026 | The turnstile has its own watchdog. |
| [v2.2](../../tree/b49a64cf89eda33d7cbb6f30af4c4507380cd1ca) | Dec 29, 2026 | Payment popup for front desk. |
| [v2.1](../../tree/76257a71a2b6129f2b1b2c6c0f4240ff91cd5fec) | Dec 29, 2026 | ACR122U backup reader, RUNNING or STOPPED in the live feed, simpler code matching. |
| [v2](../../tree/0d3faf06dcee90d126ae319d9f03f044db8e82c4) | Dec 24, 2026 | Runs as SYSTEM from a locked folder. Status page, API page and ACR122U support removed. |
| [v1](../../tree/fbd1671de6b500c2bf5991a7d17522643051c3d8) | Nov 25, 2026 | Ran from the Check In desktop folder. |

## What is not on GitHub

These files stay on the Check In PC only:

- `settings.ini` holds the Club Automation secret. Copy `settings.example.ini` to make it.
- `data\` holds the member list and the waiting check-ins.
- `logs\` holds every tap and check-in.
- `watchdog_settings.ini` holds the phone alert topic.

The `.gitignore` file blocks all of them from being uploaded.
