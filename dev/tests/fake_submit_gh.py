#!/usr/bin/env python3
"""A local catalog and contributor fork for the submission CLI tests."""
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
from urllib.parse import parse_qs

path = Path(os.environ["FAKE_SUBMIT"])
state = json.loads(path.read_text())
assert sys.argv[1:4] == ["api", "--hostname", "github.com"]
endpoint = sys.argv[4]
data = json.load(sys.stdin) if sys.argv[5:] == ["--input", "-"] else None
upstream = "repos/couchmix/catalog"
target = upstream if state.get("push") else "repos/" + state.get("fork", {}).get("full_name", "dev/catalog")
file = state.get("file", "repos/alice--arcade.json")
stem_prefix = "submit-itch-123456-" if file.startswith("itch/") else "submit-918273645-"
base, tip = state.get("base", "b" * 40), "c" * 40
branches = state.setdefault("branches", {})


def done(value):
    path.write_text(json.dumps(state))
    if value is None:
        sys.exit("gh: Not Found (HTTP 404)")
    print(json.dumps(value))
    sys.exit(0)


def contents(obj):
    if obj is None:
        done(None)
    done({"type": "file", "encoding": "base64", "content": base64.b64encode(json.dumps(obj).encode()).decode()})


def files():
    changed = {"filename": file, "status": "added"}
    if state.get("rename"):
        changed.update(status="renamed", previous_filename="repos/unrelated.json")
    return [changed, {"filename": "other.txt", "status": "added"}] if state.get("unrelated") else [changed]


if state.get("logged_out"):
    sys.exit("gh auth login required")
if endpoint == "graphql":
    assert "sponsor" not in data["query"].lower() and "repositoryOwner" not in data["query"]
    if "query CatalogRepo" in data["query"]:
        assert "fundingLinks" in data["query"]
        assert data["variables"] == {"owner": "alice", "repo": "arcade"}
        if state.get("error"):
            print(json.dumps({"errors": [state["error"]], "data": {"repository": None}}))
            sys.exit("gh: GraphQL error")
        done({"data": {"repository": state["repo"]}})
    assert "mutation SubmitGames" in data["query"]
    proposal = data["variables"]["input"]
    assert proposal["branch"] == {"repositoryNameWithOwner": target[6:], "branchName": state["branch"]}
    assert proposal["expectedHeadOid"] == branches[state["branch"]] == base
    if state.get("interrupt_commit"):
        sys.exit("interrupted before commit")
    addition, = proposal["fileChanges"]["additions"]
    assert addition["path"] == file
    state["changed"] = addition["contents"]
    assert hashlib.sha256(base64.b64decode(state["changed"])).hexdigest()[:16] in state["branch"]
    branches[state["branch"]] = tip
    state["writes"].append("commit")
    if state.get("advance_on_commit"):
        state["base"] = "d" * 40
    done({"data": {"createCommitOnBranch": {"commit": {"oid": tip}}}})
if endpoint == "repos/alice/arcade/contents/couchmix.json?ref=" + "a" * 40:
    contents(state.get("manifest"))
if endpoint == "repos/alice/arcade":
    done({"id": 918273645, "owner": {"id": 123456}, "full_name": "Alice/Arcade",
          "archived": False, "private": False})
if endpoint == "repos/alice/arcade/releases?per_page=100":
    done(state["releases"])
if endpoint == upstream + "/git/ref/heads/main":
    done({"object": {"sha": base}})
if endpoint == upstream + "/contents/" + file + "?ref=" + base:
    contents(state.get("current"))
if endpoint == upstream:
    done({"full_name": "couchmix/catalog", "id": 5, "permissions": {"push": state.get("push", False)}})
if endpoint == "user":
    done({"login": "dev"})
if endpoint == "repos/dev/catalog" or endpoint == target:
    if state.get("fork") and state.get("pending_metadata"):
        state["pending_metadata"] -= 1
        done(None)
    done(state.get("fork"))
if endpoint == upstream + "/forks":
    assert data == {"default_branch_only": True}
    state["writes"].append("fork")
    state["fork"] = {"full_name": state.get("fork_name", "dev/catalog"), "fork": True,
                     "parent": {"id": 5}, "default_branch": "main", "archived": False}
    done(state["fork"])
if endpoint == target + "/git/ref/heads/main":
    if state.get("empty"):
        state["empty"] -= 1
        path.write_text(json.dumps(state))
        sys.exit("gh: Git Repository is empty. (HTTP 409)")
    done({"object": {"sha": state.get("fork_base", base)}})
if endpoint == target + "/git/commits/" + base:
    state["checked_base"] = base
    done(None if state.get("unreachable") else {"sha": base})
if endpoint.startswith(target + "/git/matching-refs/heads/"):
    stem = endpoint.split("/")[-1]
    assert stem.startswith(stem_prefix)
    done([{"ref": "refs/heads/" + branch, "object": {"sha": sha}}
          for branch, sha in branches.items() if branch.startswith(stem)])
if endpoint.startswith(upstream + "/pulls?"):
    query = parse_qs(endpoint.split("?")[1])
    assert query["base"] == ["main"] and query["state"] == ["all"]
    head, = query["head"]
    assert head.startswith(target.split("/")[1] + ":" + stem_prefix)
    state.setdefault("queries", []).append(head)
    pr = state.get("pr")
    done([pr] if pr and head == pr["head"]["label"] else [])
if endpoint == upstream + "/pulls/1/files":
    done(files())
if endpoint.startswith(target + "/git/ref/heads/"):
    branch = endpoint.split("/")[-1]
    done({"object": {"sha": branches[branch]}} if branch in branches else None)
if endpoint == target + "/git/refs":
    assert data["sha"] == base and data["ref"].startswith("refs/heads/" + stem_prefix)
    branch = data["ref"].split("/")[-1]
    assert branch not in branches and base[:12] in branch
    assert target.split("/")[1] + ":" + branch in state["queries"]
    state["writes"].append("branch")
    state["branch"] = branch
    branches[branch] = base
    done({"object": {"sha": base}})
if endpoint == target + "/commits/" + tip:
    done({"parents": [{"sha": base}], "files": files()})
if endpoint == target + "/contents/" + file + "?ref=" + tip:
    done({"type": "file", "encoding": "base64", "content": state["changed"]})
if endpoint == upstream + "/pulls":
    if state.get("interrupt"):
        sys.exit("offline")
    assert data["base"] == "main" and data["head"] == target.split("/")[1] + ":" + state["branch"]
    assert branches[state["branch"]] == tip and state.get("pr", {}).get("state") != "open"
    state["writes"].append("PR")
    state["pr_text"] = data["title"] + " " + data["body"]
    state["pr"] = {"html_url": "https://github.com/couchmix/catalog/pull/1", "number": 1, "state": "open",
                   "head": {"sha": tip, "repo": {"full_name": target[6:]},
                            "ref": state["branch"], "label": data["head"]}}
    done(state["pr"])
sys.exit("Unexpected request " + endpoint)
