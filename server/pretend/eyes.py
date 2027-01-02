"""Eyes for the pretend server: answers one word about it and changes nothing, in the form that desk/watch.py reads. On your own server,
write a script like this for what runs there. It gets one line on its input, such as "overview" or "logs photos".
"""

import json
import os
import subprocess
import sys
import time


def sh(*words: str) -> str:
    r = subprocess.run(words, capture_output=True, text=True, errors="replace", timeout=30)
    return (r.stdout + (r.stderr if words[1] == "logs" else "")).strip()


def containers() -> list[dict]:
    names = sh("docker", "ps", "-aq").split()
    return sorted(json.loads(sh("docker", "inspect", *names)) if names else [], key=lambda c: c["Name"])


def overview() -> str:
    memory = {k: int(v.split()[0]) / 2 ** 20 for k, v in (line.split(":") for line in open("/proc/meminfo"))}
    disk = os.statvfs("/")
    size, free = (disk.f_blocks * disk.f_frsize / 1e9, disk.f_bavail * disk.f_frsize / 1e9)
    apps = containers()
    lines = [f"server: pretend, running for {float(open('/proc/uptime').read().split()[0]) / 3600:.0f} hours, "
             f"load {' '.join(open('/proc/loadavg').read().split()[:3])} on {os.cpu_count()} processor threads",
             f"memory: {memory['MemTotal']:.1f} GB in all, {memory['MemAvailable']:.1f} GB free for use; swap used: "
             f"{memory['SwapTotal'] - memory['SwapFree']:.1f} of {memory['SwapTotal']:.1f} GB",
             "disks: place, size, used, free, how full", f"  /, {size:.1f}G, {size - free:.1f}G, {free:.1f}G, {100 - 100 * free / size:.0f}%",
             "warnings about the disks' health in the last week: none", "",
             f"## apps: {len(apps)} containers, {sum(c['State']['Running'] for c in apps)} of them running. Name, version, state, "
             "restarts by itself since it was made"]
    for c in apps:
        s = c["State"]
        health = f" ({s['Health']['Status']})" if s.get("Health") else ""
        since = (s["StartedAt"] if s["Running"] and not s["Restarting"] else s["FinishedAt"])[:16].replace("T", " ")
        lines.append(f"{c['Name'][1:]} | {c['Config']['Image']} | {s['Status']}{health}{why(c)}, since {since} UTC | {c['RestartCount']}")
    return "\n".join(lines)


def why(container: dict) -> str:
    """Why it's off. Docker starts an app again by itself after a crash, so one that should always run was told to stop."""
    s = container["State"]
    if s["Restarting"]:
        return f", it ended with code {s['ExitCode']} the last time"
    if s["Running"]:
        return ""
    if s["Error"]:
        return f", because it could not start: {json.dumps(s['Error'][:500].replace('|', '/'))}"
    if s["OOMKilled"]:
        return ", because it ran out of memory"
    if container["HostConfig"]["RestartPolicy"]["Name"] in ("always", "unless-stopped"):
        return ", because it was told to stop"
    return ", because it ended without an error" if s["ExitCode"] == 0 else f", because it crashed with code {s['ExitCode']}"


def usage() -> str:
    """What an app wrote is made up here: a server inside a container can't tell."""
    rows = sh("docker", "stats", "--no-stream", "--format", "{{.Name}} | {{.CPUPerc}} | {{.MemUsage}}").splitlines()
    wrote = {row.split(" | ")[0]: 12 * len(row.split(" | ")[0]) for row in rows}
    top = max(wrote, key=wrote.get, default="")
    return "\n".join(["container, processor (100% is one thread), memory, what it wrote to the disk since it started, and how much that is "
                      "per day",
                      *(f"{row} | {wrote[row.split(' | ')[0]] * 4} MB | {wrote[row.split(' | ')[0]]} MB a day" for row in rows),
                      *([f"most to the disk per day: {top}, {wrote[top]} MB"] if top else [])])


def logs(name: str) -> str:
    if name not in (names := [c["Name"][1:] for c in containers()]):
        return f"There is no container called '{name}'. There are: {' '.join(names)}"
    return f"the latest messages of {name}, times are UTC\n" + (sh("docker", "logs", "--tail", "40", "--timestamps", name) or "none")


def search(about: str) -> str:
    """The messages of the last hours that have this text in them: "photos 48 out of memory"."""
    name, hours, text = (about.split(" ", 2) + ["", ""])[:3]
    if name not in (names := [c["Name"][1:] for c in containers()]):
        return f"There is no container called '{name}'. There are: {' '.join(names)}"
    hours = int(hours) if hours.isdigit() else 24
    found = [line for line in sh("docker", "logs", "--since", f"{hours}h", "--timestamps", name).splitlines() if text.lower() in line.lower()]
    return "\n".join([f"the messages of {name} from the last {hours} hours" + (f' with "{text}" in them' if text else "") + ", the newest 60, times are UTC",
                      *([f"{len(found)} in all, the first one at {found[0][:10]} {found[0][11:16]} UTC", *found[-60:]] if found else ["none"])])


def setup(name: str) -> str:
    """What an app is made of. Of its settings only the names, because what they are can be a password."""
    if not (c := next((c for c in containers() if c["Name"][1:] == name), None)):
        return f"There is no container called '{name}'. There are: {' '.join(c['Name'][1:] for c in containers())}"
    return "\n".join([f"how {name} is set up", f"image: {c['Config']['Image']}", f"starts again by itself: {c['HostConfig']['RestartPolicy']['Name'] or 'no'}",
                      f"most memory that it may use: {c['HostConfig']['Memory'] or 'no limit'}", f"health check: {'yes' if c['Config'].get('Healthcheck') else 'none'}",
                      f"names of its settings: {' '.join(e.partition('=')[0] for e in c['Config'].get('Env') or [])}"])


def backup() -> str:
    at = time.strftime("%a %b %e 04:00:01 AM %Z %Y", time.localtime(time.time() - (86400 if time.localtime().tm_hour < 4 else 0)))
    end = at.replace("04:00:01", "04:10:40")
    return ("the last nightly backups (exit 0 is good, 3 means that some files could not be read):\n"
            f"=== Backup started: {at} ===\nBackup exit=0\n=== Backup finished: {end} ===\n\n"
            "## the last weekly check of the whole backup, and its copy to the second disk\nThe check and the copy were good.\n\n"
            "## is a backup running right now\nno")


def updates() -> str:
    return "waiting system updates: 3, of these for security: 0\nno restart is needed"


def security() -> str:
    ports = {p["HostPort"]: c["Name"][1:] for c in containers() for all in (c["NetworkSettings"]["Ports"] or {}).values() for p in all or []
             if p["HostIp"] in ("0.0.0.0", "")}
    return "\n".join(["the last 24 hours: 4 logins over SSH, 0 failed tries", "      4   publickey for you from 192.0.2.2", "",
                      "## ports of the server that other devices in the home network can reach", " ".join(sorted(ports, key=int)), "",
                      "## which app has which of them", *(f"{app}: {port}->8000/tcp" for port, app in sorted(ports.items()))])


def images() -> str:
    """The fingerprint tells whether the place where an image comes from has another one under the same name by now."""
    rows = []
    for c in containers():
        i = (json.loads(sh("docker", "image", "inspect", c["Image"]) or "[]") or [{}])[0]
        check = (c["Config"].get("Healthcheck") or {}).get("Test") or ["NONE"]
        rows.append(f"{c['Name'][1:]} | {c['Config']['Image']} | {','.join(i.get('RepoDigests') or []) or 'none'} | {i.get('Created', 'unknown')[:10]} | "
                    f"{c['Config'].get('User') or '-'} | {'no' if check[0] == 'NONE' else 'yes'}")
    return "\n".join(["container | image | fingerprint of the one that runs | made on | runs as | has a health check", *rows])


def logins() -> str:
    """Only how many. What a failed login looks like in the messages is different for each app."""
    rows = [(n, sh("docker", "logs", "--since", "24h", n).count("wrong password")) for n in (c["Name"][1:] for c in containers()) if n == "passwords"]
    return "\n".join(["failed logins of the last 24 hours, for each app that has its own", *(f"{n} | {many}" for n, many in rows)])


def space() -> str:
    return "what takes up the space\n\n## Docker's own part\n" + sh("docker", "system", "df", "--format", "{{.Type}}: {{.Size}}, of that not in use: {{.Reclaimable}}")


def starts() -> str:
    boot = time.time() - float(open("/proc/uptime").read().split()[0])
    at, off = (time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) for t in (boot, boot - 240))
    return (f"the server has been running since {at}\n\n"
            "## its latest starts, the newest first, and how it went off before each one\n"
            f"started {at}. Before that it went off at {off}, SUDDENLY: the power was cut, or it froze. The logs can't tell "
            "which")


word, _, name = sys.stdin.readline().strip().partition(" ")
known = {"overview": overview, "usage": usage, "logs": lambda: logs(name), "search": lambda: search(name),
         "setup": lambda: setup(name), "backup": backup, "updates": updates, "security": security, "starts": starts,
         "images": images, "logins": logins, "space": space}
print(known[word]() if word in known else f"I only know: {', '.join(known)}.")
