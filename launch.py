#!/usr/bin/env python3
"""启动 Flask 服务，先清理旧进程"""
import subprocess, os, time, signal

# 杀掉所有旧的 app.py 进程
result = subprocess.run(['pgrep', '-f', 'python.*app\\.py'], capture_output=True, text=True)
for pid in result.stdout.strip().split('\n'):
    if pid:
        try:
            os.kill(int(pid), signal.SIGKILL)
            print(f"Killed old process {pid}")
        except:
            pass

time.sleep(2)

# 启动新进程
print("Starting Flask...")
os.chdir('/home/liangxinwei/workspace/mouse_platform')
subprocess.run(['/home/liangxinwei/workspace/venv/bin/python', 'app.py'])
