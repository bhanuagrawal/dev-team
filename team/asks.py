"""Deterministic review of owner asks: can a machine do this instead of the owner?

The pipeline may ask the owner only what no agent can DECIDE. A CHORE dressed as
an owner ask — "enable this API in the console", "create that product", "grant
this permission" — is a defect: the active agent host's browser control or a
native desktop tool (`desktop-use`) can do it, and asking is how the owner ends
up doing an agent's work.

This module is the deterministic judge of that question. It is a RULE TABLE, not
a model: no network, no LLM, and no project or app names (the team must carry
none). Each rule matches the TEXT of an ask (its title plus its `how`/`benefit`)
and answers with three things:

  * the TOOL that can do it (and whether this machine actually has it),
  * the ordered STEPS that tool should take,
  * the one thing the owner genuinely still has to supply — a card, a legal
    answer, a 2FA tap — because those are the only parts that really are theirs.

Determinism is the point: the same ask text on the same machine always yields the
same verdict, `evidence` names the binary or file that decided tool availability,
and a declaration the profile ALREADY holds is caught before any tool is dragged
in (the ask is then a read, not a chore).

Verdicts:
  agent  — a tool can do this end to end; it must never reach the owner as a chore
  mixed  — the agent drives, the owner supplies one named thing at one point
  owner  — no machine path: a policy act (production promotion), a payment
           instrument, or text no rule recognises (reported as such, never guessed)
"""
from __future__ import annotations

import re
import shutil
import textwrap
from pathlib import Path
from typing import Mapping

from . import browser_host

# --------------------------------------------------------------------------- #
# what this machine can actually drive
# --------------------------------------------------------------------------- #
# Availability is EVIDENCE, not a wish: active agent host session, PATH binary,
# harness config, or agent skill. A tool that is absent is still named in the
# verdict (the ask stays agent-work — it just needs the tool started), and the
# evidence line says what was missing.
TOOLS: dict[str, dict] = {
    # Note: "browser" is resolved dynamically per active agentic host via
    # browser_host.browser_profile() — always the orchestrator's OWN browser tool
    # (Claude in Chrome, the Antigravity browser subagent, or the host's built-in
    # browser). There is no relay or CLI to install.
    #
    # The agent's own shell: always present. Installing a CLI with the machine's
    # package manager, or starting a CLI's own sign-in, is work, not a chore.
    "shell": {
        "label": "the agent's own shell (Homebrew, the CLI's own commands)",
        "binaries": ("bash", "zsh"),
        "config_hints": (),
        "skill_dirs": (),
        "run": "run the steps above in the run's shell",
    },
    "desktop-use": {
        "label": "desktop-use (native macOS windows, menus and system dialogs)",
        "binaries": ("peekaboo", "desktop-use", "cliclick"),
        "config_hints": ('"desktop"', "desktop-use", "peekaboo"),
        "skill_dirs": ("desktop-use", "screen-router"),
        "run": "route it to the desktop-use agent (tools.desktop MCP)",
    },
}

_HARNESS_CONFIGS = browser_host.OPENCODE_HARNESS_CONFIGS


def probe_tools(home: Path | None = None,
                env: Mapping[str, str] | None = None) -> dict[str, dict]:
    """Which MCP/browser/desktop drivers this machine really has, with evidence.

    Pure filesystem + PATH inspection: no network, no process spawn, stable across
    machines. `evidence` is always filled — "why do you think you can do this?"
    must be answerable from the report alone.
    """
    home = Path(home or Path.home())
    texts: list[str] = []
    for rel in _HARNESS_CONFIGS:
        try:
            texts.append((home / rel).read_text(errors="ignore"))
        except OSError:
            continue
    out: dict[str, dict] = {
        "browser": browser_host.browser_profile(env=env, home=home, texts=texts),
    }
    for tid, spec in TOOLS.items():
        evidence = ""
        for binary in spec["binaries"]:
            found = shutil.which(binary)
            if found:
                evidence = f"{binary} at {found}"
                break
        if not evidence:
            for hint in spec["config_hints"]:
                if any(hint in t for t in texts):
                    evidence = f"{hint.strip(chr(34))} declared in a harness config"
                    break
        if not evidence:
            for name in spec["skill_dirs"]:
                d = home / ".agents" / "skills" / name
                if d.is_dir():
                    evidence = f"skill {d.name} installed at {d}"
                    break
        out[tid] = {
            "id": tid,
            "label": spec["label"],
            "available": bool(evidence),
            "evidence": evidence or (
                "not detected on this machine (no binary, harness config entry or "
                "agent skill) — the work is still an agent's; the tool must be started"
            ),
            "run": spec["run"],
        }
    return out


# --------------------------------------------------------------------------- #
# asks that stay the owner's — checked FIRST, so a console word cannot override
# --------------------------------------------------------------------------- #
VETO: list[dict] = [
    {
        "id": "production-promotion",
        "match": (r"\bpromot\w*\b.{0,40}\bproduction\b|"
                  r"\bproduction\b.{0,40}\bpromot\w*\b|\bpublic listing\b"),
        "why": ("promoting beyond internal testing happens only on the owner's "
                "explicit word (`devteam promote … --requested-by \"<their words>\"`) or "
                "under a provision they recorded (`devteam autopromote --on`, executed by "
                "the nightly); the agent never raises either, never treats it as a run's "
                "next step, and never promotes as a side effect — report it as a fact, act "
                "only when asked"),
    },
    {
        # An ask the team itself titled "Owner call:" / "Owner sign-off:" is a
        # product or policy DECISION (what the paid tier includes, an annual price,
        # a freeze lift). Its body describes the console steps that follow the
        # answer, and on 2026-12-03 those words ("GA4", "Play product", "price")
        # made the rule table hand three such decisions to browser-control — one
        # as "AGENT end to end". Anchored to the start of the text, i.e. the TITLE:
        # an "Owner action:" with a fully specified body stays agent work.
        "id": "owner-decision",
        "match": r"\A\s*owner (?:call|sign-?off|decision)\s*:",
        "why": ("the ask is titled as the owner's decision — a product or policy call "
                "the agent cannot make; the console work its body describes follows the "
                "answer and is the agent's then"),
    },
    {
        "id": "password",
        "match": r"\btype (?:the |your )?password\b|\benter (?:the |your )?password\b",
        "why": "a password is the owner's; no agent types one (it may start the sign-in)",
    },
    {
        "id": "payment-instrument",
        "match": r"\bcredit card\b|\bpayment method\b|\bcard on file\b|\bbilling account\b",
        "why": "a payment instrument is the owner's; no agent types a card",
    },
]

# --------------------------------------------------------------------------- #
# things only the owner can SUPPLY while a tool drives
# --------------------------------------------------------------------------- #
OWNER_INPUT: list[tuple[str, str]] = [
    (r"\b2fa\b|two-factor|verification code|passkey|captcha",
     "approve the sign-in / 2FA / CAPTCHA prompt when it appears (the agent drives, you tap)"),
    (r"application-default login|gcloud auth login|one[- ]time .{0,20}sign[- ]?in",
     "a one-time sign-in as you (the account consent is yours; the agent starts the flow)"),
    # Only while the ask names NO amount: "$3.99" in the ask IS the owner's answer
    # (2026-12-02 — the Play product sat a month as an owner chore although its
    # issue named the price, the type and the steps). See _NAMED_AMOUNT.
    (r"\bprice\b|\bpricing\b",
     "the price the item should carry"),
    (r"content rating|data safety|declaration form|\blegal\b|terms of service",
     "the factual / legal answers the form asks for"),
    (r"\btax\b|\bbank\b|\bidentity\b|date of birth",
     "your identity / tax / bank details — never typed by an agent"),
]

# An amount the ask already names: the price decision is made, so it is not an
# input the owner still has to supply.
_NAMED_AMOUNT = (r"[$₹£€]\s?\d|\b\d+(?:[.,]\d{1,2})?\s?"
                 r"(?:usd|inr|eur|gbp|dollars?|rupees?)\b")

# A decision the ask itself spells out (which property, which account, approve or
# not) is the owner's to make, even when the tooling is obvious. Deliberately
# narrow: the bare verb "approve" in a title ("Approve screen recording") is the
# ACTION, not a decision, and must not turn a mechanical task into an owner ask.
# "which" counts only as a QUESTION about a thing to pick ("which property is the
# app's"), never as a relative pronoun: "none of which a single $3.99 product
# needs" made a fully specified ask read as an open decision (2026-12-02).
_DECISION = (r"\bwhich (?:property|account|app|one|option|plan|tier|name|version|"
             r"track|group|price|currency)\b|\bchoose\b|\bdecide\b|"
             r"\bconfirm you want\b|\byour approval\b",
             "the choice the ask names (the agent cannot make it for you)")

# Verbs that REPORT and never repair. Naming one is not "the fix is this command":
# the GA4 upgrade's `how` ends "`devteam doctor` verifies", and treating that as
# the repair told an agent to run doctor until a flag cleared — a loop that cannot
# terminate when the underlying property does not exist (seen 2026-11-10). Keep
# this list to verbs whose only job is to read; a verb that writes belongs out.
AUDIT_VERBS: set[str] = {
    "doctor", "status", "tools", "takeover", "tree", "asks", "alarm", "coverage",
    "capabilities", "closure", "poll", "ux-plan", "storefront-status",
    "store-readiness",
    # `devteam law <project>` shows the clauses; its write path (--amend/--add)
    # needs the owner's own words in --requested-by, so an ask whose fix is
    # "amend the clause" is the owner's call, not a chore the agent can finish.
    "law",
}

# --------------------------------------------------------------------------- #
# tool rules — most specific first; the first match wins
# --------------------------------------------------------------------------- #
RULES: list[dict] = [
    # SELF-UNBLOCK (owner directive 2026-11-29: "try to unblock itself … use
    # browser/MCP tool to unblock"). Doctor's standing blockers — a CLI that is
    # not installed, a CLI that is not signed in, a GA4 reader key — sat for days
    # as "ASK OWNER" lines because no rule matched them (or matched the wrong one:
    # "gcloud CLI available" was read as a Firebase console trip).
    {
        "id": "cli-sign-in",
        "tool": "shell",
        "site": "the CLI's own web sign-in, approved in the owner's browser",
        # application-default login is NOT this: it is the shared ADC consent
        # (Google blocks its default client since 2026-11-05) — left to its rule.
        "match": (r"\b(?:gh|glab)\b.{0,30}\bauth(?:enticated|\s+login)?\b|"
                  r"\bgcloud auth login\b|\bfirebase login\b|"
                  r"\bcli (?:is )?not (?:signed|logged) in\b"),
        "steps": [
            "install the CLI first if `command -v <cli>` finds nothing "
            "(`/opt/homebrew/bin/brew install gh` · `brew install --cask google-cloud-sdk`)",
            "start the CLI's DEVICE / WEB sign-in in the background and read the one-time "
            "code it prints (gh: `gh auth login --hostname github.com --git-protocol https "
            "--web`; gcloud: `gcloud auth login --no-launch-browser`)",
            "open the device page it names in the active host's browser control "
            "(ask the active agent tool if needed — never a blank profile if a signed-in "
            "session is available), enter the code, press Authorize",
            "verify with the CLI itself (`gh auth status`, `gcloud auth list`) — never "
            "call it done from the click",
            "if the page asks for a password, a 2FA tap or a passkey: stop there and mail "
            "that one step to the owner (`devteam mail ask`) — never type a password",
        ],
        "action": "complete the CLI's own sign-in",
    },
    {
        "id": "cli-install",
        "tool": "shell",
        "site": "Homebrew on this machine",
        "match": (r"\b(?:cli|sdk|binary|command)\b.{0,20}\b(?:available|installed|missing|"
                  r"not found)\b|\binstall\b.{0,40}\b(?:cli|sdk|tool|binary|package)\b|"
                  r"command not found"),
        "steps": [
            "install it with the machine's package manager — `/opt/homebrew/bin/brew "
            "install <formula>` (gh → `gh`, gcloud → `--cask google-cloud-sdk`, "
            "firebase → `firebase-cli`)",
            "confirm it answers: `<cli> --version`, from the PATH the nightly uses "
            "(/opt/homebrew/bin first)",
            "re-run `devteam doctor <project>`: the check clears itself",
        ],
        "action": "install the tool and read its version back",
    },
    {
        "id": "ga4-reader-key",
        "tool": "browser",
        "site": "Google Cloud console + Google Analytics admin",
        "match": (r"ga4.{0,240}service.account|service.account.{0,240}\b(?:ga4|analytics)\b|"
                  r"analytics\.readonly"),
        "steps": [
            "via the active host's browser control, open the Google Cloud "
            "project that hosts the app's Firebase/Analytics; APIs & Services → Library → "
            "enable 'Google Analytics Data API'",
            "IAM & Admin → Service Accounts → reuse or create `devteam-ga4-reader` (no "
            "project roles needed) → Keys → Add key → JSON",
            "move the downloaded key to ~/.config/devteam/ga4-reader.json with mode 0600 "
            "— never into a repository, never pasted into a chat or a log",
            "analytics.google.com → Admin → the property the ask names → Property access "
            "management → add the service account's email as Viewer",
            "declare it: `connections.ga4.key_file` in the project profile (or "
            "DEVTEAM_GA4_KEY machine-wide), then `devteam research <project>` and read "
            "the GA4 signal answer",
            "a password / 2FA prompt on the way is the only owner step: stop there and "
            "mail it",
        ],
        "action": "create the reader key, grant it Viewer, declare it",
    },
    {
        # "open the paywall and buy the product on a device" (the money-lands
        # analytics flag). Everything up to the tap is console work an agent does;
        # only the purchase on the owner's own phone is theirs (2026-12-02).
        "id": "test-purchase",
        "tool": "browser",
        "site": "Play Console (products + license testing)",
        # Narrow on purpose: an issue that merely MENTIONS a paywall's buy
        # button is a product-creation ask, not a request to buy (2026-12-02).
        "match": (r"\bbuy the product\b|\btest purchase\b|"
                  r"\b(?:make|do) a (?:test )?purchase\b"),
        "steps": [
            "read the product ID the shipped code queries on the delivery ref "
            "(`git grep -nE 'setProductId|PRODUCT_ID' origin/main`) — the code is the truth",
            "Play Console → the app → Monetize with Play → One-time products (or "
            "Subscriptions): confirm a product with THAT id exists and is Active; if it "
            "does not, create it (rule `play-console`, in-app product recipe)",
            "Play Console → License testing (`/developers/<id>/license-tester`): "
            "confirm the owner's account is in a CHECKED list with response "
            "RESPOND_NORMALLY, so the purchase is a free test card",
            "report what you verified; the one owner step is the purchase itself",
        ],
        "action": "make the purchase possible and free; leave only the tap",
    },
    {
        "id": "play-console",
        "tool": "browser",
        "site": "Play Console",
        "match": (r"play console|google play|internal testing|testing track|"
                  r"store listing|store presence|managed publishing|app content|"
                  r"data safety|content rating|users? and permissions|"
                  r"in-app product|\biap\b|product id|subscription"),
        "pages": [
            (r"users? and permissions|permission|grant\b|access\b",
             "Users and permissions → the service account → App permissions"),
            (r"in-app product|\biap\b|product id|subscription|price",
             "Monetize → Products → In-app products"),
            (r"managed publishing|publishing overview",
             "Publishing overview → Changes ready to publish"),
            (r"store listing|store presence|screenshot|feature graphic|icon",
             "Grow → Store presence → Main store listing"),
            (r"internal testing|testing track|testers", "Test and release → Testing"),
            (r"data safety|content rating|app content|declaration",
             "Policy → App content"),
        ],
        "default_page": "the app's dashboard for the surface the ask names",
        "action": ("make the change with the console's own save / publish control "
                   "(an upload is not a publish)"),
    },
    {
        "id": "firebase-analytics",
        "tool": "browser",
        "site": "Firebase console / Google Analytics",
        "match": (r"firebase|ga4|analytics property|data stream|"
                  r"google-services\.json|register .{0,20}sha|analytics\.google\.com"),
        "pages": [
            (r"ga4|analytics property|data stream|property id|analytics\.google\.com",
             "analytics.google.com → Admin → Property → Data streams"),
            (r"google-services\.json|register .{0,20}sha|firebase console|firebase project",
             "Firebase console → Project settings → Your apps (add app / SHA / download config)"),
        ],
        "default_page": "the property / project the ask names",
        "action": "create or link the item, then copy the identifier the ask needs",
    },
    {
        "id": "google-cloud",
        "tool": "browser",
        "site": "Google Cloud console",
        # `www.googleapis.com` is an OAuth scope host, not an API to enable — the
        # lookbehind keeps a sign-in scope URL from masquerading as a console chore.
        "match": (r"cloud console|google cloud|apis? & services|enable .{0,40}\bapi\b|"
                  r"\biam\b|service account|oauth consent|credentials page|"
                  r"developerreporting|(?<!www\.)[a-z0-9-]+\.googleapis\.com"),
        "pages": [
            (r"enable .{0,40}\bapi\b|apis? & services|developerreporting|googleapis\.com",
             "APIs & Services → Library → the named API → Enable"),
            (r"service account|credentials|key_file|\bsa\b",
             "IAM & Admin → Service Accounts → the account → Keys"),
            (r"\biam\b|grant|role", "IAM & Admin → IAM → grant the named role"),
        ],
        "default_page": "the project's dashboard",
        "action": "apply the change and wait for the API/enablement to report itself on",
    },
    {
        "id": "macos-settings",
        "tool": "desktop-use",
        "site": "System Settings",
        "match": (r"system settings|system preferences|privacy & security|"
                  r"screen recording|accessibility permission|full disk access|"
                  r"login item|notification permission|keychain access"),
        "pages": [
            (r"screen recording|accessibility|full disk access|privacy & security"
             r"|notification permission",
             "Privacy & Security → the named permission → the app"),
            (r"login item|startup|background item",
             "General → Login Items & Extensions"),
        ],
        "default_page": "the pane the ask names",
        "action": "toggle the setting and let the OS apply it (a prompt may require your password / Touch ID)",
    },
    {
        "id": "native-app-dialog",
        "tool": "desktop-use",
        "site": "the app's own window",
        "match": (r"xcode|android studio (?:app|wizard|dialog)|avd manager|"
                  r"simulator (?:window|menu)|crash dialog|consent dialog"),
        "pages": [],
        "default_page": "the dialog the ask names",
        "action": "press the dialog's own control and read the result back from the window",
    },
]


def _first(items, text: str, key: str = "match"):
    for it in items:
        if re.search(it[key], text, re.I):
            return it
    return None


def _has_profile_path(profile: dict, dotted: str) -> bool:
    node = profile
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    return bool(node)


def _page(rule: dict, text: str) -> str:
    for pattern, label in rule.get("pages") or []:
        if re.search(pattern, text, re.I):
            return label
    return rule.get("default_page") or "the surface the ask names"


def _steps(rule: dict, text: str, meta: dict | None = None) -> list[str]:
    if rule.get("steps"):
        return list(rule["steps"])
    page = _page(rule, text)
    if rule["tool"] == "browser":
        label = (meta or {}).get("label") or "the active agent host's browser control"
        note = (meta or {}).get("open_note") or "use the host's native browser tool"
        return [
            f"open {rule['site']} using {label} ({note})",
            f"walk to: {page}",
            rule["action"],
            "read the change back from the page (never call it done from the click)",
        ]
    return [
        f"open {rule['site']} with the desktop driver (desktop-use reads the real "
        "window, not a screenshot guess)",
        f"walk to: {page}",
        rule["action"],
        "read the setting back from the screen and say what it now shows",
    ]


def review(title: str, how: str = "", profile: dict | None = None,
           tools: dict | None = None) -> dict:
    """Classify ONE ask. Pure: same text + same machine → same verdict."""
    profile = profile or {}
    tools = tools or probe_tools()
    text = f"{title or ''}\n{how or ''}"

    row: dict = {"title": (title or "?").strip(), "source_text": (how or "").strip(),
                 "verdict": "owner", "tool": None, "tool_label": "",
                 "available": None, "evidence": "", "steps": [],
                 "owner_input": [], "why": "", "run": ""}

    veto = _first(VETO, text)
    if veto:
        row["why"] = veto["why"]
        return row

    # A connection the profile ALREADY declares is not a chore and not a console
    # trip: it is a read the pipeline owes itself. Caught before any tool is named.
    m = re.search(r"declare\s+profile\.([A-Za-z0-9_.]+)", text)
    if m:
        path = m.group(1).rstrip(".")
        if _has_profile_path(profile, path):
            row.update(
                verdict="agent", tool=None,
                steps=[f"profile.{path} is already declared — the missing piece is the "
                       "READ, not an owner chore",
                       "run the collector (`devteam research <project>`) and re-check the "
                       "flag; a presence-driven flag clears itself when the read answers"],
                why=f"profile.{path} exists, so nothing has to be created or granted",
            )
            return row

    # An ask whose own text names a LOCAL devteam command is work the pipeline can
    # run itself — driving a console for it is a wrong trip. Seen 2026-11-06: a
    # store-readiness blocker whose fix is `devteam competition` was filed as a
    # Play Console chore only because its title said "Google Play".
    #
    # A verb that only REPORTS is not the fix (seen 2026-11-10): the GA4 upgrade's
    # `how` ends "`devteam doctor` verifies", and reading that as the repair told
    # the agent to "run doctor and the flag clears itself" — a loop that can never
    # terminate, because doctor never repairs anything and the property did not
    # exist. Skip audit verbs and keep looking for a verb that writes.
    local = next(
        (m for m in re.finditer(r"\bdevteam\s+([a-z][a-z-]+)", text)
         if m.group(1) != "promote" and m.group(1) not in AUDIT_VERBS),
        None,
    )
    if local:
        command = local.group(1)
        row.update(
            verdict="agent", tool=None,
            steps=[
                f"run `devteam {command} <project>` — the ask's own text names this local command",
                "re-run the collector that raised the flag: a presence-driven flag clears "
                "itself when the data is there",
            ],
            why=(f"the ask names the local command `devteam {command}`, so nothing has "
                 "to be driven in a console"),
        )
        return row

    # The recon agent is a local tool the machine already has: its three verbs are
    # runnable by any agent with an emulator (`recon research --yes` needs a Play
    # signed-in account, NOT a human standing by — a human is only the wall of a
    # sign-in/CAPTCHA). Filed as owner work before 2026-11-08 because no `devteam`
    # command appears in the text and no console page is named.
    recon = re.search(r"\brecon\s+(research|play|install)\b", text)
    if recon:
        row.update(
            verdict="agent", tool=None,
            steps=[
                f"run `recon {recon.group(1)}` (pass `--yes` where the verb takes it) — "
                "it drives an emulator, not a console",
                "read the log for the picks and their reasons; a human is needed only at "
                "a sign-in / CAPTCHA wall",
            ],
            why=("the ask names the local recon command, so the machine can run it "
                 "end to end"),
        )
        return row

    # AN ASK THAT WANTS CODE IS NOT A CONSOLE TRIP (2026-11-19). A GA4 upgrade
    # read "instrument lifecycle events … logging match_started", whose benefit
    # line says "GA4 is connected" — and the firebase-analytics rule matched, so
    # the report sent the agent to a browser instead of the file that emits the
    # events. The console rule is for creating/linking/granting the product; an
    # ask that names app code and an event to log is work in this repo.
    wants_code = (
        re.search(r"\b(?:wire|instrument|emit\w*|log\w*|track\w*|record\w*|send\w*)\b",
                  text, re.I)
        and re.search(r"\b(?:events?|tracker|telemetry|lifecycle)\b", text, re.I)
        and re.search(r"\b(?:commonMain|androidMain|kotlin|viewmodel|composable|"
                      r"source|module|app code|delegat\w*|screen|repository|"
                      r"call site)\b", text, re.I)
    )
    creates_resource = re.search(
        r"\b(?:create|enable|grant|link|register|add)\b.{0,40}"
        r"\b(?:api|permission|product|property|account|stream|key)\b", text, re.I)
    if wants_code and not creates_resource:
        row.update(
            verdict="agent", tool=None,
            steps=["the fix is code in this app: emit the named events from the "
                   "actions that already exist (match start/finish, screen actions)",
                   "read them back from the analytics signal on the next `devteam "
                   "research` run — no console change is needed for this ask"],
            why=("the ask names app code and the events to log, so nothing has to be "
                 "created or granted in a console"),
        )
        return row

    rule = _first(RULES, text)
    if not rule:
        row["why"] = ("no console page, cloud API, OS setting or app dialog is named in "
                      "the ask — nothing a browser or desktop tool can drive")
        return row
    meta = tools.get(rule["tool"]) or {"available": False, "evidence": "not detected",
                                       "label": rule["tool"], "run": ""}
    owner_input = [note for pattern, note in OWNER_INPUT
                   if re.search(pattern, text, re.I)]
    if re.search(_NAMED_AMOUNT, text, re.I):
        owner_input = [n for n in owner_input if n != "the price the item should carry"]
    if rule["id"] == "test-purchase":
        owner_input.append("one purchase on your own phone (paywall → Buy → Play's "
                           "test card; no charge as a license tester)")
    if rule["id"] == "firebase-analytics" and not re.search(
            r"property\s*(?:id\s*)?[:#]?\s*\d{6,}|properties/\d{6,}|G-[A-Z0-9]{6,}", text, re.I):
        # only when the ask does not already name the property
        owner_input.append("which analytics property is the app's (or approval to create one)")
    if re.search(_DECISION[0], text, re.I):
        owner_input.append(_DECISION[1])

    # De-duplicate while keeping the rule order deterministic.
    seen: set[str] = set()
    owner_input = [x for x in owner_input if not (x in seen or seen.add(x))]

    row.update(
        verdict="mixed" if owner_input else "agent",
        tool=rule["tool"], tool_label=meta["label"],
        available=bool(meta["available"]), evidence=str(meta.get("evidence") or ""),
        steps=_steps(rule, text, meta=meta), owner_input=owner_input,
        why=f"the ask names {rule['site']} — a surface a machine can drive",
        run=str(meta.get("run") or ""),
    )
    if rule["id"] == "play-console" and re.search(
            r"in-app product|one-time product|\biap\b|product id|subscription", text, re.I):
        # The recipe that cleared a month-old ask in one run (2026-12-02).
        row["steps"] = [
            "read the product ID the shipped code queries on the delivery ref "
            "(`git grep -nE 'setProductId|PRODUCT_ID' origin/main`): a Play product ID "
            "can never be changed or reused, so the CODE wins over the ask's text "
            "(an issue once named a different id than the one the app looked up)",
            "Play Console → the app → Monetize with Play → One-time products → "
            "Create (via the active agent host's browser control)",
            "fill ID, a user-facing name and a ≥50-char description; purchase option "
            "id `buy`, type Buy; Set prices → Bulk edit pricing → select all regions → "
            "Continue → the named amount in its currency (Play converts the rest) → "
            "Apply → Activate",
            "verify from a fresh read of the products list (id + 'Active purchase "
            "options' = 1), and that the owner is a license tester",
            "close the ask (issue / mail) with what was done and every decision taken "
            "— the owner is told, not asked",
        ]
    if re.search(r"declare|declared|profile\.", text, re.I):
        row["steps"].append(
            "write the identifier the console showed into the project profile "
            "(`devteam adapt <project>` verifies it — that edit is agent work too)")
    return row


# --------------------------------------------------------------------------- #
# gathering the open items (asks + agent flags) from a project
# --------------------------------------------------------------------------- #
# A collector-backed upgrade is answered as soon as its collector does: the id
# `capability_upgrades` gives the flag → the signal that silences it.
_COLLECTOR_FLAGS = {
    "analytics": "ga4",
    "vitals": "vitals",
    "store-reviews": "reviews",
    "play-store-blockers": "store_readiness",
    # The warning branch of the same audit (seen 2026-11-08: the one open warning
    # was fixed and the collector answered `ready`, but this flag was never in the
    # table, so `doctor`/`asks`/the banner kept relaying a chore that was done).
    "play-store-warnings": "store_readiness",
}

# A collector's "this is handled" word is not spelled "ok" by every collector:
# the store-readiness audit answers `ready` once every check passes. Both mean
# the same thing to a flag — the evidence is on disk, so stop relaying the chore.
_ANSWERED_STATUSES = ("ok", "ready")


def resolve_collector_flags(project: Path, flags: list[dict]) -> list[dict]:
    """Drop upgrades the project has ALREADY answered, before anyone relays them.

    A flag is presence-driven by design ("once connected, it disappears from
    reports automatically"), but `state['upgrades']` is the plan-time snapshot,
    so a run that connects the source — or an agent that connects it between
    plans — still handed the owner the same chore on the very next banner (seen
    2026-11-04: Play vitals answered with live data and both `doctor` and `asks`
    still called it open agent work). The evidence is already on disk: when the
    freshest `research.json` reports a signal `ok`, the flag that signal would
    silence is dropped. No network, no model; a missing or unreadable file
    leaves every flag in place, because a broken audit must never erase a flag.
    """
    # An app whose law forbids analytics (`analytics.mode: none`) never owes a
    # GA4 connection; a plan-time snapshot taken before that rule existed must
    # not keep relaying it as agent work (2026-12-01).
    try:
        from .core import profile_of
        from . import analytics as _analytics_mode
        if _analytics_mode.mode(profile_of(Path(project))) == "none":
            flags = [u for u in flags if str(u.get("id", "")) != "analytics"]
    except Exception:
        pass
    ids = {str(u.get("id", "")) for u in flags} & set(_COLLECTOR_FLAGS)
    if not ids:
        return flags
    try:
        import json
        signals = json.loads((Path(project) / ".pipeline" / "research.json")
                             .read_text()).get("signals") or {}
    except Exception:
        return flags
    answered = {flag for flag in ids
                if str((signals.get(_COLLECTOR_FLAGS[flag]) or {}).get("status"))
                in _ANSWERED_STATUSES}
    if not answered:
        return flags
    return [u for u in flags if str(u.get("id", "")) not in answered]


def open_items(project: Path, flags: list[dict] | None = None) -> list[dict]:
    """Every open ask/flag as {source, title, how, benefit} — one loader for the
    banner, `doctor` and the `asks` command, so they can never disagree.

    `flags` lets a caller hand in the same refreshed upgrade list its banner
    prints (cli refreshes the store-readiness ones); without it the state/research
    copy is used.
    """
    from .core import profile_of, state_of
    from . import goals

    profile = profile_of(project)
    state = state_of(project)
    rows: list[dict] = []
    for a in goals.owner_asks(profile, state, project.name):
        rows.append({"source": "owner_ask", "title": a.get("what") or "?",
                     "how": a.get("how") or "", "benefit": ""})
    if flags is None:
        flags = state.get("upgrades") or []
        if not flags:
            try:
                import json
                flags = json.loads((Path(project) / ".pipeline" / "research.json")
                                   .read_text()).get("upgrades", [])
            except Exception:
                flags = []
    # A ux-flow walk that stopped on a human is an OWNER ask by construction: the
    # audit already names the action (sign in once, start a device, approve the
    # install). Loaded here so `devteam asks` and the alarm never let it rot.
    try:
        from . import ux_flow
        blocked = ux_flow.active_block(project)
        if blocked:
            rows.append({"source": "ux_flow",
                         "title": f"ux-flow is blocked, not failing — {blocked['flow']}",
                         "how": blocked["ask"],
                         "benefit": "the release audit cannot pass until the journey "
                                    "is walked; nothing in the code can unblock it"})
    except Exception:
        pass
    # Doctor's standing blockers (a CLI missing or signed out, a reader key not
    # declared) are open items like any flag: before 2026-11-29 they were printed
    # by doctor and seen by nothing else, so `asks` said "no open asks" while the
    # same blockers sat in every report for days.
    seen_req: set[str] = set()
    for agent, rep in (((state.get("doctor") or {}).get("report")) or {}).items():
        for b in (rep or {}).get("blocked") or []:
            req = str(b.get("requirement") or "").strip()
            if not req or req in seen_req:
                continue
            seen_req.add(req)
            rows.append({"source": "doctor", "title": req, "how": b.get("fix") or "",
                         "benefit": f"unblocks the {agent}"})
    # An owner-action ISSUE is an ask like any other (2026-12-02: an issue "create
    # the in-app product" sat a month on GitHub, never reviewed, although every
    # step was browser work). Read from the research snapshot, no network here.
    try:
        import json
        repo = (json.loads((Path(project) / ".pipeline" / "research.json").read_text())
                .get("signals", {}).get("repo", {}))
        for iss in repo.get("open_asks") or []:
            t = str(iss.get("title") or "")
            if re.search(r"^\s*owner\b|\bowner (?:action|ask|decision)\b", t, re.I):
                rows.append({"source": f"issue #{iss.get('number')}", "title": t,
                             "how": str(iss.get("body") or "")[:2000], "benefit": ""})
    except Exception:
        pass
    flags = resolve_collector_flags(project, flags)
    for u in flags:
        rows.append({"source": "agent_flag",
                     "title": u.get("title") or u.get("id") or "?",
                     "how": u.get("how") or "", "benefit": u.get("benefit") or ""})
    # A listing whose frames are composed by CODE needs the owner's word: the painted
    # listing is the rule's path and the owner rates its quality far higher
    # (2026-11-04). An agent switched paths on its own judgement once; from now on the
    # only way it can ship is with consent, so the consent is a first-class ask here.
    try:
        import json
        reg = json.loads((Path(project) / "docs" / "storefront-frames.json").read_text())
        comp = reg.get("composition") or {}
        if comp.get("path") and comp.get("path") != "poster" and not comp.get("owner_approved"):
            rows.append({
                "source": "owner_ask",
                "title": "Approve drawing the Play frames in code instead of painting them",
                "how": ("docs/storefront-frames.json says the listing's frames are composed by "
                        "code (" + ", ".join(comp.get("flags") or ["no flags"]) + "). The painted "
                        "listing is the rule's path and rates higher; if you want the code frames, "
                        "say yes and the pass re-runs with --owner-approved (store-publish refuses "
                        "a code-composed listing without it)"),
                "benefit": "",
            })
    except Exception:
        pass
    return rows


def review_project(project: Path, flags: list[dict] | None = None) -> list[dict]:
    from .core import profile_of
    profile = profile_of(project)
    tools = probe_tools()
    out = []
    for item in open_items(project, flags=flags):
        row = review(item["title"], item["how"], profile=profile, tools=tools)
        row["source"] = item["source"]
        row["benefit"] = item["benefit"]
        out.append(row)
    return out


# --------------------------------------------------------------------------- #
# rendering — the block an agent quotes, and the payload a script reads
# --------------------------------------------------------------------------- #
_VERDICT_LABEL = {
    "agent": "AGENT — a tool can do this end to end; do not hand it to the owner",
    "mixed": "MIXED — the agent drives, the owner supplies one named thing",
    "owner": "OWNER — no machine path",
}


def _wrap(label: str, text: str, indent: int = 4) -> list[str]:
    pad = " " * indent
    return [pad + line for line in textwrap.wrap(f"{label}{text}",
                                                 width=96,
                                                 subsequent_indent=pad)]


def render(rows: list[dict], heading: str = "OWNER ASK REVIEW") -> str:
    if not rows:
        return f"--- {heading} ---\n  (no open asks or flags — nothing to review)"
    out = [f"--- {heading} (deterministic: rule table, no model) ---"]
    for row in rows:
        tag = "?" if row.get("source", "owner_ask") == "owner_ask" else "·"
        out.append(f"  {tag} {row['title']}")
        out.append(f"    verdict: {_VERDICT_LABEL[row['verdict']]}")
        if row["verdict"] == "owner":
            out.extend(_wrap("why: ", row["why"] + "."))
            continue
        out.append(f"    tool:    {row['tool_label']} — "
                   + ("available (" + row["evidence"] + ")"
                      if row["available"] else row["evidence"]))
        if row["steps"]:
            out.append("    plan:")
            for i, step in enumerate(row["steps"], 1):
                out.extend(_wrap(f"{i}) ", step, indent=6))
        if row["owner_input"]:
            for note in row["owner_input"]:
                out.extend(_wrap("owner supplies: ", note))
        else:
            out.append("    owner supplies: nothing — the agent can do this end to end")
    agentish = sum(1 for r in rows if r["verdict"] in ("agent", "mixed"))
    out.append(f"  summary: {len(rows)} open · {agentish} a machine can drive"
               f" · {len(rows) - agentish} owner-only")
    return "\n".join(out)


def summary_line(rows: list[dict]) -> str:
    """One line for doctor/alarm: how many open asks are actually agent work."""
    agentish = [r for r in rows if r["verdict"] in ("agent", "mixed")]
    if not agentish:
        return f"asks: {len(rows)} open, none machine-resolvable (all genuinely the owner's)"
    tools = sorted({r["tool"] for r in agentish if r.get("tool")})
    return (f"asks: {len(agentish)} of {len(rows)} open item(s) can be done by an agent "
            f"({', '.join(tools) or 'no tool detected'}) — do not hand them to the owner; "
            f"run `devteam asks <project>` for the plan")


# --------------------------------------------------------------------------- #
# the rule table is code, so it is checkable: a fixed table of representative
# asks, each with the verdict it MUST produce. `devteam asks <project> --selftest`
# runs it, so a rule edit that starts mis-filing real work is caught here rather
# than by an owner being handed a chore.
# --------------------------------------------------------------------------- #
SELFTEST: list[tuple[str, str, dict | None, str, str | None]] = [
    ("Enable playdeveloperreporting.googleapis.com on the upload project and grant "
     "'View app information' in Play Console",
     "", None, "agent", "browser"),
    # The price named in the ask IS the owner's decision (2026-12-02): agent work.
    ("Create the in-app product for the paid feature", "the product should carry a $3.99 price",
     None, "agent", "browser"),
    ("Create the in-app product for the paid feature", "set whatever price fits",
     None, "mixed", "browser"),
    # A fully specified owner-action issue (2026-12-02): its body mentions a
    # paywall's buy button and says "none of which" — neither is a decision or a
    # purchase. It is console work, done and reported.
    ("Owner action: create the $3.99 in-app product in Play Console",
     "Product ID: `voice_scoring`; type one-time; activate it. Until then the paywall "
     "shows 'not available yet' instead of a dead buy button. RevenueCat adds "
     "entitlements and experiments, none of which a single product needs.",
     None, "agent", "browser"),
    ("Analytics contract — money lands",
     "open the paywall and buy the product on a device (a payment sandbox licence counts) "
     "before believing the conversion rate", None, "mixed", "browser"),
    ("Connect app analytics", "declare profile.connections.ga4 {property: <GA4 property id>}",
     None, "mixed", "browser"),
    # SELF-UNBLOCK (2026-11-29): doctor's standing blockers are agent work.
    ("gh authenticated", "run: gh auth login", None, "agent", "shell"),
    ("gcloud CLI available", "install the gcloud SDK (the GA4 collector mints "
     "service-account tokens through it)", None, "agent", "shell"),
    ("GA4 property 123456789 answers a report with the declared credential",
     "declare a GA4 reader service-account key: set $DEVTEAM_GA4_KEY=<path> and add "
     "its SA as Viewer on property 123456789", None, "agent", "browser"),
    ("Approve screen recording", "System Settings → Privacy & Security → Screen Recording → the app",
     None, "agent", "desktop-use"),
    ("Ship it", "promote the release to production when it looks good", None, "owner", None),
    # A decision titled as the owner's is not console work, whatever its body names
    # (2026-12-03: "what does the paid tier include?" was read as "create a Play product").
    ("Owner call: what does the paid tier actually include?",
     "build the paid surface, or rewrite the offer; a new Play product check follows",
     None, "owner", None),
    ("Owner sign-off: replace the unreachable feedback dialog (freeze lift + instrumentation approval)",
     "add a GA4 funnel event and a reachable trigger", None, "owner", None),
    ("Add a payment method", "put a credit card on the account", None, "owner", None),
    ("Find out why the nightly loop stopped", "no console surface is configured",
     None, "owner", None),
    # A declaration the profile already holds is a read, not a console trip.
    ("Connect app analytics", "declare profile.connections.ga4 {property: <GA4 property id>}",
     {"connections": {"ga4": {"property": "123"}}}, "agent", None),
    # A blocker whose own fix is a local command is not a console trip, even when
    # its title says "Google Play".
    ("Resolve Google Play Store readiness blockers",
     "Run `devteam competition <project> --limit 5` to research >= 5 rivals and write docs/COMPETITION_RESEARCH.md",
     None, "agent", None),
    # An audit verb in the text is NOT the fix (2026-11-10): the real GA4 upgrade's
    # `how` ends "`devteam doctor` verifies", and reading that as the repair sent the
    # agent to a command that only reports — while the property did not exist at all.
    # The honest missing step is the console: which property is the app's (or
    # approval to create one), which only the owner can supply.
    ("Connect app analytics (GA4 / Firebase)",
     "declare profile.connections.ga4 {property: <GA4 property id>} — auth is the "
     "shared owner login (gcloud auth application-default login --scopes="
     "https://www.googleapis.com/auth/analytics.readonly, one time, all projects); "
     "`devteam doctor` verifies",
     None, "mixed", "browser"),
    # The recon agent is local work (emulator + Play account), not an owner chore:
    # its text names no `devteam` command, so before 2026-11-08 it fell through to
    # "no console page named" and was handed to the owner.
    ("Run competitor recon",
     "any agent or the owner can run this — it needs an EMULATOR and a Play-signed-in "
     "account, NOT a human standing by: `recon research --term \"<what a rival is>\" --yes`",
     None, "agent", None),
]


def selftest() -> list[str]:
    """Run the table; return human-readable failures (empty = the table holds)."""
    failures: list[str] = []
    for title, how, profile, want_verdict, want_tool in SELFTEST:
        row = review(title, how, profile=profile or {})
        if row["verdict"] != want_verdict or row["tool"] != want_tool:
            failures.append(
                f"{title!r}: got verdict={row['verdict']} tool={row['tool']}, "
                f"want verdict={want_verdict} tool={want_tool}")
    return failures
