"""Friday's watch: what counts as a warning, that each one comes once, and the weekly report."""

import asyncio
from datetime import datetime

import pytest

import bot
import core
import watch
from actions import Refused
from server import TooOld
from conftest import AGENTS, Clock
from sites import APP, FINE, GONE, ONLINE, TUNNEL, Off
from store import Store
from test_bot import chat
from watch import DAY, HOUR, SECOND_LOOK_S, Watch

FRIDAY = {"friday": core.load_agents(AGENTS)["friday"]}
MINUTE = 60


class Server:
    """A pretend server, whose answers look like those of the real script. It can be changed between two looks."""

    def __init__(self, clock):
        self.clock, self.asked, self.down = clock, [], set()
        self.free, self.disks = 6.0, {"/": 29, "/srv/data": 47}
        self.apps = {"photos": ["running (healthy)", 0], "notes": ["running", 2], "old_job": ["exited", 0]}
        self.failed, self.who, self.ports, self.owners = 1, ["me from 192.0.2.2"], [22, 8080, 45001], {8080: "photos"}
        self.good_backups, self.backup_runs = True, False
        self.heat, self.tries, self.versions = 62, {"passwords": 0}, {}
        self.used, self.left = {"/": 20.0}, {"/": 50.0}

    async def look(self, word, _params):
        self.asked.append(word)
        if word in self.down:
            raise Refused("The server can't be looked at right now.")
        return getattr(self, word)()

    def overview(self):
        return "\n".join([
            "server: box, running for 7 weeks, load 0.42 0.49 0.54 on 4 processor threads",
            f"memory: 11.6 GB in all, {self.free} GB free for use; swap used: 3.0 of 4.0 GB", f"hottest part: {self.heat} degrees Celsius",
            "disks: place, size, used, free, how full",
            *(f"  {p}, 73.0G, {self.used.get(p, 20.0)}G, {self.left.get(p, 50.0)}G, {n}%" for p, n in self.disks.items()),
            "warnings about the disks' health in the last week: none", "",
            "## apps: 3 containers, 2 of them running. Name, version, state, restarts by itself since it was made",
            *(f"{name} | example.org/{name}:{self.versions.get(name, 'v1')} | {state}, since 2026-11-06 15:55 | {count}"
              for name, (state, count) in self.apps.items())])

    def security(self):
        return "\n".join([
            f"the last 24 hours: 126 logins over SSH, {self.failed} failed tries",
            *(f"    113   publickey for {w}" for w in self.who),
            "", "## ports of the server that other devices in the home network can reach", " ".join(map(str, self.ports)),
            "", "## which app has which of them", *(f"{app}: 80/tcp, {port}->80/tcp" for port, app in self.owners.items())])

    def logins(self):
        if self.tries is None:   # a script from before this word
            raise TooOld("The script on the server is older than this desk.")
        return "\n".join(["failed logins of the last 24 hours, for each app that has its own", *(f"{app} | {n}" for app, n in self.tries.items())])

    def backup(self):
        lines = ["the last nightly backups (exit 0 is good, 3 means that some files could not be read):"]
        today = datetime.fromtimestamp(self.clock()).replace(hour=4, minute=0, second=1).timestamp()

        def written(at):
            return f"{datetime.fromtimestamp(at):%a %b %e %I:%M:%S %p IST %Y} ==="

        for night in range(3, -1, -1):
            if (at := today - night * DAY) < self.clock() and (night or self.good_backups):
                lines += [f"=== Backup started: {written(at)}", "[export] No changes",
                          "Backup exit=0 snapshot=42821d6a added=28.5MB files=126892",
                          f"=== Backup finished: {written(at + 80)}", "Shutdown command sent"]
        if not self.good_backups:
            lines += ["=== Backup started: today ===", "ABORT: the other computer did not wake up"]
        return "\n".join([*lines, "", "## is a backup running right now", "yes" if self.backup_runs else "no"])


class Web:
    """The user's websites, seen from outside. Without any, nothing is looked at."""

    def __init__(self):
        self.sites, self.online, self.asked = {}, True, 0

    async def look(self, _params):
        self.asked += 1
        if not self.sites:
            raise Off("no addresses")
        rows = [f"{name} | {'tunnel' if how == TUNNEL else name.lower()} | {how}" for name, how in self.sites.items()]
        return "\n".join(["the user's websites. all are fine", "name | its container | how it is", *rows, ONLINE + ("works" if self.online else "off, so nobody can tell")])


class Bench:
    """The watch, a pretend server and a clock that the test moves on."""

    def __init__(self, folder, at="2026-12-30 12:00"):
        self.folder, self.clock = folder, Clock()
        self.clock.now = datetime.fromisoformat(at).timestamp()
        self.server, self.web = Server(self.clock), Web()
        self.start()

    def start(self):
        """Like a restart: only what was saved is still there."""
        self.watch = Watch(self.server, sites=self.web)
        looks = dict.fromkeys(FRIDAY["friday"].looks, self.watch.week)
        self.desk = core.Desk(Store(self.folder / "desk.db"), [], looks, FRIDAY, self.clock)
        self.desk.store.set("telegram", "connected")
        self.watch.desk, self.desk.watch = self.desk, self.watch

    def go(self, seconds=0.0, report=False):
        """Everything that happens until then."""
        async def rounds():
            until = self.clock.now + seconds
            while True:
                wait = await self.watch.round()
                if report:
                    self.watch.report()
                if self.clock.now + wait > until:
                    break
                self.clock.now += max(wait, 5)
            self.clock.now = until
        asyncio.run(rounds())
        return self.told()

    def told(self):
        """What the user heard since the last time."""
        rows = self.desk.store.all("SELECT * FROM notices WHERE sent=0 ORDER BY id")
        for row in rows:
            self.desk.store.update("notices", row["id"], sent=1)
        return [r["text"] for r in rows]


@pytest.fixture
def b(tmp_path):
    bench = Bench(tmp_path)
    assert bench.go(2 * HOUR) == []   # how it is at the start is how it's meant to be
    return bench


def test_all_is_well_for_days_and_nothing_is_written(b):
    b.go(DAY)
    changes = b.desk.store._db.total_changes
    assert b.go(3 * DAY) == []
    assert b.desk.store._db.total_changes == changes
    assert b.server.asked.count("overview") <= 4.1 * 97 and b.server.asked.count("security") <= 4.1 * 25
    assert b.server.asked.count("backup") == 5   # at the start, and then once a day


def test_an_app_that_stops_is_told_once_and_again_when_it_runs(b):
    b.server.apps["photos"][0] = "exited"
    assert b.desk.overview()["troubles"] == []
    assert b.go(20 * MINUTE) == ["⚠️ Friday: photos isn't running any more."]
    assert b.go(5 * HOUR) == [] and b.desk.overview()["troubles"] == ["photos isn't running any more."]   # for Kaira's face
    b.server.apps["photos"][0] = "running (healthy)"
    assert b.go(50 * MINUTE) == []   # it has to last
    assert b.go(40 * MINUTE) == ["✅ Friday: photos runs fine again."]
    assert b.go(5 * HOUR) == [] and b.desk.overview()["troubles"] == []


@pytest.mark.parametrize("state, says", [("running (unhealthy)", "photos is running, but its own health check fails."),
                                         ("restarting", "photos keeps restarting."), ("exited (unhealthy)", "photos isn't running any more."),
                                         ("paused", "photos isn't running any more."),
                                         ("dead", "photos isn't running any more."), ("created", "photos isn't running any more.")])
def test_other_ways_in_which_an_app_can_be_in_trouble(b, state, says):
    b.server.apps["photos"][0] = state
    assert b.go(20 * MINUTE) == [f"⚠️ Friday: {says}"]


def test_a_restart_or_an_update_is_no_alarm(b):
    b.server.apps["photos"][0] = "running (starting)"
    assert b.go(HOUR) == []
    for state in ("exited", "restarting", "running (unhealthy)"):
        b.server.apps["photos"][0] = state
        assert any(b.go(MINUTE) or b.watch._doubt["overview"] for _ in range(16))   # it was seen
        b.server.apps["photos"][0] = "running (healthy)"   # but it's fine again before the second look
        assert b.go(SECOND_LOOK_S + 1) == []
    gone = b.server.apps.pop("photos")
    b.go(15 * MINUTE - 1)
    b.server.apps["photos"] = [gone[0], 0]   # made anew
    assert b.go(HOUR) == []


def test_an_app_that_falls_over_between_the_looks(b):
    async def crash():
        for _ in range(12):
            b.server.apps["notes"][1] += 3   # each time I look it runs, but it has restarted since
            b.clock.now += max(await b.watch.round(), 5)
    asyncio.run(crash())
    assert b.told() == ["⚠️ Friday: notes keeps restarting."]
    b.server.apps["notes"][1] += 1
    b.go(20 * MINUTE)
    assert b.go(2 * HOUR) == ["✅ Friday: notes runs fine again."]
    b.server.apps["notes"][1] += 1   # a single one is no alarm
    assert b.go(3 * HOUR) == []


def test_an_app_that_comes_and_goes_does_not_flood_the_user(b):
    said = []
    for _ in range(12):
        b.server.apps["photos"][0] = "exited"
        said += b.go(HOUR)
        b.server.apps["photos"][0] = "running (healthy)"
        said += b.go(2 * HOUR)
    assert len(said) == 3 and [s[0] for s in said] == ["⚠", "✅", "⚠"]
    assert b.go(DAY + HOUR) == ["✅ Friday: photos runs fine again."]


def test_an_app_that_is_gone_is_told_once_and_forgotten(b):
    del b.server.apps["photos"]
    assert b.go(20 * MINUTE) == ["⚠️ Friday: photos is gone. If you removed it yourself, that's fine."]
    assert b.go(DAY) == []
    b.server.apps["notes"][0] = "exited"
    assert len(b.go(HOUR)) == 1
    del b.server.apps["notes"]   # it was told already that something is wrong with it
    assert b.go(DAY) == [] and "app:notes" not in b.watch._state()["open"]


def test_programs_that_only_do_one_job_do_not_count(b):
    b.server.apps["funny_name"] = ["running", 0]
    b.go(HOUR)
    b.server.apps["funny_name"][0] = "exited"
    assert b.go(DAY) == []
    b.server.apps["other_name"] = ["running", 0]
    b.go(HOUR)
    del b.server.apps["other_name"], b.server.apps["old_job"]
    assert b.go(DAY) == []
    b.server.apps["shop"] = ["running", 0]
    b.go(DAY + HOUR)   # but this one stayed
    b.server.apps["shop"][0] = "exited"
    assert b.go(HOUR) == ["⚠️ Friday: shop isn't running any more."]


def test_a_disk_that_fills_up_is_told_at_each_step(b):
    said = []
    for full in (85, 90, 91, 92, 91, 94, 96, 93, 96, 99, 90, 89):
        b.server.disks["/srv/data"] = full
        said += b.go(HOUR)
    assert said == [f"⚠️ Friday: The disk /srv/data is {n} percent full." for n in (91, 96, 99)]
    b.server.disks["/srv/data"] = 88
    assert b.go(HOUR) == ["✅ Friday: The disk /srv/data has space again."]
    del b.server.disks["/srv/data"]
    assert b.go(HOUR) == ["⚠️ Friday: The disk /srv/data is gone. It's no longer connected or can't be read."]


def test_too_little_memory(b):
    said = []
    for free in (0.6, 0.4, 0.6, 0.4, 0.9, 1.0):
        b.server.free = free
        said += b.go(HOUR)
    assert said == ["⚠️ Friday: Only 0.4 gigabytes of memory are free.", "✅ Friday: There's enough free memory again."]


def test_a_login_from_a_new_place_and_a_new_port(b):
    b.server.who.append("me from 198.51.100.7")
    b.server.ports += [8081, 9999, 50123]   # the last one was given out by chance
    b.server.owners[8081] = "shop"
    said, = b.go(2 * HOUR)
    assert said == ("⚠️ Friday sees 3 problems on your server:\n"
                    "• Somebody logged in to your server over SSH as me from 198.51.100.7. That's the first time from there. If it "
                    "wasn't you, somebody else can get in.\n"
                    "• Port 8081 is new. Every device in your home network can reach it, and it leads to shop.\n"
                    "• Port 9999 is new. Every device in your home network can reach it.")
    b.server.who.pop()
    b.go(DAY)
    b.server.who.append("me from 198.51.100.7")
    assert b.go(DAY) == []


def test_many_failed_logins(b):
    said = []
    for failed in (19, 25, 80, 15, 300, 6, 5):
        b.server.failed = failed
        said += b.go(2 * HOUR)
    assert said == ["⚠️ Friday: 25 tries to log in to your server over SSH failed within a day.",
                    "⚠️ Friday: 300 tries to log in to your server over SSH failed within a day.",
                    "✅ Friday: The failed logins over SSH have stopped."]


def test_a_night_without_a_good_backup(b):
    b.server.good_backups = False
    assert b.go(12 * HOUR) == []   # it's still the night, and the last one was fine
    b.server.backup_runs = True
    assert b.go(7 * HOUR) == []    # 9 o'clock, but it still runs
    b.server.backup_runs = False
    assert b.go(HOUR) == ["⚠️ Friday: There's no good backup from last night. "
                          "The last good one is from Wednesday, 30 December, 04:01."]
    b.server.good_backups = True
    assert b.go(DAY) == ["✅ Friday: The nightly backup works again."]


@pytest.mark.parametrize("lines, good", [
    ("=== Backup started: x ===\nBackup exit=3 snapshot=1\n=== Backup finished: Wed Dec 30 04:01:02 AM IST 2026 ===", True),
    ("=== Backup started: x ===\nBackup exit=1 snapshot=?\n=== Backup finished: Wed Dec 30 04:01:02 AM IST 2026 ===", False),
    ("=== Backup started: x ===\nBackup exit=0 snapshot=1\n=== Backup finished: Sat Dec  5 04:01:02 AM IST 2026 ===", False),
    ("nothing in the log", False)])
def test_what_counts_as_a_good_backup(lines, good):
    now = datetime(2026, 12, 30, 8).timestamp()
    assert (watch.judge_backup(f"the last ones:\n{lines}\n\n## more\nBackup exit=0", {}, {}, now) == []) == good


@pytest.mark.parametrize("trouble", ["down", "strange"])
def test_a_server_that_cannot_be_looked_at(b, monkeypatch, trouble):
    if trouble == "down":
        b.server.down = {"overview", "security"}
    else:
        monkeypatch.setattr(b.server, "overview", lambda: "a new format")
    assert b.go(50 * MINUTE) == []
    assert b.go(HOUR) == ["⚠️ Friday: I can't look at your server any more, so I can't warn you if something goes wrong there."]
    assert b.go(5 * HOUR) == []
    monkeypatch.undo()
    b.server.down = set()
    assert b.go(HOUR) == ["✅ Friday: I can see your server again."]


def test_a_restart_of_the_desk_repeats_and_forgets_nothing(b):
    b.server.apps["photos"][0] = "exited"
    assert len(b.go(20 * MINUTE)) == 1
    b.start()
    assert b.go(HOUR) == []
    b.server.apps["photos"][0] = "running"
    b.server.ports.append(8081)
    b.start()
    assert sorted(t[0] for t in b.go(3 * HOUR)) == ["⚠", "✅"]


def test_a_power_cut_while_saving_loses_no_warning(b, monkeypatch):
    b.server.apps["photos"][0] = "exited"
    with monkeypatch.context() as m:
        m.setattr(Store, "set", lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            b.go(HOUR)
    b.start()
    assert b.go(HOUR) == ["⚠️ Friday: photos isn't running any more."]


# ---------- the apps' own logins, the heat, and the websites ----------
def test_a_hot_server_is_told_at_each_step(b):
    said = []
    for heat in (80, 85, 88, 91, 84, 79, 97, 78, 86, 70):
        b.server.heat = heat
        said += b.go(HOUR)
    hot = "⚠️ Friday: Your server is {} degrees hot. Please check that its fan runs and that nothing covers it."
    assert said == [hot.format(88), hot.format(97), "✅ Friday: Your server has cooled down.", hot.format(86)]


def test_a_server_without_a_thermometer_is_fine(b, monkeypatch):
    text = b.server.overview()
    monkeypatch.setattr(b.server, "overview", lambda: text.replace("hottest part: 62 degrees Celsius", "hottest part: unknown"))
    assert b.go(DAY) == []


def test_many_failed_logins_to_an_app(b):
    said = []
    for tries in (9, 25, 60, 4, 150, 3, 0):
        b.server.tries = {"passwords": tries, "photos": 2}
        said += b.go(DAY)
    guess = "⚠️ Friday: {} tries to log in to passwords failed within a day. If that wasn't you, somebody is guessing the password."
    assert said == [guess.format(25), guess.format(150), "✅ Friday: The failed logins to passwords have stopped."]
    assert b.server.asked.count("logins") <= 10   # once a day, and a second look at something new


def test_an_app_whose_logins_nobody_can_tell(b):
    b.server.tries = {"passwords": "unknown"}
    assert b.go(3 * DAY) == []


def test_a_script_that_does_not_know_logins_yet_is_no_alarm(b):
    b.server.tries = None
    b.start()
    before = b.server.asked.count("logins")
    assert b.go(3 * DAY) == [] and b.server.asked.count("logins") - before <= 13
    b.server.tries = {"passwords": 50}
    assert len(b.go(DAY)) == 1


@pytest.fixture
def w(b):
    """The same with three websites."""
    b.web.sites = dict.fromkeys(["Photos", "Notes", "Shop"], FINE)
    b.start()
    assert b.go(HOUR) == []
    return b


def test_websites_that_work_cost_little_and_say_nothing(w):
    asked, w.web.asked = w.web.asked, 0
    changes = w.desk.store._db.total_changes
    assert asked and w.go(DAY) == [] and w.web.asked <= 97 and w.desk.store._db.total_changes == changes


@pytest.mark.parametrize("how, why", [
    (APP, "The tunnel works, but the app behind it doesn't answer."), (GONE[0], "Its name can't be found on the internet."),
    (GONE[1], "Its certificate isn't valid, so browsers warn of it."), (GONE[2], "It gives no answer, although your internet works."),
    (TUNNEL, "Cloudflare has no connection to your server, so the tunnel is off. At home it can still work."),
    ("the app answers with an error (500)", "The app answers with an error (500).")])
def test_a_website_that_cannot_be_reached_is_told_once_and_soon(w, how, why):
    w.web.sites["Photos"] = how
    assert w.go(20 * MINUTE) == [f"⚠️ Friday: Photos can't be reached from outside. {why}"]
    assert w.go(5 * HOUR) == []
    w.start()
    assert w.go(5 * HOUR) == []   # a restart of the desk repeats nothing
    w.web.sites["Photos"] = FINE
    assert w.go(20 * MINUTE) == ["✅ Friday: Photos can be reached from outside again."]


def test_a_short_break_of_a_website_is_no_news(w):
    w.web.sites["Photos"] = APP
    asked = w.web.asked
    while w.web.asked == asked:
        assert w.go(MINUTE) == []
    w.web.sites["Photos"] = FINE
    assert w.go(5 * HOUR) == []


@pytest.mark.parametrize("app_first", [True, False])
def test_an_app_that_stops_is_told_and_not_its_website_too(w, app_first):
    for _ in range(3):   # whichever of the two is looked at first
        w.go(7 * MINUTE)
        if app_first:
            w.server.apps["photos"][0] = "exited"
            w.web.sites["Photos"] = APP
        else:
            w.web.sites["Photos"] = APP
            w.server.apps["photos"][0] = "exited"
        assert w.go(30 * MINUTE) == ["⚠️ Friday: photos isn't running any more."]
        assert w.go(3 * HOUR) == []
        w.server.apps["photos"][0], w.web.sites["Photos"] = "running (healthy)", FINE
        assert w.go(3 * HOUR) == ["✅ Friday: photos runs fine again."]
        w.go(DAY)


def test_the_tunnel_is_off_and_there_is_one_message_for_all(w):
    w.web.sites = dict.fromkeys(w.web.sites, TUNNEL)
    assert w.go(20 * MINUTE) == ["⚠️ Friday: None of your websites can be reached from outside. Cloudflare has no connection to your server, so the "
                                 "tunnel is off. At home it can still work."]
    assert w.go(5 * HOUR) == []
    w.web.sites = dict.fromkeys(w.web.sites, FINE)
    assert w.go(20 * MINUTE) == ["✅ Friday: Your websites can be reached from outside again."]
    assert w.go(DAY) == []


def test_the_tunnels_container_stopped_and_that_is_the_message(w):
    w.server.apps["tunnel"] = ["running", 0]
    w.go(2 * DAY)
    w.server.apps["tunnel"][0], w.web.sites = "exited", dict.fromkeys(w.web.sites, TUNNEL)
    assert w.go(30 * MINUTE) == ["⚠️ Friday: tunnel isn't running any more."]
    assert w.go(3 * HOUR) == []


def test_all_websites_fail_for_reasons_of_their_own(w):
    w.web.sites = {"Photos": APP, "Notes": APP, "Shop": GONE[1]}
    said, = w.go(20 * MINUTE)
    assert said.startswith("⚠️ Friday sees 3 problems on your server:") and said.count("can't be reached from outside") == 3


def test_cloudflare_itself_is_down(w):
    w.web.sites = dict.fromkeys(w.web.sites, GONE[2])
    assert w.go(20 * MINUTE) == ["⚠️ Friday: None of your websites can be reached from outside. Your internet works, so it's probably Cloudflare itself."]


def test_the_internet_at_home_is_off_and_is_told_when_it_is_back(w):
    w.web.online, w.web.sites = False, dict.fromkeys(w.web.sites, GONE[2])
    assert w.go(2 * HOUR) == [] and w.desk.overview()["troubles"] == []
    w.start()
    assert w.go(HOUR) == []
    w.web.online, w.web.sites = True, dict.fromkeys(w.web.sites, FINE)
    said, = w.go(20 * MINUTE)
    assert said.startswith("✅ Friday: Your internet at home works again. It was off from about Wednesday, 30 December, 15:")
    assert said.endswith("to 18:03.") or " to 18:0" in said
    assert w.go(DAY) == []


def test_a_short_break_of_the_internet_is_no_news(w):
    w.web.online, w.web.sites = False, dict.fromkeys(w.web.sites, GONE[2])
    while "offline" not in w.watch._state():
        assert w.go(MINUTE) == []
    w.web.online, w.web.sites = True, dict.fromkeys(w.web.sites, FINE)
    assert w.go(DAY) == []


def test_a_list_that_cannot_be_read_is_no_alarm(w, monkeypatch):
    async def fails(_params):
        raise Refused("The server can't be reached right now.")
    monkeypatch.setattr(w.web, "look", fails)
    assert w.go(DAY) == []


# ---------- the weekly report ----------
def sunday(bench):
    """From Wednesday to the first Sunday, 9:20."""
    bench.go(datetime(2027, 1, 3, 9, 20).timestamp() - bench.clock.now, report=True)
    return bench.desk.next_job("friday")


def test_the_report_comes_on_sunday_morning_and_only_once(b):
    b.go(datetime(2027, 1, 3, 8, 59).timestamp() - b.clock.now, report=True)
    assert not b.desk.overview()["jobs"]
    job = sunday(b)
    assert job["text"] == watch.REPORT and b.desk.next_job("friday") is None
    b.desk.finish((job["id"], job["turn"]), "All is well.")
    row = b.desk.store.one("SELECT * FROM jobs WHERE id=?", job["id"])
    assert row["owed"] == 1 and row["told"] == "telegram"   # it goes out as it is, and Kaira doesn't repeat it
    b.start()
    b.go(6 * DAY + 23 * HOUR, report=True)
    assert len(b.desk.overview()["jobs"]) == 1
    b.go(2 * HOUR, report=True)
    assert len(b.desk.overview()["jobs"]) == 2


def test_the_report_reaches_the_user_word_for_word_and_only_once(b, monkeypatch):
    async def go():
        async with chat(b, monkeypatch) as t:
            job = b.desk.add_job("weekly-1", watch.REPORT, "friday", own=True)["id"]
            turn = b.desk.next_job("friday")["turn"]
            b.desk.kaira_seen = b.clock.now
            b.desk.finish((job, turn), "All is well.\n\nNobody new logged in.")
            said = await t.until_text("All is well.")
            assert said.splitlines()[0] == "📋 Friday's weekly report:" and said.endswith("Nobody new logged in.")
            b.clock.now += bot.TELL_AFTER_S
            await asyncio.sleep(1.2)
            assert t.sent == 1
    asyncio.run(go())


def test_a_report_that_fails_is_tried_again_and_then_given_up(b):
    job = sunday(b)
    for tries in range(1, 4):
        assert len(b.desk.overview()["jobs"]) == tries
        b.desk.finish((job["id"], job["turn"]), "I couldn't finish this.", failed=True)
        assert b.desk.store.one("SELECT * FROM jobs WHERE id=?", job["id"])["owed"] == 0
        assert b.go(40 * MINUTE, report=True) == ([] if tries < 3 else [
            "Friday couldn't write its weekly report about your server. The warnings work anyway. "
            "Ask me for it later if you want it."])
        b.go(40 * MINUTE, report=True)
        job = b.desk.next_job("friday")
    assert job is None and b.go(DAY, report=True) == []


def test_no_report_while_all_agents_are_stopped_or_telegram_is_off(b):
    b.desk.stop_all()
    assert sunday(b) is None
    b.desk.go()
    b.desk.store.set("telegram", "can't be reached")
    b.go(HOUR, report=True)
    assert not b.desk.overview()["jobs"]
    b.desk.store.set("telegram", "connected")
    b.go(HOUR, report=True)
    assert len(b.desk.overview()["jobs"]) == 1


def test_a_server_that_was_off_for_long_sends_no_old_report(b):
    b.clock.now = datetime(2027, 1, 5, 12).timestamp()
    b.go(HOUR, report=True)
    b.clock.now = datetime(2027, 1, 13, 12).timestamp()
    b.go(HOUR, report=True)
    assert not b.desk.overview()["jobs"]


def test_what_friday_sees_of_the_week(b):
    def week():
        return asyncio.run(b.watch.week({}))
    assert "nothing, no problem came up" in week() and "how full the disks were then: / 29%, /srv/data 47%" in week()
    b.server.apps["photos"][0] = "exited"
    b.server.disks["/"] = 60
    b.go(20 * MINUTE)
    assert week().count("photos isn't running any more.") == 2   # when it was told, and that it's still so
    b.server.apps["photos"][0] = "running"
    b.go(3 * HOUR)
    assert "fine again: photos runs fine again." in week() and "still there now:\n  none" in week()
    job = sunday(b)
    b.desk.finish((job["id"], job["turn"]), "One app had stopped.")
    b.go(20 * MINUTE, report=True)
    assert "since Sunday, 03 January, 09:" in week() and "photos" not in week() and "/ 60%" in week()


def test_the_report_knows_what_is_different_and_how_fast_the_disks_fill_up(b):
    def week():
        return asyncio.run(b.watch.week({}))
    assert "  no app is new or gone, and no version changed" in week() and "a week" not in week()
    b.server.apps["shop"], b.server.versions["photos"] = ["running", 0], "v2"
    del b.server.apps["old_job"]
    b.server.used["/"], b.server.left["/"] = 24.0, 46.0
    b.go(3 * DAY)
    text = week()
    for line in ("  new: shop, which runs example.org/shop:v1", "  gone: old_job",
                 "  photos has another version: example.org/photos:v1 before, example.org/photos:v2 now"):
        assert line in text.splitlines()
    assert "GB a week" not in text   # after three days nobody can tell
    job = sunday(b)
    b.go(DAY + 12 * HOUR)
    grows = [line for line in week().splitlines() if line.startswith("the disk /")]
    assert "/srv/data hardly grows" in grows[1] and grows[0].startswith("the disk / grows by about 5.") and "it's full in about 9 weeks" in grows[0], grows
    b.desk.finish((job["id"], job["turn"]), "Fine.")
    b.go(HOUR, report=True)
    assert "no app is new or gone" in week() and "grows by about" in week()   # the first is since the report, the second over all the weeks
    b.server.used["/"] = 20.0
    b.go(HOUR)
    assert "the disk / hardly grows" in week()
    b.start()
    assert "nobody can tell yet" in week()   # before the first look


@pytest.mark.parametrize("weeks, says", [(0.3, "a week"), (2, "2 weeks"), (11, "11 weeks"), (26, "6 months"), (300, "more than two years")])
def test_how_long_until_a_disk_is_full(weeks, says):
    assert watch._long(weeks) == says


def test_sizes_in_all_units():
    lines = "  /, 73.0G, 20.5G, 50.0G, 29%\n  /srv/data, 2T, 1.5T, 500.0M, 47%\nx, 1G, 1G, 1G, 1%"
    assert watch.read_space(lines) == {"/": [20.5, 50.0], "/srv/data": [1500.0, 0.5]}


def test_the_times_of_day(monkeypatch):
    def at(text):
        return datetime.fromisoformat(text).timestamp()
    assert watch._next_morning(at("2026-12-31 07:59")) == at("2026-12-31 08:00")
    assert watch._next_morning(at("2026-12-31 08:00")) == at("2027-01-01 08:00")
    for now, due in (("2027-01-03 08:59", "2026-12-27 09:00"), ("2027-01-03 09:00", "2027-01-03 09:00"),
                     ("2027-01-04 00:10", "2027-01-03 09:00")):
        assert watch.last_due(at(now), watch.REPORT_DAY, watch.REPORT_HOUR) == datetime.fromisoformat(due)
