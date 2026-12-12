"""Submit a reviewed per-game catalog change, without touching the game checkout."""
import base64
import difflib
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from urllib.parse import quote, urlencode

from cli_common import Fail, clean_text, say
from kit import catalog, publish
from library import catalog as directory
from library.registry import github_id
from library.release_assets import RELEASE_PAGE, assets_by_arch
from runner import manifest

CATALOG = "couchmix/catalog"
BASE = "main"
COMMIT = """
mutation SubmitGames($input: CreateCommitOnBranchInput!) {
  createCommitOnBranch(input: $input) { commit { oid } }
}
"""


class _LoginRequired(Fail):
    """An itch.io preview can still show the manual approval without a GitHub login."""


def _api(endpoint, data=None, *, missing_ok=False, initializing=False):
    """Use gh only for authenticated API requests, never its current repo or Git remotes."""
    gh = shutil.which("gh")
    if not gh:
        raise Fail("Install the GitHub CLI (gh) and run gh auth login, or open a catalog PR manually.")
    command = [gh, "api", "--hostname", "github.com", endpoint]
    if data is not None:
        command += ["--input", "-"]
    try:
        result = subprocess.run(command, capture_output=True, timeout=60,
                                input=json.dumps(data).encode() if data is not None else None,
                                stdin=None if data is not None else subprocess.DEVNULL)
    except subprocess.TimeoutExpired as error:
        raise Fail(f"GitHub timed out on {endpoint}. Check your connection and retry.") from error
    if result.returncode:
        if (missing_ok or initializing) and b"(HTTP 404)" in result.stderr:
            return None
        if initializing and b"(HTTP 409)" in result.stderr:
            return None  # GitHub can return an empty Git database during fork creation.
        if endpoint == "graphql" and result.stdout:
            # gh exits nonzero even for a structured GraphQL error response.
            try:
                body = directory.load_json(result.stdout)
            except ValueError:
                body = None
            if isinstance(body, dict) and body.get("errors"):
                return body
        reason = clean_text(result.stderr.decode("utf-8", errors="replace"), 512)
        if b"(HTTP 401)" in result.stderr or "gh auth login" in reason or "not logged in" in reason.lower():
            raise _LoginRequired("Sign in with gh auth login to access the catalog.")
        raise Fail(f"GitHub request failed for {endpoint}: {reason}. Check gh auth login and repository access.")
    value = directory.load_json(result.stdout)
    if not isinstance(value, (dict, list)):
        raise Fail(f"Unexpected GitHub response for {endpoint}.")
    return value


def _graphql(query, **variables):
    result = _api("graphql", {"query": query, "variables": variables})
    if result.get("errors"):
        error = result["errors"][0]
        detail = clean_text(error.get("message", "Unknown GitHub error"), 512)
        if error.get("type") == "NOT_FOUND" and query == directory.CATALOG_QUERY:
            raise Fail(f"GitHub couldn't find {variables['owner']}/{variables['repo']}. "
                       f"Check --repo OWNER/REPO and make sure it is public. {detail}")
        raise Fail(f"GitHub: {detail}. Check repository access and retry the submission.")
    if not result.get("data"):
        raise Fail("GitHub returned incomplete data. Check gh auth status and retry.")
    return result["data"]


def _contents(repo, path, ref, *, missing_ok=False):
    if not directory.SHA.fullmatch(ref):
        raise Fail(f"Invalid commit for {repo}.")
    result = _api(f"repos/{repo}/contents/{path}?ref={ref}", missing_ok=missing_ok)
    if result is None and missing_ok:
        return None
    if not isinstance(result, dict) or result.get("type") != "file" or result.get("encoding") != "base64":
        raise Fail(f"Expected a regular file at {repo}/{path}.")
    return base64.b64decode("".join(result["content"].splitlines()), validate=True)


def _source(explicit):
    if explicit:
        # The checkout can belong to a completely different project.
        return publish.check_repo(explicit).lower(), {}
    root = catalog.locate(Path.cwd())
    if not shutil.which("git"):
        raise Fail("Install git or specify --repo OWNER/REPO.")
    result = subprocess.run(["git", "-C", root, "remote", "get-url", "--all", "origin"],
                            capture_output=True, text=True, stdin=subprocess.DEVNULL)
    urls = result.stdout.splitlines()
    name = publish.repo_from_remote(urls[0]) if len(urls) == 1 and not result.returncode else None
    if not name:
        raise Fail("Expected one GitHub origin. Specify --repo OWNER/REPO to choose a repository.")
    try:
        local = catalog.read(root)
    except (Fail, OSError):
        say("Can't compare the local couchmix.json. Using the public default branch.", sys.stderr)
        local = {}
    return publish.check_repo(name).lower(), local


def _remote_games(repo):
    owner, name = repo.split("/")
    node = _graphql(directory.CATALOG_QUERY, owner=owner, repo=name)["repository"]
    if not node or node["visibility"] != "PUBLIC" or node["isArchived"] is not False:
        raise Fail(f"{repo} must be public and active before submission.")
    if node["nameWithOwner"].lower() != repo:
        raise Fail(f"{repo} moved. Check its new owner and specify the current --repo OWNER/REPO.")
    branch = node["defaultBranchRef"]
    if not branch:
        raise Fail(f"Push couchmix.json to the default branch of {repo} first.")
    raw = _contents(repo, "couchmix.json", branch["target"]["oid"], missing_ok=True)
    if raw is None:
        raise Fail(f"Missing couchmix.json on {repo}'s default branch. Commit and push it first.")
    try:
        games = manifest.games(raw)
    except manifest.Refused as error:
        raise Fail(f"Invalid couchmix.json on {repo}'s default branch: {error}") from error
    try:
        identity = directory.repo_identity(node)
    except ValueError:
        # Older GraphQL databaseId fields can be null even for a public account.
        rest = _api(f"repos/{repo}")
        if (rest["full_name"].lower() != repo or rest["private"] is not False or rest["archived"] is not False
                or not directory.numeric_id(rest["id"]) or not directory.numeric_id(rest["owner"]["id"])):
            raise Fail(f"{repo} changed during lookup. Check the repository before retrying.")
        identity = {"repo_id": rest["id"], "owner_id": rest["owner"]["id"]}
    return node, games, identity


def _check_releases(repo, slugs):
    if not slugs:
        return
    releases = _api(f"repos/{repo}/releases?per_page={RELEASE_PAGE}")
    if len(releases) >= RELEASE_PAGE and all(r.get("prerelease") or r.get("draft") for r in releases):
        latest = _api(f"repos/{repo}/releases/latest", missing_ok=True)
        if latest:
            releases.append(latest)
    for slug in slugs:
        gid = github_id(repo, slug)
        if not any(assets_by_arch(release, gid, allow_prerelease=True) for release in releases):
            raise Fail(f"No published Couchmix archive for {repo}/{slug}. Run couchmix release "
                       "and wait for the release workflow to finish.")


def _funding(node, stream):
    for link in node.get("fundingLinks") or []:
        try:
            directory.funding_host(link["url"])
            destination = link["url"]
            if link["platform"] == "GITHUB":
                destination = directory.github_sponsors_url(destination)
        except ValueError as error:
            destination = f"skipped ({error})"
        say(f"  {clean_text(link['platform'])}: {destination}", stream)
    funding = directory.funding_for(node)
    host = directory.funding_host(funding["url"]) if funding else None
    selected = f"{funding['url']} ({host})" if funding else "none (support will stay hidden)"
    say(f"Selected support destination: {selected}", stream)
    if funding and funding["platform"] == "GITHUB":
        say("Couchmix doesn't verify GitHub Sponsors status. Check that the page accepts sponsorships.", stream)
    say("QR links must use HTTPS, an ASCII hostname and at most 458 UTF-8 bytes.", stream)
    say("Deleting FUNDING.yml may restore GitHub account defaults. Without an eligible funding link, "
        "support stays hidden. Use --no-support SLUG to disable support for a game.", stream)
    return host


def _confirm(message):
    try:
        return input(f"{message} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _choose(args, games, existing, interactive):
    selected, enable, disable = ({s.lower() for s in values or []}
                                 for values in (args.game, args.support, args.no_support))
    if enable & disable:
        raise Fail("Choose either --support or --no-support for each game.")
    if selected and (enable | disable) - selected:
        raise Fail("Use --game for every game named with --support or --no-support.")
    selected = selected or (enable | disable)
    if not args.game and disable - existing.keys():
        raise Fail("Use --game SLUG to request a new listing. --no-support alone only edits listed games.")
    if not selected and len(games) == 1:
        selected = set(games)
    if not selected and interactive:
        try:
            selected = set(input("Game slugs to submit (space-separated): ").lower().split())
        except EOFError:
            pass
    if not selected:
        raise Fail("Choose at least one game with --game SLUG. Repeat for additional games.")
    # An approved game may have left the manifest since review. Its author
    # must still be able to withdraw support without republishing the game.
    missing = selected - games.keys() - (disable & existing.keys())
    if missing:
        raise Fail(f"Missing from the default branch: {', '.join(sorted(missing))}. Check the slugs and git push.")
    merged = existing.copy()
    for slug in sorted(selected):
        if slug in disable:
            merged[slug] = {}
        elif slug in enable or (interactive and not (enable or disable) and not existing.get(slug)
                                and _confirm(f"Request developer support for {slug}?")):
            merged[slug] = {"support": True}
        else:
            merged.setdefault(slug, {})
    return sorted(selected), merged


def _base():
    return _api(f"repos/{CATALOG}/git/ref/heads/{BASE}")["object"]["sha"]


def _fork(upstream, base):
    """Find the contributor's writable fork and wait for GitHub to populate it."""
    if upstream.get("permissions", {}).get("push"):
        return CATALOG
    login = _api("user")["login"]
    name = publish.check_repo(f"{login}/catalog")
    fork = _api(f"repos/{name}", initializing=True)
    if not fork:
        created = _api(f"repos/{CATALOG}/forks", {"default_branch_only": True})
        name = publish.check_repo(created["full_name"])
        if name.split("/")[0].lower() != login.lower():
            raise Fail(f"{name} is not your fork of {CATALOG}. Check your GitHub login.")
    for delay in (0, 1, 2, 3, 4):
        if delay:
            time.sleep(delay)
        if not fork:
            fork = _api(f"repos/{name}", initializing=True)
            if not fork:
                continue
        # GitHub may redirect an old fork name after its owner renames it.
        name = publish.check_repo(fork["full_name"])
        if (name.split("/")[0].lower() != login.lower() or not fork.get("fork")
                or (fork.get("parent") or {}).get("id") != upstream["id"]):
            raise Fail(f"{name} is not your fork of {CATALOG}. Check your forks or open a manual PR.")
        if fork["archived"] or fork.get("disabled"):
            raise Fail(f"{name} is archived or disabled. Restore the fork or open a manual PR.")
        # A fork can exist before its first ref does. An older fork may also
        # lack the commit we reviewed. Never reset or merge its default branch.
        branch = quote(fork["default_branch"], safe="/")
        ref = _api(f"repos/{name}/git/ref/heads/{branch}", initializing=True)
        if ref and ref["object"]["sha"] == base:
            return name
        if ref:
            commit = _api(f"repos/{name}/git/commits/{base}", initializing=True)
            if commit and commit["sha"] == base:
                return name
    raise Fail(f"{name} cannot access the current {CATALOG}/{BASE} yet. Wait and retry. "
               "If it remains unavailable, check your fork or submit a manual PR. "
               "Couchmix left the fork's default branch unchanged.")


def _only_approval(files, path):
    return (len(files) == 1 and files[0]["filename"] == path
            and files[0]["status"] in ("added", "modified") and "previous_filename" not in files[0])


def _submission(target, stem, base, path, content):
    """Find an existing PR across base revisions, or a branch safe to resume."""
    prefix = "refs/heads/"
    refs = _api(f"repos/{target}/git/matching-refs/heads/{stem}")
    branches = {ref["ref"].removeprefix(prefix): ref["object"]["sha"] for ref in refs
                if ref["ref"].startswith(prefix) and re.fullmatch(stem + r"-[0-9a-f]{12}(-[0-9]+)?",
                                                                  ref["ref"][len(prefix):])}
    # A new base gets a new branch. A closed PR reserves its old branch
    # name even when the contributor has deleted the corresponding ref.
    candidate = f"{stem}-{base[:12]}"
    owner = target.split("/")[0]
    pulls = f"repos/{CATALOG}/pulls"

    def history(branch):
        query = urlencode({"state": "all", "base": BASE, "head": f"{owner}:{branch}"})
        rows = _api(f"{pulls}?{query}")
        for pr in rows:
            if pr["state"] != "open":
                continue
            head = pr["head"]
            if ((head.get("repo") or {}).get("full_name", "").lower() != target.lower()
                    or head["ref"] != branch or head["sha"] != branches.get(branch)
                    or not _only_approval(_api(f"{pulls}/{pr['number']}/files"), path)
                    or _contents(target, path, head["sha"], missing_ok=True) != content):
                raise Fail(f"The existing submission changed. Review {pr['html_url']} before retrying.")
            return pr["html_url"], True
        return None, bool(rows)

    used = set()
    for branch in branches:
        url, taken = history(branch)
        if url:
            return url, None, None
        if taken:
            used.add(branch)
    for number in range(1, 11):
        branch = candidate if number == 1 else f"{candidate}-{number}"
        if branch in used:
            continue
        if branch not in branches:
            url, taken = history(branch)
            if url:
                return url, None, None
            if taken:
                continue
        return None, branch, branches.get(branch)
    raise Fail(f"Several prior submissions occupy branches in {target}. Review them or open a manual PR.")


def _open_pr(entry, path, base, content):
    upstream = _api(f"repos/{CATALOG}")
    if upstream["full_name"].lower() != CATALOG or _base() != base:
        raise Fail("The upstream catalog changed. Rerun submit to review the new diff.")
    target = _fork(upstream, base)
    if "game_id" in entry:
        from library.itch import project_url
        key = f"itch-{entry['game_id']}"
        title = f"Update itch.io listing for {entry['project']}"
        body = f"Please verify creator attribution and access for {project_url(entry['project'])}."
    else:
        # Preserve the existing GitHub branch namespace for safe retries.
        key = entry["repo_id"]
        title = f"Update catalog listing for {entry['repo']}"
        body = f"Please review the selected games in https://github.com/{entry['repo']}."
    stem = f"submit-{key}-{hashlib.sha256(content).hexdigest()[:16]}"
    existing, branch, sha = _submission(target, stem, base, path, content)
    if existing:
        return existing
    head = f"{target.split('/')[0]}:{branch}"
    remote = f"repos/{target}"
    if not sha:
        ref = _api(f"{remote}/git/refs", {"ref": "refs/heads/" + branch, "sha": base})
        sha = ref["object"]["sha"]
    if sha == base:
        # The expected head prevents a concurrent edit from being overwritten.
        result = _graphql(COMMIT, input={
            "branch": {"repositoryNameWithOwner": target, "branchName": branch},
            "expectedHeadOid": base,
            "message": {"headline": title},
            "fileChanges": {"additions": [{"path": path, "contents": base64.b64encode(content).decode()}]},
        })
        sha = result["createCommitOnBranch"]["commit"]["oid"]
    else:
        # Resume only our exact one-file change on the reviewed upstream commit.
        commit = _api(f"{remote}/commits/{sha}")
        if ([p["sha"] for p in commit["parents"]] != [base]
                or not _only_approval(commit["files"], path)
                or _contents(target, path, sha) != content):
            raise Fail(f"Inspect https://github.com/{target}/tree/{branch} before retrying. "
                       "The branch has other changes or a different base. Open a manual PR if needed.")
    if _api(f"{remote}/git/ref/heads/{branch}")["object"]["sha"] != sha:
        raise Fail(f"{head} changed while submitting. Inspect it before retrying.")
    if _base() != base:
        raise Fail("The upstream catalog changed. Rerun submit to review the new diff.")
    pr = _api(f"repos/{CATALOG}/pulls", {
        "base": BASE, "head": head, "title": title,
        "body": body,
    })
    return pr["html_url"]


def _publish_slugs(folder):
    """Skip local build/watch validation for GitHub games. Never guess past a broken target."""
    path = folder / "couchmix-dev.json"
    if path.is_symlink():
        raise Fail("Use a regular couchmix-dev.json or specify --repo OWNER/REPO for GitHub.")
    if not path.exists():
        return set()
    try:
        cfg = directory.load_json(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise Fail("Can't read couchmix-dev.json. Fix it or specify --repo OWNER/REPO for GitHub.") from error
    table = cfg.get("publish", {}) if isinstance(cfg, dict) else None
    if not isinstance(table, dict) or any(not manifest.SLUG.fullmatch(k) or k != k.lower() for k in table):
        raise Fail("Check the publish settings in couchmix-dev.json or specify --repo OWNER/REPO for GitHub.")
    return set(table)


def _itch_games(args, factory):
    """Resolve local publication choices before touching the source remote."""
    if args.repo or not factory:
        return []
    from kit import itch_target
    cwd = Path.cwd()
    root = catalog.locate(cwd)
    requested = [name.lower() for flags in (args.game, args.support, args.no_support) for name in flags or []]
    try:
        games = catalog.read(root)
    except (Fail, OSError):
        # The local manifest may be a work in progress. A visible target in
        # this game folder still takes precedence over the source remote.
        for folder in (cwd, *cwd.parents):
            local = _publish_slugs(folder)
            if local and (not requested or local.intersection(requested)):
                raise Fail("Check couchmix.json for the local publish target or specify --repo OWNER/REPO for GitHub.")
            if folder == root:
                break
        return []  # GitHub can submit from its public manifest without a local one.
    ambiguous = False
    if not requested:
        try:
            requested = [catalog.choose(cwd, None, root, games)]
        except Fail:
            # Without any local itch targets, keep the GitHub submitter's
            # default-branch selection and interactive behavior unchanged.
            requested = list(games)
            ambiguous = True
    selected = []
    for slug in dict.fromkeys(requested):
        if slug in games and slug in _publish_slugs(catalog.game_root(root, games[slug])):
            project = factory(cwd, slug)
            target = itch_target.selected(project)
            if target is None:
                raise Fail(f"The publish settings for {slug} changed. Check couchmix-dev.json and retry.")
            selected.append((project, target))
    if selected:
        if ambiguous:
            raise Fail("Select a game with --game SLUG. Repeat --game for more games.")
        missing = set(requested) - games.keys()
        if missing:
            raise Fail("Unknown game in couchmix.json: " + ", ".join(sorted(missing)) + ". Check the slugs.")
        names = {project.name for project, _ in selected}
        other = set(requested) - names
        if other:
            raise Fail("Submit providers separately. Run couchmix submit --game " + sorted(names)[0]
                       + " and couchmix submit --game " + sorted(other)[0] + ".")
        if args.support or args.no_support:
            raise Fail("--support and --no-support are only for GitHub games.")
        if len(selected) != len({target.game_id for _, target in selected}):
            raise Fail("Only one game can be listed per itch.io game ID.")
    return selected


def _itch_submit(args, selected):
    from library import itch, itch_catalog
    stream = sys.stderr if args.json else sys.stdout
    source = itch.Source()
    manual = not shutil.which("gh")
    try:
        base = None if manual else _base()
    except _LoginRequired:
        if not args.dry_run:
            raise
        manual = True
        base = None
    reports = []
    changes = []
    for project, target in selected:
        info = source.resolve(target.project)
        if not isinstance(info, dict) or not directory.numeric_id(info.get("game_id")):
            raise Fail("Unexpected itch.io project data. Check the public project and retry.")
        if info["game_id"] != target.game_id:
            raise Fail("The public project ID changed. Verify the destination with couchmix publish-target.")
        channels = itch_catalog.validate_channels(source.channels(target.game_id, target.targets))
        entry = itch_catalog.approval(target.game_id, target.project, project.name, project.entry())
        path = "itch/" + itch_catalog.approval_filename(target.game_id)
        raw = None if manual else _contents(CATALOG, path, base, missing_ok=True)
        current = None if raw is None else itch_catalog.validate_approval(directory.load_json(raw))
        if current and any(entry[key] != current[key] for key in ("game_id", "project", "slug")):
            raise Fail(f"{path} has a different project or slug. Request a manual review.")
        content = (json.dumps(entry, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode()
        before = json.dumps(current, indent=2, ensure_ascii=False, sort_keys=True) if current else ""
        diff = "\n".join(difflib.unified_diff(before.splitlines(), content.decode().splitlines(),
                                               fromfile=path if current else "/dev/null", tofile=path, lineterm=""))
        report = {"ok": True, "provider": "itch", "dry_run": args.dry_run, "manual": manual,
                  "project_url": itch.project_url(target.project), "entry": entry, "path": path,
                  "channels": channels, "changed": entry != current, "diff": diff, "url": None}
        reports.append(report)
        say(f"Confirm developer attribution for {report['project_url']} (ID {target.game_id}).", stream)
        say("Visible channels: " + ", ".join(sorted(channels)), stream)
        say(f"Only these public fields leave this checkout in {path}:\n" + content.decode().rstrip(), stream)
        if diff:
            say(diff, stream)
            changes.append((report, content))
        else:
            say("The catalog already matches. No changes.", stream)
        if manual:
            say(f"Without a GitHub CLI login, compare {path} manually and open a one-file PR "
                f"to https://github.com/{CATALOG}.", stream)
    if changes and not manual and not args.dry_run:
        if not args.yes:
            if args.json or not sys.stdin.isatty():
                raise Fail("Use --dry-run to preview or --yes to open the catalog PRs.")
            if not _confirm(f"Open {len(changes)} separate catalog PR(s), creating a personal fork if needed?"):
                raise Fail("Submission cancelled.")
        for report, content in changes:
            report["url"] = _open_pr(report["entry"], report["path"], base, content)
            say(f"Catalog pull request: {report['url']}", stream)
    return (reports[0] if len(reports) == 1 else
            {"ok": True, "provider": "itch", "dry_run": args.dry_run, "submissions": reports})


def run(args, *, project_factory=None):
    try:
        selected = _itch_games(args, project_factory)
        if selected:
            return _itch_submit(args, selected)
        return _submit(args)
    except (KeyError, AttributeError, TypeError, IndexError) as error:
        raise Fail("Unexpected submission data. Check the publishing target and catalog access, then retry.") from error


def _submit(args):
    interactive = not args.json and not args.yes and sys.stdin.isatty()
    stream = sys.stderr if args.json else sys.stdout
    repo, local = _source(args.repo)
    node, games, identity = _remote_games(repo)
    path = "repos/" + directory.approval_filename(repo)
    base = _base()
    raw = _contents(CATALOG, path, base, missing_ok=True)
    current = None
    if raw is not None:
        current = directory.validate_approval(directory.load_json(raw))
        if current["repo"] != repo or any(current[k] != v for k, v in identity.items()):
            raise Fail(f"{path} has a different repository or owner ID. Ask maintainers for a new review.")
    existing = current["games"] if current else {}
    say(f"Public games in {repo}:", stream)
    for slug, entry in games.items():
        status = "support enabled" if existing.get(slug) else "listed" if slug in existing else "unlisted"
        say(f"  {slug} ({clean_text(entry.get('title') or slug, 128)}) — {status}", stream)
    unpublished = sorted(local.keys() - games.keys())
    if unpublished:
        say(f"Only in this checkout: {', '.join(unpublished)}. Push before submitting.", stream)
    host = _funding(node, stream)
    selected, merged = _choose(args, games, existing, interactive)
    entry = directory.validate_approval({"repo": repo, **identity, "games": merged})
    report = {"ok": True, "dry_run": args.dry_run, "path": path, "entry": entry,
              "selected": selected, "local_only": unpublished, "funding_host": host,
              "changed": entry != current, "url": None}
    if entry == current:
        say("The catalog already matches. No changes.", stream)
        return report
    _check_releases(repo, [s for s in selected if s not in existing or (merged[s] and not existing[s])])
    content = (json.dumps(entry, indent=2) + "\n").encode()
    before = raw.decode("utf-8") if raw is not None else ""
    diff = difflib.unified_diff(before.splitlines(), content.decode().splitlines(),
                                fromfile=path if current else "/dev/null", tofile=path, lineterm="")
    say("\n".join(diff), stream)
    if args.dry_run:
        say("Dry run. No fork, branch or pull request created.", stream)
        return report
    if not args.yes:
        if not interactive:
            raise Fail("Use --dry-run to preview the change or --yes to open the catalog PR.")
        if not _confirm(f"Create a branch, a personal fork if needed, and a PR to {CATALOG}?"):
            raise Fail("Submission cancelled.")
    report["url"] = _open_pr(entry, path, base, content)
    say(f"Catalog pull request: {report['url']}", stream)
    return report
