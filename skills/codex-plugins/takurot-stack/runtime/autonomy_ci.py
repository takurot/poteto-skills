"""Verify the GitHub Actions workflow subset supported for enrolled publication."""

from pathlib import PurePosixPath
import unicodedata

try:
    import yaml
except ImportError:
    yaml = None


BOOTSTRAP = """\
git init
git fetch --no-tags https://github.com/takurot/poteto-skills.git "$GITHUB_SHA"
git checkout --detach FETCH_HEAD
"""
RUNNERS = {"ubuntu-latest", "ubuntu-22.04", "ubuntu-24.04"}
TRIGGERS = {"push", "pull_request"}


class UnsafeCI(RuntimeError):
    """Committed workflow behavior could not be verified for autonomous publication."""


class MissingPrerequisite(UnsafeCI):
    """A host dependency required to evaluate the workflow is unavailable."""


class WorkflowLoader(yaml.BaseLoader if yaml is not None else object):
    def construct_scalar(self, node):
        value = super().construct_scalar(node)
        if "${{" in value:
            raise UnsafeCI("workflow expressions are unsupported")
        return value

    def construct_mapping(self, node, deep=False):
        value = super().construct_mapping(node, deep=deep)
        if len(value) != len(node.value):
            raise UnsafeCI("duplicate workflow mapping key")
        return value


def _check_fields(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() <= {*required, *optional}:
        raise UnsafeCI("unsupported workflow, job or step configuration")


def _check_events(value):
    if isinstance(value, dict) and all(option in ("", "null", "~") for option in value.values()):
        events = list(value)
    elif isinstance(value, list) and all(isinstance(event, str) for event in value):
        events = value
    elif isinstance(value, str):
        events = [value]
    else:
        raise UnsafeCI("unsupported workflow trigger configuration")
    if not events or set(events) - TRIGGERS or len(events) != len(set(events)):
        raise UnsafeCI("workflow triggers must be push or pull_request")
    return set(events)


def _check_job(job):
    _check_fields(job, {"runs-on", "steps"}, {"name", "permissions"})
    if job["runs-on"] not in RUNNERS or job.get("permissions", {}) != {}:
        raise UnsafeCI("workflow jobs require a GitHub-hosted Ubuntu runner and no token permissions")
    steps = job["steps"]
    if not isinstance(steps, list) or len(steps) < 2:
        raise UnsafeCI("workflow jobs require anonymous checkout and a command")
    for step in steps:
        _check_fields(step, {"run"}, {"name"})
        if not isinstance(step["run"], str) or not step["run"].strip():
            raise UnsafeCI("workflow command must be a static string")
    if steps[0]["run"].rstrip("\n") != BOOTSTRAP.rstrip("\n"):
        raise UnsafeCI("first workflow step must anonymously check out the event commit")


def _workflow(content):
    if len(content) > 256_000:
        raise UnsafeCI("oversized workflow sources are unsupported")
    if any(isinstance(token, (yaml.AliasToken, yaml.AnchorToken, yaml.TagToken))
           for token in yaml.scan(content)):
        raise UnsafeCI("workflow aliases, anchors and tags are unsupported")
    document = yaml.load(content, Loader=WorkflowLoader)
    _check_fields(document, {"on", "permissions", "jobs"}, {"name"})
    events = _check_events(document["on"])
    if document["permissions"] != {}:
        raise UnsafeCI("workflow must explicitly disable all token permissions")
    jobs = document["jobs"]
    if not isinstance(jobs, dict) or not jobs:
        raise UnsafeCI("workflow jobs are missing")
    for job in jobs.values():
        _check_job(job)
    return events


def verify_ci_workflows(checkout, commit: str) -> None:
    if getattr(yaml, "__version__", None) != "6.0.3":
        raise MissingPrerequisite("the enrolled host requires PyYAML 6.0.3")
    events = set()
    for path in sorted(checkout.files(commit)):
        parts = PurePosixPath(path).parts
        directory = (".github", "workflows")
        if tuple(unicodedata.normalize("NFKC", part).casefold() for part in parts[:2]) != directory:
            continue
        if parts == (*directory, "README.md"):
            continue
        if parts[:2] != directory or len(parts) != 3 or not path.endswith((".yml", ".yaml")):
            raise UnsafeCI("unsupported path in workflow directory")
        try:
            events.update(_workflow(checkout.read(path, commit)))
        except (UnsafeCI, yaml.YAMLError, TypeError, RecursionError) as error:
            raise UnsafeCI(f"{path}: {error if isinstance(error, UnsafeCI) else 'invalid workflow format'}") from None
    if "pull_request" not in events:
        raise UnsafeCI("no verifiable pull_request workflow in the selected commit")
