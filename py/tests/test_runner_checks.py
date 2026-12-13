"""Preflight checks used by run_all_countries.sh (py/runner_checks.py)."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import runner_checks as rc  # noqa: E402

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)


def status(**kw):
    base = {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
            "email": "someone@example.org", "orgId": "org-123", "orgName": "Some Org",
            "subscriptionType": "max"}
    base.update(kw)
    return json.dumps(base)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


# ------------------------------------------------------------------- login --
def test_parse_expiry_forms():
    assert rc.parse_expiry("2026-12-21T11:43:52.747Z") == datetime(
        2026, 12, 21, 11, 43, 52, 747000, tzinfo=timezone.utc)
    assert rc.parse_expiry("2026-12-21T11:43:52") .tzinfo is not None   # naive -> UTC
    for bad in (None, "", "  ", "next tuesday", 12345):
        assert rc.parse_expiry(bad) is None


def test_token_passes_without_asking_the_cli():
    ok, msg = rc.check_login(72, status_text="not json", env={"CLAUDE_CODE_OAUTH_TOKEN": "x"}, now=NOW)
    assert ok and "CLAUDE_CODE_OAUTH_TOKEN" in msg


def test_zero_hours_disables_the_check():
    ok, _ = rc.check_login(0, status_text="not json", env={}, now=NOW)
    assert ok


def test_login_far_enough_away_passes():
    ok, msg = rc.check_login(72, status(loginExpiresAt=iso(NOW + timedelta(days=9))), env={}, now=NOW)
    assert ok and "216 h" in msg


def test_login_expiring_soon_is_refused_with_a_remedy():
    ok, msg = rc.check_login(72, status(loginExpiresAt=iso(NOW + timedelta(hours=30))), env={}, now=NOW)
    assert not ok
    assert "30 h" in msg and "claude auth login" in msg and "CLAUDE_CODE_OAUTH_TOKEN" in msg


def test_expired_and_logged_out_are_refused():
    ok, _ = rc.check_login(72, status(loginExpiresAt=iso(NOW - timedelta(hours=1))), env={}, now=NOW)
    assert not ok
    ok, msg = rc.check_login(72, status(loggedIn=False), env={}, now=NOW)
    assert not ok and "not logged in" in msg


def test_unknown_expiry_and_garbage_are_refused():
    ok, msg = rc.check_login(72, status(), env={}, now=NOW)          # no loginExpiresAt
    assert not ok and "--login-min-hours 0" in msg
    for text in ("", "not json", "[]", "null"):
        ok, _ = rc.check_login(72, text, env={}, now=NOW)
        assert not ok


def test_messages_never_carry_identity_fields():
    for text in (status(loginExpiresAt=iso(NOW + timedelta(days=9))),
                 status(loginExpiresAt=iso(NOW + timedelta(hours=1))),
                 status(), status(loggedIn=False)):
        _, msg = rc.check_login(72, text, env={}, now=NOW)
        for secret in ("someone@example.org", "org-123", "Some Org"):
            assert secret not in msg


def test_login_cli_reads_a_status_file(tmp_path, capsys):
    f = tmp_path / "status.json"
    f.write_text(status(loginExpiresAt=iso(datetime.now(timezone.utc) + timedelta(days=30))))
    assert rc.main(["login", "--min-hours", "72", "--status-json", str(f)]) == 0
    f.write_text(status(loginExpiresAt=iso(datetime.now(timezone.utc) + timedelta(hours=5))))
    assert rc.main(["login", "--min-hours", "72", "--status-json", str(f)]) == 1
    assert "someone@example.org" not in capsys.readouterr().out


# ------------------------------------------------------------------ agents --
def test_runner_launched_agents_are_found():
    ps = "\n".join([
        "  101 claude -p ETH --agent workflow-orchestrator --model claude-opus-5-5 --effort max",
        "  102 /Users/x/.local/bin/claude -p KEN (run cycle 2027-01). This is run cycle 2027-01 "
        "of the full workflow --agent workflow-orchestrator --permission-mode bypassPermissions",
        "  103 claude -p RECENCY PASS\\012multi-line prompt --agent cholera-baseline-collector --max-turns 600",
        "  104 claude -p x --agent=cholera-quality-auditor",
        "  105 /bin/bash /tmp/stub/claude -p ETH --agent workflow-orchestrator",
        "  106 node /usr/local/lib/node_modules/@anthropic-ai/claude-code/cli.js -p SEN "
        "--agent workflow-orchestrator",
    ])
    found = rc.find_agents(ps)
    assert [f[0] for f in found] == [101, 102, 103, 104, 105, 106]
    assert found[2][1] == "cholera-baseline-collector"
    assert found[3][1] == "cholera-quality-auditor"


def test_raw_newlines_in_arguments_are_joined_back():
    ps = ("  301 claude -p RECENCY PASS for ETH\n"
          "window 2026-10-26 to 2026-12-12\n"
          "  more prompt text --agent cholera-baseline-collector --max-turns 600\n"
          "  302 claude")
    assert [(f[0], f[1]) for f in rc.find_agents(ps)] == [(301, "cholera-baseline-collector")]


def test_lookalikes_are_not_agents():
    ps = "\n".join([
        "  201 claude",                                              # an interactive session
        "  202 claude -p ETH --agent geographic-expansion-specialist",  # not runner-launched
        "  203 /bin/zsh -c grep 'claude -p ETH --agent workflow-orchestrator' x.log",
        "  204 timeout 172800 claude -p ETH --agent workflow-orchestrator",  # the wrapper itself
        "  205 vim run_all_countries.sh",
        "  206 claude -p ETH --agent workflow-orchestrator-old",
        "  207 myclaude -p ETH --agent workflow-orchestrator",
        "garbage line",
    ])
    assert rc.find_agents(ps) == []


# -------------------------------------------------------------------- tree --
def test_logs_are_exempt_everything_else_is_dirty():
    text = "\n".join([
        " M logs/full_run_20261010.out",
        "?? logs/",
        "?? logs/run_20261212-101010/",
        "R  logs/a.out -> logs/b.out",
        " M data/ETH/cholera_data_ai.csv",
        "?? STOPPED.txt",
        '?? "data/ETH/odd name.csv"',
        "R  data/ETH/x.csv -> logs/x.csv",        # moves a file out of data/
        "R  logs/x.csv -> data/ETH/x.csv",
        " M logsheet.csv",                        # not under logs/
    ])
    dirty = rc.porcelain_problems(text)
    assert dirty == [
        " M data/ETH/cholera_data_ai.csv",
        "?? STOPPED.txt",
        '?? "data/ETH/odd name.csv"',
        "R  data/ETH/x.csv -> logs/x.csv",
        "R  logs/x.csv -> data/ETH/x.csv",
        " M logsheet.csv",
    ]
    assert rc.porcelain_problems("") == []
