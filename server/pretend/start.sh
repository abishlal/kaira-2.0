# In Git Bash or on Linux: makes the pretend server, a container called "pretend-server". Needs about 1 GB of memory and 3 GB of disk.
# Its two socket files for the desk, eyes.sock and hands.sock, are in the volume "kaira-pretend". They end with it: after a stop,
# make it anew. Away with it: docker rm -fv pretend-server
# If Docker Desktop can't end it, one of its file bridges to Windows hangs. Then it goes after a restart of Docker.
set -eu; export MSYS_NO_PATHCONV=1; cd "$(dirname "$0")/.."
docker build -q -t pretend-server -f pretend/Dockerfile . >/dev/null
N=${PRETEND_NAME:-pretend-server}
docker run -d --privileged --name "$N" --hostname pretend --memory 1500m --memory-swap 1500m -e DOCKER_TLS_CERTDIR= -e TZ=Asia/Kolkata \
  -v "${PRETEND_VOLUME:-kaira-pretend}:/run/kaira" pretend-server >/dev/null
until docker exec "$N" docker info >/dev/null 2>&1; do sleep 1; done
docker save python:3.12-slim postgres:18-alpine registry:2 portainer/portainer-ce:2.33.1 | docker exec -i "$N" docker load -q
docker exec "$N" python3 /pretend/start.py
docker exec -d "$N" python3 /pretend/serve.py /run/kaira/hands.sock python3 /usr/local/lib/kaira/hands.py
docker exec -d "$N" python3 /pretend/serve.py /run/kaira/eyes.sock python3 /pretend/eyes.py
