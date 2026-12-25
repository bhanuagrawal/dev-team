"""`devteam graph new`: one sentence to an app, with nothing outside this folder touched."""
import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

try:
    import langgraph  # noqa: F401
    from team import graph, newapp
    HAVE = True
except ImportError:
    HAVE = False

BRIEF = {"name": "Seed Log", "folder": "SeedLog", "package": "agrawal.bhanu.seedlog",
         "pitch": "Know what you planted and when.", "vision": "Every garden remembered.",
         "job": "write down a sowing", "terms": ["garden planner", "seed tracker"],
         "server": False, "server_why": "a garden diary lives on the phone"}
MARKET = [{"package": f"com.rival{i}.garden", "title": f"Rival {i}", "installs": "1M+",
           "earning": True} for i in range(6)]
ANSWER = "It is a gardener with muddy hands who wants to remember a sowing. "
FLOWS = {"flows": [{"id": "core-sow", "core": True, "fresh": True, "surface": "Log",
                    "goal": "write down a sowing and find it again in the list",
                    "expect": [{"kind": "text", "all": ["Sown today"]}]}]}


def write(root: Path, files: dict) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)


def draft(root: Path) -> None:
    heads = ("Who uses it", "The job", "Who pays", "Why switch", "When we stop")
    write(root, {
        "docs/CONCEPT.md": "".join(f"## {h}\n\n{ANSWER}\n\n" for h in heads)
        + "## Platforms\n- android: shipping — in the garden\n",
        "PRODUCT.md": "".join(f"- **P{i}** — Rule number {i} stays true.\n" for i in range(1, 4)),
        "docs/ux-flows.json": json.dumps(FLOWS),
        "docs/PRD.md": " ".join(m["package"] for m in MARKET) + " feature" * 250})


def scaffold(app: Path) -> None:
    core = "composeApp/src/commonMain/kotlin/agrawal/bhanu/seedlog/core/store/"
    write(app, {
        "composeApp/build.gradle.kts": 'applicationId = "agrawal.bhanu.seedlog"\n'
                                       'versionName = "1.0.0"\nkeystore.properties',
        core + "StateStore.kt": "x", core + "StoreViewModel.kt": "x", "gradlew": "x",
        "AGENTS.md": "x", "docs/privacy.html": "x", "distribution/whatsnew/whatsnew-en-US": "x",
        ".gitignore": "keystore.properties\nconfig/\n.pipeline/\nlocal.properties\n"})


@unittest.skipUnless(HAVE, "langgraph not installed (.venv/bin/python runs this)")
class NewApp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home, self.app = self.root / "new", self.root / "apps/SeedLog"
        self.home.mkdir()
        self.log, self.prompts, self.ideas, self.judges = [], [], [], []
        self.briefs, self.market, self.taken = [BRIEF], [MARKET], []
        self.lazy: set = set()
        self.services, self.jobs, self.poor = True, {}, False
        self.build = ["success"]
        self.verdicts = [{"answer": "yes", "why": "fits the words"}]

    def ops(self):
        t = self

        class Fake(graph.Ops):
            def do(self, name, *args, backend="", limit=0):
                t.log.append(name)
                t.jobs[name] = (self.project, args)
                if name == "known":
                    write(t.app, {".pipeline/profile.json": json.dumps({"repo_slug": "me/SeedLog"})})
                    return ["competitor features were not read: quota"] if t.poor else []

            def retired(self):
                return False

            def probe(self):
                return {"claude-sub": "", "agy-sub": ""}

            def ask(self, backend, prompt, role="evaluator"):
                if "about to be created" in prompt:
                    t.judges.append(backend)
                    return json.dumps(t.verdicts.pop(0) if len(t.verdicts) > 1 else t.verdicts[0])
                t.ideas.append(prompt)
                return json.dumps(t.briefs.pop(0) if len(t.briefs) > 1 else t.briefs[0])

            def market(self, terms, own):
                return t.market.pop(0) if len(t.market) > 1 else t.market[0]

            def taken(self, b):
                return t.taken.pop(0) if t.taken else []

            def path_for(self, folder):
                return t.app

            def session(self, backend, cwd, name, prompt, result, minutes, spec="", resume=""):
                t.log.append(name)
                t.prompts.append((name, prompt))
                if name in t.lazy:
                    return
                if name == "concept":
                    draft(cwd)
                elif name == "scaffold":
                    scaffold(cwd)
                elif name == "designs":
                    write(cwd, {"docs/stitch/screens/log/index.html": "x",
                                "docs/stitch/screens/log/screen.png": "x"})
                elif name == "backend":
                    p = cwd / ".pipeline/profile.json"
                    p.write_text(json.dumps({**json.loads(p.read_text()),
                                             "backend": {"url": "https://api.example.test"}}))

            def compiles(self, app):
                return ""

            def save(self, app, message, push=False):
                t.log.append("push" if push else "commit")

            def create_repo(self, app):
                t.log.append("create repo")
                return "me/SeedLog"

            def sign(self, app, slug):
                t.log.append("secrets")

            def alive(self, url):
                return url.startswith("https://")

            def connections(self, app):
                ok = t.services and "services" in t.log
                return [{"key": k, "name": k, "ok": ok, "who": "browser", "how": "make it"}
                        for k in ("firebase", "ga4", "events", "crashes")] + [
                    {"key": "play_app", "name": "app exists on Google Play", "ok": False,
                     "who": "browser", "how": "create it"}]

            def fix_connections(self, app):
                return []

            def first_build(self, app):
                t.log.append("tag")
                return t.build.pop(0) if len(t.build) > 1 else t.build[0]
        return Fake

    def go(self, **kw):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = graph.run(self.home, ops_factory=self.ops(), **{"stop_before": "preflight", **kw})
        self.out = out.getvalue()
        return rc

    def state(self):
        """What the run knows, read from the app's own folder."""
        from langgraph.checkpoint.sqlite import SqliteSaver
        home = self.app / ".pipeline/graph"
        run = json.loads((home / "current.json").read_text())["run_id"]
        with SqliteSaver.from_conn_string(str(home / "checkpoints.sqlite")) as db:
            return graph.inside(graph.build(self.ops()(self.app, run), db), graph._cfg(run))[0]

    CHANGE = {"answer": "change", "why": "the name is too close to Seedling"}

    def test_one_sentence_becomes_a_connected_app(self):
        self.assertEqual(self.go(idea="a garden diary", coder="claude-sub", unattended=True), 0)
        self.assertEqual(self.judges, ["agy-sub"])      # not the AI that wrote the brief
        log = self.log
        self.assertLess(log.index("designs"), log.index("tag"))
        self.assertLess(log.index("create repo"), log.index("secrets"))
        self.assertLess(log.index("secrets"), log.index("push"))
        self.assertLess(log.index("push"), log.index("tag"))
        self.assertLess(log.index("secrets"), log.index("back_up_key"))
        self.assertLess(log.index("back_up_key"), log.index("write_ci"))
        self.assertLess(log.index("write_ci"), log.index("push"))
        self.assertEqual({p for p, _ in self.jobs.values()}, {self.app})  # never on the holding folder
        self.assertNotIn("backend", log)
        self.assertIn("created as Seed Log, agrawal.bhanu.seedlog", self.out)
        self.assertFalse(self.jobs["known"][1][0]["passion"])

    def test_the_same_run_goes_on_inside_the_new_app(self):
        self.poor = True
        self.assertEqual(self.go(idea="a garden diary", unattended=True), 0)
        self.assertFalse(graph.is_open(self.home))      # free for the next idea
        self.assertTrue(graph.is_open(self.app))
        said = graph.status(self.app)
        self.assertIn("next step: preflight", said)
        for step in ("idea", "ready", "start"):
            self.assertRegex(said, rf"\n  {step} ")
        run = json.loads((self.app / ".pipeline/graph/current.json").read_text())["run_id"]
        self.assertIn("▶ idea", (self.app / f".pipeline/graph/{run}/run.log").read_text())
        s = self.state()
        self.assertTrue(any("Google Play" in x for x in s["left"]))
        self.assertIn("competitor features were not read: quota", s["left"])
        self.assertEqual((s["tries"], s["feedback"]), ({}, []))

    def test_a_run_that_died_before_moving_in_moves_in_next_time(self):
        from unittest import mock
        with mock.patch.object(graph, "move_in", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.go(idea="a garden diary", unattended=True)
        self.assertEqual(self.go(), 0)
        self.assertTrue(graph.is_open(self.app))
        self.assertEqual(self.log.count("tag"), 1)

    def test_the_orchestrator_is_asked_once_before_anything_exists(self):
        self.assertEqual(self.go(idea="a garden diary"), 3)
        self.assertIn("agrawal.bhanu.seedlog (can never change", self.out)
        self.assertFalse(self.app.exists())
        self.briefs = [{**BRIEF, "name": "Sown"}]
        self.assertEqual(self.go(answer="call it Sown"), 3)
        self.assertIn("call it Sown", self.ideas[-1])
        self.assertEqual(self.go(answer="yes"), 0)
        self.assertEqual(self.judges, [])               # somebody drives: no stand-in
        self.assertIn("created as Sown", self.out)

    def test_stop_makes_nothing(self):
        self.go(idea="a garden diary")
        self.assertEqual(self.go(answer="stop"), 4)
        self.assertFalse(self.app.exists())

    def test_with_nobody_driving_a_stand_in_decides_and_gives_up_in_time(self):
        self.verdicts = [self.CHANGE, {"answer": "yes", "why": "ok"}]
        self.assertEqual(self.go(idea="a garden diary", unattended=True), 0)
        self.assertIn("too close to Seedling", self.ideas[-1])
        self.verdicts, self.judges = [self.CHANGE], []
        shutil.rmtree(self.app)
        self.assertEqual(self.go(idea="a garden diary", unattended=True), 4)
        self.assertEqual(len(self.judges), 3)
        self.assertFalse(self.app.exists())

    def test_the_stance_is_read_from_the_owners_words(self):
        self.go(idea="a garden diary. Passion project", unattended=True)
        self.assertTrue(self.jobs["known"][1][0]["passion"])

    def test_a_taken_name_and_a_thin_market_are_tried_again(self):
        self.taken = [["agrawal.bhanu.seedlog is already an app"]]
        self.market = [MARKET[:2], MARKET]
        self.assertEqual(self.go(idea="a garden diary", unattended=True), 0)
        self.assertIn("already an app", self.ideas[1])
        self.assertIn("other search terms", self.ideas[2])
        self.market = [MARKET[:2]]
        self.assertEqual(self.go(idea="another", new=True), 4)

    def test_an_unfinished_step_stops_there_and_continues_there(self):
        self.lazy = {"designs"}
        self.assertEqual(self.go(idea="a garden diary", unattended=True), 5)
        self.assertIn("0 screens are exported", self.out)
        self.assertEqual(self.log.count("designs"), 2)
        self.assertNotIn("create repo", self.log)
        self.lazy = set()
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.log.count("scaffold"), 1)

    def test_a_red_first_build_is_not_a_finished_app(self):
        self.build = ["failure", "success"]
        self.assertEqual(self.go(idea="a garden diary", unattended=True), 5)
        self.assertNotIn("every_night", self.log)
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.log.count("create repo"), 1)

    def test_a_server_is_built_only_when_the_job_needs_one(self):
        self.briefs = [{**BRIEF, "server": True, "server_why": "neighbours swap seeds"}]
        self.assertEqual(self.go(idea="seed swapping", unattended=True), 0)
        self.assertIn("backend", self.log)
        self.assertIn("BRAND-NEW user", dict(self.prompts)["backend"])

    def test_missing_services_are_named_not_hidden(self):
        self.services = False
        self.assertEqual(self.go(idea="a garden diary", unattended=True), 0)
        self.assertTrue(any(x.startswith("events") for x in self.state()["left"]))


@unittest.skipUnless(HAVE, "langgraph not installed")
class Checks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_a_draft_and_a_scaffold_say_what_is_missing(self):
        self.assertGreater(len(newapp.draft_gaps(self.root, MARKET)), 6)
        draft(self.root)
        self.assertEqual(newapp.draft_gaps(self.root, MARKET), [])
        self.assertGreater(len(newapp.scaffold_gaps(self.root, BRIEF["package"])), 8)
        scaffold(self.root)
        self.assertEqual(newapp.scaffold_gaps(self.root, BRIEF["package"]), [])
        (self.root / "iosApp").mkdir()
        self.assertEqual(len(newapp.scaffold_gaps(self.root, BRIEF["package"])), 1)

    def test_the_question_shows_the_closest_apps_not_the_biggest(self):
        market = [{"package": "big.app", "title": "Big Thing", "installs": 5e7},
                  {"package": "near.app", "title": "Near: a diary", "installs": 1e4},
                  {"package": "said.app", "title": "Planta: garden", "installs": 1e6}]
        got = newapp.closest(market, "a diary. Like Planta.", "near.app near.app")
        self.assertEqual([m["package"] for m in got], ["said.app", "near.app"])
        self.assertEqual(newapp._count(5e7), "50,000,000+")

    def test_a_brief_needs_a_permanent_package_id(self):
        for bad in ("seedlog", "Agrawal.bhanu.x", "agrawal.bhanu.", "a.b"):
            with self.assertRaises(ValueError):
                newapp.check_brief({**BRIEF, "package": bad}, "x")

    @unittest.skipUnless(shutil.which("keytool"), "no keytool")
    def test_the_key_is_random_private_and_never_committed(self):
        app, sent = self.root / "App", {}
        app.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=app, check=True)
        subprocess.run(["git", "config", "user.email", "t@t"], cwd=app, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=app, check=True)

        class Local(graph.Ops):
            def sh(self, *argv, **kw):
                if argv[0] == "gh":
                    sent[argv[3]] = (argv, kw["stdin"])
                    return 0, ""
                return super().sh(*argv, **kw)
        ops = Local(self.root / "home", "r")
        ops.sign(app, "me/App")
        word = sent["KEYSTORE_PASSWORD"][1]
        self.assertGreaterEqual(len(word), 24)
        self.assertNotIn(word, " ".join(sent["KEYSTORE_PASSWORD"][0]))
        self.assertEqual(oct((app / "keystore.properties").stat().st_mode)[-3:], "600")
        self.assertEqual(set(sent), {"RELEASE_KEYSTORE_BASE64", "KEYSTORE_PASSWORD",
                                     "KEY_ALIAS", "KEY_PASSWORD"})
        ops.sign(app, "me/App")                          # a second time keeps the same key
        self.assertEqual(sent["KEYSTORE_PASSWORD"][1], word)
        with self.assertRaises(graph.NotYet):            # not ignored: refused, not committed
            ops.save(app, "x")
        (app / ".gitignore").write_text("config/\nkeystore.properties\n")
        ops.save(app, "x")
        files = subprocess.run(["git", "ls-files"], cwd=app, capture_output=True, text=True).stdout
        self.assertEqual(files.split(), [".gitignore"])


class FirstPush(unittest.TestCase):
    """The jobs behind `repo` and `sign`, on real files and a local stand-in for GitHub."""

    def test_an_app_nobody_pushed_yet_becomes_known_and_keeps_pushing(self):
        from unittest import mock
        from team import work
        with tempfile.TemporaryDirectory() as tmp:
            app, bare = Path(tmp).resolve() / "SeedLog", Path(tmp).resolve() / "bare.git"
            app.mkdir()

            def git(*argv):
                r = subprocess.run(["git", *argv], cwd=app, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
                return r.stdout
            git("init", "-q", "--bare", "-b", "main", str(bare))
            git("init", "-q", "-b", "main")
            git("config", "user.email", "t@t")
            git("config", "user.name", "t")
            git("remote", "add", "origin", str(bare))
            scaffold(app)
            write(app, {"composeApp/src/commonMain/kotlin/a/b/c/ui/LogScreen.kt": "fun LogScreen() {}"})
            git("add", "-A")
            git("commit", "-qm", "scaffold")
            about = {**BRIEF, "slug": "me/SeedLog", "passion": True, "words": "a passion project"}
            with contextlib.redirect_stdout(io.StringIO()), mock.patch(
                    "team.competition.research_competitors", side_effect=SystemExit("quota")):
                self.assertEqual(work.known(app, about), ["competitor features were not read: quota"])
                self.assertTrue(work.write_ci(app)["written"])
            made = json.loads((app / ".pipeline/profile.json").read_text())
            self.assertEqual((made["repo_slug"], made["goals"]["vision"], made["strategy"]["stance"]),
                             ("me/SeedLog", BRIEF["vision"], "passion"))
            for word in ("one", "two"):
                git("add", "-A")
                git("commit", "-qm", word, "--allow-empty")
                git("push", "-q", "-u", "origin", "main")
            self.assertIn(".github/workflows/release.yml", git("ls-tree", "-r", "--name-only", "origin/main"))


class Connections(unittest.TestCase):
    def test_only_an_app_that_is_on_play_is_connected_to_it(self):
        from unittest import mock
        from team import connections
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp)
            key = app / "key.json"
            key.write_text("{}")
            prof = app / ".pipeline/profile.json"
            write(app, {".pipeline/profile.json": json.dumps(
                {"ci": {"package_name": "a.b.c"}, "repo_slug": "me/x"})})
            with mock.patch.object(connections, "PLAY_KEY", key), mock.patch.object(
                    connections, "_secrets", return_value={"PLAY_SERVICE_ACCOUNT_JSON"}):
                self.assertEqual(connections.fix(app), [])
                data = json.loads(prof.read_text())
                data["connections"] = {"play_vitals": {"package": "a.b.c", "key_file": "own"}}
                prof.write_text(json.dumps(data))
                self.assertEqual(connections.fix(app), ["Play listing", "Play reviews"])
                self.assertEqual(connections.fix(app), [])
            made = json.loads(prof.read_text())["connections"]
            self.assertEqual(made["play_reviews"]["package"], "a.b.c")
            self.assertEqual(made["play_vitals"]["key_file"], "own")


if __name__ == "__main__":
    unittest.main()
