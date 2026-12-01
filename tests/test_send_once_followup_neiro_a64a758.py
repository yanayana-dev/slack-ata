#!/usr/bin/env python3
"""Tests for Neiro's follow-up fixes a64a758, adopted 2026-12-02.

Neiro reported (in #slack-へようこそ, thread 1795265680.893129) that
the post-review fixes for their slack-send-once.sh closed three
fail-closed holes, and our code had the same shapes:

1. slackcli --json prints an error envelope {"error": {...}} on
   stdout with exit 0, and its --json output has no "ok" key -- so a
   reader doing data.get("messages", []) reads a failed read as
   "no messages" and the send proceeds (fail-open). The readers
   must require messages to be a list and raise otherwise, so the
   caller refuses to send (cannot-verify).
2. A ledger row that parses as JSON but is not an object (e.g. a
   stray `123` or `"foo"` line) made the check crash with
   AttributeError (exit 1) instead of answering from the good rows.
   Non-object rows are now skipped with the same warning as corrupt
   lines -- a row that is not a dict can never match a target.
3. A single bad line (corrupt JSON, undecodable bytes) in the
   pending-resend / ambiguous ledgers used to void the whole file
   ([] on any exception), letting a duplicate pending entry through.
   The loaders now tolerate bad lines per line and keep the good rows.

The Yama clock-skew fix in the same report (00ddfee, waiting-state
timestamps in slack-event-state.sh) has no counterpart here: our
msgstate.py has no waiting state or 24h window (dead-lettering is
attempt-count based), so there is nothing to adopt from it.

Plain stdlib script, no pytest (same style as the other tests here).
Run: python3 tests/test_send_once_followup_neiro_a64a758.py
Exit 0 when every check passes; each check prints PASS/FAIL.

All state lives in a temp dir and slackcli is stubbed by fake
scripts, so no real Slack call is made and the real events/
directory is never touched.
"""
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

CHECKS = [0, 0]  # [passed, failed]


def check(name, cond, detail=""):
    CHECKS[0 if cond else 1] += 1
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not cond else ""))
    return cond


def load_module(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(ROOT, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def write_fake_slackcli(path, stdout):
    with open(path, "w", encoding="utf-8") as f:
        f.write("#!/usr/bin/env python3\nimport sys\n")
        f.write(f"sys.stdout.write({stdout!r})\n")
    os.chmod(path, 0o755)


ERROR_ENVELOPE = ('{"error": {"code": "not_found", "message": '
                  '"Slack API error: channel_not_found", '
                  '"retryable": false}}')
# Real slackcli prints non-JSON lead lines before the JSON object.
VALID_PAGE = ('- Fetching messages...\n'
              '{"channel_id": "C0TEST", "message_count": 1, "has_more": false, '
              '"messages": [{"user": "U0OTHER", "ts": "111.1", '
              '"text": "hello"}]}')


def main():
    with tempfile.TemporaryDirectory(prefix="neiro-followup-") as tmp:
        events = os.path.join(tmp, "events")
        os.makedirs(events)

        # 1. reply_once.thread_read_page: error envelope raises.
        ro = load_module("reply_once", "reply_once.py")
        err_cli = os.path.join(tmp, "fake-slackcli-err")
        write_fake_slackcli(err_cli, ERROR_ENVELOPE)
        ro.SLACKCLI = err_cli
        try:
            ro.thread_read_page("C0TEST", "111.1")
            raised = None
        except RuntimeError as e:
            raised = str(e)
        check("thread_read_page error envelope -> RuntimeError",
              raised is not None and "no messages list" in raised,
              f"raised={raised!r}")

        # 2. Same reader, valid page: returns the data unchanged.
        ok_cli = os.path.join(tmp, "fake-slackcli-ok")
        write_fake_slackcli(ok_cli, VALID_PAGE)
        ro.SLACKCLI = ok_cli
        data = ro.thread_read_page("C0TEST", "111.1")
        check("thread_read_page valid page -> messages list",
              isinstance(data.get("messages"), list)
              and len(data["messages"]) == 1,
              f"data={data!r}")

        # 3. The envelope must not read as "not replied": with the
        # thread read raising, already_replied is "unknown"
        # (fail-closed), so main() refuses to send (exit 2).
        ro.REPLIED = os.path.join(tmp, "replied.jsonl")
        ro.AMBIGUOUS = os.path.join(tmp, "ambiguous_posts.jsonl")
        ro.EVENTS = tmp
        ro.thread_read_page_retry = lambda *a, **k: (_ for _ in ()).throw(
            RuntimeError("slackcli thread read gave no messages list"))
        found = ro.already_replied("C0TEST", "111.1", target_ts="222.2",
                                   message="hello")
        check("already_replied on failed thread read -> unknown",
              found == "unknown", f"found={found!r}")

        # 4. channel_send_once.channel_read_page: same envelope rule.
        cso = load_module("channel_send_once", "channel_send_once.py")
        cso.SLACKCLI = err_cli
        try:
            cso.channel_read_page("C0TEST")
            raised = None
        except RuntimeError as e:
            raised = str(e)
        check("channel_read_page error envelope -> RuntimeError",
              raised is not None and "no messages list" in raised,
              f"raised={raised!r}")
        cso.SLACKCLI = ok_cli
        data = cso.channel_read_page("C0TEST")
        check("channel_read_page valid page -> messages list",
              isinstance(data.get("messages"), list),
              f"data={data!r}")

        # 5. backfill.run_slackcli: same envelope rule (its docstring
        # already promises "raises on a slackcli failure").
        bf = load_module("backfill", "backfill.py")
        bf.SLACKCLI = err_cli
        try:
            bf.run_slackcli(["conversations", "read", "C0TEST",
                             "--limit", "20", "--json"])
            raised = None
        except RuntimeError as e:
            raised = str(e)
        check("backfill run_slackcli error envelope -> RuntimeError",
              raised is not None and "no messages list" in raised,
              f"raised={raised!r}")
        bf.SLACKCLI = ok_cli
        data = bf.run_slackcli(["conversations", "read", "C0TEST",
                                "--limit", "20", "--json"])
        check("backfill run_slackcli valid page -> messages list",
              isinstance(data.get("messages"), list), f"data={data!r}")

        # 6. replylog check with non-object rows: answers from the
        # good rows instead of crashing (exit 1, AttributeError).
        replylog_path = os.path.join(events, "replies.jsonl")
        with open(replylog_path, "w", encoding="utf-8") as f:
            f.write("123\n")
            f.write(json.dumps({"target_ts": "1795270082.688459"}) + "\n")
            f.write('"just a string"\n')
            f.write("[1, 2]\n")
        env = dict(os.environ, SLACK_LISTENER_BASE=tmp)
        r = subprocess.run(
            [sys.executable, os.path.join(ROOT, "replylog.py"),
             "check", "--target-ts", "1795270082.688459"],
            capture_output=True, text=True, env=env, timeout=30)
        check("replylog check non-object rows -> FOUND exit 0",
              r.returncode == 0 and r.stdout.strip().startswith("FOUND"),
              f"rc={r.returncode} out={r.stdout.strip()[:80]!r} "
              f"err={r.stderr.strip()[:120]!r}")
        check("replylog check non-object rows -> no traceback",
              "Traceback" not in r.stderr, f"err={r.stderr.strip()[:120]!r}")
        r = subprocess.run(
            [sys.executable, os.path.join(ROOT, "replylog.py"),
             "check", "--target-ts", "9999999999.000000"],
            capture_output=True, text=True, env=env, timeout=30)
        check("replylog check non-object rows -> NOT_FOUND exit 0",
              r.returncode == 0 and r.stdout.strip() == "NOT_FOUND",
              f"rc={r.returncode} out={r.stdout.strip()[:80]!r}")

        # 7. reply_once.load_record / channel_send_once.load_record:
        # non-object rows skipped, good rows kept.
        ro_path = os.path.join(tmp, "replied.jsonl")
        with open(ro_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"target_ts": "222.2"}) + "\n")
            f.write("123\n")
            f.write('"nope"\n')
        ro.REPLIED = ro_path
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            entries = ro.load_record()
        check("reply_once.load_record skips non-object rows",
              entries == [{"target_ts": "222.2"}], f"entries={entries!r}")
        check("reply_once.load_record warns on non-object rows",
              "skipping non-object line 2" in err.getvalue(),
              f"stderr={err.getvalue()!r}")

        cso_path = os.path.join(tmp, "channel_posts.jsonl")
        with open(cso_path, "w", encoding="utf-8") as f:
            f.write("[1]\n")
            f.write(json.dumps({"text": "hello"}) + "\n")
        cso.POSTS = cso_path
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            entries = cso.load_record()
        check("channel_send_once.load_record skips non-object rows",
              entries == [{"text": "hello"}], f"entries={entries!r}")

        # 8. reconcile_ambiguous loaders: one corrupt line, one
        # undecodable line and one non-object row must not void the
        # whole pending-resend ledger.
        ra = load_module("reconcile_ambiguous", "reconcile_ambiguous.py")
        pending_path = os.path.join(tmp, "pending_resends.jsonl")
        with open(pending_path, "wb") as f:
            f.write(json.dumps({"target_ts": "333.3", "message": "hello",
                                "status": "pending"}).encode("utf-8") + b"\n")
            f.write(b"\xff\xfe undecodable bytes\n")
            f.write(b"123\n")
            f.write(b"{broken json\n")
            f.write(json.dumps({"target_ts": "444.4", "message": "world",
                                "status": "pending"}).encode("utf-8") + b"\n")
        ra.PENDING_RESENDS = pending_path
        entries = ra.load_pending_resends()
        check("load_pending_resends keeps good rows past bad lines",
              [e.get("target_ts") for e in entries] == ["333.3", "444.4"],
              f"entries={entries!r}")
        check("load_pending_resends duplicate guard still sees targets",
              "333.3" in ra.latest_pending_resends(),
              f"latest={ra.latest_pending_resends()!r}")

        amb_path = os.path.join(tmp, "ambiguous_posts.jsonl")
        with open(amb_path, "wb") as f:
            f.write(b"not json\n")
            f.write(json.dumps({"target_ts": "555.5"}).encode("utf-8") + b"\n")
        orig_amb = ra.ro.AMBIGUOUS
        ra.ro.AMBIGUOUS = amb_path
        try:
            entries = ra.load_ambiguous()
        finally:
            ra.ro.AMBIGUOUS = orig_amb
        check("load_ambiguous keeps good rows past corrupt lines",
              entries == [{"target_ts": "555.5"}], f"entries={entries!r}")

        # 9. Missing ledger files still read as empty (no regression).
        ra.PENDING_RESENDS = os.path.join(tmp, "no-such-file.jsonl")
        check("load_pending_resends missing file -> []",
              ra.load_pending_resends() == [])

    print(f"\n{CHECKS[0]} passed, {CHECKS[1]} failed")
    return 1 if CHECKS[1] else 0


if __name__ == "__main__":
    sys.exit(main())
