"""Repository access and asset submission policy."""

import base64
import hashlib
import hmac
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


class AppError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class GitHubError(AppError):
    def __init__(self, status=None):
        super().__init__(502, "GitHub did not complete the request. You can retry the submission.")
        self.github_status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def asset_path(path):
    if not isinstance(path, str) or not path.startswith("assets/"):
        raise AppError(400, "Use a destination under assets/.")
    try:
        valid_length = len(path.encode("utf-8")) <= 1024
    except UnicodeEncodeError:
        valid_length = False
    parts = path.split("/")
    if not valid_length or any(
        not part or part.casefold() == ".git" or part.endswith((".", " "))
        or re.search(r'[\\:\x00-\x1f\x7f<>|"*?]', part)
        for part in parts
    ):
        raise AppError(400, "The asset path contains an invalid component.")
    return path


class GitHub:
    def __init__(self, repository, token):
        if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repository):
            raise ValueError("Invalid GitHub owner/repository.")
        self.repository = repository
        self.owner = repository.split("/")[0]
        self.url = "https://api.github.com/repos/" + repository
        self.token = token
        self.opener = build_opener(NoRedirect())

    def request(self, method, path, data=None, missing=False):
        request = Request(
            self.url + path,
            data=json.dumps(data).encode() if data is not None else None,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with self.opener.open(request, timeout=20) as response:
                return json.load(response)
        except HTTPError as error:
            if error.code == 404 and missing:
                return None
            raise GitHubError(error.code) from error
        except (URLError, TimeoutError, ValueError) as error:
            raise GitHubError() from error

    def head(self, branch):
        ref = self.request("GET", "/git/ref/heads/" + quote(branch, safe="/"), missing=True)
        return ref["object"]["sha"] if ref else None

    def commit(self, sha):
        return self.request("GET", "/git/commits/" + sha)

    def tree(self, sha):
        tree = self.request("GET", "/git/trees/" + sha)
        if tree["truncated"]:
            raise AppError(409, "GitHub truncated a tree. Its paths could not be verified.")
        return {entry["path"]: entry for entry in tree["tree"]}

    def compare(self, main, head):
        return self.request("GET", f"/compare/{main}...{head}?per_page=1")

    def open_pr(self, branch):
        query = urlencode({"state": "open", "base": "main", "head": f"{self.owner}:{branch}"})
        pulls = self.request("GET", "/pulls?" + query)
        return pulls[0] if pulls else None

    def create_pr(self, branch, username):
        return self.request("POST", "/pulls", {
            "head": branch,
            "base": "main",
            "title": f"Asset updates from {username}",
            "body": f"Asset submissions from OnlineCommit collaborator `{username}`.",
        })


class AssetTree:
    def __init__(self, github, commit):
        self.github = github
        self.root = github.commit(commit)["tree"]["sha"]
        self.trees = {}

    def entry(self, path, destination=False):
        parts = asset_path(path).split("/")
        sha = self.root
        for index, part in enumerate(parts):
            if sha not in self.trees:
                self.trees[sha] = self.github.tree(sha)
            entry = self.trees[sha].get(part)
            if entry is None:
                return None
            if index == len(parts) - 1:
                if entry["type"] == "blob" and entry["mode"] in {"100644", "100755"}:
                    return entry
                break
            if entry["type"] != "tree":
                break
            sha = entry["sha"]
        if destination:
            raise AppError(409, f"{path} conflicts with an existing repository entry.")
        return None

    def read(self, path):
        entry = self.entry(path)
        if entry is None:
            return None
        if entry.get("size", 0) > 20 * 1024 * 1024:
            raise ValueError("Repository asset exceeds the preview size limit.")
        blob = self.github.request("GET", "/git/blobs/" + entry["sha"])
        return base64.b64decode(blob["content"])


class Submissions:
    def __init__(self, github, secret):
        self.github = github
        self.secret = secret

    def heads(self, branch):
        main = self.github.head("main")
        if not main:
            raise AppError(502, "GitHub did not return the main branch.")
        return main, self.github.head(branch)

    def guard_trees(self, before_sha, after_sha):
        before = self.github.tree(before_sha)
        after = self.github.tree(after_sha)
        for root in (before, after):
            assets = root.pop("assets", None)
            if assets and assets["type"] != "tree":
                raise AppError(409, "The pull request must use assets/ as a directory.")
        if before != after:
            raise AppError(409, "The collaborator branch has pull request changes outside assets/.")

    def guard_pr(self, main, head):
        """Prove every root entry outside assets matches the PR merge base."""
        if main == head:
            return 0
        comparison = self.github.compare(main, head)
        base = comparison["merge_base_commit"]["sha"]
        self.guard_trees(self.github.commit(base)["tree"]["sha"],
                         self.github.commit(head)["tree"]["sha"])
        return comparison["ahead_by"]

    def baseline(self, branch, main, head):
        if not head or head == main:
            return "main", main
        ahead = self.guard_pr(main, head)
        if self.github.open_pr(branch):
            return branch, head
        if ahead:
            raise AppError(409, "The branch has pending commits without an open pull request. "
                                "Retry the original submission or ask the maintainer to resolve the branch.")
        return "main", main

    def signature(self, username, files, fields):
        batch = sorted((path, hashlib.sha256(data).hexdigest()) for path, data in files.items())
        message = json.dumps([self.github.repository, username, batch, fields], sort_keys=True)
        return hmac.new(self.secret, message.encode(), hashlib.sha256).hexdigest()

    def preview(self, username, files, review):
        branch = "assets/" + username
        main, head = self.heads(branch)
        ref, sha = self.baseline(branch, main, head)
        tree = AssetTree(self.github, sha)
        for path in files:
            tree.entry(path, destination=True)
        snapshot = {"main": main, "head": head, "base": sha}
        snapshot["signature"] = self.signature(username, files, snapshot)
        return {
            "snapshot": snapshot,
            "baseline": {"ref": ref, "sha": sha},
            "files": review(files, tree.read),
        }

    def submit(self, username, files, snapshot):
        if not isinstance(snapshot, dict) or set(snapshot) != {"main", "head", "base", "signature"}:
            raise AppError(400, "Preview the batch before submitting it.")
        signature = snapshot["signature"]
        fields = {key: snapshot[key] for key in ("main", "head", "base")}
        if not isinstance(signature, str) or not hmac.compare_digest(
            signature.encode(), self.signature(username, files, fields).encode()
        ):
            raise AppError(409, "The batch differs from the preview or the preview has expired.")
        branch = "assets/" + username
        message = f"Submit assets from {username}\n\nOnlineCommit submission: {signature}"
        main, head = self.heads(branch)

        if head and head != fields["head"]:
            current = self.github.commit(head)
            if current["message"] == message and [parent["sha"] for parent in current["parents"]] == [fields["base"]]:
                return self.finish(branch, username, main, head)
        if main != fields["main"] or head != fields["head"]:
            raise AppError(409, "The repository changed. Preview the batch again before submitting.")
        _, baseline = self.baseline(branch, main, head)
        if baseline != fields["base"]:
            raise AppError(409, "The pull request changed. Preview the batch again before submitting.")

        tree = AssetTree(self.github, baseline)
        changes = []
        for path, data in files.items():
            entry = tree.entry(path, destination=True)
            blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
            if entry and entry["sha"] == blob:
                continue
            created = self.github.request("POST", "/git/blobs", {
                "encoding": "base64", "content": base64.b64encode(data).decode(),
            })
            changes.append({"path": path, "mode": entry["mode"] if entry else "100644",
                            "type": "blob", "sha": created["sha"]})

        if not changes:
            raise AppError(409, "This batch matches the repository. There are no changes to submit.")

        updated = self.github.request("POST", "/git/trees", {"base_tree": tree.root, "tree": changes})
        self.guard_trees(tree.root, updated["sha"])
        commit = self.github.request("POST", "/git/commits", {
            "message": message, "tree": updated["sha"], "parents": [baseline],
        })["sha"]
        if self.heads(branch) != (main, head):
            raise AppError(409, "The repository changed. Preview the batch again before submitting.")
        try:
            if head:
                self.github.request("PATCH", "/git/refs/heads/" + quote(branch, safe="/"),
                                    {"sha": commit, "force": False})
            else:
                self.github.request("POST", "/git/refs", {"ref": "refs/heads/" + branch, "sha": commit})
        except GitHubError as error:
            if error.github_status in {409, 422} and self.github.head(branch) != head:
                raise AppError(409, "The branch changed. Retry the submission or preview the batch again.") from error
            raise
        return self.finish(branch, username, main, commit)

    def finish(self, branch, username, main, commit):
        self.guard_pr(main, commit)
        if self.heads(branch) != (main, commit):
            raise AppError(409, "The repository changed during submission. Retry the submission.")
        pull = self.github.open_pr(branch)
        if not pull:
            try:
                pull = self.github.create_pr(branch, username)
            except GitHubError as error:
                if error.github_status != 422:
                    raise
                pull = self.github.open_pr(branch)
                if not pull:
                    raise
        return {"url": pull["html_url"], "number": pull["number"], "commit": commit}
