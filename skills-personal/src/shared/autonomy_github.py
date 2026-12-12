"""GitHub observations and one-task pull request delivery for enrolled runs."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

REPOSITORY = "takurot/poteto-skills"
REPOSITORY_ID = 1388683276
GITHUB_ACTIONS = 15368
_OID = re.compile(r"[a-f0-9]{40}")
_TASK_BRANCH = re.compile(r"issue/([1-9][0-9]*)-takurot-[a-f0-9]{16,64}")
_TOKEN_LIKE = re.compile(r"\b(?:github_pat_|gh[pousr]_|sk-)[A-Za-z0-9_-]{16,}")
_GH = ("/opt/homebrew/bin/gh", "/usr/local/bin/gh", "/usr/bin/gh")
CheckResult = Literal["pass", "fail", "pending", "blocked"]


class GitHubError(RuntimeError):
    pass


class IncompatiblePolicy(GitHubError):
    """An observed repository setting conflicts with the enrolled policy."""


class RepositoryIdentityError(IncompatiblePolicy):
    pass


class UncertainPullRequest(GitHubError):
    pass


@dataclass(frozen=True)
class RequiredCheck:
    context: str
    app_id: int


@dataclass(frozen=True)
class PublicationPolicy:
    base: str
    required: tuple[RequiredCheck, ...]


@dataclass(frozen=True)
class PullRequest:
    number: int
    head: str
    base: str
    branch: str
    url: str
    merge_sha: str | None
    base_sha: str
    issue: int


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, url):
        return None


def _oid(value: object) -> str:
    if not isinstance(value, str) or not _OID.fullmatch(value):
        raise GitHubError("GitHub object ID is unavailable")
    return value


def _positive(value: object) -> int:
    if type(value) is not int or value < 1:
        raise GitHubError("GitHub object number is unavailable")
    return value


def _object(value: object) -> dict:
    if not isinstance(value, dict):
        raise GitHubError("GitHub object is unavailable")
    return value


def _array(value: object) -> list:
    if not isinstance(value, list):
        raise GitHubError("GitHub collection is unavailable")
    return value


def _diagnostic_text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    clean = "".join(character for character in value if character.isprintable() or character == "\n")
    return _TOKEN_LIKE.sub("[redacted]", clean)[:limit]


def _run_result(run: dict) -> CheckResult:
    if run.get("status") != "completed":
        return "pending"
    conclusion = run.get("conclusion")
    if conclusion == "success":
        return "pass"
    return "fail" if conclusion == "failure" else "blocked"


def _token() -> str:
    binary = next((path for path in _GH if Path(path).is_file()), None)
    if binary is None:
        raise GitHubError("GitHub CLI is unavailable")
    environment = {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "GH_NO_UPDATE_NOTIFIER": "1"}
    for name in ("GH_CONFIG_DIR", "GH_TOKEN", "GITHUB_TOKEN"):
        if name in os.environ:
            environment[name] = os.environ[name]
    try:
        result = subprocess.run(
            [binary, "auth", "token", "--hostname", "github.com"], check=True,
            capture_output=True, text=True, timeout=15, cwd="/", env=environment,
        )
    except (OSError, subprocess.SubprocessError):
        raise GitHubError("GitHub authentication is unavailable") from None
    token = result.stdout.strip()
    if not re.fullmatch(r"[A-Za-z0-9_]+", token):
        raise GitHubError("GitHub authentication is unavailable")
    return token


class _REST:
    def __init__(self):
        self.token = _token()
        self.opener = build_opener(ProxyHandler({}), _NoRedirect())

    def __call__(self, method: str, path: str, params: dict | None, body: dict | None):
        url = f"https://api.github.com/{path}"
        if params:
            url = f"{url}?{urlencode(params)}"
        request = Request(
            url, method=method, data=json.dumps(body).encode() if body is not None else None,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with self.opener.open(request, timeout=30) as response:
                data = response.read(4_000_001)
                if len(data) > 4_000_000:
                    raise GitHubError("GitHub response exceeded the supported size")
                return json.loads(data)
        except HTTPError as error:
            if error.code == 404 and method == "GET":
                return None
            raise GitHubError(f"GitHub {method} failed with HTTP {error.code}") from None
        except (URLError, OSError, ValueError):
            raise GitHubError(f"GitHub {method} response is unavailable") from None


class GitHub:
    def __init__(self, repository: str, *, transport: Callable | None = None):
        if repository != REPOSITORY:
            raise GitHubError("repository is outside the supported enrollment scope")
        self.repository = repository
        self._request = transport if transport is not None else _REST()

    def _get(self, path: str = "", **params):
        suffix = f"/{path}" if path else ""
        return self._request("GET", f"repos/{self.repository}{suffix}", params or None, None)

    def _actor_id(self) -> int:
        actor = _object(self._request("GET", "user", None, None))
        return _positive(actor.get("id"))

    def _repository(self) -> dict:
        self._actor_id()
        repository = _object(self._get())
        owner = _object(repository.get("owner"))
        if (repository.get("full_name") != self.repository or repository.get("id") != REPOSITORY_ID
                or repository.get("default_branch") != "main" or owner.get("type") != "User"):
            raise RepositoryIdentityError("authenticated repository identity or default branch changed")
        return repository

    def repository_id(self) -> int:
        return self._repository()["id"]

    def git_token(self) -> str:
        if not isinstance(self._request, _REST):
            raise GitHubError("Git HTTPS credential is unavailable")
        return self._request.token

    def base_tip(self, base: str) -> str:
        self._check_base(base)
        return self._tip("main", _object(self._get("git/ref/heads/main")))

    def issue(self, number: int) -> dict:
        number = _positive(number)
        issue = _object(self._get(f"issues/{number}"))
        if issue.get("number") != number or "pull_request" in issue or issue.get("state") != "open":
            raise GitHubError("open Issue identity is unavailable")
        if not isinstance(issue.get("title"), str) or (
            issue.get("body") is not None and not isinstance(issue.get("body"), str)
        ):
            raise GitHubError("Issue content is unavailable")
        return {"number": number, "state": "open", "title": issue["title"], "body": issue.get("body") or ""}

    def task_tip(self, branch: str) -> str | None:
        self._check_branch(branch)
        response = self._get(f"git/ref/heads/{quote(branch, safe='/')}")
        if response is None:
            return None
        return self._tip(branch, _object(response))

    def _tip(self, branch: str, ref: dict) -> str:
        target = _object(ref.get("object"))
        if ref.get("ref") != f"refs/heads/{branch}" or target.get("type") != "commit":
            raise GitHubError("GitHub ref did not match the expected branch")
        return _oid(target.get("sha"))

    def _check_base(self, base: str) -> None:
        if base != "main":
            raise GitHubError("base branch is outside the enrollment scope")

    def _check_branch(self, branch: str, issue: int | None = None) -> None:
        match = _TASK_BRANCH.fullmatch(branch)
        if not match or (issue is not None and match[1] != str(_positive(issue))):
            raise GitHubError("task branch is outside the enrollment scope")

    def _marker(self, branch: str, issue: int) -> str:
        return f"<!-- takurot issue {issue} task {branch} -->"

    def pull_request(self, *, branch: str, base: str, head: str, issue: int) -> PullRequest | None:
        self._check_base(base)
        self._check_branch(branch, issue)
        _oid(head)
        owner = self.repository.split("/", 1)[0]
        entries = _array(self._get("pulls", state="all", head=f"{owner}:{branch}", per_page=2))
        if not entries:
            return None
        if len(entries) != 1:
            raise GitHubError("task branch has conflicting pull requests")
        number = _positive(_object(entries[0]).get("number"))
        return self._pull_request(number, branch, base, head, issue)

    def _pull_request(self, number: int, branch: str, base: str, head: str, issue: int) -> PullRequest:
        details = _object(self._get(f"pulls/{number}"))
        head_ref = _object(details.get("head"))
        base_ref = _object(details.get("base"))
        body = details.get("body")
        if (details.get("number") != number or details.get("state") != "open"
                or details.get("draft") is not False or details.get("merged") is not False
                or _object(details.get("user")).get("id") != self._actor_id()
                or head_ref.get("ref") != branch or head_ref.get("sha") != head
                or base_ref.get("ref") != base
                or _object(head_ref.get("repo")).get("id") != REPOSITORY_ID
                or _object(base_ref.get("repo")).get("id") != REPOSITORY_ID
                or not isinstance(body, str) or self._marker(branch, issue) not in body.splitlines()):
            raise GitHubError("pull request is outside the exact task destination")
        merge_sha = details.get("merge_commit_sha")
        return PullRequest(number, head, base, branch, f"https://github.com/{self.repository}/pull/{number}",
                           _oid(merge_sha) if merge_sha is not None else None, _oid(base_ref.get("sha")), issue)

    def ensure_pull_request(self, *, branch: str, base: str, head: str, issue: int,
                            allow_create: bool = True) -> PullRequest:
        self.repository_id()
        existing = self.pull_request(branch=branch, base=base, head=head, issue=issue)
        if existing is not None:
            return existing
        if allow_create is not True:
            raise UncertainPullRequest("prior pull request creation is not yet verified")
        if self.task_tip(branch) != head:
            raise GitHubError("task branch changed before pull request creation")
        try:
            self._request("POST", f"repos/{self.repository}/pulls", None, {
                "title": f"fix: resolve issue #{issue}", "head": branch, "base": base, "draft": False,
                "body": f"{self._marker(branch, issue)}\n\nCloses #{issue}",
            })
        except GitHubError:
            pass
        try:
            created = self.pull_request(branch=branch, base=base, head=head, issue=issue)
        except GitHubError:
            raise UncertainPullRequest("pull request reconciliation failed") from None
        if created is None:
            raise UncertainPullRequest("created pull request is not yet verified")
        return created

    def publication_policy(self, base: str) -> PublicationPolicy:
        self._check_base(base)
        repository = self._repository()
        if _object(repository.get("permissions")).get("admin") is not True:
            raise GitHubError("GitHub publication policy review is unavailable")
        if repository.get("has_pages") is True:
            raise IncompatiblePolicy("GitHub Pages is enabled")
        if repository.get("has_pages") is not False:
            raise GitHubError("GitHub Pages publication cannot be ruled out")
        rules = _array(self._get("rules/branches/main", per_page=100))
        if len(rules) >= 100:
            raise GitHubError("branch rules exceed the supported policy limit")
        required = set()
        for entry in rules:
            rule = _object(entry)
            if rule.get("type") in {"required_workflows", "workflows", "merge_queue", "required_deployments"}:
                raise IncompatiblePolicy("branch policy has unsupported required CI context")
            if rule.get("type") == "required_status_checks":
                values = _array(_object(rule.get("parameters")).get("required_status_checks"))
                required.update(self._required(value, "integration_id") for value in values)
        legacy = self._get("branches/main/protection")
        if legacy is not None:
            checks = _object(legacy).get("required_status_checks")
            if checks is not None:
                checks = _object(checks)
                listed = {self._required(value, "app_id") for value in _array(checks.get("checks"))}
                if not set(_array(checks.get("contexts"))).issubset({check.context for check in listed}):
                    raise IncompatiblePolicy("branch policy has unpinned required checks")
                required.update(listed)
        if not required:
            raise IncompatiblePolicy("provider does not define required CI checks")
        self._check_actions()
        return PublicationPolicy(base, tuple(sorted(required, key=lambda check: check.context)))

    def _required(self, value: object, app_field: str) -> RequiredCheck:
        check = _object(value)
        context = check.get("context")
        if not isinstance(context, str) or not context or check.get(app_field) != GITHUB_ACTIONS:
            raise IncompatiblePolicy("required check is not pinned to GitHub Actions")
        return RequiredCheck(context, GITHUB_ACTIONS)

    def _check_actions(self) -> None:
        enabled = _object(self._get("actions/permissions")).get("enabled")
        if enabled is False:
            raise IncompatiblePolicy("GitHub Actions is disabled")
        if enabled is not True:
            raise GitHubError("GitHub Actions is unavailable")
        workflow = _object(self._get("actions/permissions/workflow"))
        if ("default_workflow_permissions" not in workflow or "can_approve_pull_request_reviews" not in workflow):
            raise GitHubError("GitHub Actions workflow permission evidence is incomplete")
        if (workflow.get("default_workflow_permissions") != "read"
                or workflow.get("can_approve_pull_request_reviews") is not False):
            raise IncompatiblePolicy("GitHub Actions permissions exceed the enrolled baseline")
        for endpoint in ("actions/secrets", "actions/runners", "environments"):
            count = _object(self._get(endpoint, per_page=1)).get("total_count")
            if type(count) is int and count > 0:
                raise IncompatiblePolicy(f"GitHub Actions boundary is incompatible for {endpoint}")
            if type(count) is not int or count != 0:
                raise GitHubError(f"GitHub Actions boundary is unavailable for {endpoint}")
        hooks = _array(self._get("hooks", per_page=100))
        if any(_object(hook).get("active") is True for hook in hooks):
            raise IncompatiblePolicy("active repository webhooks are unsupported")
        if len(hooks) >= 100 or any(_object(hook).get("active") is not False for hook in hooks):
            raise GitHubError("repository webhook boundary is unavailable")

    def _required_runs(
        self, pr: PullRequest, base_tip: str, policy: PublicationPolicy,
    ) -> tuple[PullRequest, dict[RequiredCheck, dict]] | Literal["blocked", "pending"]:
        if policy.base != pr.base or not policy.required:
            return "blocked"
        _oid(base_tip)
        current = self._pull_request(pr.number, pr.branch, pr.base, pr.head, pr.issue)
        if current != pr or current.base_sha != base_tip or current.merge_sha is None:
            return "pending"
        candidate = _object(self._get(f"git/commits/{current.merge_sha}"))
        parents = [_oid(_object(parent).get("sha")) for parent in _array(candidate.get("parents"))]
        if candidate.get("sha") != current.merge_sha or parents != [base_tip, pr.head]:
            return "pending"
        result = _object(self._get(f"commits/{current.merge_sha}/check-runs", filter="latest", per_page=100))
        runs = _array(result.get("check_runs"))
        if result.get("total_count") != len(runs) or len(runs) >= 100:
            return "blocked"
        observed = {}
        required = {check.context: check for check in policy.required}
        for raw in runs:
            run = _object(raw)
            name = run.get("name")
            if not isinstance(name, str) or name not in required:
                continue
            app = run.get("app")
            key = required[name]
            if not isinstance(app, dict) or app.get("id") != key.app_id:
                continue
            if key in observed or run.get("head_sha") != current.merge_sha:
                return "blocked"
            observed[key] = run
        return current, observed

    def _ci_context_matches(self, pr: PullRequest, base_tip: str) -> bool:
        return (pr == self._pull_request(pr.number, pr.branch, pr.base, pr.head, pr.issue)
                and self.base_tip(pr.base) == base_tip)

    def checks(self, *, pr: PullRequest, base_tip: str, policy: PublicationPolicy) -> CheckResult:
        result = self._required_runs(pr, base_tip, policy)
        if isinstance(result, str):
            return result
        current, runs = result
        if not self._ci_context_matches(current, base_tip):
            return "pending"
        observed = {check: _run_result(run) for check, run in runs.items()}
        if "fail" in observed.values():
            return "fail" if self.publication_policy(pr.base) == policy else "pending"
        if "blocked" in observed.values():
            return "blocked"
        if not all(observed.get(check) == "pass" for check in policy.required):
            return "pending"
        return "pass" if self.publication_policy(pr.base) == policy else "pending"

    def failure_details(self, *, pr: PullRequest, base_tip: str, policy: PublicationPolicy) -> list[dict]:
        result = self._required_runs(pr, base_tip, policy)
        if isinstance(result, str):
            return []
        current, runs = result
        failed = [(check, run) for check, run in runs.items() if _run_result(run) == "fail"]
        if not failed or not self._ci_context_matches(current, base_tip):
            return []
        details = []
        for check, run in failed[:5]:
            run_id = _positive(run.get("id"))
            annotations = []
            for raw in _array(self._get(f"check-runs/{run_id}/annotations", per_page=10))[:10]:
                entry = _object(raw)
                if entry.get("annotation_level") != "failure":
                    continue
                start, end = entry.get("start_line"), entry.get("end_line")
                if type(start) is not int or type(end) is not int or not 1 <= start <= end:
                    continue
                annotations.append({
                    "path": _diagnostic_text(entry.get("path"), 256),
                    "start_line": start, "end_line": end,
                    "message": _diagnostic_text(entry.get("message"), 600),
                })
                if len(annotations) == 3:
                    break
            output = run.get("output")
            details.append({"name": _diagnostic_text(check.context, 256), "annotations": annotations,
                            "title": _diagnostic_text(output.get("title"), 256) if isinstance(output, dict) else ""})
        if not self._ci_context_matches(current, base_tip) or self.publication_policy(pr.base) != policy:
            return []
        return details
