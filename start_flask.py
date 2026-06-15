#!/usr/bin/env python3
"""Start Flask app, killing any existing instance first."""
import subprocess, time, os, signal

# Kill existing Flask processes
result = subprocess.run(['pgrep', '-f', 'python.*app\\.py'], capture_output=True, text=True)
pids = result.stdout.strip().split('\n')
for pid in pids:
    if pid:
        try:
            os.kill(int(pid), signal.SIGKILL)
            print(f"Killed pid {pid}")
        except (ProcessLookupError, ValueError):
            pass

time.sleep(2)

# Verify port is free
result = subprocess.run(['ss', '-tlnp'], capture_output=True, text=True)
if '5001' in result.stdout:
    print("Port 5001 still in use, forcing kill with fuser...")
    subprocess.run(['fuser', '-k', '5001/tcp'], capture_output=True)
    time.sleep(2)

# Start Flask
print("Starting Flask on 0.0.0.0:5001...")
proc = subprocess.Popen(
    ['/home/liangxinwei/workspace/venv/bin/python', 'app.py'],
    cwd='/home/liangxinwei/workspace/mouse_platform',
    stdout=open('/tmp/flask.log', 'w'),
    stderr=subprocess.STDOUT
)
print(f"Flask started with pid {proc.pid}")

# Wait and verify
time.sleep(3)
result = subprocess.run(['curl', '-s', '-o', '/dev/null', '-w', '%{http_code}', 'http://127.0.0.1:5001/login'], capture_output=True, text=True)
if result.stdout.strip() == '200':
    print("SUCCESS: Flask running, HTTP 200")
else:
    print(f"WARNING: HTTP {result.stdout.strip()}")
