# DDC Field Technician Quick Guide

Designed for DDC startup, point checkout, and trunk troubleshooting — works on standard-user Windows laptops without admin rights.

## 1. Launch the Visual Workbench
Double-click **`BACnetTools.bat`** (or run `python -m bacnet_tools ui --open`).
- **Discover & Points**: Click **Scan BACnet/IP Network** -> click a controller -> click any point to **Override (Priority 8)** or **Release to Auto**.
- **Live Traffic & Health**: Click **Check Health** for an instant **HEALTHY / WARNING / CRITICAL** summary.
- **Capture Analyzer**: Drop any Wireshark `.pcap` / `.pcapng` to diagnose token drops, CRC errors, or broadcast storms.
- **Tools & Diagnostics**: Pick your USB-RS485 COM port, run **Auto-Detect Baud**, or check **System & Non-Admin** status.

## 2. Check Out Points on a Job
Open **Point Checkout** in the row of tabs at the top (BACnet/IP controllers, including those behind a router).

1. **Start a job** for the building, then import the points list: paste the cells from Excel or choose a CSV file. **Blank template** gives you a starter VAV list. The controller and point name columns are required. Device instance, address, units, range and tolerance are used if present, and your own columns are kept.
2. For repeated equipment, set up one controller and use **Copy a controller**.
3. On **Controllers**, click **Search network**. Controllers link by device instance; link any others by hand. **Compare with list** shows missing, extra and mismatched points.
4. On **Checkout**, choose a point:
   - **Inputs**: type your meter reading to compare it with the live value.
   - **Outputs**: command it, confirm what the equipment did, then **Release** it. It cannot pass until it is released.
5. Enter your initials once, then use **Pass**, **Fail** (needs a note) or **N/A**.

**When the points list is revised:** use **Export for Excel**, edit it and import it again, or use **Edit** for one point. You see every change before it applies. Results stay with their points, and tested points whose address, units, range or controller changed show **Retest**. Importing a list for some controllers leaves the others alone.

**Functional tests:** open **Tests** to check how equipment works, such as a damper stroke or a reheat valve.

1. Start from an example or click **New test**, then change the points, values and times to fit your sequence. Use the point names from your list. If a name includes the controller's own name, write `{controller}` in its place.
2. Each step commands a point, waits, records a reading, checks a point, or asks you a question. A check with a time passes as soon as it is true.
3. Choose the controllers and click **Run**. They run one at a time.
4. **Stop and release** ends the test and gives control back. The test also releases its points when it finishes or fails.

Keep the program open while a test runs. If the computer loses power or the network, points can stay overridden: open BACnetTools again and use **Release all**.

**Taking over from the vendor's tool:**

1. Get the points in. Under **Points list**, import an EDE file if the vendor's tool can export one. If you have no list, open **Controllers**, choose **Search network**, then **Add to list** to read the points from the controllers.
2. Check ranges and tolerances. EDE files have no tolerances, and controllers don't give a range, so add them by exporting the list to Excel.
3. Under **Startup**, use the example checklist or write your own. Select one unit or many, then mark each step **Done**. Use **More** for a note, a problem or N/A.
4. Under **Controllers**, choose **Check models and firmware** to find controllers that are silent or have a different version from the rest.

Loading applications, firmware and addresses still needs the vendor's tool.

**Restarting a controller:**

Under **Controllers**, choose **Restart**. Its equipment is not controlled until it has started again, so read the warning and release your overrides first. If the controller wants a password, you are asked for it. This is the BACnet password for remote restarts, which may not be the same as its ABT Site or web page login. BACnetTools then waits and tells you when the controller answers again, or to go and check it. If it is refused, restart it with the vendor's tool or at the controller.

**Working on one job with other techs:**

You need a folder that Dropbox or Google Drive syncs to everyone's computer. It will hold controller addresses and results, so check that your organization allows that, and only share it with people who may change the job. Everyone needs the same version of BACnetTools.

1. One person sets up the job: points list, checklists, tests and matched points. Then open **Team**, choose the folder and **Share job**. That computer keeps the points list.
2. Everyone else chooses **Join a shared job** on the first screen. Use different initials on each computer.
3. Work as usual, with or without a network. Choose **Sync** at the top when you start, when you finish, and whenever you have a connection. Give Dropbox or Google Drive a moment to upload before you close the laptop.
4. If two people changed the same setting, **Team** shows both. Choose the one to keep.
5. Only the computer that keeps the points list can change it. Use **Take over the list** if that person is away; ask them to sync first.

Syncing is not live. It does not show who is commanding equipment now, so agree on who works on which controllers. Keep computer clocks set automatically, because the later result counts. Never put a job file (`.bacjob`) itself in a synced folder, and do not open one from there. Use **Share job** instead.

**Matching point names from different vendors:**

Balancing, VAV tests and group control look for generic points, such as "Damper command" or "Airflow setpoint". Each vendor's names have to be matched to them once per job.

1. Choose **Match points** in **Group control** or **VAV tests**. Common names already have a suggestion. Check each one, and choose the generic point for names that have none.
2. For the airflow setpoint, choose the one the controller is using now, not the minimum or maximum.
3. If there are many unknown names, open **Get a first pass from an LLM**. Copy the text into an LLM you are allowed to use, paste its reply back, and choose **Use reply**. Check every match it filled in, then **Save**. The program sends nothing itself.
4. **Edit generic points** renames points or adds your own, such as a room setpoint. Added points get a column in group control. If the tags include `cmd`, you can command them there.

**Balancing VAV boxes:**

1. Under **Balancing**, check that the airflow, airflow setpoint and flow factor are matched, then set the tolerance under **Tolerance and flow factor**. Check the controller's manual for which way the factor works.
2. Choose **Design airflows** and paste the schedule: controller, cooling maximum, minimum, heating maximum.
3. Open a box, choose **Drive to** its design airflow, and wait for the reading to settle. Measure with the hood, enter the result, then **Record**.
4. If the controller disagrees with the hood, a new flow factor is suggested. Change it in the vendor's tool, then measure again. BACnetTools never changes the factor.
5. Choose **Release to automatic** when the box is done.

**Testing VAV dampers and reheat valves:**

1. Make sure the air handler is running, heat is available, and nobody is working on the boxes.
2. Open **VAV tests** and tick the boxes. **Match points** sets which point is the damper, airflow, valve and discharge air. If the airflow setpoint is matched, each box also has to hold it in automatic. Enter design airflows under **Balancing** first if you want the airflow checked against them.
3. Look over **Limits**. The longest damper travel should be a little more than the actuator's rated time. Keep **Boxes tested at once** low enough that the ductwork can take that many closed dampers.
4. Choose **Test**. You can close the page, but leave the program open and the computer awake. **Stop and release** ends it early.
5. Each failure says what was wrong and is added to issues. After a repair, use **Select not passed** to test again; a pass closes the issue.

If you checked a box yourself, or it cannot be tested automatically, choose **Mark** and give it a pass, fail or N/A with a
reason. Functional tests have the same button. The report shows these were marked by hand.

"Not finished" means the box could not be judged, such as no airflow, no answer, or a point already overridden.

**Controlling many boxes (air and water balancing):**

1. Open **Group control**. Each row is a box with its damper, airflow, heating valves and temperatures, updated every few seconds. If a column shows the wrong point, use **Match points**.
2. Tick the boxes you want, or search by name first. Only ticked boxes that are showing are commanded.
3. Pick the damper, reheat valve or perimeter heating valve, enter a value and a time, then **Command**. Check that the fan, ductwork and pump can take it first.
4. Command the same point again to change its value. Command another point to hold both together.
5. **Release** gives back the chosen point on the ticked boxes. **Release them now** gives back everything.

Commands are released when their time is up, but only while the program is open and the computer is awake. Points someone else has overridden at priority 8 are left alone.

**Overriding a point for a set time:**

Next to each command, **When to release** offers 2 minutes, 30 minutes, 1, 2 or 8 hours, or your own time up to 480 minutes. The yellow bar counts down to the next release.

- Commanding the point again starts a new time. Choosing **When I release it** removes the limit.
- Timed overrides need the program open and the computer awake. If the computer sleeps, they are released when it wakes and can reach the controller. Closing the program normally releases them early.
- If the computer crashes, the override stays on the controller. It is listed the next time you start the program; use **Release all** once you are at the right site.

**Finishing a job:**

- **Issues** lists everything that failed. Passing the point or test closes its issue. Add your own for things like missing access, and use **Assigned to** for whoever has to fix it.
- **Snapshots** record every point on the controllers you choose. Take one before the work and one after, then **Compare** to see changed setpoints and overrides.
- **Trends** record points over time, such as a morning warm-up. Keep the program open and stop the computer from going to sleep while it records.
- **Report** shows what is still outstanding and makes the commissioning report. Fill in the details, choose what to include, then **Open report to print**. **Record a sign-off** notes who accepted the job and what state it was in; use the signature lines on the printed copy if you need a signature.

Each job is one file in `.bacnet_tools\jobs` in your user folder. Hover over the progress text for its full path, and copy that file to back up the job.

## 3. Five-Command CLI Cheat Sheet
```powershell
$env:PYTHONPATH = "src"

python -m bacnet_tools scan                             # Find all BACnet/IP controllers
python -m bacnet_tools points 192.168.10.21             # List all points on a controller
python -m bacnet_tools get 192.168.10.21 ai 1           # Read Analog Input 1 present-value
python -m bacnet_tools set 192.168.10.21 av 1 72.5      # Override Analog Value 1 at Priority 8
python -m bacnet_tools set 192.168.10.21 ao 4 100 --minutes 30  # Hold for 30 minutes, then release
python -m bacnet_tools release 192.168.10.21 av 1       # Release Priority 8 override back to Auto

python -m bacnet_tools doctor                           # Check COM ports, UDP 47808, & permissions
```

## 4. Quick Troubleshooting Table

| Symptom | Likely Cause | What to Check |
| :--- | :--- | :--- |
| **No controllers found on `scan`** | Wrong subnet, firewall, or BBMD needed | Run `doctor` to verify NIC IP; try `scan --bbmd <BBMD_IP>:47808`; to watch that subnet live, `ip serve --bbmd <BBMD_IP>:47808` |
| **UDP 47808 busy** | Another BACnet app (YABE, Niagara) is open | Close the other app or use `--port 47809` with `--bbmd` |
| **MS/TP trunk slow or dropping** | Baud mismatch, missing EOL resistor, or slow 3rd-party device | Run `mstp autobaud --port COM3` or drop capture into **Capture Analyzer** |
| **Point won't accept `set`** | Read-only object (e.g. `AI`/`BI`) or higher priority active | Toggle **Out of Service** first, or check **16-Level Priority Array** |
