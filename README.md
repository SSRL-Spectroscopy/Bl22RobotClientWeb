# RobotClientWeb

Web page for watching and controlling the BL22 experiment. The design is in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

- `backend/`: Python 3.12, FastAPI. Talks to the control server, the BL22 REST API and EPICS.
- `frontend/`: React, TypeScript, Vite.
- `reference/csharp/`: excerpts of the older C# client, for reference only.

## Backend

```powershell
cd backend
py -3.12 -m venv .venv          # or any Python 3.12 interpreter
.\.venv\Scripts\python -m pip install -e ".[dev]"
.\.venv\Scripts\python -m pytest
```

### Starting and stopping

Start it in a PowerShell window (single worker only):

```powershell
cd C:\SSRL_LOCAL_OM\ai\RobotClientWeb\backend
$env:EPICS_CA_ADDR_LIST = [Environment]::GetEnvironmentVariable("EPICS_CA_ADDR_LIST","Machine")
.\.venv\Scripts\python.exe -m uvicorn robotweb.main:app --host 192.168.22.8 --port 8600 --log-level info
```

- `--host` is the address the page is served on. `192.168.22.8` is this computer on the beamline network, so other computers there reach the page at http://192.168.22.8:8600/. Without `--host` only this computer can open it, at http://127.0.0.1:8600/.
- `EPICS_CA_ADDR_LIST` tells EPICS where to ask for the PVs (for example `BL22:STORE`). The line above copies the value stored on the computer into the terminal; a terminal inside VS Code does not always have it. To give the addresses yourself, separated by spaces: `$env:EPICS_CA_ADDR_LIST = "ADDRESS1 ADDRESS2"`. The setting lasts for that window only.
- `--log-level` sets how much the window prints: `critical`, `error`, `warning`, `info` (the default, one line per request), `debug` or `trace`. The log files in `data/` are written the same at every level.

It is up when it prints `Uvicorn running on ...`. Keep the window open: closing it stops the backend.

Stop it with `Ctrl+C` in that window. Do this only when no sequence or command is running: what is loaded is "unknown" after a stop in the middle of a command. If the window is gone, stop the process that holds the port:

```powershell
Get-NetTCPConnection -LocalPort 8600 -State Listen | Select-Object OwningProcess
Stop-Process -Id NUMBER
```

### HTTPS

With a certificate the page is served encrypted, so operator passwords and session cookies no longer cross the network in clear text. Start the backend with three additions:

```powershell
$env:ROBOTWEB_COOKIE_SECURE = "true"
.\.venv\Scripts\python.exe -m uvicorn robotweb.main:app --host 192.168.22.8 --port 8600 --log-level info --ssl-certfile ..\data\tls\cert.pem --ssl-keyfile ..\data\tls\key.pem
```

- The page is then at https://192.168.22.8:8600/. The plain `http://` address stops working: the port speaks only HTTPS.
- `ROBOTWEB_COOKIE_SECURE` keeps the browser from ever sending the login cookie unencrypted. It can also go in `backend/.env`. With it set, logging in over plain HTTP does not work.
- The certificate is self-signed, made with `sh tools/make_cert.sh 192.168.22.8 OMDEV3` in `backend` (Git Bash; needs `openssl`). Name every address and host name the page is opened by. It is valid for 825 days; to renew, delete the two files in `data/tls` and run the script again.
- `data/tls/key.pem` is a secret like `backend/.env`: it stays on this computer and out of git (`data/` is ignored). `data/tls/cert.pem` is public.
- A browser warns about a self-signed certificate until it is told to trust it. Copy `cert.pem` to the user's computer. Chrome and Edge on Windows: double-click it, "Install Certificate", "Current User", "Place all certificates in the following store", "Trusted Root Certification Authorities", then restart the browser. Firefox: open the page, "Advanced", "Accept the Risk and Continue". Before trusting it, compare the fingerprint the browser shows with the one the script printed (`openssl x509 -in cert.pem -noout -fingerprint -sha256`).

Only one backend can use the port; a second start fails until the first is stopped. A restart is needed after a change to the backend code, `backend/.env` or the files in `config/`. It logs every operator out, frees the helm and switches the exchange log off. A change to the page needs only `npm run build` in `frontend` and a reload in the browser.

If `frontend/dist` exists (after `npm run build`), the backend serves the page itself. While running, the backend polls `GET_STATUS` on the control server about once a second and holds Channel Access monitors on the PVs in `backend/src/robotweb/pvs.py`.

Settings come from environment variables or `backend/.env`, prefixed with `ROBOTWEB_`. Copy `backend/.env.example` to `backend/.env` to start. Secrets such as the BL22 API key (`ROBOTWEB_BL22_API_KEY`) go only in that file, which git ignores; never put them in the code or in a file that is committed.

| Variable | Default | Meaning |
|---|---|---|
| `ROBOTWEB_CONTROL_HOST` | `127.0.0.1` | Control server address |
| `ROBOTWEB_CONTROL_PORT` | `5000` | Control server port (the live server on this machine uses 13000) |
| `ROBOTWEB_STATUS_POLL_ENABLED` | `true` | Poll the subsystem states |
| `ROBOTWEB_STATUS_POLL_IDLE_S` | `1.0` | Poll interval while everything is idle |
| `ROBOTWEB_STATUS_POLL_BUSY_S` | `0.5` | Poll interval while any subsystem is busy |
| `ROBOTWEB_EPICS_ENABLED` | `true` | Monitor the EPICS PVs |
| `ROBOTWEB_HISTORY_WINDOW_S` | `300` | Seconds of history kept for plotted PVs |
| `ROBOTWEB_MOTION_COMMANDS_ENABLED` | `false` | Allow commands that move hardware. Read-only queries work either way |
| `ROBOTWEB_DATA_DIR` | `data/` in the project folder | Where the accounts file, the audit log and the equipment record live |
| `ROBOTWEB_SESSION_LIFETIME_S` | `43200` | How long an operator stays logged in (12 hours) |
| `ROBOTWEB_COOKIE_SECURE` | `false` | Set to `true` when the site is served over HTTPS (see "HTTPS") |
| `ROBOTWEB_HELM_REQUEST_TIMEOUT_S` | `60` | Control transfers if the holder does not answer a request in this time |
| `ROBOTWEB_HELM_ABSENCE_GRACE_S` | `30` | Control is freed if the holder has no page open for this long |

### Camera

The top of the page shows the live picture of an AXIS network camera next to the plots. Set `ROBOTWEB_CAMERA_HOST`, `ROBOTWEB_CAMERA_USER` and `ROBOTWEB_CAMERA_PASSWORD` in `backend/.env` (see `backend/.env.example`) and restart the backend. A viewer account of the camera is enough for the picture; turning and zooming it from the page needs an operator account of the camera. Without a host the box says that no camera is configured.

The backend reads the camera's MJPEG stream (`/axis-cgi/mjpg/video.cgi`) over one connection, however many pages are open, and passes the pictures on at `/api/camera/stream`. The connection is opened when the first page asks and closed a few seconds after the last one has left. Browsers never talk to the camera and never see its user name or password. Everyone who can open the page can see the picture, without a login.

Latency comes before picture quality: a page that cannot keep up gets the newest picture and the ones in between are dropped. If the picture lags, lower `ROBOTWEB_CAMERA_RESOLUTION` (default `1280x720`) or `ROBOTWEB_CAMERA_FPS` (default `15`), or raise `ROBOTWEB_CAMERA_COMPRESSION` (0 to 100, default `30`). The password travels between backend and camera with HTTP digest authentication, the pictures unencrypted.

The "Camera" page shows the picture large, with controls to turn and zoom the camera (PTZ). Any operator who is logged in may use them; the helm is not needed, because the camera is not part of the experiment.

- Hold an arrow or a zoom button: the camera moves while the button is held and stops when it is let go. The page keeps asking while the button is held, and the backend stops the camera by itself about a second after the asking ends, so a closed page or a lost connection cannot leave it turning.
- Click a point in the picture to bring it to the middle.
- The page has six buttons: up, down, left, right, zoom in and zoom out. The backend can also send the camera to its home position or to one of its stored preset positions (`POST /api/camera/ptz` with `home` or `preset`, written to the audit log), but the page has no buttons for these.
- If the camera account may not move the camera, the page says so.

### Operator accounts

Observers need no account. Operators are created on the machine that runs the backend:

```powershell
.\.venv\Scripts\python -m robotweb.manage_users add NAME
.\.venv\Scripts\python -m robotweb.manage_users set-password NAME
.\.venv\Scripts\python -m robotweb.manage_users remove NAME
.\.venv\Scripts\python -m robotweb.manage_users list
```

The password is asked for at the prompt (at least 8 characters) and stored only as an argon2 hash in `data/users.json`. Changes take effect without a restart. Removing an account ends its sessions; changing a password does not log out browsers that are already logged in.

Every login, logout and helm action is appended to `data/audit.log`, one JSON object per line. Sessions and the helm are held in memory, so a backend restart logs everyone out and frees the helm.

The defaults point at the fake control server, for working without the real one:

```powershell
.\.venv\Scripts\python -m robotweb.control.fake_server --port 5000
```

### Looking at raw responses

This prints the raw bytes of a few read-only requests (nothing moves). It was used to confirm the message framing:

```powershell
.\.venv\Scripts\python tools\capture_raw.py HOST PORT
```

### Commands and the equipment record

Commands that move hardware are refused until `ROBOTWEB_MOTION_COMMANDS_ENABLED=true` is set and the backend is restarted. The commands and the rules for when each is allowed are in `backend/src/robotweb/commands.py`.

The backend records what is loaded (frame on the beam, reference foil, FY filter) in `data/equipment.json`. An item is "unknown" until an operator at the helm declares it on the page, and becomes unknown again when a command fails or when the sample robot is moved by anything other than this backend. Commands that depend on an unknown item are refused.

### Simulation

To try commands and sequences without moving anything on the beamline:

```powershell
.\.venv\Scripts\python -m robotweb.simulate          # page on http://127.0.0.1:8601/
.\.venv\Scripts\python -m robotweb.simulate --busy 10 # each simulated process takes 10 s
```

**A simulated measurement run writes to the portal in `backend/.env`:** frames are reported scheduled, loaded and returned, and measurements are set to `done` although no data is uploaded. Use it with the dev portal only.

The control server is simulated and hardware commands are switched on. The portal is the one in `backend/.env`; the simulated storage is filled from its slot list, so queued frames are found where the portal says, with the right barcodes. Accounts are copied from `data/` on the first start; the equipment record, queue and logs live in `data-sim/`. EPICS is off, so the plot is empty. The page shows a "Simulation" banner. It can run next to the real backend.

### Science files

`config/` holds the edge and fluorescence tables and two mappings that can be edited: `reference_foils.json` (which reference foil calibrates the mono for an element and edge) and `fy_filters.json` (which filter goes in front of the PIPS detector). `config/gas_mixer/` holds one file per ion chamber (`i0.json`, `i1.json`, `i2.json`) with the helium, nitrogen and argon pressures for each energy range; the rules are described in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). "Fill ion chambers" on the "Manual control" page fills them for an energy typed in, without a measurement run. They are read when the backend starts, and a mistake in one of them stops the start with a message naming the file. `config/motor_rules/` holds the motor interlock rules; keep it the same as the control server's copy.

### The measurement sequence

"Measure the queue" runs every queued measurement and reports progress to the portal; the steps are described in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). It needs the crystal values (the "Monochromator crystal" panel: Reload reads the two PVs, Apply writes them). It waits while the SPEAR current is below 400 mA and goes on where it was 10 minutes after it is above 480 mA, without optimising the beamline again. A scan that was running when the beam was lost is uploaded, and only the scan is repeated.

"Measure the queue (speed up)" is the same run without the beamline optimisation (gas fill, detune, optimisation slits, table alignment, gain, mono calibration) and without the frame alignment, for a beamline that is optimised already. The reference foil and the FY filter are still exchanged and each measurement still sets its own slits and gain.

"Measure the queue (image alignment)" is the full run with one addition: right after a sample is placed it is imaged with the SDD, and the control server then moves the sample to where the image shows it and sets the slits. The measurement does not set the slits itself after that.

"Image the queue" takes a 2D image of every queued sample, once per element and edge, with the beamline optimised as for an EXAFS scan. It runs no scan and changes no measurement in the portal, so the same queue can be measured afterwards.

To record the raw exchange with the control server (every request and answer, including the status polling), tick "Log the control server exchange" in the sequence view. It is off by default and after every backend restart; each time it is switched on a new file is started in `data/exchange/`. E-mail addresses are masked, and the log switches itself off when a file reaches 200 MB.

When the control server is stopped at a breakpoint it answers nothing, and after the usual wait (10 seconds; 3 minutes for an upload) the run stops with an error. For such a session the operator at the helm can tick "Wait up to 60 min for the control server" in the sequence view: a request then waits up to an hour for its answer and the run goes on when the control server does. After one minute without an answer the page shows a notice and the operators get an e-mail (only with a mail server in `backend/.env`), and another when the answer arrives. A control server that is closed is still noticed at once. While a request waits, the run cannot be paused or aborted. The switch is off after every backend restart; with it off nothing changes.

To have the operators e-mailed when a run stops and when the beam is lost or restored during a measurement run, add their addresses to `backend/.env`, comma separated: `ROBOTWEB_OPERATOR_EMAILS=first@example.org,second@example.org`. With a mail server in the same file (`ROBOTWEB_SMTP_HOST`, `_PORT`, `_SECURITY`, `_USER`, `_PASSWORD`, `_FROM`; see `backend/.env.example`) the backend sends them itself; without one the control server sends them. `python -m robotweb.notify` in `backend` sends one test message.

## Frontend

```powershell
cd frontend
npm install
npm run dev      # http://localhost:5173, forwards /api to the backend on port 8600
npm run build    # writes frontend/dist, which the backend then serves
```

## Not done yet

- TLS: possible with a self-signed certificate (see "HTTPS"), which every browser has to be told to trust. A certificate from SLAC IT for a host name would do away with that.
