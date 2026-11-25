# Turnstile

This program reads member tags, checks them against the Club Automation member list, and clicks the relay to open the turnstile. Each entry is also sent to Club Automation as a check-in.

## What is in this folder

| Item | What it is | Do you touch it? |
| --- | --- | --- |
| `Start Turnstile.bat` | Starts the program. Leave its black window open. | Yes, to start it |
| `settings.ini` | All settings. Edit in Notepad, save, then restart the program. | Yes |
| `program\` | The program code and the status pages. | No |
| `data\` | The saved member list, waiting check-ins, the API call counter and `problems.csv`. | Only to read `problems.csv` |
| `logs\taps\` | Every tap, one file per day. | To look things up |
| `logs\checkins\` | Check-ins sent to Club Automation, and any that failed. | To look things up |
| `logs\api\` | Every Club Automation API call. | To look things up |
| `tools\` | Tests and one-time setup. | Only when needed |

The program creates `data` and the `logs` folders by itself. If it finds old files from the previous layout, it moves them into place when it starts.

## Pages

- http://localhost:8080 shows the API calls left today.
- http://localhost:8080/details shows the full status page, recent taps and the **Open turnstile once** button.

## Tools

- `Install (one time).bat`: installs the reader software (pyscard). Already done on this PC.
- `Enable reader beeps.bat`: lets the program beep the reader. Already done on this PC.
- `Test Daxko connection.bat`: checks the Club Automation login and member report.
- `Test check-in.bat`: sends one test check-in.
- `Why did it stop.bat`: reads Windows' records if the program stopped by itself.

Each tool saves its results in the `tools` folder.

## Privacy

The `data` and `logs` folders and `settings.ini` contain member names or the Daxko secret. Keep them on this PC.

## Troubleshooting

- **"Reader software missing":** run `tools\Install (one time).bat`.
- **"No reader found":** check the USB cable. In Windows Services, make sure **Smart Card** is running.
- **"Could not reach the relay":** check the relay's IP and port in `settings.ini`, and that the relay's network lights are on.
- **"Port 8080 is already in use":** the program is already running in another window.
