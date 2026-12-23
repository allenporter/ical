#!/usr/bin/env python3
"""Helper CLI for the pr-supervisor meta-loop skill.

Subcommands:
  status                                        Show active pr-loop workers, PRs, CI, and worktrees.
  dispatch <issue> <branch> <worktree> <title>  Create worktree from origin/main and start a worker.
  cleanup <conversation_id> <branch> <worktree> Remove worktree/branch and archive conversation.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import urllib.request
from pathlib import Path
from typing import Any


def _rpc(method: str, body: dict[str, Any]) -> dict[str, Any]:
    addr = os.environ["ANTIGRAVITY_LS_ADDRESS"]
    csrf = os.environ["ANTIGRAVITY_CSRF_TOKEN"]
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        f"http://{addr}/product.v1.ConversationService/{method}",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
        method="POST",
    )
    with opener.open(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _last_transcript_line(conv_id: str) -> str:
    app_dir = Path.home() / ".gemini" / "antigravity"
    tpath = (
        app_dir / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    )
    if not tpath.exists():
        return ""
    lines = tpath.read_text(encoding="utf-8").splitlines()
    if not lines:
        return ""
    last = json.loads(lines[-1])
    content = (last.get("content") or "")[:200].replace("\n", " ")
    return f"step {last.get('step_index')} ({last.get('created_at')}): {content}"


def _issue_from_tags(tags: list[str]) -> str | None:
    for tag in tags:
        if tag.startswith("issue-"):
            return tag.removeprefix("issue-")
    return None


def cmd_status(_args: argparse.Namespace) -> None:
    list_req: dict[str, Any] = {"tags": ["pr-loop"], "includeArchived": False}
    if project_id := os.environ.get("ANTIGRAVITY_PROJECT_ID"):
        list_req["projectId"] = project_id
    convs = _rpc("ListConversations", list_req).get("conversations", [])
    prs = json.loads(
        subprocess.check_output(
            [
                "gh",
                "pr",
                "list",
                "--state",
                "all",
                "--limit",
                "20",
                "--json",
                "number,title,state,headRefName,url,statusCheckRollup",
            ]
        )
    )
    pr_by_issue: dict[str, dict[str, Any]] = {}
    for pr in prs:
        branch = pr.get("headRefName", "")
        if "issue-" in branch:
            part = branch.split("issue-", 1)[1].split("-", 1)[0]
            if part.isdigit() and part not in pr_by_issue:
                pr_by_issue[part] = pr

    print(f"Active pr-loop workers: {len(convs)}")
    for conv in convs:
        cid = conv["id"]
        title = conv.get("annotations", {}).get("title", "")
        state = conv.get("state", {})
        run_state = state.get("runState", "")
        tags = conv.get("metadata", {}).get("tags", [])
        issue = _issue_from_tags(tags) or "?"
        print(f"\n- #{issue} | {run_state} | updated={state.get('updateTime')} | {cid}")
        print(f"  title: {title}")
        if issue in pr_by_issue:
            pr = pr_by_issue[issue]
            checks = [
                f"{c.get('name')}={c.get('conclusion') or c.get('status')}"
                for c in (pr.get("statusCheckRollup") or [])
            ]
            print(
                f"  pr: #{pr['number']} ({pr['state']}) {pr['url']} | checks: {', '.join(checks)}"
            )
        if run_state == "RUN_STATE_IDLE":
            summary = _last_transcript_line(cid)
            if summary:
                print(f"  last: {summary}")


def _build_worker_prompt(issue: int, worktree: str, branch: str) -> str:
    return f"""Resolve GitHub issue #{issue} using the `pr-loop` skill end-to-end.

## Workspace Isolation (CRITICAL)
A dedicated git worktree and branch have already been created for you from `origin/main`:
- **Worktree path**: `{worktree}`
- **Branch**: `{branch}`

Run ALL commands, file reads, and file edits exclusively inside `{worktree}`. Do NOT run `git checkout` or touch files in any other worktree. Skip Stage 0 branch creation since your branch is already checked out cleanly on `origin/main`.

## Goal & Completion Criteria
1. Read `{worktree}/.agent/skills/pr-loop/SKILL.md` and `gh issue view {issue}`.
2. Execute Stages 1 through 5 of `pr-loop` without skipping any gate.
3. **Plain-English PR Description (REQUIRED)**: Lead with `Closes #{issue}`, explain in plain English what was broken/missing before ("Previously, ...") and what this change does behaviorally (avoid file-by-file symbol dumps), state clearly upfront if the PR is test-only, and summarize what tests cover and any deferred follow-ups.
4. After creating the PR, verify GitHub Actions CI passes (`gh pr checks --watch`). Fix any CI failures and re-verify until all checks are green.
5. End with a concise summary linking the PR URL, CI status, and any notes for the reviewer."""


def cmd_dispatch(args: argparse.Namespace) -> None:
    subprocess.check_call(["git", "fetch", "origin", "main"])
    subprocess.check_call(
        ["git", "worktree", "add", "-b", args.branch, args.worktree, "origin/main"]
    )
    res = _rpc(
        "CreateConversation",
        {
            "projectId": os.environ["ANTIGRAVITY_PROJECT_ID"],
            "title": f"#{args.issue}: {args.title}",
            "model": args.model,
            "tags": ["pr-loop", f"issue-{args.issue}"],
            "prompt": [
                {"text": _build_worker_prompt(args.issue, args.worktree, args.branch)}
            ],
        },
    )
    conv = res["conversation"]
    print(
        json.dumps(
            {
                "issue": args.issue,
                "id": conv["id"],
                "runState": conv["state"]["runState"],
            }
        )
    )


def cmd_cleanup(args: argparse.Namespace) -> None:
    if Path(args.worktree).exists():
        subprocess.check_call(["git", "worktree", "remove", args.worktree])
    subprocess.run(["git", "branch", "-D", args.branch], check=False)
    _rpc(
        "UpdateConversation",
        {"conversationId": args.conversation_id, "annotations": {"archived": True}},
    )
    print(
        json.dumps(
            {"archived": args.conversation_id, "removed_worktree": args.worktree}
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="PR Supervisor Meta-Loop helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show active pr-loop workers, PRs, and CI status")

    p_disp = sub.add_parser(
        "dispatch", help="Create worktree and spawn a pr-loop worker"
    )
    p_disp.add_argument("issue", type=int)
    p_disp.add_argument("branch")
    p_disp.add_argument("worktree")
    p_disp.add_argument("title")
    p_disp.add_argument("--model", default="pro")

    p_clean = sub.add_parser(
        "cleanup", help="Remove worktree/branch and archive conversation"
    )
    p_clean.add_argument("conversation_id")
    p_clean.add_argument("branch")
    p_clean.add_argument("worktree")

    args = parser.parse_args()
    if args.cmd == "status":
        cmd_status(args)
    elif args.cmd == "dispatch":
        cmd_dispatch(args)
    elif args.cmd == "cleanup":
        cmd_cleanup(args)


if __name__ == "__main__":
    main()
