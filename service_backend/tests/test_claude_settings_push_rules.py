"""The committed Claude Code project settings (.claude/settings.json).

REPO-PUSH-ALLOW (ported from sorento-crm, R51): unattended worker sessions kept stopping to
ask the owner to allow `git push`. The shared project settings file pre-approves a
plain push to origin, and denies the pushes the owner never wants from an agent:
force, branch delete, and main.

Rule syntax, https://code.claude.com/docs/en/permissions#wildcard-patterns : a rule
with no `*` is one exact command, a trailing ` *` also matches the bare command
(only when it is the rule's single `*`, which is why a flag at the very end of a
command needs its own rule), a `*` with no space before it is a plain prefix match,
and a trailing `:*` is the same as a trailing ` *`. Deny is evaluated before allow, so a deny rule that is too
wide silently takes the allowed push away again: that is what the last test pins.

Skipped when the file's directory is not in the checkout, which is the case inside
the backend Docker image (it holds only service_backend/).
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CLAUDE_DIR = REPO / ".claude"
SETTINGS = CLAUDE_DIR / "settings.json"

pytestmark = pytest.mark.skipif(
    not CLAUDE_DIR.is_dir(), reason=".claude/ is not in this checkout (backend image)"
)


def _rules(kind: str) -> list[str]:
    return json.loads(SETTINGS.read_text())["permissions"][kind]


def _matches(rule: str, command: str) -> bool:
    """Bash rule matching for one simple command, as the Claude Code CLI does it."""
    inner = re.fullmatch(r"Bash\((.*)\)", rule)
    if not inner:
        return False
    pattern = inner.group(1)
    if pattern.endswith(":*"):
        # The suffix form: a prefix match, whitespace before the colon dropped.
        prefix = pattern[:-2].rstrip()
        return command == prefix or command.startswith(prefix + " ")
    if "*" not in pattern:
        return command == pattern
    regex = ".*".join(re.escape(part) for part in pattern.split("*"))
    if pattern.endswith(" *") and pattern.count("*") == 1:
        # Only a rule whose single `*` is the trailing one also matches the bare
        # command; `git push * -f *` does NOT match `git push origin x -f`.
        regex = regex[: -len(re.escape(" ") + ".*")] + "( .*)?"
    return re.fullmatch(regex, command, re.DOTALL) is not None


def _decision(command: str) -> str:
    if any(_matches(rule, command) for rule in _rules("deny")):
        return "deny"
    if any(_matches(rule, command) for rule in _rules("allow")):
        return "allow"
    return "ask"


@pytest.mark.parametrize(
    "command",
    [
        "git push origin claude/some-lane-branch",
        "git push -u origin claude/some-lane-branch",
        "git push origin crew/some-lane",
        "git push --set-upstream origin claude/some-lane-branch",
        "git push origin claude/fix-main-nav",
        "git push -u origin claude/x-f",
        "git push",
        "git add .claude/settings.json",
        "git commit -m msg",
        "git fetch origin main",
        "git merge --no-edit FETCH_HEAD",
    ],
)
def test_everyday_git_commands_are_allowed_without_a_prompt(command: str) -> None:
    assert _decision(command) == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "git push --force",
        "git push --force-with-lease origin claude/x",
        "git push -f origin claude/x",
        "git push origin --force claude/x",
        "git push origin -f claude/x",
        "git push origin claude/x --force",
        "git push origin claude/x -f",
        "git push -u origin claude/x --force-with-lease",
        "git push --delete origin claude/x",
        "git push origin --delete claude/x",
        "git push origin main",
        "git push -u origin main",
        "git push origin HEAD:main",
        "git push -u origin HEAD:main",
        "git push origin claude/x:main",
        "git push --set-upstream origin main",
        "git push origin HEAD:refs/heads/main",
        "git push -u origin claude/x -f",
        "git push origin claude/x --delete",
        "git push origin -d claude/x",
        "git push origin +claude/x",
        "git push origin +HEAD:claude/x",
        "git push origin :claude/x",
        "git push origin :crew/x",
    ],
)
def test_force_delete_and_main_pushes_are_denied(command: str) -> None:
    assert _decision(command) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "gh pr create --repo o/r --title t --body b",
        "gh pr comment 1 --repo o/r --body b",
        "gh pr view 1 --repo o/r --json mergeable",
        "gh api repos/o/r/issues/1/comments -X POST -f body=b",
        "gh api -X GET search/code -f q=x",
        "gh api repos/o/r/pulls/1 -X PATCH -f title=t",
    ],
)
def test_the_gh_calls_a_lane_needs_are_allowed(command: str) -> None:
    assert _decision(command) == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "gh pr merge 1 --repo o/r",
        "gh pr merge 1 --repo o/r --admin --squash",
        "gh pr close 1 --repo o/r",
        "gh api repos/o/r/git/refs/heads/x -X DELETE",
        "gh api repos/o/r/git/refs/heads/x --method DELETE",
        "gh api -X DELETE repos/o/r/git/refs/heads/x",
        "gh api --method DELETE repos/o/r/git/refs/heads/x",
        "gh api repos/o/r/git/refs/heads/main -X PATCH -f sha=abc -F force=true",
        "gh api repos/o/r/git/refs/heads/main --method PATCH -f sha=abc",
        "gh api -f sha=abc -X PATCH repos/o/r/git/refs/heads/main",
        "gh api -X PATCH repos/o/r/git/refs/heads/main -f sha=abc",
        "gh api --method PATCH repos/o/r/git/refs/heads/main -f sha=abc",
        "gh repo delete o/r --yes",
        "gh release create v1",
        "gh release delete v1",
    ],
)
def test_merge_close_delete_and_ref_moves_through_gh_are_denied(command: str) -> None:
    assert _decision(command) == "deny"


def test_settings_file_is_tracked_and_the_local_one_stays_ignored() -> None:
    if not (REPO / ".git").exists():
        pytest.skip("not a git checkout")

    def ignored(path: str) -> bool:
        return (
            subprocess.run(
                ["git", "check-ignore", "-q", path], cwd=REPO, check=False
            ).returncode
            == 0
        )

    assert not ignored(".claude/settings.json")
    tracked = subprocess.run(
        ["git", "ls-files", "--error-unmatch", ".claude/settings.json"],
        cwd=REPO,
        check=False,
        capture_output=True,
    )
    assert tracked.returncode == 0
    assert ignored(".claude/settings.local.json")


def test_no_deny_rule_takes_the_plain_push_away() -> None:
    # `Bash(git push origin :*)` reads as "delete by refspec", but a trailing `:*`
    # is the wildcard suffix, and the docs do not say what a space before it does.
    # Read as `git push origin *` it denies every push to origin, so it stays out.
    for rule in _rules("deny"):
        assert not _matches(rule, "git push origin claude/some-lane-branch"), rule
