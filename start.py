#!/usr/bin/env python3
"""Startup script for mouse platform - kills old processes then starts Flask"""
import subprocess, time, os, signal

os.chdir(os.path.dirname(os.path.abspath(__file__)))

# Kill any existing Flask processes
result = subprocess.run(["ps", "aux"], capture_output=True, text=True)
for line in result.stdout.split("\n"):
    if "python" in line and "app.py" in line and "grep" not in line:
        pid = line.split()[1]
        print(f"Killing old process {pid}")
        try:
            os.kill(int(pid), signal.SIGKILL)
        except:
            pass

time.sleep(1)

# Verify port is free
result = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True)
if "5001" in result.stdout:
    print("Port still in use, forcing kill...")
    subprocess.run(["fuser", "-k", "5001/tcp"], capture_output=True)
    time.sleep(1)

print("Starting Flask server...")
subprocess.run(["../venv/bin/python", "app.py"])
