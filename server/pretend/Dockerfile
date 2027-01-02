# A pretend server for trying hands.py on this computer: its own Docker, a real Portainer, and small apps that are built like
# common ones. Nothing in it is real. See start.sh.
FROM docker:dind
RUN apk add --no-cache python3 bash procps
COPY hands.py /usr/local/lib/kaira/hands.py
COPY pretend/ /pretend/
RUN mkdir -p /etc/kaira /run/kaira && cp /pretend/apps.json /etc/kaira/apps.json
