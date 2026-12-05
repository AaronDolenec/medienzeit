"""CI helper: wait until the installed client has sent a heartbeat. Usage: e2e_check.py <workdir>"""
import pathlib
import sqlite3
import sys
import time

work = pathlib.Path(sys.argv[1])
device_id = (work / "device_id").read_text()
deadline = time.time() + 90
while time.time() < deadline:
    conn = sqlite3.connect(work / "e2e.db")
    row = conn.execute("SELECT value FROM state WHERE key = ?", (f"agent_last_seen:{device_id}",)).fetchone()
    polls = conn.execute("SELECT COUNT(*) FROM intervals WHERE device = ? AND kind = 'poll'", (device_id,)).fetchone()[0]
    conn.close()
    if row and polls:
        print(f"heartbeat received at {row[0]} ({polls} coverage interval)")
        sys.exit(0)
    time.sleep(3)
print("no heartbeat from the client within 90 s")
sys.exit(1)
