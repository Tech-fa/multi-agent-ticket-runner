"""`ticket-runner.yml`: the per-repository project config, and the server's read-only copy of it.

The file sits at the repository root and is changed through pull requests. `trun` reads it from its clone. The
server reads it through the GitHub App at the base branch head (refresh_project_config) to show it on the
project tab and to refuse work for a project whose file is invalid. The skill files it names are cached in
project_skill_cache so the project tab can show them, the knowledge pages (`knowledge:`, default docs/knowledge/)
in project_knowledge_cache so the board can show them (services/knowledge.py), and the design page (`design:`,
default docs/design.html) in project_design_cache so the board can show it and gate work on it (services/design.py).

A missing file means the defaults: read AGENTS.md (and the knowledge README when that folder is on the
base branch), no setup, and no test command (the agent names its own). Commands that trun runs
(`setup`, `services`, `cleanup`, `after_merge`) have no server default: they come only from the file.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..config import now_iso
from ..db import Connection, fetch_all, lock_project, transaction

CONFIG_FILE = "ticket-runner.yml"
SKILL_MAX_FILES = 50
SKILL_MAX_BYTES = 512 * 1024
DESIGN_DEFAULT_PATH = "docs/design.html"
DESIGN_MAX_BYTES = 1024 * 1024
KNOWLEDGE_DEFAULT_PATH = "docs/knowledge/"
COMMAND_KEYS = ("setup", "services", "cleanup", "after_merge")
REQUIRE_OPS = (">=", "<=", "==", "!=", ">", "<")
_REQUIRE_RE = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._+-]*)\s*(?:([<>=!~^]+)\s*(\S+))?\s*")
_VERSION_RE = re.compile(r"[0-9][0-9A-Za-z.+-]*")
_PATH_RE = re.compile(r"[A-Za-z0-9._/@+-]{1,300}")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _string_list(value: Any) -> Any:
    """A single command may be written as a string."""
    return [value] if isinstance(value, str) else value


def parse_requirement(text: Any) -> dict[str, str | None]:
    """"tool" or "tool >= 1.2" -> {name, op, version}. Raises ValueError for anything else."""
    if not isinstance(text, str):
        raise ValueError("must be text such as 'git' or 'node >= 20'")
    m = _REQUIRE_RE.fullmatch(text)
    if m is None:
        raise ValueError(f"'{text}' must be a tool name, optionally with a version: 'git' or 'node >= 20'")
    name, op, version = m.group(1), m.group(2), m.group(3)
    if op is None:
        return {"name": name, "op": None, "version": None}
    if op not in REQUIRE_OPS:
        raise ValueError(f"unknown operator '{op}' in '{text}'. Use one of " + ", ".join(REQUIRE_OPS))
    if version is None or _VERSION_RE.fullmatch(version) is None:
        raise ValueError(f"'{text}' needs a version after '{op}', such as 20 or 1.2.3")
    return {"name": name, "op": op, "version": version}


class Requirement(_Strict):
    name: str
    op: str | None = None
    version: str | None = None


def _repo_path(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("must be a path in the repository")
    path = value.strip()
    if path == "" or path.startswith("/") or ".." in path.split("/") or _PATH_RE.fullmatch(path) is None:
        raise ValueError(f"'{value}' must be a relative path inside the repository")
    return path


class Skills(_Strict):
    always: list[str] = Field(default_factory=lambda: ["AGENTS.md"])
    when_relevant: list[str] = Field(default_factory=list)

    @field_validator("always", "when_relevant", mode="before")
    @classmethod
    def _one(cls, v: Any) -> Any:
        return _string_list(v)

    @field_validator("always", "when_relevant", mode="after")
    @classmethod
    def _paths(cls, v: list[str]) -> list[str]:
        return [_repo_path(p) for p in v]


class Services(_Strict):
    up: str | None = None
    down: str | None = None


class PullRequest(_Strict):
    required_sections: list[str] = Field(default_factory=list)
    skill_must_change: str | None = None
    # The CI checks that must pass before review. Empty: every check on the pull request must pass.
    required_checks: list[str] = Field(default_factory=list)

    @field_validator("required_sections", mode="after")
    @classmethod
    def _sections(cls, v: list[str]) -> list[str]:
        out = []
        for s in v:
            s = re.sub(r"^#+\s*", "", s.strip())
            if s == "":
                raise ValueError("a section name cannot be empty")
            if s not in out:
                out.append(s)
        return out

    @field_validator("skill_must_change", mode="after")
    @classmethod
    def _skill(cls, v: str | None) -> str | None:
        return None if v is None else _repo_path(v)


class Review(_Strict):
    merge_method: Literal["merge", "squash", "rebase"] = "merge"
    # How a reviewer uses what the project builds, by hand: start the app and where to open it, or the commands
    # to run. Goes into the review brief. Empty: the reviewer works it out from the README and AGENTS.md.
    user_test: str | None = None

    @field_validator("user_test", mode="after")
    @classmethod
    def _user_test(cls, v: str | None) -> str | None:
        if v is None or v.strip() == "":
            return None
        if len(v) > 4000:
            raise ValueError("keep it under 4000 characters")
        return v.strip()


class ProjectConfig(_Strict):
    version: Literal[1] = 1
    base_branch: str | None = None
    requires: list[Requirement] = Field(default_factory=list)
    skills: Skills = Field(default_factory=Skills)
    setup: list[str] = Field(default_factory=list)
    test: str | None = None
    build: list[str] = Field(default_factory=list)
    services: Services = Field(default_factory=Services)
    cleanup: list[str] = Field(default_factory=list)
    after_merge: list[str] = Field(default_factory=list)
    pull_request: PullRequest = Field(default_factory=PullRequest)
    review: Review = Field(default_factory=Review)
    # The project's design page: one self-contained HTML file that is the reference for every UI change.
    design: str = DESIGN_DEFAULT_PATH
    # Folder or file of Markdown pages. Unset: docs/knowledge/ when that folder is on the base branch.
    # false turns knowledge off. Existing files that set a path stay valid.
    knowledge: bool | str | None = None

    @field_validator("design", mode="after")
    @classmethod
    def _design(cls, v: str) -> str:
        return _repo_path(v)

    @field_validator("knowledge", mode="before")
    @classmethod
    def _knowledge(cls, v: Any) -> Any:
        if v is None or v is False:
            return v
        if v is True:
            raise ValueError("must be a path in the repository, or false")
        if not isinstance(v, str):
            raise ValueError("must be a path in the repository, or false")
        raw = v.strip()
        folder = raw.endswith("/")
        path = _repo_path(raw[:-1] if folder else raw)
        if folder or not path.lower().endswith(".md"):
            return path + "/"
        return path

    @field_validator("requires", mode="before")
    @classmethod
    def _requires(cls, v: Any) -> Any:
        if not isinstance(v, list):
            return v
        return [parse_requirement(item) if not isinstance(item, dict) else item for item in v]

    @field_validator("setup", "cleanup", "build", "after_merge", mode="before")
    @classmethod
    def _commands(cls, v: Any) -> Any:
        return _string_list(v)

    @field_validator("base_branch", mode="after")
    @classmethod
    def _branch(cls, v: str | None) -> str | None:
        if v is not None and re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", v) is None:
            raise ValueError(f"'{v}' is not a branch name")
        return v


class ConfigError(ValueError):
    """An invalid ticket-runner.yml. errors: [{path, line, message}]; str() is the text the project tab shows."""

    def __init__(self, errors: list[dict[str, Any]]) -> None:
        self.errors = errors
        super().__init__("\n".join(format_error(e) for e in errors))


def format_error(error: dict[str, Any]) -> str:
    where = CONFIG_FILE
    if error.get("line"):
        where += " line " + str(error["line"])
    if error.get("path"):
        where += " (" + str(error["path"]) + ")"
    return where + ": " + str(error["message"])


def _loc_path(loc: tuple) -> str:
    out = ""
    for part in loc:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += ("." if out else "") + str(part)
    return out


def _node_line(node: yaml.Node | None, loc: tuple) -> int | None:
    """The 1-based line of the YAML node at loc, or of the deepest parent found."""
    line = node.start_mark.line + 1 if node is not None else None
    for part in loc:
        if node is None:
            break
        nxt = None
        if isinstance(node, yaml.MappingNode) and isinstance(part, str):
            for key, value in node.value:
                if isinstance(key, yaml.ScalarNode) and key.value == part:
                    nxt = value
                    line = key.start_mark.line + 1
                    break
        elif isinstance(node, yaml.SequenceNode) and isinstance(part, int) and 0 <= part < len(node.value):
            nxt = node.value[part]
            line = nxt.start_mark.line + 1
        node = nxt
    return line


def _message(err: dict) -> str:
    kind = err.get("type", "")
    msg = str(err.get("msg", "is not valid"))
    if kind == "extra_forbidden":
        return "unknown field"
    if kind == "literal_error":
        expected = (err.get("ctx") or {}).get("expected", "")
        return f"must be {expected}" if expected else msg
    if kind in ("list_type",):
        return "must be a list"
    if kind in ("string_type",):
        return "must be text"
    if kind in ("model_type", "model_attributes_type", "dict_type"):
        return "must be a mapping of fields"
    if msg.startswith("Value error, "):
        msg = msg[len("Value error, "):]
    return msg


def parse_config(text: str) -> ProjectConfig:
    """Parse and check ticket-runner.yml. Raises ConfigError with precise messages (line and field)."""
    config, _keys = parse_config_with_keys(text)
    return config


def parse_config_with_keys(text: str) -> tuple[ProjectConfig, list[str]]:
    """parse_config, plus the top-level keys the file actually names."""
    try:
        node = yaml.compose(text, Loader=yaml.SafeLoader)
        data = yaml.load(text, Loader=yaml.SafeLoader)
    except yaml.MarkedYAMLError as e:
        mark = e.problem_mark or e.context_mark
        line = mark.line + 1 if mark is not None else None
        column = mark.column + 1 if mark is not None else None
        problem = (e.problem or e.context or "is not valid YAML").strip()
        msg = problem + (f" (column {column})" if column else "")
        raise ConfigError([{"path": "", "line": line, "message": "not valid YAML: " + msg}]) from None
    except yaml.YAMLError as e:
        raise ConfigError([{"path": "", "line": None, "message": "not valid YAML: " + str(e)}]) from None
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError([{"path": "", "line": 1, "message": "the file must be a mapping of fields (version, skills, ...)"}])
    try:
        return ProjectConfig.model_validate(data), [str(k) for k in data]
    except ValidationError as e:
        errors = []
        for err in e.errors():
            loc = tuple(err.get("loc") or ())
            # A requires entry fails in the "before" validator, so pydantic reports it on the list: point at
            # the entry when the message names it.
            errors.append({"path": _loc_path(loc), "line": _node_line(node, loc), "message": _message(err)})
        if any(e2["path"] == "requires" for e2 in errors) and isinstance(data.get("requires"), list):
            errors = _requires_errors(data["requires"], node) + [e2 for e2 in errors if e2["path"] != "requires"]
        raise ConfigError(errors) from None


def _requires_errors(items: list, node: yaml.Node | None) -> list[dict]:
    out = []
    for i, item in enumerate(items):
        if isinstance(item, dict):
            continue
        try:
            parse_requirement(item)
        except ValueError as e:
            out.append({"path": f"requires[{i}]", "line": _node_line(node, ("requires", i)), "message": str(e)})
    return out or [{"path": "requires", "line": _node_line(node, ("requires",)), "message": "must be a list"}]


def default_config() -> ProjectConfig:
    return ProjectConfig()


def config_json(config: ProjectConfig) -> dict[str, Any]:
    """The normalised config (every field, defaults filled in)."""
    return config.model_dump(mode="json")


def tree_paths(tree: list[dict] | None) -> set[str]:
    return {str(e.get("path") or "") for e in (tree or []) if e.get("path")}


def knowledge_folder_present(paths: set[str], folder: str = KNOWLEDGE_DEFAULT_PATH) -> bool:
    prefix = folder if folder.endswith("/") else folder + "/"
    bare = prefix.rstrip("/")
    return any(p == bare or p.startswith(prefix) for p in paths)


def resolve_knowledge(value: bool | str | None, paths: set[str] | None) -> bool | str:
    """The knowledge path in effect, or False when it is off."""
    if value is False:
        return False
    if isinstance(value, str) and value != "":
        return value
    if paths is None:
        return False
    return KNOWLEDGE_DEFAULT_PATH if knowledge_folder_present(paths) else False


def apply_resolved_knowledge(config: ProjectConfig, paths: set[str] | None, named: list[str] | None = None) -> ProjectConfig:
    """Fill knowledge from the base branch when the file left it unset, and add the default reads."""
    named = named or []
    data = config.model_dump()
    data["knowledge"] = resolve_knowledge(config.knowledge, paths)
    resolved = ProjectConfig.model_validate(data)
    if "skills" in named:
        return resolved
    knowledge = resolved.knowledge
    if not knowledge or knowledge is False:
        return resolved
    always = list(resolved.skills.always)
    relevant = list(resolved.skills.when_relevant)
    path = str(knowledge)
    if path.lower().endswith(".md"):
        if path not in always:
            always.append(path)
    else:
        folder = path if path.endswith("/") else path + "/"
        readme = folder + "README.md"
        if readme not in always:
            always.append(readme)
        if folder not in relevant:
            relevant.append(folder)
    resolved.skills.always = always
    resolved.skills.when_relevant = relevant
    return resolved


def knowledge_target(config: dict | ProjectConfig) -> str:
    """The knowledge path jobs and the done check use, or '' when knowledge is off."""
    value = config.knowledge if isinstance(config, ProjectConfig) else config.get("knowledge")
    if value is False or value is None or value == "":
        return ""
    return str(value)


def defaults_hold_no_command(config: ProjectConfig | None = None) -> bool:
    cfg = config or default_config()
    return cfg.setup == [] and cfg.cleanup == [] and cfg.after_merge == [] and cfg.services.up is None and cfg.services.down is None


def skill_entries(config: ProjectConfig) -> list[tuple[str, str]]:
    """[(path, kind)] in file order; a path in both lists counts as always."""
    seen: dict[str, str] = {}
    for kind in ("always", "when_relevant"):
        for path in getattr(config.skills, kind):
            if path not in seen:
                seen[path] = kind
    return list(seen.items())


# --- reading it through the GitHub App ------------------------------------------------------------------

def expand_skill_paths(entries: list[tuple[str, str]], tree: list[dict] | None,
                       max_files: int = SKILL_MAX_FILES, max_bytes: int = SKILL_MAX_BYTES) -> tuple[list[dict], list[str]]:
    """The files to fetch: [{path, kind, size|None}], and warnings. A path ending in / is every .md file under
    it (from the git tree). At most max_files files; files over max_bytes are skipped."""
    files: list[dict] = []
    warnings: list[str] = []
    seen: set[str] = set()
    blobs = {e["path"]: e for e in (tree or []) if e.get("type") == "blob"}
    for path, kind in entries:
        if path.endswith("/"):
            found = sorted(p for p in blobs if p.startswith(path) and p.lower().endswith(".md"))
            if not found:
                warnings.append(f"{path} has no .md files.")
            candidates = [(p, blobs[p].get("size")) for p in found]
        else:
            candidates = [(path, blobs[path].get("size") if path in blobs else None)]
        for p, size in candidates:
            if p in seen:
                continue
            seen.add(p)
            if isinstance(size, int) and size > max_bytes:
                warnings.append(f"{p} is skipped: it is larger than {max_bytes // 1024} KB.")
                continue
            if len(files) >= max_files:
                warnings.append(f"Only the first {max_files} skill files are shown; {p} and later ones are skipped.")
                return files, warnings
            files.append({"path": p, "kind": kind, "size": size})
    return files, warnings


def fetch_skills(client: Any, installation_id: int, owner: str, repo: str, ref: str,
                 config: ProjectConfig) -> tuple[list[dict], list[str]]:
    """Fetch the skill files the config names: ([{path, kind, sha, size, content}], warnings)."""
    entries = skill_entries(config)
    tree: list[dict] | None = None
    warnings: list[str] = []
    if any(p.endswith("/") for p, _ in entries):
        listing = client.tree(installation_id, owner, repo, ref, recursive=True)
        tree = listing["entries"]
        if listing.get("truncated"):
            warnings.append("The repository tree is too large to list completely; some skill folders may be incomplete.")
    plan, more = expand_skill_paths(entries, tree)
    warnings += more
    out: list[dict] = []
    for item in plan:
        found = client.file_contents(installation_id, owner, repo, item["path"], ref)
        if found is None:
            warnings.append(f"{item['path']} was not found on {ref}.")
            continue
        size = len(found["content"].encode("utf-8"))
        if max(size, int(found.get("size") or 0)) > SKILL_MAX_BYTES:
            warnings.append(f"{item['path']} is skipped: it is larger than {SKILL_MAX_BYTES // 1024} KB.")
            continue
        out.append({"path": item["path"], "kind": item["kind"], "sha": found["sha"],
                    "size": int(found.get("size") or size), "content": found["content"]})
    return out, warnings


def fetch_design(client: Any, installation_id: int, owner: str, repo: str, ref: str,
                 config: ProjectConfig) -> tuple[dict | None, str, bool]:
    """The design page config.design names: ({path, sha, size, content} or None when the file is not there, a
    warning or '', and whether the answer is certain). Not certain (it could not be read): keep the cached copy."""
    from .github_app import GitHubAppError

    path = config.design
    try:
        found = client.file_contents(installation_id, owner, repo, path, ref)
    except GitHubAppError as e:
        return None, f"Could not read the design page {path}: {e}", False
    if found is None:
        return None, "", True
    size = len(found["content"].encode("utf-8"))
    if max(size, int(found.get("size") or 0)) > DESIGN_MAX_BYTES:
        return None, f"The design page {path} is skipped: it is larger than {DESIGN_MAX_BYTES // 1024} KB.", False
    return {"path": path, "sha": found["sha"], "size": int(found.get("size") or size), "content": found["content"]}, "", True


def refresh_project_config(db: Connection, project: dict, client: Any) -> dict[str, Any]:
    """Read ticket-runner.yml at the head of the project's base branch, store the normalised config (or a
    precise error) and the skill files it names. Returns {ok, error, sha, skills, warnings}.

    - No file: the defaults are stored (sha '').
    - Invalid file: config_json is cleared, config_error says what is wrong, the cached skills stay as they were.
    - GitHub could not be read: config_error says so.
    """
    from .github_app import GitHubAppError, split_repo

    project_id = int(project["id"])
    repo = str(project.get("github_repo") or "")
    if repo == "":
        raise ValueError("This project has no GitHub repository.")
    owner, name = split_repo(repo)
    ref = str(project.get("base_branch") or "main")
    now = now_iso()

    def store(sha: str, cfg: str, error: str, warnings: list[str]) -> None:
        db.execute(
            """UPDATE projects SET config_sha = :sha, config_json = :cfg, config_error = :err,
                config_warnings = :warn, config_checked_at = :now WHERE id = :id""",
            {"sha": sha, "cfg": cfg, "err": error, "warn": json.dumps(warnings), "now": now, "id": project_id},
        )

    try:
        installation_id = int(project.get("installation_id") or 0)
        if installation_id < 1:
            found = client.find_installation(owner, name)
            if found is None:
                store("", "", "The GitHub App is not installed on " + repo + ".", [])
                return {"ok": False, "error": "The GitHub App is not installed on " + repo + ".", "sha": "", "skills": 0, "warnings": []}
            installation_id = int(found["id"])
            db.execute("UPDATE projects SET installation_id = :i WHERE id = :id", {"i": installation_id, "id": project_id})
        info = client.repo_info(installation_id, owner, name)
        db.execute("UPDATE projects SET default_branch = :b WHERE id = :id", {"b": info["default_branch"], "id": project_id})
        file = client.file_contents(installation_id, owner, name, CONFIG_FILE, ref)
        sha = file["sha"] if file else ""
        named: list[str] = []
        try:
            if file:
                config, named = parse_config_with_keys(file["content"])
            else:
                config = default_config()
        except ConfigError as e:
            store(sha, "", str(e), [])
            return {"ok": False, "error": str(e), "sha": sha, "skills": 0, "warnings": []}
        listing = client.tree(installation_id, owner, name, ref, recursive=True)
        config = apply_resolved_knowledge(config, tree_paths(listing.get("entries")), named)
        skills, warnings = fetch_skills(client, installation_id, owner, name, ref, config)
        from .knowledge import fetch_knowledge

        pages, knowledge_warnings, knowledge_commit, knowledge_known = fetch_knowledge(
            client, installation_id, owner, name, ref, config)
        warnings += knowledge_warnings
        design, design_warning, design_known = fetch_design(client, installation_id, owner, name, ref, config)
        if design_warning:
            warnings.append(design_warning)
        from .codeowners import fetch_codeowners

        codeowners = fetch_codeowners(client, installation_id, owner, name, ref)
    except GitHubAppError as e:
        message = "Could not read the repository through the GitHub App: " + str(e)
        store(str(project.get("config_sha") or ""), "", message, [])
        return {"ok": False, "error": message, "sha": "", "skills": 0, "warnings": []}
    with transaction(db):
        lock_project(db, project_id)
        store(sha, json.dumps(config_json(config), separators=(",", ":")), "", warnings)
        db.execute("UPDATE projects SET codeowners = :c, config_file_keys = :k WHERE id = :id",
                   {"c": codeowners, "k": json.dumps(named), "id": project_id})
        db.execute("DELETE FROM project_skill_cache WHERE project_id = :id", {"id": project_id})
        for s in skills:
            db.execute(
                """INSERT INTO project_skill_cache (project_id, path, sha, size, content, kind, fetched_at)
                 VALUES (:p, :path, :sha, :size, :content, :kind, :now)""",
                {"p": project_id, "path": s["path"], "sha": s["sha"], "size": s["size"], "content": s["content"],
                 "kind": s["kind"], "now": now},
            )
        if knowledge_known:
            from .knowledge import store_knowledge

            store_knowledge(db, project_id, pages, knowledge_warnings, knowledge_commit)
        if design_known:
            db.execute("DELETE FROM project_design_cache WHERE project_id = :id", {"id": project_id})
        if design is not None:
            db.execute(
                """INSERT INTO project_design_cache (project_id, path, sha, size, content, fetched_at)
                 VALUES (:p, :path, :sha, :size, :content, :now)""",
                {"p": project_id, "path": design["path"], "sha": design["sha"], "size": design["size"],
                 "content": design["content"], "now": now},
            )
    return {"ok": True, "error": "", "sha": sha, "skills": len(skills), "warnings": warnings}


def project_skills(db: Connection, project_id: int) -> list[dict]:
    return fetch_all(db, """SELECT path, kind, size, sha, fetched_at FROM project_skill_cache WHERE project_id = :id
                          ORDER BY CASE kind WHEN 'always' THEN 0 ELSE 1 END, id""", {"id": project_id})


def project_skill(db: Connection, project_id: int, path: str) -> dict | None:
    rows = fetch_all(db, "SELECT path, kind, size, sha, content, fetched_at FROM project_skill_cache WHERE project_id = :id AND path = :path",
                     {"id": project_id, "path": path})
    return rows[0] if rows else None
