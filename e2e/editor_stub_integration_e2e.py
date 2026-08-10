#!/usr/bin/env python3
"""INTEGRATION E2E: editor.html against the REAL stub publisher server.

Unlike editor_v015_e2e.py (route-intercepted fixtures), this suite starts the
generator repo's stub_publisher.py — the reference implementation of the
FROZEN wire contract (07-worksheet-crud-contract.md v0.2) over a local
filesystem store, with the real validate_worksheet.py as its write gate —
and lets editor.html talk to it over real HTTP + CORS via the ?api= override.
Nothing is mocked: every PUT is judged by the real validator, every version
token is a real file token, every banner comes from real server state.

Layout:
  - stub publisher   http://127.0.0.1:<stub_port>/api/agents/publisher
  - editor.html      http://127.0.0.1:<web_port>/editor.html?api=…&id=…
    (cross-origin on purpose — that is exactly the dev topology)

Seed data:
  - the known-good LESSON fixture from the generator repo's own conformance
    tests (tests/test_validator_contract.py — passes the validator with zero
    warnings), for the surgical scenarios;
  - a REAL generated worksheet (iteration-8-v0140 eval-0,
    G_reception_four-day-work-week) vendored under e2e/fixtures/ — its
    text.body is blank-line-separated, which create accepts (§5: both forms
    hash identically) — for the rich render scenario.

The generator repo checkout (stub + validator + fixtures) is located via
$CAPISH_GENERATOR_REPO, falling back to the known local checkout path.

Run:  python3 e2e/editor_stub_integration_e2e.py
"""
import copy
import functools
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

# The generator repo checkout is read-only for us — never litter it with
# bytecode caches (applies to the fixture import below and the stub child).
sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

ROOT = Path(__file__).resolve().parent.parent          # the editor repo
BASE = "/api/agents/publisher"
FIXTURE = ROOT / "e2e" / "fixtures" / "G_reception_four-day-work-week_2026-08-06.json"

DEFAULT_GEN_REPO = ("/private/tmp/claude-501/-Users-dnissimi-PycharmProjects-"
                    "Hilma-devops-ai-capish-content/e2a5f031-9686-4772-afa2-"
                    "f72f97ba87f5/scratchpad/wt3-stubrun")
GEN_REPO = Path(os.environ.get("CAPISH_GENERATOR_REPO", DEFAULT_GEN_REPO))
STUB = GEN_REPO / "skill" / "capish-content-generator" / "scripts" / "dev" / "stub_publisher.py"

if not STUB.exists():
    sys.exit("stub_publisher.py not found at {}\n"
             "Set CAPISH_GENERATOR_REPO to a generator repo checkout that "
             "contains skill/capish-content-generator/scripts/dev/stub_publisher.py"
             .format(STUB))

# The stub's own conformance fixtures: a lesson that passes the validator
# clean, plus the shared normalize/hash implementation (vw).
sys.path.insert(0, str(GEN_REPO / "tests"))
from test_validator_contract import BODY, lesson, vw  # noqa: E402

# Replacement passages for "teacher edited the Doc" drift — same ones the
# stub's conformance tests use (built only from the fixture's own words, so
# live-text re-validation stays inside the lexical envelope). Numbered `I. `
# per v0.15.6 (ADR-0006): high-school passages carry in-text numerals and
# the write gate enforces them.
LIVE2 = "I. Most people forgot half of the words after one week."
LIVE3 = ("I. People forget new words very fast. "
         "The study was repeated with a bigger group.")

# Editor edits typed in the UI. Both stay inside the fixture's lexical
# envelope; PROMPT2 is verbatim the conformance suite's drift-proof edit.
PROMPT2 = "What did the bigger study find?"
PROMPT4 = "How were the results written down?"


# ---------------------------------------------------------------- REST client
def api(port, method, path, body=None, headers=None):
    url = "http://127.0.0.1:{}{}{}".format(port, BASE, path)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        resp = urllib.request.urlopen(req, timeout=30)
        status, raw = resp.getcode(), resp.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    return status, json.loads(raw.decode("utf-8")) if raw else None


def if_match(sidecar_token=None, doc_token=None):
    bv = {}
    if sidecar_token is not None:
        bv["sidecar_token"] = sidecar_token
    if doc_token is not None:
        bv["doc_token"] = doc_token
    return {"If-Match": json.dumps(bv)}


class Stub:
    """The real stub publisher as a subprocess over a tmp store."""

    def __init__(self):
        self.store = Path(tempfile.mkdtemp(prefix="capish-stub-store-"))
        self.log = open(str(self.store.parent / (self.store.name + ".log")), "w")
        self.proc = subprocess.Popen(
            [sys.executable, str(STUB), "--root", str(self.store), "--port", "0"],
            stdout=subprocess.PIPE, stderr=self.log, text=True)
        line = self.proc.stdout.readline()
        if not line.startswith("LISTENING "):
            self.stop()
            raise RuntimeError("stub did not start: {!r}".format(line))
        self.port = int(line.split()[1])

    def create(self, slug, sidecar):
        status, out = api(self.port, "POST", "/ws", {"slug": slug, "sidecar": sidecar})
        assert status == 201, "create {} failed: {} {}".format(slug, status, out)
        return out

    def get(self, wsid):
        status, out = api(self.port, "GET", "/ws/" + wsid)
        assert status == 200, "get {} failed: {} {}".format(wsid, status, out)
        return out

    def passage_file(self, slug):
        hits = list(self.store.rglob(slug + ".passage.txt"))
        assert len(hits) == 1, "passage file for {}: {}".format(slug, hits)
        return hits[0]

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.log.close()
        shutil.rmtree(str(self.store), ignore_errors=True)


# ---------------------------------------------------------------- helpers
def wait_until(page, cond, msg, timeout_ms=10000):
    deadline = time.time() + timeout_ms / 1000.0
    while time.time() < deadline:
        if cond():
            return
        page.wait_for_timeout(100)
    raise AssertionError("timed out waiting for: " + msg)


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


class NetLog:
    """Observe (never intercept) the editor's real API traffic."""

    def __init__(self, page):
        self.responses = []
        page.on("response", self._on_response)

    def _on_response(self, response):
        if BASE in response.url:
            self.responses.append(response)

    def calls(self, method, suffix):
        return [r for r in self.responses
                if r.request.method == method and
                urllib.parse.urlparse(r.url).path.endswith(suffix)]


def open_editor(browser, web_port, stub, wsid):
    ctx = browser.new_context()
    page = ctx.new_page()
    net = NetLog(page)
    api_base = "http://127.0.0.1:{}{}".format(stub.port, BASE)
    page.goto("http://127.0.0.1:{}/editor.html?api={}&id={}".format(
        web_port, urllib.parse.quote(api_base, safe=""), wsid))
    try:
        page.wait_for_selector(".cp-header h1", timeout=10000)
    except Exception:
        raise AssertionError(
            "editor did not render a worksheet; page shows: " +
            page.locator("#main").inner_text()[:300])
    return ctx, page, net


def retype(page, path, text):
    """Edit-mode field replace: select-all, then type (or just clear)."""
    field = page.locator('[data-path="{}"]'.format(path))
    field.click()
    page.keyboard.press("ControlOrMeta+a")
    if text:
        page.keyboard.type(text)
    else:
        page.keyboard.press("Delete")
    return field

def savestate(page):
    return page.locator("#cp-savestate").inner_text()


# ---------------------------------------------------------------- tests
def test_1_render_real_worksheet(browser, web_port, stub):
    """Seed a REAL generated worksheet via REST create; everything renders."""
    sidecar = json.loads(FIXTURE.read_text(encoding="utf-8"))
    ws = stub.create("e2e_unseen", sidecar)
    check(ws["passage"]["in_sync"] is True, "fresh create must be in sync")

    ctx, page, net = open_editor(browser, web_port, stub, ws["worksheet_id"])
    try:
        check(page.locator(".cp-header h1").inner_text().strip() == sidecar["title"],
              "title not rendered")
        body = page.locator("#main").inner_text()
        for q in sidecar["questions"]:
            first_line = q["prompt"].splitlines()[0]
            check(first_line in body, "question missing: " + first_line)
        # passage: every server-normalized paragraph is on the page, read-only.
        # The in-text "I. " numeral prefix is lifted into the cp-pnum slot, so
        # match the paragraph text without it.
        for para in ws["passage"]["body"].split("\n"):
            text = re.sub(r"^[IVXLC]+\.\s+", "", para)
            check(text[:60] in body, "passage paragraph missing: " + text[:60])
        check(page.locator('[data-path="text.body"]').count() == 0,
              "passage must not be an editable field")
        check("read-only" in body, "read-only affordance text missing")
        # vocabulary chips (10 words incl. glosses on the real worksheet)
        check(page.locator(".cp-word").count() == len(sidecar["vocabulary"]),
              "vocabulary chips missing")
        for v in sidecar["vocabulary"]:
            check(v["word"] in body, "vocabulary word missing: " + v["word"])
        # Open in Google Docs button, wired to the server-issued doc link
        btn = page.locator("a.cp-docbtn")
        check(btn.count() == 1, "Open in Google Docs button missing")
        check(btn.get_attribute("href") == ws["links"]["doc_url"],
              "doc button href != links.doc_url")
        # even in edit mode the passage stays read-only, questions editable
        page.click("#cp-editmode")
        check(page.locator('.cp-passage[contenteditable="true"]').count() == 0,
              "passage became editable in edit mode")
        check(page.locator('[data-path="questions.0.prompt"]')
              .get_attribute("contenteditable") == "true",
              "question prompt not editable in edit mode")
    finally:
        ctx.close()


def test_2_autosave_roundtrip(browser, web_port, stub):
    """UI edit -> debounced PUT through the real stub -> store changed,
    review.status untouched, stamps not blessed."""
    ws = stub.create("e2e_l2", lesson())
    wsid = ws["worksheet_id"]
    ctx, page, net = open_editor(browser, web_port, stub, wsid)
    try:
        page.click("#cp-editmode")
        retype(page, "questions.1.prompt", PROMPT2)
        # stay in edit mode: the 900 ms autosave debounce must fire on its own
        wait_until(page, lambda: len(net.calls("PUT", "/ws/" + wsid)) >= 1,
                   "autosave PUT to the real stub")
        wait_until(page, lambda: "All changes saved" in savestate(page),
                   "saved state after autosave")
        puts = net.calls("PUT", "/ws/" + wsid)
        check(len(puts) == 1, "expected exactly one PUT, saw {}".format(len(puts)))
        check(puts[0].status == 200, "real stub rejected the PUT: {}".format(puts[0].status))
        sent = json.loads(puts[0].request.post_data)
        check(list(sent.keys()) == ["sidecar"], "PUT body must be {sidecar}")
        hdrs = puts[0].request.all_headers()
        check(json.loads(hdrs.get("if-match", "{}")) ==
              {"sidecar_token": ws["version"]["sidecar_token"],
               "doc_token": ws["version"]["doc_token"]},
              "If-Match must carry the tokens from the load-time GET")
    finally:
        ctx.close()

    stored = stub.get(wsid)
    sc = stored["sidecar"]
    check(sc["questions"][1]["prompt"] == PROMPT2, "edit not in the store")
    check(sc["review"]["status"] == "draft", "review.status must not change on update")
    check("checked_by" not in sc["review"], "update must not stamp checked_by")
    check(sc["text"]["body_hash"] == vw.body_hash(BODY),
          "questions-only update must not restamp body_hash")
    check(stored["version"]["sidecar_token"] != ws["version"]["sidecar_token"],
          "sidecar_token must advance after the write")
    check(stored["passage"]["in_sync"] is True, "unchanged Doc must stay in sync")


def test_3_concurrent_stale_retry(browser, web_port, stub):
    """A second writer bumps the worksheet mid-session; the editor's
    STALE_VERSION retry-once path merges and lands the edit."""
    ws = stub.create("e2e_l3", lesson())
    wsid = ws["worksheet_id"]
    ctx, page, net = open_editor(browser, web_port, stub, wsid)
    try:
        # concurrent writer (chat session): rename via direct REST PUT
        other = copy.deepcopy(ws["sidecar"])
        other["title"] = "Lesson 1: Forgetting Fast — Renamed by Chat"
        status, bumped = api(stub.port, "PUT", "/ws/" + wsid, {"sidecar": other},
                             headers=if_match(ws["version"]["sidecar_token"]))
        check(status == 200, "concurrent PUT failed: {} {}".format(status, bumped))
        fresh_token = bumped["version"]["sidecar_token"]
        check(fresh_token != ws["version"]["sidecar_token"], "token must move")

        # teacher edit in the UI on the now-stale editor state
        page.click("#cp-editmode")
        retype(page, "questions.3.prompt", PROMPT4)
        page.click("#cp-editmode")  # Done editing -> immediate flush
        wait_until(page, lambda: len(net.calls("PUT", "/ws/" + wsid)) >= 2,
                   "retry PUT after STALE_VERSION")
        wait_until(page, lambda: "All changes saved" in savestate(page),
                   "saved state after the merge retry")
        puts = net.calls("PUT", "/ws/" + wsid)
        check(len(puts) == 2, "expected stale PUT + one retry, saw {}".format(len(puts)))

        # exact STALE_VERSION shape the real stub emits (§6: details IS the
        # current Worksheet, not wrapped)
        check(puts[0].status == 409, "first PUT should be 409 stale")
        err = puts[0].json()["error"]
        check(err["code"] == "STALE_VERSION", "code: {}".format(err["code"]))
        check("stale" in err["message"], "message should say stale: " + err["message"])
        details = err["details"]
        check(sorted(details.keys()) ==
              ["links", "meta", "passage", "sidecar", "version", "worksheet_id"],
              "details must be the bare Worksheet resource, got keys: {}"
              .format(sorted(details.keys())))
        check(details["version"]["sidecar_token"] == fresh_token,
              "details must carry the fresh token")
        check(details["sidecar"]["title"] == other["title"],
              "details must carry the other writer's content")

        # the editor's tolerant parsing consumed that shape: retry used the
        # fresh token and merged both changes
        check(puts[1].status == 200, "retry PUT should land: {}".format(puts[1].status))
        retry_hdrs = puts[1].request.all_headers()
        check(json.loads(retry_hdrs.get("if-match", "{}"))["sidecar_token"] == fresh_token,
              "retry must re-issue with the token from details")
        retry_sc = json.loads(puts[1].request.post_data)["sidecar"]
        check(retry_sc["title"] == other["title"], "other writer's change lost in merge")
        check(retry_sc["questions"][3]["prompt"] == PROMPT4, "teacher's edit lost in merge")
        check(other["title"] in page.locator(".cp-header h1").inner_text(),
              "merged title not shown in the editor")
    finally:
        ctx.close()

    stored = stub.get(wsid)
    check(stored["sidecar"]["title"] == other["title"], "store lost the rename")
    check(stored["sidecar"]["questions"][3]["prompt"] == PROMPT4,
          "store lost the teacher's edit")


def test_4_doc_drift_banner(browser, web_port, stub):
    """Teacher rewrote the Doc (the stub's .passage.txt) -> Doc-wins banner;
    question editing still works and does not bless the drift."""
    ws = stub.create("e2e_l4", lesson())
    wsid = ws["worksheet_id"]
    stub.passage_file("e2e_l4").write_text(LIVE2 + "\n", encoding="utf-8")

    ctx, page, net = open_editor(browser, web_port, stub, wsid)
    try:
        banner = page.locator("#cp-insync")
        check(banner.count() == 1, "in_sync/Doc-wins banner missing")
        check("the Doc is the source of truth" in banner.inner_text(),
              "banner wording wrong: " + banner.inner_text())
        # the editor lifts the leading `I. ` into the margin-numeral slot, so
        # match the numeral-stripped body (same treatment as test_1)
        check(re.sub(r"^[IVXLC]+\.\s+", "", LIVE2)
              in page.locator("#main").inner_text(),
              "live (drifted) Doc text must be what renders")
        # questions still editable and savable against the LIVE text
        page.click("#cp-editmode")
        retype(page, "questions.1.prompt", PROMPT2)
        wait_until(page, lambda: len(net.calls("PUT", "/ws/" + wsid)) >= 1,
                   "autosave PUT during drift")
        wait_until(page, lambda: "All changes saved" in savestate(page),
                   "questions-only save must not conflict with Doc drift")
        check(page.locator("#cp-insync").count() == 1,
              "Doc-wins banner must survive the save")
    finally:
        ctx.close()

    stored = stub.get(wsid)
    check(stored["sidecar"]["questions"][1]["prompt"] == PROMPT2, "edit not stored")
    check(stored["sidecar"]["text"]["body_hash"] == vw.body_hash(BODY),
          "a questions-only update must NOT bless the drifted Doc")
    check(stored["passage"]["in_sync"] is False, "drift must remain visible")


def test_5_approve_blesses(browser, web_port, stub):
    """Approve: the real stub restamps body_hash to the live Doc (bless) and
    the editor reflects the approved state."""
    ws = stub.create("e2e_l5", lesson())
    wsid = ws["worksheet_id"]
    stub.passage_file("e2e_l5").write_text(LIVE3 + "\n", encoding="utf-8")

    ctx, page, net = open_editor(browser, web_port, stub, wsid)
    try:
        page.click("#cp-done")
        wait_until(page, lambda: len(net.calls("POST", "/status")) >= 1,
                   "POST /ws/{id}/status")
        posts = net.calls("POST", "/status")
        check(posts[0].status == 200, "approve refused: {}".format(posts[0].status))
        wait_until(page, lambda: "Approved" in page.locator("#cp-overlay").inner_text(),
                   "approved modal")
        check("stub-user" in page.locator("#cp-overlay").inner_text(),
              "modal should name the server-stamped approver")
        check("approved" in page.locator(".cp-footer").inner_text(),
              "footer must show the blessed status")
        check(page.locator(".cp-chip.green").inner_text() == "approved",
              "status chip must flip to approved")
        check(len(net.calls("PUT", "/ws/" + wsid)) == 0,
              "a clean approve must not issue a PUT")
    finally:
        ctx.close()

    stored = stub.get(wsid)
    sc = stored["sidecar"]
    check(sc["review"]["status"] == "approved", "store not approved")
    check(sc["review"]["checked_by"] == "stub-user", "checked_by not stamped")
    check(sc["review"]["checked_on"], "checked_on not stamped")
    check(sc["text"]["body_hash"] == vw.body_hash(LIVE3),
          "approve must bless (restamp) the live Doc hash")
    check(stored["passage"]["in_sync"] is True, "blessed pair must be in sync")
    check(stored["meta"]["status"] == "approved", "meta.status mirror wrong")


def test_6_validation_refusal(browser, web_port, stub):
    """Blank a definitive answer_key in the UI -> the REAL validator refuses
    (422), the editor shows the report and keeps the edit; store unchanged."""
    ws = stub.create("e2e_l6", lesson())
    wsid = ws["worksheet_id"]
    ctx, page, net = open_editor(browser, web_port, stub, wsid)
    try:
        page.click("#cp-editmode")
        retype(page, "questions.1.answer_key", "")   # blank the key
        page.click("#cp-editmode")                   # Done -> immediate flush
        wait_until(page, lambda: len(net.calls("PUT", "/ws/" + wsid)) >= 1,
                   "PUT carrying the bad edit")
        puts = net.calls("PUT", "/ws/" + wsid)
        check(puts[0].status == 422, "real validator should refuse: {}".format(puts[0].status))
        err = puts[0].json()["error"]
        check(err["code"] == "VALIDATION_FAILED", "code: {}".format(err["code"]))

        wait_until(page, lambda: page.locator("#cp-valreport").count() == 1,
                   "validation report card")
        card = page.locator("#cp-valreport").inner_text()
        # the real validator emits plain-string failures — the message must
        # actually reach the teacher
        check("definitive but has no key" in card,
              "real failure text not shown; card says: " + card[:200])
        check("Not saved" in savestate(page),
              "save state should flag the refusal: " + savestate(page))
        # the teacher's (bad) edit stays in the form for fixing
        field = page.locator('[data-path="questions.1.answer_key"]')
        check(field.inner_text().strip() == "", "the blanked key must stay in the form")
    finally:
        ctx.close()

    stored = stub.get(wsid)
    check(stored["sidecar"]["questions"][1]["answer_key"] ==
          ws["sidecar"]["questions"][1]["answer_key"],
          "store must be untouched by the refused write")
    check(stored["version"]["sidecar_token"] == ws["version"]["sidecar_token"],
          "version token must not move on a refused write")


# ---------------------------------------------------------------- runner
class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def main():
    handler = functools.partial(QuietHandler, directory=str(ROOT))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    web_port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    stub = Stub()
    tests = [
        ("real worksheet renders: title, questions, vocab, read-only passage",
         test_1_render_real_worksheet),
        ("autosave PUT through the real stub; status/stamps untouched",
         test_2_autosave_roundtrip),
        ("concurrent writer -> STALE_VERSION shape + retry-once merge",
         test_3_concurrent_stale_retry),
        ("Doc drift -> Doc-wins banner; questions still editable",
         test_4_doc_drift_banner),
        ("approve -> real bless: restamped hash, approved state shown",
         test_5_approve_blesses),
        ("real validator refusal -> report shown, edit kept, store unchanged",
         test_6_validation_refusal),
    ]
    failures = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for name, fn in tests:
                try:
                    fn(browser, web_port, stub)
                    print("PASS  " + name)
                except Exception as exc:  # noqa: BLE001 — report and continue
                    failures.append((name, exc))
                    print("FAIL  {}\n      {}".format(name, exc))
            browser.close()
    finally:
        stub.stop()
        httpd.shutdown()

    print("\n{}/{} passed".format(len(tests) - len(failures), len(tests)))
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
