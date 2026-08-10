#!/usr/bin/env python3
"""E2E tests for editor.html — the v0.15 REST client of the content server.

The editor is served from a local HTTP server; every call to the contract
base path (/api/agents/publisher) is route-intercepted in Playwright and
answered with contract-shaped fixtures (07-worksheet-crud-contract.md v0.2).
No real server, no Google APIs.

Run:  python3 e2e/editor_v015_e2e.py
"""
import copy
import functools
import http.server
import json
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
BASE = "/api/agents/publisher"
WS_ID = "w123"


# ---------------------------------------------------------------- fixtures
def make_worksheet():
    """A contract-shaped Worksheet (§1)."""
    return {
        "worksheet_id": WS_ID,
        "sidecar": {
            "title": "Urban Heat Islands",
            "kind": "reception",
            "topic": "urban heat",
            "position": {"stage": "high", "module": "G", "track": "4-5", "cefr": "B2"},
            "opening_instruction": "Read the text and answer the questions.",
            "questions": [
                {"n": 1, "type": "multiple-choice",
                 "prompt": "What is the main idea of the text?",
                 "points": 20, "definitive": True,
                 "options": [
                     {"text": "Cities are warmer than their surroundings", "is_correct": True},
                     {"text": "Cities are colder at night", "is_correct": False},
                     {"text": "Parks make cities warmer", "is_correct": False},
                     {"text": "Rain avoids big cities", "is_correct": False}]},
                {"n": 2, "type": "open",
                 "prompt": "According to paragraph II, why do cities stay warm at night?",
                 "points": 20, "definitive": True,
                 "answer_key": "Concrete and asphalt release stored heat.",
                 "answer_line_count": 3},
                {"n": 3, "type": "open",
                 "prompt": "Suggest one way a city can cool itself.",
                 "points": 20, "definitive": True,
                 "answer_key": "Planting trees / green roofs."}],
            "vocabulary": [
                {"word": "heat", "status": "new", "band": "Band II", "gloss_he": "חום"},
                {"word": "surface", "status": "reused"}],
            "focus_structures": [
                {"category": "comparatives", "student_label": "Comparing with -er / more",
                 "instances": ["warmer than the countryside"],
                 "notice": "We add -er to short adjectives.",
                 "term_he": "השוואה"}],
            "text": {"drive_file_id": "doc123", "body_hash": "sha256:abc",
                     "word_count": 42, "paragraph_count": 2,
                     "genre": "expository", "hook": "why cities sizzle",
                     "source": "original",
                     # asphalt: glossed but NOT in vocabulary[]
                     # heat: glossed AND a "new" vocabulary word
                     # store: glossed lemma appearing inflected ("stored")
                     "glossed_words": [{"word": "asphalt", "gloss": "אספלט"},
                                       {"word": "heat", "gloss": "חום"},
                                       {"word": "store", "gloss": "לאחסן"}]},
            "review": {"status": "draft"},
            "validation": {"schema_valid": True, "keys_complete": True,
                           "lexical_envelope": {"in_envelope_ratio": 0.97},
                           "validated_at": "2026-08-09"},
            "generation": {"model": "opus", "generated_at": "2026-08-09",
                           "skill_version": "0.15.0", "channel": "production"},
        },
        "passage": {
            "doc_file_id": "doc123",
            # high-school wire form: the numeral is IN the text (I. / II. …)
            "body": ("I. Cities are often warmer than the countryside around them.\n"
                     "II. At night, concrete and asphalt release the heat they stored during the day."),
            "live_hash": "sha256:abc", "in_sync": True, "doc_missing": False},
        "version": {"sidecar_token": "s1", "doc_token": "d1"},
        "links": {"editor_url": "https://capish.me/api/agents/publisher/editor?id=w123",
                  "doc_url": "https://docs.google.com/document/d/doc123/edit"},
        "meta": {"folder_path": ["High School — Bagrut (10–12)", "Module G"],
                 "modified_time": "2026-08-09T10:00:00Z", "status": "draft"},
    }


def error_body(code, message, details=None):
    err = {"code": code, "message": message}
    if details is not None:
        err["details"] = details
    return {"error": err}


# ---------------------------------------------------------------- stub API
class StubApi:
    """Route handler answering the contract's REST surface with scripted
    responses. Captures every request for assertions."""

    def __init__(self, worksheet, put_script=None, post_script=None):
        self.worksheet = worksheet
        self.put_script = list(put_script or [])
        self.post_script = list(post_script or [])
        self.gets, self.puts, self.posts = [], [], []

    def handler(self, route):
        req = route.request
        path = urlparse(req.url).path

        def fulfill(status, body):
            route.fulfill(status=status, content_type="application/json",
                          body=json.dumps(body))

        if path == f"{BASE}/ws/{WS_ID}" and req.method == "GET":
            self.gets.append({"headers": req.headers})
            fulfill(200, self.worksheet)
        elif path == f"{BASE}/ws/{WS_ID}" and req.method == "PUT":
            self.puts.append({"headers": req.headers,
                              "body": json.loads(req.post_data or "{}")})
            status, body = (self.put_script.pop(0) if self.put_script
                            else (200, self.worksheet))
            fulfill(status, body)
        elif path == f"{BASE}/ws/{WS_ID}/status" and req.method == "POST":
            self.posts.append({"headers": req.headers,
                               "body": json.loads(req.post_data or "{}")})
            status, body = (self.post_script.pop(0) if self.post_script
                            else (200, self.worksheet))
            fulfill(status, body)
        else:
            fulfill(404, error_body("NOT_FOUND", f"no route: {req.method} {path}"))


# ---------------------------------------------------------------- helpers
def wait_until(page, cond, msg, timeout_ms=8000):
    deadline = time.time() + timeout_ms / 1000.0
    while time.time() < deadline:
        if cond():
            return
        page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for: {msg}")


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def open_editor(browser, port, api, with_csrf=False):
    ctx = browser.new_context()
    if with_csrf:
        ctx.add_cookies([{"name": "csrf", "value": "tok123",
                          "url": f"http://127.0.0.1:{port}"}])
    ctx.route(f"**{BASE}/**", api.handler)
    page = ctx.new_page()
    page.goto(f"http://127.0.0.1:{port}/editor.html?id={WS_ID}")
    page.wait_for_selector(".cp-header h1")
    return ctx, page


def edit_first_prompt(page, suffix=" EDITED"):
    page.click("#cp-editmode")  # enter edit mode
    field = page.locator('[data-path="questions.0.prompt"]')
    field.click()
    page.keyboard.press("End")
    page.keyboard.type(suffix)
    page.click("#cp-editmode")  # Done editing -> flushes the save immediately


def savestate(page):
    return page.locator("#cp-savestate").inner_text()


# ---------------------------------------------------------------- tests
def test_1_load_renders(browser, port):
    api = StubApi(make_worksheet())
    ctx, page = open_editor(browser, port, api)
    try:
        check(page.locator(".cp-header h1").inner_text().strip() == "Urban Heat Islands",
              "title not rendered")
        body = page.locator("#main").inner_text()
        for prompt in ("What is the main idea of the text?",
                       "why do cities stay warm at night?",
                       "Suggest one way a city can cool itself."):
            check(prompt in body, f"question missing: {prompt}")
        for para in ("Cities are often warmer than the countryside",
                     "concrete and asphalt release the heat"):
            check(para in body, f"passage paragraph missing: {para}")
        check("Language in This Text" in body, "focus_structures card missing")
        check("Teacher Answer Key" in body, "answer-key card missing")
        # passage is READ-ONLY: no editable field is bound to text.body
        check(page.locator('[data-path="text.body"]').count() == 0,
              "passage must not be an editable field")
        doc_link = page.locator("a.cp-docbtn")
        check(doc_link.count() == 1, "Open in Google Docs button missing")
        check(doc_link.get_attribute("href") == "https://docs.google.com/document/d/doc123/edit",
              "doc button href wrong")
        check(doc_link.get_attribute("target") == "_blank", "doc button must open a new tab")
        # even in edit mode, the passage stays read-only while questions edit
        page.click("#cp-editmode")
        check(page.locator('.cp-passage[contenteditable="true"]').count() == 0,
              "passage became editable in edit mode")
        check(page.locator('[data-path="questions.0.prompt"]').get_attribute("contenteditable") == "true",
              "question prompt not editable in edit mode")
    finally:
        ctx.close()


def test_1b_intext_numerals_and_glossing(browser, port):
    """In-text Roman numerals land in the cp-pnum slot (never doubled, never
    vocab-matched); glossed_words get the .glossed affordance + tooltip."""
    api = StubApi(make_worksheet())
    ctx, page = open_editor(browser, port, api)
    try:
        paras_loc = page.locator(".cp-para")
        pnums = page.locator(".cp-para .cp-pnum")
        check(paras_loc.count() == 2, "expected 2 passage paragraphs")
        check(pnums.count() == 2, "each numbered paragraph must get a cp-pnum")
        check(pnums.nth(0).inner_text() == "I", "first numeral must be the in-text I")
        check(pnums.nth(1).inner_text() == "II", "second numeral must be the in-text II")
        # (a) no double numeral: the "I. " prefix is stripped from the body
        p1 = paras_loc.nth(0).inner_text()
        p2 = paras_loc.nth(1).inner_text()
        check("I." not in p1, f"numeral prefix not stripped (doubled): {p1[:40]!r}")
        check("II." not in p2, f"numeral prefix not stripped (doubled): {p2[:40]!r}")
        check("Cities are often warmer" in p1, "paragraph text lost while stripping")
        check("At night, concrete" in p2, "paragraph text lost while stripping")
        # (b) the stripped numeral is never vocab-highlighted
        check(page.locator(".cp-pnum a").count() == 0,
              "numeral must not be wrapped in a vocab anchor")
        vhits = page.locator(".cp-para a.vhit")
        for i in range(vhits.count()):
            t = vhits.nth(i).inner_text().strip()
            check(not re.fullmatch(r"[IVXLC]+", t), f"numeral vocab-highlighted: {t!r}")
        # (c) glossed word that is ALSO vocabulary: combined classes, tooltip
        # AND the chip-link behavior all on one anchor
        heat = page.locator(".cp-para a.vhit.new.glossed")
        check(heat.count() == 1, "vocab+glossed combined hit missing for 'heat'")
        check(heat.inner_text() == "heat", f"wrong combined hit: {heat.inner_text()!r}")
        check(heat.get_attribute("title") == "חום", "gloss tooltip missing on combined hit")
        check(heat.get_attribute("href") == "#vw-0", "chip link lost on combined hit")
        # (d) glossed-but-not-vocabulary words are still wrapped (asphalt),
        # and inflected forms match via the same machinery (store -> stored)
        spans = page.locator(".cp-para span.glossed")
        by_text = {spans.nth(i).inner_text(): spans.nth(i).get_attribute("title")
                   for i in range(spans.count())}
        check("asphalt" in by_text, f"non-vocab glossed word not wrapped; got {by_text}")
        check(by_text["asphalt"] == "אספלט", "tooltip wrong on non-vocab glossed word")
        check("stored" in by_text, "inflected form of glossed lemma not wrapped")
        check(by_text["stored"] == "לאחסן", "tooltip wrong on inflected glossed hit")
        # the gloss strip below the passage is unchanged
        strip = page.locator(".cp-gloss-list")
        check(strip.count() == 1, "gloss strip below the passage missing")
        for w in ("asphalt", "heat", "store"):
            check(w in strip.inner_text(), f"gloss strip lost {w!r}")
    finally:
        ctx.close()


def test_1c_legacy_autonumbering(browser, port):
    """(e) legacy unnumbered passages keep today's behavior exactly: auto
    Roman numerals in the anchored (lesson) layout, no numerals otherwise;
    and when in-text numerals exist they win over the computed ones."""
    legacy = make_worksheet()
    legacy["passage"]["body"] = (
        "Cities are often warmer than the countryside around them.\n"
        "At night, concrete and asphalt release the heat they stored during the day.")
    legacy["sidecar"]["questions"][0]["after_paragraph"] = 1   # lesson layout
    api = StubApi(legacy)
    ctx, page = open_editor(browser, port, api)
    try:
        pnums = page.locator(".cp-para .cp-pnum")
        check(pnums.count() == 2, "legacy anchored passage must auto-number")
        check(pnums.nth(0).inner_text() == "I", "auto numeral I missing")
        check(pnums.nth(1).inner_text() == "II", "auto numeral II missing")
        check("Cities are often warmer" in page.locator(".cp-para").nth(0).inner_text(),
              "legacy paragraph text must be untouched")
    finally:
        ctx.close()

    flat = make_worksheet()
    flat["passage"]["body"] = legacy["passage"]["body"]        # unnumbered, no anchors
    api2 = StubApi(flat)
    ctx2, page2 = open_editor(browser, port, api2)
    try:
        check(page2.locator(".cp-para").count() == 2, "flat passage must render")
        check(page2.locator(".cp-para .cp-pnum").count() == 0,
              "unnumbered flat passage must stay numeral-free (current behavior)")
    finally:
        ctx2.close()

    # in-text numerals win over the computed roman(i+1) in the lesson layout
    shifted = make_worksheet()
    shifted["passage"]["body"] = (
        "II. Cities are often warmer than the countryside around them.\n"
        "III. At night, concrete and asphalt release the heat they stored during the day.")
    shifted["sidecar"]["questions"][0]["after_paragraph"] = 1
    api3 = StubApi(shifted)
    ctx3, page3 = open_editor(browser, port, api3)
    try:
        pnums3 = page3.locator(".cp-para .cp-pnum")
        check(pnums3.nth(0).inner_text() == "II",
              "in-text numeral must beat the computed one")
        check(pnums3.nth(1).inner_text() == "III",
              "in-text numeral must beat the computed one")
    finally:
        ctx3.close()


def test_2_save_put_ifmatch_stripped_status(browser, port):
    updated = make_worksheet()
    updated["version"] = {"sidecar_token": "s2", "doc_token": "d1"}
    api = StubApi(make_worksheet(), put_script=[(200, updated)])
    ctx, page = open_editor(browser, port, api, with_csrf=True)
    try:
        # force a UI-state status divergence: the save must strip it
        page.evaluate("__capishState.ws.review.status = 'approved'")
        edit_first_prompt(page)
        wait_until(page, lambda: len(api.puts) == 1, "PUT to /ws/{id}")
        wait_until(page, lambda: "All changes saved" in savestate(page), "saved state")
        put = api.puts[0]
        check(json.loads(put["headers"].get("if-match", "{}")) ==
              {"sidecar_token": "s1", "doc_token": "d1"},
              f"If-Match wrong: {put['headers'].get('if-match')}")
        check(put["headers"].get("x-csrf-token") == "tok123",
              "csrf cookie not echoed into X-CSRF-Token")
        sc = put["body"]["sidecar"]
        check(sc["review"]["status"] == "draft",
              f"review.status not stripped back to stored value: {sc['review']['status']}")
        check("EDITED" in sc["questions"][0]["prompt"], "edited prompt not in PUT body")
        check("body" not in sc.get("text", {}), "sidecar.text.body must never be sent")
        check(list(put["body"].keys()) == ["sidecar"], "PUT body must be {sidecar}")
    finally:
        ctx.close()


def test_3_stale_version_retry_once(browser, port):
    current = make_worksheet()
    current["sidecar"]["title"] = "Renamed by chat"
    current["version"] = {"sidecar_token": "s5", "doc_token": "d5"}
    after = copy.deepcopy(current)
    after["version"] = {"sidecar_token": "s6", "doc_token": "d5"}
    api = StubApi(make_worksheet(), put_script=[
        (409, error_body("STALE_VERSION", "version token is stale", details=current)),
        (200, after)])
    ctx, page = open_editor(browser, port, api)
    try:
        edit_first_prompt(page)
        wait_until(page, lambda: len(api.puts) == 2, "retry PUT after STALE_VERSION")
        wait_until(page, lambda: "All changes saved" in savestate(page), "saved after retry")
        retry = api.puts[1]
        check(json.loads(retry["headers"].get("if-match", "{}")) ==
              {"sidecar_token": "s5", "doc_token": "d5"},
              "retry must use the fresh version from details")
        sc = retry["body"]["sidecar"]
        check(sc["title"] == "Renamed by chat", "other session's change lost in the merge")
        check("EDITED" in sc["questions"][0]["prompt"], "teacher's edit lost in the merge")
        check("Renamed by chat" in page.locator(".cp-header h1").inner_text(),
              "merged content not shown after retry")
    finally:
        ctx.close()


def test_3b_stale_twice_banner(browser, port):
    current1 = make_worksheet()
    current1["sidecar"]["title"] = "Renamed by chat"
    current1["version"] = {"sidecar_token": "s5", "doc_token": "d5"}
    current2 = make_worksheet()
    current2["sidecar"]["title"] = "Renamed twice"
    current2["version"] = {"sidecar_token": "s7", "doc_token": "d7"}
    api = StubApi(make_worksheet(), put_script=[
        (409, error_body("STALE_VERSION", "stale", details=current1)),
        (409, error_body("STALE_VERSION", "stale again", details=current2))])
    ctx, page = open_editor(browser, port, api)
    try:
        edit_first_prompt(page)
        wait_until(page, lambda: page.locator("#cp-stale").count() == 1, "stale banner")
        banner = page.locator("#cp-stale").inner_text()
        check("Someone else saved" in banner and "reloaded latest" in banner,
              f"banner wording wrong: {banner}")
        page.wait_for_timeout(1600)  # longer than the save debounce
        check(len(api.puts) == 2, f"must retry exactly once, saw {len(api.puts)} PUTs")
        check("Renamed twice" in page.locator(".cp-header h1").inner_text(),
              "latest server content not reloaded")
        check("EDITED" in page.locator('[data-path="questions.0.prompt"]').inner_text(),
              "teacher's pending edit lost after reload")
    finally:
        ctx.close()


def test_4_validation_failed_keeps_edits(browser, port):
    report = {"ok": False,
              "failures": [{"code": "points_total", "message": "points must sum to 100"}],
              "warnings": [{"message": "paragraph II is long"}]}
    api = StubApi(make_worksheet(), put_script=[
        (422, error_body("VALIDATION_FAILED", "validation failed", details=report))])
    ctx, page = open_editor(browser, port, api)
    try:
        edit_first_prompt(page)
        wait_until(page, lambda: page.locator("#cp-valreport").count() == 1,
                   "validation report card")
        card = page.locator("#cp-valreport").inner_text()
        check("points must sum to 100" in card, "failure message not shown")
        check("paragraph II is long" in card, "warning not shown")
        check("EDITED" in page.locator('[data-path="questions.0.prompt"]').inner_text(),
              "teacher's edits lost from the form")
        check("Not saved" in savestate(page), f"save state should flag failure: {savestate(page)}")
    finally:
        ctx.close()


def test_5_approve_posts_status(browser, port):
    blessed = make_worksheet()
    blessed["sidecar"]["review"] = {"status": "approved",
                                    "checked_by": "teacher@hilma.tech",
                                    "checked_on": "2026-08-09"}
    blessed["meta"]["status"] = "approved"
    blessed["version"] = {"sidecar_token": "s2", "doc_token": "d1"}
    api = StubApi(make_worksheet(), post_script=[(200, blessed)])
    ctx, page = open_editor(browser, port, api, with_csrf=True)
    try:
        page.click("#cp-done")
        wait_until(page, lambda: len(api.posts) == 1, "POST to /ws/{id}/status")
        post = api.posts[0]
        check(post["body"] == {"status": "approved",
                               "base_version": {"sidecar_token": "s1", "doc_token": "d1"}},
              f"approve body wrong: {post['body']}")
        check(post["headers"].get("x-csrf-token") == "tok123",
              "csrf token missing on approve")
        wait_until(page, lambda: "Approved" in page.locator("#cp-overlay").inner_text(),
                   "approved modal")
        check("approved" in page.locator(".cp-footer").inner_text(),
              "blessed status not reflected on the page")
        check(len(api.puts) == 0, "clean approve must not issue a PUT")
    finally:
        ctx.close()

    # DOC_MISSING refusal explains that the Doc must exist
    api2 = StubApi(make_worksheet(), post_script=[
        (409, error_body("DOC_MISSING", "the passage Doc is gone"))])
    ctx2, page2 = open_editor(browser, port, api2)
    try:
        page2.click("#cp-done")
        wait_until(page2, lambda: len(api2.posts) == 1, "POST despite missing doc")
        wait_until(page2, lambda: "Doc is missing" in page2.locator("#cp-overlay").inner_text(),
                   "DOC_MISSING explanation modal")
        check("approve" in page2.locator("#cp-overlay").inner_text().lower(),
              "modal should explain approval needs the Doc")
    finally:
        ctx2.close()


def test_6_in_sync_and_doc_missing_banners(browser, port):
    drifted = make_worksheet()
    drifted["passage"]["in_sync"] = False
    drifted["passage"]["live_hash"] = "sha256:other"
    api = StubApi(drifted)
    ctx, page = open_editor(browser, port, api)
    try:
        banner = page.locator("#cp-insync")
        check(banner.count() == 1, "in_sync banner missing")
        check("the Doc is the source of truth" in banner.inner_text(),
              f"in_sync banner wording wrong: {banner.inner_text()}")
        # non-blocking: editing still available
        page.click("#cp-editmode")
        check(page.locator('[data-path="questions.0.prompt"]').get_attribute("contenteditable") == "true",
              "in_sync banner must not block editing")
    finally:
        ctx.close()

    gone = make_worksheet()
    gone["passage"] = {"doc_file_id": "doc123", "in_sync": False, "doc_missing": True}
    api2 = StubApi(gone)
    ctx2, page2 = open_editor(browser, port, api2)
    try:
        banner2 = page2.locator("#cp-docmissing")
        check(banner2.count() == 1, "doc_missing banner missing")
        check("reopen the chat session to restore it" in banner2.inner_text(),
              f"doc_missing wording wrong: {banner2.inner_text()}")
        body = page2.locator("#main").inner_text()
        check("What is the main idea of the text?" in body,
              "questions must still render without the Doc")
        page2.click("#cp-editmode")
        check(page2.locator('[data-path="questions.0.prompt"]').get_attribute("contenteditable") == "true",
              "question editing must still be allowed without the Doc")
    finally:
        ctx2.close()


# ---------------------------------------------------------------- runner
class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def main():
    handler = functools.partial(QuietHandler, directory=str(ROOT))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    tests = [
        ("load renders title, questions, read-only passage", test_1_load_renders),
        ("in-text numerals + glossed-word highlighting", test_1b_intext_numerals_and_glossing),
        ("legacy auto-numbering unchanged; in-text numeral wins", test_1c_legacy_autonumbering),
        ("save: PUT + If-Match + stripped review.status + CSRF", test_2_save_put_ifmatch_stripped_status),
        ("STALE_VERSION: re-apply edits, retry once", test_3_stale_version_retry_once),
        ("STALE_VERSION twice: banner, no third PUT", test_3b_stale_twice_banner),
        ("VALIDATION_FAILED: report shown, edits kept", test_4_validation_failed_keeps_edits),
        ("approve POSTs /status with base_version; DOC_MISSING explained", test_5_approve_posts_status),
        ("in_sync:false and doc_missing banners", test_6_in_sync_and_doc_missing_banners),
    ]
    failures = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for name, fn in tests:
            try:
                fn(browser, port)
                print(f"PASS  {name}")
            except Exception as exc:  # noqa: BLE001 — report and continue
                failures.append((name, exc))
                print(f"FAIL  {name}\n      {exc}")
        browser.close()
    httpd.shutdown()

    print(f"\n{len(tests) - len(failures)}/{len(tests)} passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
