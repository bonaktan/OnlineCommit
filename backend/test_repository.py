import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from .repository import AppError, GitHubError, Submissions
from .server import Accounts, decode_batch, password_hash


class FakeGitHub:
    repository = "example/assets"

    def __init__(self):
        self.heads = {"main": "main-sha"}
        self.commits = {"main-sha": {"tree": {"sha": "base-tree"}}}
        self.trees = {"base-tree": {"README.md": {"sha": "readme", "type": "blob"}}}
        self.pr = None
        self.closed = set()
        self.fail_create = False
        self.commit_count = 0

    def head(self, branch):
        return self.heads.get(branch)

    def commit(self, sha):
        return self.commits[sha]

    def tree(self, sha):
        return self.trees[sha].copy()

    def compare(self, main, head):
        return {"merge_base_commit": {"sha": "main-sha"}, "ahead_by": 1}

    def open_pr(self, branch):
        return self.pr

    def create_pr(self, branch, username):
        if self.fail_create:
            raise GitHubError(503)
        self.pr = {"html_url": "https://github.com/example/assets/pull/1", "number": 1}
        return self.pr

    def has_closed_pr(self, branch, commit):
        return commit in self.closed

    def request(self, method, path, data=None):
        if method == "POST" and path == "/git/blobs":
            return {"sha": data["content"]}
        if method == "POST" and path == "/git/trees":
            index = self.commit_count + 1
            assets_tree = f"assets-tree-{index}"
            root_tree = f"root-tree-{index}"
            root = self.tree(data["base_tree"])
            assets = self.tree(root["assets"]["sha"]) if "assets" in root else {}
            for entry in data["tree"]:
                parts = entry["path"].split("/")
                assert len(parts) == 2 and parts[0] == "assets"
                assets[parts[1]] = entry
            root["assets"] = {"sha": assets_tree, "type": "tree"}
            self.trees[assets_tree] = assets
            self.trees[root_tree] = root
            return {"sha": root_tree}
        if method == "POST" and path == "/git/commits":
            self.commit_count += 1
            sha = f"commit-{self.commit_count}"
            self.commits[sha] = {
                "tree": {"sha": data["tree"]}, "message": data["message"],
                "parents": [{"sha": sha} for sha in data["parents"]],
            }
            return {"sha": sha}
        if method == "POST" and path == "/git/refs":
            branch = data["ref"].removeprefix("refs/heads/")
            assert branch not in self.heads
            self.heads[branch] = data["sha"]
            return {}
        if method == "PATCH" and path == "/git/refs/heads/assets/alex":
            assert data["force"] is False
            self.heads["assets/alex"] = data["sha"]
            return {}
        if method == "GET" and path.startswith("/git/blobs/"):
            return {"content": path.removeprefix("/git/blobs/")}
        raise AssertionError((method, path))


class SubmissionTests(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub()
        self.service = Submissions(self.github, b"synthetic testing secret")
        self.files = {"assets/portrait.png": b"image"}

    def preview(self):
        return self.service.preview(
            "alex", self.files, lambda files, read: {path: read(path) for path in files},
        )

    def test_retries_pr_creation_without_second_commit(self):
        preview = self.preview()
        self.assertEqual(preview["baseline"], {"ref": "main", "sha": "main-sha"})
        self.github.fail_create = True
        with self.assertRaises(GitHubError):
            self.service.submit("alex", self.files, preview["snapshot"])
        self.assertEqual(self.github.head("assets/alex"), "commit-1")

        self.github.fail_create = False
        result = self.service.submit("alex", self.files, preview["snapshot"])
        self.assertEqual(result["number"], 1)
        self.assertEqual(self.github.commit_count, 1)
        self.assertEqual(self.github.head("main"), "main-sha")

        self.files = {"assets/portrait.png": b"new image"}
        preview = self.preview()
        self.assertEqual(preview["files"], {"assets/portrait.png": b"image"})
        self.assertEqual(preview["baseline"], {"ref": "assets/alex", "sha": "commit-1"})
        result = self.service.submit("alex", self.files, preview["snapshot"])
        self.assertEqual((result["number"], result["commit"]), (1, "commit-2"))

    def test_stale_or_changed_snapshot_cannot_write(self):
        snapshot = self.preview()["snapshot"]
        with self.assertRaisesRegex(AppError, "batch differs"):
            self.service.submit("alex", {"assets/portrait.png": b"changed"}, snapshot)
        self.github.heads["main"] = "moved-main"
        with self.assertRaisesRegex(AppError, "repository changed"):
            self.service.submit("alex", self.files, snapshot)
        self.assertEqual(self.github.commit_count, 0)

    def test_does_not_reopen_a_closed_pr_on_retry(self):
        snapshot = self.preview()["snapshot"]
        self.service.submit("alex", self.files, snapshot)

        self.files = {"assets/portrait.png": b"replacement image"}
        replacement = self.preview()["snapshot"]
        self.service.submit("alex", self.files, replacement)
        self.github.pr = None

        with self.assertRaisesRegex(AppError, "no longer open"):
            self.service.submit("alex", self.files, replacement)

    def test_does_not_reopen_a_closed_initial_pr(self):
        snapshot = self.preview()["snapshot"]
        result = self.service.submit("alex", self.files, snapshot)
        self.github.pr = None
        self.github.closed.add(result["commit"])
        with self.assertRaisesRegex(AppError, "already been closed"):
            self.service.submit("alex", self.files, snapshot)
        self.assertIsNone(self.github.pr)

    def test_detects_existing_non_asset_changes(self):
        self.github.heads["assets/alex"] = "unsafe-head"
        self.github.commits["unsafe-head"] = {"tree": {"sha": "unsafe-tree"}}
        self.github.trees["unsafe-tree"] = {
            "README.md": {"sha": "changed-readme", "type": "blob"},
        }
        with self.assertRaisesRegex(AppError, "outside assets"):
            self.preview()

    def test_rejects_path_traversal_and_file_directory_collision(self):
        content = base64.b64encode(b"data").decode()
        for path in ("readme.md", "assets/../README.md", "assets/.GiT/foo", "assets/a\\b"):
            with self.subTest(path=path), self.assertRaises(AppError):
                decode_batch({"files": [{"path": path, "data": content}]})
        with self.assertRaisesRegex(AppError, "both a file and a directory"):
            decode_batch({"files": [
                {"path": "assets/folder", "data": content},
                {"path": "assets/folder/file", "data": content},
            ]})

    def test_removing_account_revokes_existing_session(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "accounts.json"
            salt = b"synthetic-test-salt"
            password = "synthetic-test-password"
            path.write_text(json.dumps({
                "alex": {"salt": salt.hex(), "hash": password_hash(password, salt)},
            }))
            accounts = Accounts(path)
            token = accounts.login("alex", password, "127.0.0.1", None)
            self.assertEqual(accounts.username(token), "alex")
            path.unlink()
            with self.assertRaisesRegex(AppError, "Sign in"):
                accounts.username(token)
            self.assertNotIn(token, accounts.sessions)


if __name__ == "__main__":
    unittest.main()
