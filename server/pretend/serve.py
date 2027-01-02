"""What systemd does on a real server: starts a program for each question that comes through a socket file.

    python3 serve.py /run/kaira/hands.sock python3 /usr/local/lib/kaira/hands.py
"""

import os
import socket
import subprocess
import sys

path, *program = sys.argv[1:]
if os.path.exists(path):
    os.unlink(path)
os.makedirs(os.path.dirname(path), exist_ok=True)
server = socket.socket(socket.AF_UNIX)
server.bind(path)
os.chmod(path, 0o666)
server.listen(8)
running = []
while True:
    one, _ = server.accept()
    running = [p for p in running if p.poll() is None]
    running.append(subprocess.Popen(program, stdin=one, stdout=one))
    one.close()
