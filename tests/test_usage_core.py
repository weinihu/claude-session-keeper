"""Usage: emails per account, current account, exact reset times from transcripts."""
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "claude_sessions.py"
H = 3600 * 1000


def iso(ms):
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).isoformat().replace("+00:00", "Z")


class UsageCoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        b = Path(self.tmp.name)
        self.now = int(time.time() * 1000)
        app, vault, proj = b / "Claude", b / "vault", b / "projects" / "-demo"
        for p in (app / "claude-code-sessions" / "acc" / "org-a", vault, proj, b / "nobackups"):
            p.mkdir(parents=True)
        (app / "config.json").write_text(json.dumps({"lastKnownAccountUuid": "acc"}))
        now = self.now
        # A signed in 30 h ago and hit the weekly limit; B signed in 2 h ago (latest sample = current)
        samples = [
            {"t": now - 30 * H + 5 * 60000, "org": "org-a", "u": {"fh": 40, "sd": 90}},
            {"t": now - 29 * H, "org": "org-a", "u": {"fh": 60, "sd": 100}},
            {"t": now - 28 * H, "org": "org-a", "u": {"fh": 70, "sd": 100}},
            {"t": now - 2 * H + 5 * 60000, "org": "org-b", "u": {"fh": 10, "sd": 20}},
            {"t": now - 1 * H, "org": "org-b", "u": {"fh": 30, "sd": 22}},
        ]
        (app / "plan-usage-history.json").write_text(json.dumps({"version": 2, "samples": samples}))
        self.weekly_reset_a = now + 2 * 24 * H      # Claude said: A's week resets in 2 days
        lines = [
            {"type": "attachment", "timestamp": iso(now - 30 * H), "userEmail": 1,
             "rendered": "# userEmail\nThe user's email address is a@example.com. Use it only..."},
            {"type": "attachment", "timestamp": iso(now - 29 * H - 10 * 60000), "userEmail": 1,
             "rendered": "The user's email address is a@example.com."},
            {"type": "assistant", "timestamp": iso(now - 29 * H),
             "apiErrorParams": {"rate_limit_info": {"rateLimitType": "seven_day", "status": "rejected",
                                                    "resetsAt": (self.weekly_reset_a - 7 * 24 * H) // 1000}}},
            {"type": "attachment", "timestamp": iso(now - 2 * H), "userEmail": 1,
             "rendered": "The user's email address is b@example.com."},
            {"type": "attachment", "timestamp": iso(now - 1 * H - 10 * 60000), "userEmail": 1,
             "rendered": "The user's email address is b@example.com."},
        ]
        (proj / "s.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")
        self.env = dict(os.environ, CSV_APP_DIR=str(app), CSV_VAULT=str(vault),
                        CSV_SESS_ROOT=str(app / "claude-code-sessions"), CSV_APP_CONFIG=str(app / "config.json"),
                        CSV_PROJECTS=str(b / "projects"), CSV_USAGE_SRC=str(app / "plan-usage-history.json"),
                        CSV_CLAUDE_JSON=str(b / "none.json"), CSV_CLAUDE_JSON_BACKUPS=str(b / "nobackups"),
                        CSV_IGNORE_RUNNING="1", CSV_LANG="en")

    def tearDown(self):
        self.tmp.cleanup()

    def usage(self):
        r = subprocess.run([sys.executable, str(CORE), "usage", "--json"], env=self.env,
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return {a["org"]: a for a in json.loads(r.stdout)["accounts"]}

    def core(self, *args):
        r = subprocess.run([sys.executable, str(CORE), *args], env=self.env,
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_current_account_comes_from_claudes_config(self):
        # the newest usage record is B's, but Claude says A is signed in now (e.g. right after a switch)
        cfg = Path(self.env["CSV_APP_CONFIG"])
        cfg.write_text(json.dumps({"lastKnownAccountUuid": "acc",
                                   "sshTransportFlagLastAnswer": {"accountUuid": "acc", "orgUuid": "org-a"}}))
        acc = self.usage()
        self.assertTrue(acc["org-a"]["current"])
        self.assertFalse(acc["org-b"]["current"])

    def test_weekly_reset_you_enter_wins_and_repeats(self):
        self.core("usage", "--set-weekly", "org-b", "0", "15:00")      # Monday 15:00
        b = self.usage()["org-b"]
        at = dt.datetime.fromtimestamp(b["weeklyResetAt"] / 1000)
        self.assertEqual((at.weekday(), at.hour, at.minute), (0, 15, 0))
        self.assertTrue(b["weeklyResetExact"])
        self.assertLess(b["weeklyResetAt"] - self.now, 7 * 24 * H + 60000)
        self.assertEqual(b["weeklyResetMine"], {"dow": 0, "hm": "15:00"})
        self.core("usage", "--clear-weekly", "org-b")
        self.assertIsNone(self.usage()["org-b"]["weeklyResetMine"])

    def test_pasted_usage_page_is_saved_for_the_signed_in_account(self):
        cfg = Path(self.env["CSV_APP_CONFIG"])
        cfg.write_text(json.dumps({"lastKnownAccountUuid": "acc",
                                   "sshTransportFlagLastAnswer": {"accountUuid": "acc", "orgUuid": "org-b"}}))
        page = "套餐使用限额 · Pro\n5 小时限额\n23:30 重置\n77%\n每周 · 所有模型\n周一15:00 重置\n96%\n"
        r = subprocess.run([sys.executable, str(CORE), "usage", "--paste", "--json"], env=self.env, input=page,
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["org"], "org-b")
        b = self.usage()["org-b"]
        self.assertEqual(b["weekly"], 96)
        self.assertFalse(b["weeklyEstimated"])
        self.assertEqual(b["weeklyResetMine"], {"dow": 0, "hm": "15:00"})
        self.assertEqual(self.usage()["org-a"]["weekly"], 100)    # other accounts untouched
        # English page and junk
        r = subprocess.run([sys.executable, str(CORE), "usage", "--paste", "--json"], env=self.env,
                           input="hello", capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(json.loads(r.stdout)["got"], {})

    def test_paste_goes_to_the_account_shown_as_signed_in(self):
        # Claude's config doesn't name the org: the paste must still land on the account the app shows
        page = "Weekly · All models\nResets Mon 3:00 PM\n96% used\n"
        r = subprocess.run([sys.executable, str(CORE), "usage", "--paste", "--json"], env=self.env, input=page,
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(json.loads(r.stdout)["org"], "org-b")
        self.assertEqual(self.usage()["org-b"]["weekly"], 96)

    def signed_in_desktop(self, acc, org, email):
        app = Path(self.env["CSV_APP_DIR"])
        Path(self.env["CSV_APP_CONFIG"]).write_text(json.dumps(
            {"lastKnownAccountUuid": acc, "sshTransportFlagLastAnswer": {"accountUuid": acc, "orgUuid": org}}))
        db = app / "IndexedDB" / "https_claude.ai_0.indexeddb.leveldb"
        db.mkdir(parents=True, exist_ok=True)
        blob = (b"\x00junk\x01" + b'{"account":{"uuid":"' + acc.encode() + b'","email_address":"' + email.encode()
                + b'","memberships":[{"organization":{"uuid":"' + org.encode() + b'"}}]}}\x00')
        (db / "000004.log").write_bytes(blob)

    def test_desktop_profile_beats_an_old_wrong_guess(self):
        # an earlier version guessed the wrong email for org-b (what happened on a real Mac)
        (Path(self.env["CSV_VAULT"]) / "accounts.json").write_text(json.dumps(
            {"org-b": {"email": "wrong@example.com"}}))
        self.signed_in_desktop("acc-b", "org-b", "b.real@example.com")
        acc = self.usage()
        self.assertEqual(acc["org-b"]["email"], "b.real@example.com")
        self.assertEqual(acc["org-b"]["emailSource"], "desktop")
        self.assertTrue(acc["org-b"]["current"])
        # after switching to A the desktop cache shows A; B's confirmed email is remembered
        self.signed_in_desktop("acc-a", "org-a", "a@example.com")
        acc = self.usage()
        self.assertEqual(acc["org-b"]["email"], "b.real@example.com")
        self.assertTrue(acc["org-a"]["current"])

    def test_known_emails_are_kept_unless_contradicted(self):
        (Path(self.env["CSV_VAULT"]) / "accounts.json").write_text(json.dumps(
            {"org-x": {"email": "x@example.com"}, "org-y": {"email": "b.real@example.com"}}))
        self.signed_in_desktop("acc-b", "org-b", "b.real@example.com")
        self.usage()
        names = json.loads((Path(self.env["CSV_VAULT"]) / "accounts.json").read_text())
        self.assertEqual(names["org-x"]["email"], "x@example.com")      # nothing says otherwise: kept
        self.assertNotIn("email", names["org-y"])                       # the desktop app says it's org-b's
        self.assertEqual(names["org-b"]["email"], "b.real@example.com")

    def test_billing_details_and_email_correction(self):
        self.usage()
        page = json.dumps({"channel": "Apple", "plan": "Pro", "since": "2026-10-18", "renews": "2026-11-18",
                           "card": "招行 6222 0000 1111 1234", "note": "苹果20付的", "email": "B.Fixed@example.com"})
        r = subprocess.run([sys.executable, str(CORE), "usage", "--set-billing", "org-b"], env=self.env, input=page,
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        b = self.usage()["org-b"]
        self.assertEqual(b["email"], "b.fixed@example.com")
        self.assertEqual(b["emailSource"], "manual")
        self.assertEqual(b["billing"]["card"], "招行 1234")              # never the full number
        nxt = dt.date.fromisoformat(b["billing"]["nextCharge"])
        self.assertEqual(nxt.day, 18)
        self.assertGreaterEqual(nxt, dt.date.today())
        self.assertLess((nxt - dt.date.today()).days, 32)
        self.assertEqual(b["billing"]["nextChargeDays"], (nxt - dt.date.today()).days)

    def test_remove_and_add_back_an_account(self):
        self.usage()                                        # learns the emails
        self.core("usage", "--remove", "org-a")
        data = json.loads(self.core("usage", "--json"))
        self.assertEqual([a["org"] for a in data["accounts"]], ["org-b"])
        self.assertEqual(data["removed"], [{"org": "org-a", "email": "a@example.com", "name": "a"}])
        self.core("usage", "--remove", "org-b")             # the signed-in account always shows
        self.assertIn("org-b", self.usage())
        self.core("usage", "--unremove", "org-a")
        self.core("usage", "--unremove", "org-b")
        data = json.loads(self.core("usage", "--json"))
        self.assertEqual({a["org"] for a in data["accounts"]}, {"org-a", "org-b"})
        self.assertEqual(data["removed"], [])
        names = json.loads((Path(self.env["CSV_VAULT"]) / "accounts.json").read_text())
        self.assertEqual(names["org-a"]["email"], "a@example.com")   # nothing else was lost

    def test_emails_current_and_exact_weekly_reset(self):
        acc = self.usage()
        self.assertEqual(acc["org-a"]["email"], "a@example.com")
        self.assertEqual(acc["org-b"]["email"], "b@example.com")
        self.assertTrue(acc["org-b"]["current"])
        self.assertFalse(acc["org-a"]["current"])
        # the weekly reset Claude reported a week ago repeats every 7 days
        self.assertTrue(acc["org-a"]["weeklyResetExact"])
        self.assertEqual(acc["org-a"]["weeklyResetAt"] // 1000, self.weekly_reset_a // 1000)
        self.assertIn("week", acc["org-a"]["weeklyReset"]["week"])
        # B never hit a limit: no exact time, but still an estimate
        self.assertFalse(acc["org-b"]["weeklyResetExact"])

    def test_statusline_capture_is_exact(self):
        # Claude Code's statusline reported official numbers for B a moment ago
        reset5 = (self.now + 3 * H) // 1000
        reset7 = (self.now + 4 * 24 * H) // 1000
        rec = {"t": self.now - 60000, "session": "s",
               "five_hour": {"used": 37.5, "resets_at": reset5}, "seven_day": {"used": 23, "resets_at": reset7}}
        (Path(self.env["CSV_VAULT"]) / "statusline-usage.jsonl").write_text(json.dumps(rec) + "\n")
        b = self.usage()["org-b"]
        self.assertTrue(b["fiveHourResetExact"])
        self.assertEqual(b["fiveHourResetAt"] // 1000, reset5)
        self.assertEqual(b["fiveHour"], 38)
        self.assertTrue(b["weeklyResetExact"])
        self.assertEqual(b["weekly"], 23)

    def test_second_run_reads_only_new_lines(self):
        self.usage()
        events = json.loads((Path(self.env["CSV_VAULT"]) / "transcript-events.json").read_text())
        self.assertTrue(events["files"])
        self.usage()   # must not duplicate events
        again = json.loads((Path(self.env["CSV_VAULT"]) / "transcript-events.json").read_text())
        self.assertEqual(len(events["emails"]), len(again["emails"]))


if __name__ == "__main__":
    unittest.main()
