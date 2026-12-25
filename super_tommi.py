#!/usr/bin/env python3
import argparse
import json
import logging
import os
from pathlib import Path
import sys
import types
import urllib.request

COMMENTER_URL = "https://raw.githubusercontent.com/thomasglasser/tommi/HEAD/src/commenter.py"

REVIEW_TITLE = "### ⚡🤖✨ SUPER T.O.M.M.I. Code Review ✨🤖⚡"
COMMENT_BADGE = "⚡"

SUMMARY_NOTE = (
    "> ⚡ **SUPER T.O.M.M.I. MODE:** Extended high-reasoning manual review "
    "posted via the T.O.M.M.I. bot. Comments marked with ⚡ were left by Super T.O.M.M.I."
)

APPROVAL_MESSAGE = (
    f"{REVIEW_TITLE}\n\n"
    "#### 🏆🎉 **SUPER APPROVED! Ready to Merge!** 🎉🏆\n\n"
    "Everything checked out cleanly under the T.O.M.M.I. rule set. "
    "No bugs, no style nits, no loose ends. Ship it! 🚀\n\n"
    f"{SUMMARY_NOTE}"
)


def is_payload(obj: object) -> bool:
    return isinstance(obj, dict) and ("comments" in obj or "replies" in obj)


def extract_payload(raw: str) -> dict:
    text = raw.strip()
    if not text:
        raise SystemExit("Error: Empty input.")

    try:
        data = json.loads(text)
        if is_payload(data):
            return data
    except json.JSONDecodeError:
        pass

    decoder = json.JSONDecoder()
    candidates = []
    idx = 0
    while idx < len(text):
        brace = text.find("{", idx)
        if brace == -1:
            break
        try:
            obj, end = decoder.raw_decode(text, brace)
            if is_payload(obj):
                candidates.append(obj)
            idx = end
        except json.JSONDecodeError:
            idx = brace + 1

    if not candidates:
        raise SystemExit("Error: No Super TOMMI JSON payload found in input.")

    return candidates[-1]


def with_badge(body: str) -> str:
    badge_prefix = f"{COMMENT_BADGE} "
    if COMMENT_BADGE and not body.startswith(badge_prefix):
        return f"{badge_prefix}{body}"
    return body


def prepare_comments(comments: list) -> list[dict]:
    if not isinstance(comments, list):
        raise SystemExit("Error: 'comments' must be a list.")

    prepared = []
    for idx, item in enumerate(comments, start=1):
        if not isinstance(item, dict):
            raise SystemExit(f"Error: Comment #{idx} must be an object.")
        path = item.get("path")
        line = item.get("line")
        body = item.get("body", "")
        if not isinstance(path, str) or not path.strip():
            raise SystemExit(f"Error: Comment #{idx} is missing a valid 'path'.")
        if not isinstance(line, int) or isinstance(line, bool) or line < 1:
            raise SystemExit(f"Error: Comment #{idx} is missing a valid positive integer 'line'.")
        if not isinstance(body, str) or not body.strip():
            raise SystemExit(f"Error: Comment #{idx} is missing a valid 'body'.")
        prepared.append({
            "path": path.strip(),
            "line": line,
            "severity": item.get("severity", "WARNING"),
            "is_valid_line": bool(item.get("is_valid_line", True)),
            "body": with_badge(body.strip()),
        })
    return prepared


def prepare_replies(replies: list) -> list[dict]:
    if not isinstance(replies, list):
        raise SystemExit("Error: 'replies' must be a list.")

    prepared = []
    for idx, item in enumerate(replies, start=1):
        if not isinstance(item, dict):
            raise SystemExit(f"Error: Reply #{idx} must be an object.")
        comment_id = item.get("in_reply_to")
        body = item.get("body", "")
        if not isinstance(comment_id, int) or isinstance(comment_id, bool) or comment_id < 1:
            raise SystemExit(f"Error: Reply #{idx} is missing a valid positive integer 'in_reply_to'.")
        if not isinstance(body, str) or not body.strip():
            raise SystemExit(f"Error: Reply #{idx} is missing a valid 'body'.")
        prepared.append({
            "in_reply_to": comment_id,
            "body": with_badge(body.strip()),
        })
    return prepared


def load_commenter():
    base_dir = Path(__file__).resolve().parent
    local_candidates = (
        base_dir / "src" / "commenter.py",
        base_dir / "commenter.py",
    )
    source = None
    origin = COMMENTER_URL
    for candidate in local_candidates:
        if candidate.is_file():
            source = candidate.read_text(encoding="utf-8")
            origin = str(candidate)
            break

    if source is None:
        with urllib.request.urlopen(COMMENTER_URL, timeout=30) as resp:
            source = resp.read().decode("utf-8")

    source = source.replace("### 🤖 T.O.M.M.I. Code Review", REVIEW_TITLE)
    mod = types.ModuleType("tommi_commenter")
    exec(compile(source, origin, "exec"), mod.__dict__)
    return mod.GitHubCommenter


def build_github_client(repo_name: str):
    from github import Auth, Github, GithubIntegration

    app_id = os.environ.get("TOMMI_APP_ID")
    private_key = os.environ.get("TOMMI_PRIVATE_KEY")
    key_path = os.environ.get("TOMMI_PRIVATE_KEY_PATH")

    if app_id and (private_key or key_path):
        if not private_key:
            pem_file = Path(key_path).expanduser()
            if not pem_file.is_file():
                raise SystemExit(f"Error: TOMMI_PRIVATE_KEY_PATH not found: {pem_file}")
            private_key = pem_file.read_text(encoding="utf-8-sig").strip()
        else:
            private_key = private_key.replace("\\n", "\n").strip()

        owner, repo = repo_name.split("/", 1)
        gi = GithubIntegration(auth=Auth.AppAuth(app_id, private_key))
        installation = gi.get_repo_installation(owner, repo)
        return installation.get_github_for_installation()

    token = os.environ.get("TOMMI_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        return Github(auth=Auth.Token(token))

    raise SystemExit(
        "Error: Set TOMMI_APP_ID and TOMMI_PRIVATE_KEY_PATH (or TOMMI_PRIVATE_KEY) "
        "to post as the TOMMI bot, or set TOMMI_GITHUB_TOKEN / GITHUB_TOKEN."
    )


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Post a Super TOMMI review, thread replies, or approval from JSON.")
    parser.add_argument("source", nargs="?", default="-", help="Path to JSON payload file, or '-' for stdin.")
    parser.add_argument("--repo", help="Override OWNER/REPO from payload.")
    parser.add_argument("--pr", type=int, help="Override PR number from payload.")
    parser.add_argument("--dry-run", action="store_true", help="Print findings, replies, or approval without posting.")
    parser.add_argument("--max-inline", type=int, default=None, help="Optional cap on inline comments.")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    if args.source == "-":
        raw = sys.stdin.read()
    else:
        src_path = Path(args.source).expanduser()
        if not src_path.is_file():
            raise SystemExit(f"Error: Payload file not found: {src_path}")
        raw = src_path.read_text(encoding="utf-8-sig")

    payload = extract_payload(raw)
    repo_name = (args.repo or payload.get("repo") or "").strip()
    pr_number = args.pr if args.pr is not None else payload.get("pr_number")

    if not repo_name or "/" not in repo_name or repo_name == "OWNER/REPO":
        raise SystemExit("Error: Missing valid 'repo' (set in JSON or pass --repo OWNER/REPO).")
    if not isinstance(pr_number, int) or isinstance(pr_number, bool) or pr_number < 1:
        raise SystemExit("Error: Missing valid positive 'pr_number' (set in JSON or pass --pr NUMBER).")

    prepared_comments = prepare_comments(payload.get("comments", []))
    prepared_replies = prepare_replies(payload.get("replies", []))

    if "approve" in payload:
        if not isinstance(payload["approve"], bool):
            raise SystemExit("Error: 'approve' must be a boolean.")
        approve = payload["approve"]
    else:
        approve = (len(prepared_comments) == 0 and len(prepared_replies) == 0)

    if approve and prepared_comments:
        raise SystemExit("Error: Cannot set 'approve': true when 'comments' is non-empty.")

    if args.dry_run:
        print(f"[DRY RUN] Target: {repo_name}#{pr_number}")
        print(f"[DRY RUN] Title: {REVIEW_TITLE}")
        print(f"[DRY RUN] Replies: {len(prepared_replies)} | New comments: {len(prepared_comments)} | Approve: {approve}\n")

        for idx, r in enumerate(prepared_replies, start=1):
            print(f"Reply {idx} -> thread root #{r['in_reply_to']}")
            print(r["body"])
            print("-" * 60)

        if prepared_comments:
            print(f"[DRY RUN] Summary note: {SUMMARY_NOTE}\n")
            for idx, c in enumerate(prepared_comments, start=1):
                placement = "inline" if c["is_valid_line"] else "summary"
                print(f"{idx}. [{c['severity']}] {c['path']}:{c['line']} ({placement})")
                print(c["body"])
                print("-" * 60)

        if approve:
            print("[DRY RUN] Approval message:\n")
            print(APPROVAL_MESSAGE)

        if not prepared_replies and not prepared_comments and not approve:
            print("[DRY RUN] Nothing to post.")
        return 0

    if not prepared_replies and not prepared_comments and not approve:
        logging.info("Nothing to post for %s#%s.", repo_name, pr_number)
        return 0

    gh = build_github_client(repo_name)

    if prepared_replies:
        pr = gh.get_repo(repo_name).get_pull(pr_number)
        for r in prepared_replies:
            pr.create_review_comment_reply(r["in_reply_to"], r["body"])
            logging.info("Posted reply to comment #%s on %s#%s.", r["in_reply_to"], repo_name, pr_number)

    if prepared_comments or approve:
        GitHubCommenter = load_commenter()
        commenter = GitHubCommenter(
            gh,
            repo_name,
            pr_number,
            max_inline_comments=args.max_inline,
        )
        if prepared_comments:
            commenter.post_review_comments(prepared_comments, summary_note=SUMMARY_NOTE)
        if approve:
            commenter.post_issue_comment(APPROVAL_MESSAGE)
            logging.info("Posted Super T.O.M.M.I. approval comment to %s#%s.", repo_name, pr_number)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())