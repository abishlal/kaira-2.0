"""Sets the pretend server up, once: a registry with several versions of each app, Portainer, and the apps as its stacks."""

import json
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = "localhost:5000/you"
VERSIONS = {"site": ["1.0.0", "1.1.0", "1.2.0", "2.0.0", "1.3.0:exit", "1.4.0:error"],
            "vault": ["2.5.1", "2.5.2", "2.6.0", "2.6.1:exit", "2.6.2:unhealthy"],
            "photos": ["v1.3.3", "v1.3.4", "v1.4.0", "v1.4.1:exit", "v1.4.2:later", "v1.5.0"],
            "tunnel": ["2024.3.1", "2024.4.0", "2024.4.1:exit"], "game": ["latest"]}
STACKS = {
    "portfolio": ("""name: Portfolio
services:
    portfolio:
        container_name: portfolio
        restart: always
        ports:
            - "8080:8000"
        image: localhost:5000/you/site:1.0.0
""", {}),
    "second": ("""services:
  site:
    container_name: portfolio_test
    image: localhost:5000/you/site:1.0.0
    restart: always
    environment: {SLOW: 55}
    ports: ["8084:8000"]
""", {}),
    "passwords": ("""version: '3'
services:
  passwords:
    container_name: passwords
    image: "localhost:5000/you/vault:2.5.1"   # the version
    restart: always
    volumes:
      - '/srv/apps/passwords/data/:/data/'
    ports:
      - 8081:8000
    environment:
      - KIND=vault
      - ADMIN_TOKEN=${ADMIN_TOKEN}
""", {"ADMIN_TOKEN": "made-up $ value"}),
    "imagio": ("""name: imagio
services:
  imagio-server:
    container_name: imagio_server
    image: localhost:5000/you/photos:${IMAGIO_VERSION:-v1.3.3}
    env_file:
      - stack.env
    environment: {KIND: photos}
    ports:
      - 8083:8000
    depends_on:
      - database
    restart: always
  imagio-machine-learning:
    container_name: imagio_machine_learning
    image: localhost:5000/you/photos:${IMAGIO_VERSION:-v1.3.3}
    environment: {KIND: worker}
    restart: always
  database:
    container_name: imagio_postgres
    image: postgres:18-alpine
    env_file: [stack.env]
    environment:
      POSTGRES_PASSWORD: ${DB_PASSWORD}
      POSTGRES_USER: photos
    volumes:
      - ${UPLOAD_LOCATION}/db:/var/lib/postgresql
    shm_size: 128mb
    restart: always
""", {"DB_PASSWORD": "made-up", "UPLOAD_LOCATION": "/srv/apps/imagio"}),
    "tunnel": ("""name: Tunnel
services:
    tunnel:
        container_name: Tunnel
        restart: always
        image: localhost:5000/you/tunnel:2024.3.1
        environment: {KIND: tunnel}
        command: python
            /app.py
""", {}),
    "game": ("""services:
  client:
    image: localhost:5000/you/game:latest
    ports:
      - "8082:8000"
    restart: always
""", {})}


def run(*words, **more) -> str:
    return subprocess.run(words, check=True, capture_output=True, text=True, **more).stdout


def call(method: str, path: str, sent=None, key: str = "", form: bytes = b"") -> dict:
    kind = "multipart/form-data; boundary=x" if form else "application/json"
    r = urllib.request.Request("http://127.0.0.1:9000" + path, method=method, data=form or (json.dumps(sent).encode() if sent else None),
                               headers={"Content-Type": kind, **({"Authorization": f"Bearer {key}"} if key else {})})
    try:
        return json.loads(urllib.request.urlopen(r, timeout=300).read() or b"{}")
    except urllib.error.HTTPError as e:
        sys.exit(f"Portainer: {method} {path}: {e.code} {e.read().decode()[:400]}")


def until(check, what: str, seconds: int = 90) -> None:
    for _ in range(seconds):
        try:
            if check():
                return
        except (OSError, subprocess.CalledProcessError):
            pass
        time.sleep(1)
    sys.exit(f"waited too long for {what}")


run("docker", "run", "-d", "--name", "registry", "--restart", "always", "-p", "127.0.0.1:5000:5000", "--memory", "100m", "registry:2")
until(lambda: urllib.request.urlopen("http://127.0.0.1:5000/v2/", timeout=2), "the registry")


def make(app: str, version: str) -> None:
    tag, _, broken = version.partition(":")
    run("docker", "build", "-q", "-t", f"{HERE}/{app}:{tag}", "--build-arg", f"VERSION={tag}", "--build-arg", f"BROKEN={broken}",
        "/pretend/app")
    run("docker", "push", "-q", f"{HERE}/{app}:{tag}")


make("site", "1.0.0")   # the first one fetches what the others share
with ThreadPoolExecutor(4) as many:
    list(many.map(lambda one: make(*one), [(app, v) for app, versions in VERSIONS.items() for v in versions]))
for app, versions in VERSIONS.items():   # only the first one is on the server, the others have to be downloaded
    if old := versions[1:]:
        run("docker", "rmi", *(f"{HERE}/{app}:{v.partition(chr(58))[0]}" for v in old))
print("the registry has", sum(map(len, VERSIONS.values())), "versions", flush=True)

password = secrets.token_urlsafe(24)   # for this pretend Portainer only
Path("/etc/kaira/admin").write_text(password)
run("docker", "run", "-d", "--name", "portainer", "--restart", "always", "-p", "127.0.0.1:9000:9000", "--memory", "300m",
    "-v", "/var/run/docker.sock:/var/run/docker.sock", "-v", "/srv/apps/portainer:/data", "-v", "/etc/kaira/admin:/admin:ro",
    "portainer/portainer-ce:2.33.1", "--admin-password-file", "/admin")
until(lambda: urllib.request.urlopen("http://127.0.0.1:9000/api/status", timeout=2), "Portainer")
token = call("POST", "/api/auth", {"Username": "admin", "Password": password})["jwt"]
if not (places := call("GET", "/api/endpoints", key=token)):
    form = "".join(f'--x\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in (("Name", "local"), ("EndpointCreationType", 1)))
    places = [call("POST", "/api/endpoints", key=token, form=(form + "--x--\r\n").encode())]
mine = call("GET", "/api/users/me", key=token)["Id"]
key = Path("/etc/kaira/portainer")
key.touch(mode=0o600)
key.write_text(call("POST", f"/api/users/{mine}/tokens", {"password": password, "description": "kaira"}, token)["rawAPIKey"])
for name, (text, values) in STACKS.items():
    call("POST", f"/api/stacks/create/standalone/string?endpointId={places[0]['Id']}", key=token, sent={
        "name": name, "stackFileContent": text, "env": [{"name": k, "value": v} for k, v in values.items()]})
print("Portainer runs", len(STACKS), "apps", flush=True)
