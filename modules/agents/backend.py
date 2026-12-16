"""Backend do modulo Agentes: issues, workspace ABC, repositorios e sessoes PTY nativas.

Rotas (todas sob /api/m/agents, submodulo "agents"):
- GET    /status
- PUT    /settings
- GET    /repos
- POST   /repos
- DELETE /repos?id=...
- GET    /issues
- GET    /issue?repo=&number=
- POST   /runs
- GET    /runs?limit=&active=
- GET    /runs/detail?id=...
- GET    /runs/output?id=...&after=...&wait=0|1
- POST   /runs/input
- POST   /runs/message
- POST   /runs/resize
- POST   /runs/stop

As execucoes rodam agentes CLI locais (opencode, cursor-agent ou claude) em
PTYs proprios deste processo. Nenhum token do GitHub e guardado aqui: leitura
usa o cliente `gh` do nucleo (`ctx.github`).
"""

from __future__ import annotations

import codecs
import json
import os
import re
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from easywork import paths, registry
from easywork.app import Route

ORG_RE = re.compile(r"^[A-Za-z0-9-]{1,39}$")
OWNER_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
REPO_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
CUSTOM_ORG_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
AGENT_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\|\x9c)")
ANSI_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
ANSI_C1_CSI_RE = re.compile(r"\x9b[0-?]*[ -/]*[@-~]")
ANSI_ESC_RE = re.compile(r"\x1b[ -/]*[0-9@-~]")
LOG_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x0c\x0e-\x1f\x7f\x80-\x9f]")

MAX_Q = 200
MAX_BUFFER = 500_000
MAX_LOG_CHARS = 400_000
MAX_OUTPUT_CHUNK = 64_000
MAX_MESSAGE = 4_000
MAX_INPUT = 4_000
POLL_WAIT = 1.0
STOP_WAIT = 2.0
KILL_GRACE = 3.0
DEFAULT_COLS = 100
DEFAULT_ROWS = 30
MIN_COLS, MAX_COLS = 20, 400
MIN_ROWS, MAX_ROWS = 5, 200

AGENT_SPECS = (
    {
        "id": "opencode",
        "name": "OpenCode",
        "bins": ("opencode",),
        "style": "flag",
    },
    {
        "id": "cursor-agent",
        "name": "Cursor Agent",
        "bins": ("cursor-agent", "cursor"),
        "style": "plain",
    },
    {
        "id": "claude",
        "name": "Claude Code",
        "bins": ("claude",),
        "style": "plain",
    },
)

AGENT_ALIASES = {
    "opencode": "opencode",
    "cursor": "cursor-agent",
    "cursor-agent": "cursor-agent",
    "cursor_agent": "cursor-agent",
    "cursoragent": "cursor-agent",
    "claude": "claude",
    "claude-code": "claude",
    "claude_code": "claude",
}

RUN_FIELDS = (
    "id", "issue", "agent", "agent_name", "objective", "workspace_root",
    "issue_home", "status", "exit_code", "created_at", "updated_at",
    "last_output_at", "cols", "rows", "error", "prompt",
)

Q_ISSUES = """
query($q: String!, $n: Int!) {
  search(query: $q, type: ISSUE, first: $n) {
    nodes {
      ... on Issue {
        number title url state updatedAt
        repository { nameWithOwner }
        labels(first: 5) { nodes { name color } }
        assignees(first: 5) { nodes { login } }
      }
    }
  }
}"""

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    try:
        from winpty import PtyProcess  # type: ignore[import-not-found]
    except ImportError:  # pragma: no cover - depende do Windows
        PtyProcess = None  # type: ignore[assignment]
else:  # pragma: no cover - importado apenas no POSIX
    import fcntl
    import pty
    import termios


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        raw = value.strip()
        if raw and (raw.isdigit() or (raw.startswith("-") and raw[1:].isdigit())):
            try:
                return int(raw)
            except ValueError:
                return None
    return None


def _copy_run(run: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in RUN_FIELDS:
        value = run.get(key)
        if key == "issue" and isinstance(value, dict):
            out[key] = {
                "repo": value.get("repo", ""),
                "number": value.get("number"),
                "title": value.get("title", ""),
                "url": value.get("url", ""),
            }
        else:
            out[key] = value
    return out


def _find_cli(cmd: str) -> str | None:
    """Localiza um binario no PATH; no POSIX tenta o PATH de login do bash."""
    found = shutil.which(cmd)
    if found:
        return found
    if IS_WINDOWS:
        return None
    try:
        proc = subprocess.run(
            ["/bin/bash", "-lc", f"command -v {shlex.quote(cmd)}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    for line in (proc.stdout or "").splitlines():
        candidate = line.strip()
        if (
            candidate
            and os.path.isabs(candidate)
            and os.path.isfile(candidate)
            and os.access(candidate, os.X_OK)
        ):
            return candidate
    return None


def _normalize_agent_id(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return ""
    return AGENT_ALIASES.get(raw, raw)


def _agent_args(agent_id: str, prompt: str) -> list[str]:
    if agent_id == "opencode":
        return ["--prompt", prompt]
    return [prompt]


def _sanitize_log(text: str) -> str:
    if not text:
        return ""
    text = ANSI_OSC_RE.sub("", text)
    text = ANSI_CSI_RE.sub("", text)
    text = ANSI_C1_CSI_RE.sub("", text)
    text = ANSI_ESC_RE.sub("", text)
    text = text.replace("\r\n", "\n")
    return LOG_CONTROL_RE.sub("", text)


def _conn_nodes(value: Any) -> list[Any]:
    if isinstance(value, dict):
        nodes = value.get("nodes")
        return nodes if isinstance(nodes, list) else []
    if isinstance(value, list):
        return value
    return []


def _normalize_labels(value: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for item in _conn_nodes(value)[:5]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if not name:
            continue
        color = str(item.get("color") or "").strip().lstrip("#").lower()
        if not re.match(r"^[0-9a-f]{6}$", color):
            color = "888888"
        out.append({"name": name, "color": f"#{color}"})
    return out


def _normalize_assignees(value: Any) -> list[str]:
    out: list[str] = []
    for item in _conn_nodes(value)[:5]:
        if isinstance(item, dict):
            login = str(item.get("login") or "").strip()
        elif isinstance(item, str):
            login = item.strip()
        else:
            login = ""
        if login:
            out.append(login)
    return out


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "repo"


def _custom_id(entry: dict[str, Any]) -> str:
    org = str(entry.get("org") or "").strip()
    name = str(entry.get("name") or "").strip()
    if org:
        return f"{org}/{name}"
    return _slug(name)


def _template_opencode(root: str) -> str:
    data = {
        "$schema": "https://opencode.ai/config.json",
        "default_agent": "issue-orchestrator",
        "instructions": [f"{root}/rules.md"],
    }
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _build_prompt(root: str, issue_home: str, issue: dict[str, Any], objective: str) -> str:
    number = issue["number"]
    url = issue["url"]
    repo = issue["repo"]
    return (
        "Voce e o issue-orchestrator do workflow ABC.\n\n"
        f"Leia as regras do workspace em {root}/rules.md e siga o fluxo para a issue abaixo.\n\n"
        f"O EasyWork ja abriu esta sessao/terminal na pasta da issue ({issue_home}), "
        "que e o projeto/workspace da issue. Use este terminal e esta pasta para o "
        "trabalho; ignore instrucoes do rules.md/perfil que peçam criar/usar outro "
        "aplicativo de orquestracao ou projeto externo.\n\n"
        f"Issue #{number}: {url}\n"
        f"Repositorio: {repo}\n"
        f"Objetivo: {objective}\n\n"
        "Fase 1: crie/valide o issue home, inspecione, monte o plano e aguarde "
        "confirmacao explicita; nao crie worktrees nem edite codigo antes.\n\n"
        "Restricoes:\n"
        "- Repositorios somente leitura (nao edite diretamente os repositorios do workspace).\n"
        f"- Worktrees em {root}/worktress/Issue {number} (worktress/Issue {number}).\n"
        f"- dev.sh em {root}/scripts/Issue {number}/dev.sh.\n"
        "- PRs sem merge.\n"
        "- Commits pequenos e descritivos.\n"
    )


def _issue_templates(root: str, issue_home: str, issue: dict[str, Any], objective: str) -> dict[str, str]:
    number = issue["number"]
    repo = issue["repo"]
    title = issue["title"]
    url = issue["url"]
    org = repo.split("/", 1)[0] if "/" in repo else repo
    name = repo.split("/", 1)[1] if "/" in repo else repo
    instrucoes = (
        f"# Issue #{number}: {title}\n\n"
        f"- Repositorio: {repo}\n"
        f"- Link: {url}\n"
        f"- Issue home: {issue_home}\n\n"
        "## Objetivo\n"
        f"{objective}\n\n"
        "## Escopo\n"
        f"Trabalhar somente no escopo descrito na issue e nas regras do workspace ({root}/rules.md).\n\n"
        "## Restricoes\n"
        "- Repositorios somente leitura ate a aprovacao da Fase 1.\n"
        f"- Worktrees em worktress/Issue {number}.\n"
        "- PRs sem merge.\n"
        "- Commits pequenos e descritivos.\n"
    )
    sessions = (
        f"# Sessoes - Issue #{number}\n\n"
        f"- Issue: #{number} ({url})\n"
        f"- Repositorio: {repo}\n"
        "- Registre aqui as sessoes do agente e as decisoes combinadas.\n"
    )
    dev = (
        f"# Ambiente de desenvolvimento - Issue #{number}\n\n"
        f"- Workspace ABC: {root}\n"
        f"- Regras: {root}/rules.md\n"
        f"- Issue home: {issue_home}\n"
        f"- Repositorio local: {root}/repos/CONECTADO BANCO LOCAL/{org}/{name}\n"
        f"- Repositorio HML: {root}/repos/CONECTADO BANCO HML/{org}/{name}\n"
        f"- Worktrees: {root}/worktress/Issue {number}\n"
        f"- Dev script: {root}/scripts/Issue {number}/dev.sh\n\n"
        "Consulte as regras do workspace antes de qualquer alteracao.\n"
    )
    report = (
        f"# Relatorio - Issue #{number}\n\n"
        "## Resumo\n\n"
        "## Mudancas\n\n"
        "## Testes\n\n"
        "## Pendencias\n"
    )
    return {
        "INSTRUCOES.md": instrucoes,
        "SESSIONS.md": sessions,
        "DEV.md": dev,
        "REPORT.md": report,
        ".opencode/opencode.json": _template_opencode(root),
    }


def _write_if_missing(path: Path, content: str) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "x", encoding="utf-8") as fh:
            fh.write(content)
    except FileExistsError:
        return False
    return True


class _BufferState:
    """Buffer de saida bruta com indices absolutos de caracteres."""

    __slots__ = ("text", "first", "decoder")

    def __init__(self) -> None:
        self.text = ""
        self.first = 0
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")

    @property
    def next(self) -> int:
        return self.first + len(self.text)

    def append(self, chunk: str) -> None:
        if not chunk:
            return
        self.text += chunk
        overflow = len(self.text) - MAX_BUFFER
        if overflow > 0:
            self.text = self.text[overflow:]
            self.first += overflow


class AgentsManager:
    """Estado, workspace, issues, repositorios e sessoes PTY dos agentes."""

    def __init__(self, ctx):
        self.ctx = ctx
        self._ApiError = ctx.ApiError
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._runs: dict[str, dict[str, Any]] = {}
        self._buffers: dict[str, _BufferState] = {}
        self._procs: dict[str, subprocess.Popen] = {}
        self._fds: dict[str, int] = {}
        self._winptys: dict[str, Any] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._stop_requested: set[str] = set()
        self._load_runs()

    # -- erros / persistencia -------------------------------------------

    def _fail(self, status: int, code: str, message: str) -> None:
        raise self._ApiError(status, code, message)

    def _agents_dir(self) -> Path:
        return paths.home() / "agents"

    def _runs_file(self) -> Path:
        return self._agents_dir() / "runs.json"

    def _runs_dir(self) -> Path:
        return self._agents_dir() / "runs"

    def _workspace_file(self) -> Path:
        return self._agents_dir() / "workspace.json"

    def _log_file(self, run_id: str) -> Path:
        return self._runs_dir() / f"{run_id}.log"

    def _ensure_dir(self, directory: Path) -> None:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass

    def _atomic_json(self, path: Path, data: Any) -> None:
        self._ensure_dir(path.parent)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", text=True)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def _append_log(self, run_id: str, text: str) -> None:
        if not text:
            return
        self._ensure_dir(self._agents_dir())
        self._ensure_dir(self._runs_dir())
        path = self._log_file(run_id)
        try:
            with open(path, "a", encoding="utf-8", newline="") as fh:
                fh.write(text)
        except OSError:
            return
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def _log_header(self, run: dict[str, Any]) -> str:
        issue = run.get("issue") or {}
        return (
            f"# EasyWork Agents - execucao {run['id']}\n"
            f"Issue: #{issue.get('number')} {issue.get('title')} ({issue.get('repo')})\n"
            f"Link: {issue.get('url')}\n"
            f"Agente: {run.get('agent')} ({run.get('agent_name')})\n"
            f"Workspace: {run.get('workspace_root')}\n"
            f"Issue home: {run.get('issue_home')}\n"
            f"Iniciado: {run.get('created_at')}\n"
            f"Status: {run.get('status')}\n"
            "Prompt:\n"
            f"{run.get('prompt')}\n"
            "---\n"
        )

    def _write_log_header(self, run: dict[str, Any]) -> None:
        self._ensure_dir(self._agents_dir())
        self._ensure_dir(self._runs_dir())
        path = self._log_file(run["id"])
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(self._log_header(run))
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def _load_runs(self) -> None:
        path = self._runs_file()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        items = raw.get("runs") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            return
        changed = False
        for item in items:
            if not isinstance(item, dict):
                continue
            rid = item.get("id")
            if not isinstance(rid, str) or not re.match(r"^[0-9a-f]{8}$", rid):
                continue
            issue = item.get("issue") if isinstance(item.get("issue"), dict) else {}
            cols = _int_or_none(item.get("cols"))
            rows = _int_or_none(item.get("rows"))
            if cols is None or not MIN_COLS <= cols <= MAX_COLS:
                cols = DEFAULT_COLS
            if rows is None or not MIN_ROWS <= rows <= MAX_ROWS:
                rows = DEFAULT_ROWS
            status = str(item.get("status") or "error")
            if status not in ("running", "done", "stopped", "error"):
                status = "error"
            exit_code = _int_or_none(item.get("exit_code"))
            if status == "running":
                status = "stopped"
                exit_code = None
                changed = True
            last_output = item.get("last_output_at")
            if not isinstance(last_output, str):
                last_output = None
            error = item.get("error")
            if not isinstance(error, str):
                error = None
            run = {
                "id": rid,
                "issue": {
                    "repo": str(issue.get("repo") or ""),
                    "number": issue.get("number"),
                    "title": str(issue.get("title") or ""),
                    "url": str(issue.get("url") or ""),
                },
                "agent": str(item.get("agent") or ""),
                "agent_name": str(item.get("agent_name") or ""),
                "objective": str(item.get("objective") or ""),
                "workspace_root": str(item.get("workspace_root") or ""),
                "issue_home": str(item.get("issue_home") or ""),
                "status": status,
                "exit_code": exit_code,
                "created_at": str(item.get("created_at") or _now_iso()),
                "updated_at": str(item.get("updated_at") or _now_iso()),
                "last_output_at": last_output,
                "cols": cols,
                "rows": rows,
                "error": error,
                "prompt": str(item.get("prompt") or ""),
            }
            self._runs[rid] = run
        if changed:
            self._save_runs_locked()

    def _save_runs_locked(self) -> None:
        self._atomic_json(
            self._runs_file(),
            {"runs": [_copy_run(self._runs[rid]) for rid in sorted(self._runs)]},
        )

    def _update_run(self, rid: str, mutator=None, persist: bool = True) -> dict[str, Any] | None:
        with self._lock:
            run = self._runs.get(rid)
            if run is None:
                return None
            if mutator is not None:
                mutator(run)
            if persist:
                self._save_runs_locked()
            return _copy_run(run)

    def _snapshot_run(self, rid: str) -> dict[str, Any] | None:
        with self._lock:
            run = self._runs.get(rid)
            return _copy_run(run) if run is not None else None

    def _all_runs(self) -> list[dict[str, Any]]:
        with self._lock:
            return [_copy_run(self._runs[rid]) for rid in self._runs]

    # -- config / workspace --------------------------------------------

    def _config(self) -> dict[str, str]:
        try:
            raw = self.ctx.config() or {}
        except Exception:  # noqa: BLE001
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        out: dict[str, str] = {}
        for key in ("workspace_root", "org", "repo", "default_agent"):
            value = raw.get(key)
            out[key] = "" if value is None else str(value)
        return out

    def _valid_workspace(self, path: str, strict: bool = False) -> bool:
        try:
            base = Path(os.path.expanduser(path))
        except (OSError, ValueError):
            return False
        if not base.is_dir():
            return False
        has_rules = (base / "rules.md").is_file()
        has_issues = (base / "issues").is_dir()
        has_repos = (base / "repos").is_dir()
        if strict:
            return has_rules and (has_issues or has_repos)
        return has_rules or (has_issues and has_repos)

    def _candidate_paths(self) -> list[Path]:
        raw: list[Path] = []
        env = os.environ.get("ABC_ROOT", "").strip()
        if env:
            raw.append(Path(os.path.expanduser(env)))
        home = Path.home()
        for rel in (
            "abc",
            "Área de trabalho/abc",
            "Documentos/abc",
            "abc-workflow",
            "Área de trabalho/abc-workflow",
            "Documentos/abc-workflow",
        ):
            raw.append(home / rel)
        return raw

    def _detect_candidates(self) -> list[dict[str, Any]]:
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        order = 0
        for raw in self._candidate_paths():
            try:
                resolved = raw.expanduser().resolve()
            except (OSError, ValueError):
                continue
            key = str(resolved)
            if key in seen:
                continue
            seen.add(key)
            if not self._valid_workspace(key, strict=True):
                continue
            issues_dir = resolved / "issues"
            issue_entries = []
            if issues_dir.is_dir():
                try:
                    issue_entries = [
                        p for p in issues_dir.iterdir()
                        if p.is_dir() and not p.name.startswith(".")
                    ]
                except OSError:
                    issue_entries = []
            real_issues = [p for p in issue_entries if p.name != "_template"]
            only_template = (
                issues_dir.is_dir()
                and not real_issues
                and any(p.name == "_template" for p in issue_entries)
            )
            template = resolved.name.endswith("-workflow") or only_template
            worktress_issue = False
            wt = resolved / "worktress"
            if wt.is_dir():
                try:
                    worktress_issue = any(
                        p.name.lower().startswith("issue")
                        for p in wt.iterdir()
                        if not p.name.startswith(".")
                    )
                except OSError:
                    worktress_issue = False
            score = 0
            if worktress_issue:
                score += 100
            if real_issues:
                score += 10
            if (resolved / ".run").exists():
                score += 1
            out.append({
                "root": key,
                "name": resolved.name,
                "score": score,
                "template": bool(template),
                "_order": order,
            })
            order += 1
        out.sort(key=lambda c: (-c["score"], c["template"], c["_order"]))
        for item in out:
            item.pop("_order", None)
        return out

    def _workspace_info(self) -> tuple[dict[str, Any], str | None]:
        cfg = self._config()
        candidates = self._detect_candidates()
        configured = cfg.get("workspace_root", "").strip()
        if configured:
            expanded = os.path.expanduser(configured)
            if self._valid_workspace(expanded, strict=False):
                root = os.path.abspath(expanded)
                return {
                    "root": root,
                    "detected": False,
                    "valid": True,
                    "candidates": candidates,
                }, root
        if candidates:
            best = candidates[0]
            return {
                "root": best["root"],
                "detected": True,
                "valid": True,
                "candidates": candidates,
            }, best["root"]
        return {
            "root": None,
            "detected": False,
            "valid": False,
            "candidates": candidates,
        }, None

    # -- deteccao de agentes CLI ----------------------------------------

    def _find_cli(self, cmd: str) -> str | None:
        return _find_cli(cmd)

    def _detect_agents(self) -> list[dict[str, Any]]:
        agents: list[dict[str, Any]] = []
        for spec in AGENT_SPECS:
            path: str | None = None
            for binary in spec["bins"]:
                path = self._find_cli(binary)
                if path:
                    break
            if path:
                agents.append({
                    "id": spec["id"],
                    "name": spec["name"],
                    "path": path,
                })
        return agents

    @staticmethod
    def _select_default_agent(
        agents: list[dict[str, Any]], configured: str
    ) -> dict[str, Any] | None:
        if not agents:
            return None
        wanted = (configured or "").strip().lower()
        if wanted:
            normalized = _normalize_agent_id(wanted)
            for agent in agents:
                if (
                    agent["id"].lower() == wanted
                    or agent["name"].lower() == wanted
                    or agent["id"].lower() == normalized
                ):
                    return agent
        return agents[0]

    def _cli_availability(self, agents: list[dict[str, Any]] | None = None) -> dict[str, bool]:
        if agents is None:
            agents = self._detect_agents()
        installed = {a["id"] for a in agents}
        return {
            "opencode": "opencode" in installed,
            "cursor_agent": "cursor-agent" in installed,
            "claude": "claude" in installed,
            "git": bool(shutil.which("git")),
            "gh": bool(shutil.which("gh")),
            "pstack": bool(shutil.which("pstack")),
        }

    # -- status / settings ---------------------------------------------

    def get_status(self) -> dict[str, Any]:
        workspace, _root = self._workspace_info()
        cfg = self._config()
        detected = self._detect_agents()
        chosen = self._select_default_agent(detected, cfg.get("default_agent", ""))
        chosen_id = chosen["id"] if chosen else None
        agents = [
            {
                "id": a["id"],
                "name": a["name"],
                "path": a["path"],
                "default": a["id"] == chosen_id,
            }
            for a in detected
        ]
        return {
            "ok": True,
            "workspace": workspace,
            "config": cfg,
            "agents": agents,
            "default_agent": chosen_id,
            "cli": self._cli_availability(detected),
        }

    def save_settings(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            body = {}
        allowed = ("workspace_root", "org", "repo", "default_agent")
        unknown = [k for k in body if k not in allowed]
        if unknown:
            self._fail(400, "invalid", f"Campo desconhecido: {unknown[0]}")
        current = self._config()
        values = dict(current)
        provided: list[str] = []
        for key in allowed:
            if key not in body:
                continue
            provided.append(key)
            raw = body.get(key)
            if raw is None:
                raw = ""
            if not isinstance(raw, str):
                self._fail(400, "invalid", f"{key} precisa ser texto.")
            value = raw.strip()
            if key == "workspace_root":
                if value:
                    if CONTROL_RE.search(value):
                        self._fail(400, "invalid", "Workspace invalido.")
                    expanded = os.path.expanduser(value)
                    if not os.path.isabs(expanded):
                        self._fail(400, "invalid", "O workspace precisa ser um caminho absoluto.")
                    if not self._valid_workspace(expanded, strict=False):
                        self._fail(
                            400, "invalid",
                            "Workspace invalido: informe uma pasta existente com rules.md ou issues+repos.",
                        )
                    value = os.path.abspath(expanded)
            elif key == "org":
                if value and not ORG_RE.match(value):
                    self._fail(400, "invalid", "Organizacao invalida.")
            elif key == "repo":
                if value and (not OWNER_REPO_RE.match(value) or ".." in value):
                    self._fail(400, "invalid", "Repositorio invalido. Use owner/name.")
            elif key == "default_agent":
                if value and not AGENT_RE.match(value):
                    self._fail(400, "invalid", "Agente padrao invalido.")
            values[key] = value

        state = registry.load_state()
        cfg_root = state.get("config")
        if not isinstance(cfg_root, dict):
            cfg_root = {}
            state["config"] = cfg_root
        mod_cfg = cfg_root.get("agents")
        if not isinstance(mod_cfg, dict):
            mod_cfg = {}
            cfg_root["agents"] = mod_cfg
        for key in provided:
            if values[key] == "":
                mod_cfg.pop(key, None)
            else:
                mod_cfg[key] = values[key]
        registry.save_state(state)
        return {"settings": self._config(), "status": self.get_status()}

    # -- repositorios ---------------------------------------------------

    def _load_workspace_store(self) -> dict[str, Any]:
        path = self._workspace_file()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        custom: list[dict[str, Any]] = []
        raw_custom = raw.get("custom_repos")
        if isinstance(raw_custom, list):
            for item in raw_custom:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                if not name:
                    continue
                local_path = item.get("local_path")
                hml_path = item.get("hml_path")
                custom.append({
                    "name": name,
                    "org": str(item.get("org") or "").strip(),
                    "local_path": str(local_path) if isinstance(local_path, str) else "",
                    "hml_path": str(hml_path) if isinstance(hml_path, str) and hml_path else None,
                })
        hidden: list[str] = []
        raw_hidden = raw.get("hidden_repos")
        if isinstance(raw_hidden, list):
            for item in raw_hidden:
                if isinstance(item, str) and item.strip() and item.strip() not in hidden:
                    hidden.append(item.strip())
        return {"custom_repos": custom, "hidden_repos": hidden}

    def _save_workspace_store(self, store: dict[str, Any]) -> None:
        data = {
            "custom_repos": [
                {
                    "name": entry.get("name", ""),
                    "org": entry.get("org", ""),
                    "local_path": entry.get("local_path", ""),
                    "hml_path": entry.get("hml_path"),
                }
                for entry in store.get("custom_repos", [])
                if isinstance(entry, dict)
            ],
            "hidden_repos": list(store.get("hidden_repos", [])),
        }
        self._atomic_json(self._workspace_file(), data)

    def _scan_bucket(self, base: str | None) -> dict[tuple[str, str], str]:
        out: dict[tuple[str, str], str] = {}
        if not base:
            return out
        root = Path(base)
        if not root.is_dir():
            return out
        try:
            org_dirs = sorted(root.iterdir(), key=lambda p: p.name)
        except OSError:
            return out
        for org_dir in org_dirs:
            if not org_dir.is_dir() or org_dir.name.startswith("."):
                continue
            try:
                repo_dirs = sorted(org_dir.iterdir(), key=lambda p: p.name)
            except OSError:
                continue
            for repo_dir in repo_dirs:
                if not repo_dir.is_dir() or repo_dir.name.startswith("."):
                    continue
                out[(org_dir.name, repo_dir.name)] = str(repo_dir)
        return out

    def _git_branch(self, path: str | None) -> str | None:
        if not path:
            return None
        try:
            proc = subprocess.run(
                ["git", "-C", path, "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=3,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None
        name = (proc.stdout or "").strip()
        return name or None

    def _build_repo(self, repo_id: str, name: str, org: str, local_path: str | None,
                    hml_path: str | None, source: str) -> dict[str, Any]:
        local_exists = bool(local_path and os.path.isdir(local_path))
        hml_exists = bool(hml_path and os.path.isdir(hml_path))
        primary = local_path if local_exists else (hml_path if hml_exists else (local_path or hml_path))
        is_git = bool(primary and (Path(primary) / ".git").exists())
        branch = self._git_branch(primary) if is_git else None
        has_env = bool(primary and (Path(primary) / ".env").exists())
        has_local_vars = False
        if primary and os.path.isdir(primary):
            try:
                has_local_vars = any(
                    p.is_file() for p in Path(primary).glob("_localVars*")
                )
            except OSError:
                has_local_vars = False
        return {
            "id": repo_id,
            "name": name,
            "org": org,
            "local_path": local_path,
            "hml_path": hml_path,
            "local_exists": local_exists,
            "hml_exists": hml_exists,
            "branch": branch,
            "is_git": is_git,
            "has_env": has_env,
            "has_local_vars": has_local_vars,
            "source": source,
        }

    def _hml_root(self, root: str | None) -> str | None:
        """HML do abc-workflow; aceita o nome legado da pasta como fallback."""
        if not root:
            return None
        base = os.path.join(root, "repos")
        primary = os.path.join(base, "CONECTADO BANCO HML")
        if os.path.isdir(primary):
            return primary
        legacy = os.path.join(base, "HML")
        if os.path.isdir(legacy):
            return legacy
        return primary

    def get_repos(self) -> dict[str, Any]:
        workspace_info, root = self._workspace_info()
        local_root = os.path.join(root, "repos", "CONECTADO BANCO LOCAL") if root else None
        hml_root = self._hml_root(root)
        workspace = {
            "root": root,
            "local_root": local_root,
            "hml_root": hml_root,
            "valid": bool(workspace_info.get("valid")),
        }
        local_map = self._scan_bucket(local_root)
        hml_map = self._scan_bucket(hml_root)
        repos: dict[str, dict[str, Any]] = {}
        for org, name in sorted(set(local_map) | set(hml_map)):
            repo_id = f"{org}/{name}"
            repos[repo_id] = self._build_repo(
                repo_id, name, org, local_map.get((org, name)), hml_map.get((org, name)),
                "workspace",
            )
        store = self._load_workspace_store()
        for entry in store["custom_repos"]:
            repo_id = _custom_id(entry)
            if not repo_id or repo_id == "repo" and not entry.get("name"):
                continue
            repos[repo_id] = self._build_repo(
                repo_id,
                str(entry.get("name") or ""),
                str(entry.get("org") or ""),
                entry.get("local_path") or None,
                entry.get("hml_path") or None,
                "custom",
            )
        for hidden in store["hidden_repos"]:
            repos.pop(hidden, None)
        return {"workspace": workspace, "repos": [repos[k] for k in sorted(repos)]}

    def _clean_repo_path(self, value: Any, label: str, required: bool) -> str | None:
        if value is None or value == "":
            if required:
                self._fail(400, "invalid", f"{label} e obrigatoria.")
            return None
        if not isinstance(value, str):
            self._fail(400, "invalid", f"{label} precisa ser texto.")
        raw = value.strip()
        if not raw:
            if required:
                self._fail(400, "invalid", f"{label} e obrigatoria.")
            return None
        if CONTROL_RE.search(raw):
            self._fail(400, "invalid", f"{label} invalida.")
        expanded = os.path.expanduser(raw)
        if not os.path.isabs(expanded):
            self._fail(400, "invalid", f"{label} precisa ser um caminho absoluto.")
        norm = os.path.abspath(expanded)
        if not os.path.isdir(norm):
            self._fail(400, "invalid", f"{label} nao existe ou nao e um diretorio.")
        return norm

    def add_repo(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            body = {}
        raw_name = body.get("name")
        if not isinstance(raw_name, str) or not REPO_NAME_RE.match(raw_name.strip()):
            self._fail(400, "invalid", "Nome do repositorio invalido.")
        name = raw_name.strip()
        raw_org = body.get("org")
        if raw_org is None:
            raw_org = ""
        if not isinstance(raw_org, str):
            self._fail(400, "invalid", "Organizacao invalida.")
        org = raw_org.strip()
        if org and not CUSTOM_ORG_RE.match(org):
            self._fail(400, "invalid", "Organizacao invalida.")
        local_path = self._clean_repo_path(body.get("local_path"), "Pasta local", True)
        hml_path = self._clean_repo_path(body.get("hml_path"), "Pasta HML", False)
        entry = {
            "name": name,
            "org": org,
            "local_path": local_path,
            "hml_path": hml_path,
        }
        new_id = _custom_id(entry)
        store = self._load_workspace_store()
        custom = [e for e in store["custom_repos"] if _custom_id(e) != new_id]
        custom.append(entry)
        hidden = [h for h in store["hidden_repos"] if h != new_id]
        self._save_workspace_store({"custom_repos": custom, "hidden_repos": hidden})
        return self.get_repos()

    def delete_repo(self, repo_id: Any) -> dict[str, Any]:
        if not isinstance(repo_id, str) or not repo_id.strip():
            self._fail(400, "invalid", "Informe o id do repositorio.")
        target = repo_id.strip()
        store = self._load_workspace_store()
        remaining = []
        removed_custom = False
        for entry in store["custom_repos"]:
            if _custom_id(entry) == target:
                removed_custom = True
                continue
            remaining.append(entry)
        if removed_custom:
            self._save_workspace_store({
                "custom_repos": remaining,
                "hidden_repos": store["hidden_repos"],
            })
            return self.get_repos()

        _info, root = self._workspace_info()
        local_root = os.path.join(root, "repos", "CONECTADO BANCO LOCAL") if root else None
        hml_root = self._hml_root(root)
        local_map = self._scan_bucket(local_root)
        hml_map = self._scan_bucket(hml_root)
        discovered = {f"{org}/{name}" for org, name in set(local_map) | set(hml_map)}
        if target in discovered:
            hidden = list(store["hidden_repos"])
            if target not in hidden:
                hidden.append(target)
            self._save_workspace_store({
                "custom_repos": store["custom_repos"],
                "hidden_repos": hidden,
            })
            return self.get_repos()
        self._fail(404, "not_found", "Repositorio nao encontrado.")

    # -- issues / issue -------------------------------------------------

    def search_issues(self, req) -> dict[str, Any]:
        scope = (req.query.get("scope") or "mine").strip().lower()
        if scope not in ("mine", "assigned", "all"):
            self._fail(400, "invalid", "Escopo invalido.")
        state = (req.query.get("state") or "open").strip().lower()
        if state not in ("open", "closed", "all"):
            self._fail(400, "invalid", "Estado invalido.")
        raw_q = req.query.get("q") or ""
        if len(raw_q) > MAX_Q or CONTROL_RE.search(raw_q):
            self._fail(400, "invalid", "Busca invalida (maximo 200 caracteres, sem controles).")
        q = raw_q.strip()
        if len(q) > MAX_Q:
            self._fail(400, "invalid", "Busca invalida (maximo 200 caracteres, sem controles).")
        try:
            limit = int(req.query.get("limit") or 30)
        except (TypeError, ValueError):
            self._fail(400, "invalid", "Limite invalido.")
        if limit < 1:
            self._fail(400, "invalid", "Limite invalido.")
        limit = min(limit, 100)

        cfg = self._config()
        org = cfg.get("org", "").strip()
        repo = cfg.get("repo", "").strip()

        parts = ["is:issue", "archived:false", "sort:updated-desc"]
        if state == "open":
            parts.append("is:open")
        elif state == "closed":
            parts.append("is:closed")
        if scope == "mine":
            parts.append("involves:@me")
        elif scope == "assigned":
            parts.append("assignee:@me")
        else:
            if q:
                parts.append(q)
            elif repo and OWNER_REPO_RE.match(repo):
                parts.append(f"repo:{repo}")
            elif org and ORG_RE.match(org):
                parts.append(f"org:{org}")
            else:
                self._fail(400, "missing_config", "Configure org/repo ou digite uma busca.")
        if scope in ("mine", "assigned") and q:
            parts.append(q)
        query = " ".join(parts)

        data = self.ctx.github.graphql(
            Q_ISSUES, {"q": query, "n": limit}, refresh=req.refresh,
        )
        search = data.get("search") if isinstance(data, dict) else {}
        nodes = search.get("nodes") if isinstance(search, dict) else []
        if not isinstance(nodes, list):
            nodes = []
        items: list[dict[str, Any]] = []
        for node in nodes:
            if not isinstance(node, dict) or not isinstance(node.get("number"), int):
                continue
            repository = node.get("repository") if isinstance(node.get("repository"), dict) else {}
            items.append({
                "number": node["number"],
                "title": str(node.get("title") or ""),
                "url": str(node.get("url") or ""),
                "state": str(node.get("state") or "").upper(),
                "repo": str(repository.get("nameWithOwner") or ""),
                "updated_at": node.get("updatedAt") or "",
                "labels": _normalize_labels(node.get("labels")),
                "assignees": _normalize_assignees(node.get("assignees")),
            })
        return {
            "items": items[:limit],
            "scope": scope,
            "state": state,
            "query": query,
        }

    def get_issue(self, req) -> dict[str, Any]:
        repo = (req.query.get("repo") or "").strip()
        if not OWNER_REPO_RE.match(repo) or ".." in repo:
            self._fail(400, "invalid", "Repositorio invalido.")
        try:
            number = int(req.query.get("number") or "")
        except (TypeError, ValueError):
            self._fail(400, "invalid", "Numero da issue invalido.")
        if not 0 < number < 10_000_000:
            self._fail(400, "invalid", "Numero da issue invalido.")
        data = self.ctx.github.rest_get(
            f"/repos/{repo}/issues/{number}", refresh=req.refresh,
        )
        if not isinstance(data, dict) or not data:
            self._fail(404, "not_found", f"Issue #{number} nao encontrada.")
        if "pull_request" in data and data.get("pull_request") is not None:
            self._fail(400, "invalid", "Isso nao e uma issue (e um pull request).")
        return {
            "issue": {
                "repo": repo,
                "number": data.get("number") if isinstance(data.get("number"), int) else number,
                "title": str(data.get("title") or "(sem titulo)"),
                "url": str(data.get("html_url") or data.get("url") or ""),
                "state": str(data.get("state") or "").upper(),
                "labels": _normalize_labels(data.get("labels")),
                "assignees": _normalize_assignees(data.get("assignees")),
                "body": str(data.get("body") or ""),
            }
        }

    # -- PTY: spawn / leitura / finalizacao -----------------------------

    @staticmethod
    def _signal_group(proc: subprocess.Popen, force: bool = False) -> None:
        if IS_WINDOWS:
            try:
                proc.kill() if force else proc.terminate()
            except OSError:
                pass
            return
        sig = signal.SIGKILL if force else signal.SIGTERM
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            try:
                proc.kill() if force else proc.terminate()
            except OSError:
                pass

    def _kill_after_grace(self, proc: subprocess.Popen) -> None:
        try:
            proc.wait(timeout=KILL_GRACE)
            return
        except subprocess.TimeoutExpired:
            pass
        if proc.poll() is not None:
            return
        self._signal_group(proc, force=True)
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            pass

    @staticmethod
    def _kill_winpty_after_grace(pty_proc: Any) -> None:
        deadline = time.monotonic() + KILL_GRACE
        while time.monotonic() < deadline:
            try:
                if not pty_proc.isalive():
                    return
            except OSError:
                return
            time.sleep(0.05)
        try:
            pty_proc.terminate(force=True)
        except TypeError:
            try:
                pty_proc.terminate()
            except OSError:
                pass
        except OSError:
            pass

    def _spawn_session(
        self,
        agent_path: str,
        agent_args: list[str],
        cwd: str,
        cols: int,
        rows: int,
    ) -> dict[str, Any]:
        env = os.environ.copy()
        env["TERM"] = "xterm-256color"
        env["COLORTERM"] = "truecolor"

        if IS_WINDOWS:
            argv = [agent_path, *agent_args]
            if PtyProcess is not None:
                cmdline = subprocess.list2cmdline(argv)
                pty_proc = PtyProcess.spawn(
                    cmdline,
                    dimensions=(rows, cols),
                    cwd=cwd,
                    env=env,
                )
                return {"mode": "winpty", "proc": None, "fd": None, "pty": pty_proc}
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                cwd=cwd,
                env=env,
            )
            return {"mode": "pipe", "proc": proc, "fd": None, "pty": None}

        argv = ["/bin/bash", "-lc", 'exec "$@"', "easywork-agent", agent_path, *agent_args]
        master, slave = pty.openpty()
        try:
            try:
                fcntl.ioctl(
                    master, termios.TIOCSWINSZ,
                    struct.pack("HHHH", rows, cols, 0, 0),
                )
            except OSError:
                pass

            def _preexec() -> None:
                os.setsid()
                fcntl.ioctl(0, termios.TIOCSCTTY, 0)

            proc = subprocess.Popen(
                argv,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                cwd=cwd,
                env=env,
                preexec_fn=_preexec,
                close_fds=True,
            )
        except Exception:
            for fd in (master, slave):
                try:
                    os.close(fd)
                except OSError:
                    pass
            raise
        try:
            os.close(slave)
        except OSError:
            pass
        return {"mode": "posix", "proc": proc, "fd": master, "pty": None}

    def _append_locked(self, rid: str, text: str) -> None:
        if not text:
            return
        buffer = self._buffers.get(rid)
        if buffer is not None:
            buffer.append(text)
        run = self._runs.get(rid)
        if run is not None:
            now = _now_iso()
            run["last_output_at"] = now
            run["updated_at"] = now
        self._append_log(rid, text)
        self._cond.notify_all()

    def _finalize_locked(self, rid: str, exit_code: int | None) -> None:
        run = self._runs.get(rid)
        stopped = rid in self._stop_requested
        changed = False
        if run is not None:
            status = run.get("status")
            if status == "running" and not stopped:
                run["status"] = "done"
                changed = True
            if exit_code is not None and run.get("exit_code") != exit_code:
                run["exit_code"] = int(exit_code)
                changed = True
            run["updated_at"] = _now_iso()
            changed = True
        self._procs.pop(rid, None)
        self._winptys.pop(rid, None)
        fd = self._fds.pop(rid, None)
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        self._stop_requested.discard(rid)
        if self._threads.get(rid) is threading.current_thread():
            self._threads.pop(rid, None)
        if changed:
            try:
                self._save_runs_locked()
            except OSError:
                pass
        self._cond.notify_all()

    def _read_posix(self, rid: str, fd: int, proc: subprocess.Popen,
                    buffer: _BufferState) -> None:
        code: int | None = None
        try:
            while True:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                text = buffer.decoder.decode(chunk)
                if text:
                    with self._cond:
                        self._append_locked(rid, text)
            tail = buffer.decoder.decode(b"", final=True)
            if tail:
                with self._cond:
                    self._append_locked(rid, tail)
        finally:
            try:
                code = proc.wait()
            except (OSError, subprocess.SubprocessError):
                code = None
            with self._cond:
                self._finalize_locked(rid, code if code is not None else proc.poll())

    def _read_pipe(self, rid: str, proc: subprocess.Popen,
                   buffer: _BufferState) -> None:
        code: int | None = None
        try:
            if proc.stdout is not None:
                while True:
                    read = getattr(proc.stdout, "read1", proc.stdout.read)
                    chunk = read(65536)
                    if not chunk:
                        break
                    if isinstance(chunk, bytes):
                        text = buffer.decoder.decode(chunk)
                    else:
                        text = str(chunk)
                    if text:
                        with self._cond:
                            self._append_locked(rid, text)
            tail = buffer.decoder.decode(b"", final=True)
            if tail:
                with self._cond:
                    self._append_locked(rid, tail)
        finally:
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            try:
                code = proc.wait()
            except (OSError, subprocess.SubprocessError):
                code = None
            with self._cond:
                self._finalize_locked(rid, code if code is not None else proc.poll())

    def _read_winpty(self, rid: str, pty_proc: Any, buffer: _BufferState) -> None:
        try:
            while True:
                try:
                    chunk = pty_proc.read(65536)
                except (EOFError, OSError):
                    break
                if not chunk:
                    break
                if isinstance(chunk, bytes):
                    text = buffer.decoder.decode(chunk)
                else:
                    text = str(chunk)
                if text:
                    with self._cond:
                        self._append_locked(rid, text)
            tail = buffer.decoder.decode(b"", final=True)
            if tail:
                with self._cond:
                    self._append_locked(rid, tail)
        finally:
            with self._cond:
                self._finalize_locked(rid, self._winpty_exit_code(pty_proc))

    @staticmethod
    def _winpty_exit_code(pty_proc: Any) -> int | None:
        try:
            status = pty_proc.exitstatus
        except (AttributeError, OSError):
            return None
        try:
            if callable(status):
                status = status()
        except (OSError, TypeError):
            return None
        if isinstance(status, int) and not isinstance(status, bool):
            return status
        return None

    # -- runs: criacao e leitura ----------------------------------------

    def _new_run_id_locked(self) -> str:
        while True:
            rid = uuid.uuid4().hex[:8]
            if rid not in self._runs:
                return rid

    def start_run(self, body: Any, refresh: bool = False) -> dict[str, Any]:
        if not isinstance(body, dict):
            body = {}
        issue_in = body.get("issue")
        if not isinstance(issue_in, dict):
            self._fail(400, "invalid", "Informe a issue.")
        repo = str(issue_in.get("repo") or "").strip()
        if not OWNER_REPO_RE.match(repo) or ".." in repo:
            self._fail(400, "invalid", "Repositorio invalido.")
        raw_number = issue_in.get("number")
        if isinstance(raw_number, bool):
            self._fail(400, "invalid", "Numero da issue invalido.")
        try:
            number = int(raw_number)
        except (TypeError, ValueError):
            self._fail(400, "invalid", "Numero da issue invalido.")
        if not 0 < number < 10_000_000:
            self._fail(400, "invalid", "Numero da issue invalido.")

        title = str(issue_in.get("title") or "").strip()
        url = str(issue_in.get("url") or "").strip()
        if not title or not url:
            data = self.ctx.github.rest_get(
                f"/repos/{repo}/issues/{number}", refresh=refresh,
            )
            if isinstance(data, dict):
                if "pull_request" in data and data.get("pull_request") is not None:
                    self._fail(400, "invalid", "Isso nao e uma issue (e um pull request).")
                if not title:
                    title = str(data.get("title") or "").strip()
                if not url:
                    url = str(data.get("html_url") or data.get("url") or "").strip()
            if not title:
                title = f"Issue #{number}"
            if not url:
                url = f"https://github.com/{repo}/issues/{number}"

        objective_raw = body.get("objective")
        if objective_raw is None:
            objective = title
        elif not isinstance(objective_raw, str):
            self._fail(400, "invalid", "Objetivo invalido.")
        else:
            objective = objective_raw.strip() or title

        _ws_info, root = self._workspace_info()
        if not root:
            self._fail(
                400, "workspace_missing",
                "Workspace ABC nao configurado ou invalido (informe em Configuracoes).",
            )
        issue = {"repo": repo, "number": number, "title": title, "url": url}
        issue_home = os.path.join(root, "issues", str(number))
        try:
            os.makedirs(issue_home, exist_ok=True)
            for rel, content in _issue_templates(root, issue_home, issue, objective).items():
                _write_if_missing(Path(issue_home) / rel, content)
        except OSError:
            self._fail(500, "workspace_error", "Nao foi possivel preparar a issue home.")

        prompt_in = body.get("prompt")
        if prompt_in is not None and not isinstance(prompt_in, str):
            self._fail(400, "invalid", "Prompt invalido.")
        prompt = (prompt_in or "").strip()
        if not prompt:
            prompt = _build_prompt(root, issue_home, issue, objective)

        requested_raw = body.get("agent")
        if requested_raw is not None and not isinstance(requested_raw, str):
            self._fail(400, "invalid", "Agente invalido.")
        detected = self._detect_agents()
        if not detected:
            self._fail(
                412, "agent_unavailable",
                "Nenhum agente CLI encontrado (instale opencode, cursor-agent ou claude).",
            )
        requested = (requested_raw or "").strip()
        if requested:
            wanted = requested.lower()
            normalized = _normalize_agent_id(wanted)
            agent = next(
                (
                    a for a in detected
                    if a["id"].lower() == wanted
                    or a["name"].lower() == wanted
                    or a["id"].lower() == normalized
                ),
                None,
            )
            if agent is None:
                self._fail(
                    400, "agent_not_installed",
                    f"O agente '{requested}' nao esta instalado.",
                )
        else:
            agent = self._select_default_agent(detected, self._config().get("default_agent", ""))
            if agent is None:
                self._fail(
                    412, "agent_unavailable",
                    "Nenhum agente CLI encontrado (instale opencode, cursor-agent ou claude).",
                )

        agent_args = _agent_args(agent["id"], prompt)
        try:
            info = self._spawn_session(
                agent["path"], agent_args, issue_home, DEFAULT_COLS, DEFAULT_ROWS,
            )
        except Exception:  # noqa: BLE001 - qualquer falha de spawn vira 502
            self._fail(
                502, "launch_failed",
                f"Nao foi possivel iniciar o agente '{agent['id']}'.",
            )

        now = _now_iso()
        with self._cond:
            rid = self._new_run_id_locked()
            run = {
                "id": rid,
                "issue": issue,
                "agent": agent["id"],
                "agent_name": agent["name"],
                "objective": objective,
                "workspace_root": root,
                "issue_home": issue_home,
                "status": "running",
                "exit_code": None,
                "created_at": now,
                "updated_at": now,
                "last_output_at": None,
                "cols": DEFAULT_COLS,
                "rows": DEFAULT_ROWS,
                "error": None,
                "prompt": prompt,
            }
            self._runs[rid] = run
            buffer = _BufferState()
            self._buffers[rid] = buffer
            try:
                self._write_log_header(run)
                self._save_runs_locked()
            except OSError:
                self._runs.pop(rid, None)
                self._buffers.pop(rid, None)
                proc = info.get("proc")
                if proc is not None:
                    self._signal_group(proc, force=True)
                pty_proc = info.get("pty")
                if pty_proc is not None:
                    try:
                        pty_proc.terminate(force=True)
                    except (OSError, TypeError):
                        pass
                fd = info.get("fd")
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                self._fail(500, "workspace_error", "Nao foi possivel salvar a execucao.")

            proc = info.get("proc")
            fd = info.get("fd")
            pty_proc = info.get("pty")
            if proc is not None:
                self._procs[rid] = proc
            if fd is not None:
                self._fds[rid] = fd
            if pty_proc is not None:
                self._winptys[rid] = pty_proc

            mode = info.get("mode")
            if mode == "posix":
                target = self._read_posix
                args: tuple[Any, ...] = (rid, fd, proc, buffer)
            elif mode == "pipe":
                target = self._read_pipe
                args = (rid, proc, buffer)
            else:
                target = self._read_winpty
                args = (rid, pty_proc, buffer)
            thread = threading.Thread(
                target=target,
                args=args,
                daemon=True,
                name=f"agents-run-{rid}",
            )
            self._threads[rid] = thread
            result = {"run": _copy_run(run)}
            self._cond.notify_all()

        thread.start()
        return result

    def _run_locked(self, raw_id: Any) -> dict[str, Any]:
        if not isinstance(raw_id, str) or not raw_id.strip():
            self._fail(400, "invalid", "Informe o id da execucao.")
        rid = raw_id.strip()
        run = self._runs.get(rid)
        if run is None:
            self._fail(404, "not_found", "Execucao nao encontrada.")
        return run

    def _session_running_locked(self, rid: str, run: dict[str, Any]) -> bool:
        if run.get("status") != "running":
            return False
        proc = self._procs.get(rid)
        if proc is not None and proc.poll() is not None:
            return False
        pty_proc = self._winptys.get(rid)
        if pty_proc is not None:
            try:
                if not pty_proc.isalive():
                    return False
            except OSError:
                return False
        return True

    def _write_session_locked(
        self, rid: str, data: str, run: dict[str, Any]
    ) -> None:
        if not self._session_running_locked(rid, run):
            self._fail(409, "not_running", "A execucao nao esta rodando.")
        fd = self._fds.get(rid)
        proc = self._procs.get(rid)
        pty_proc = self._winptys.get(rid)
        encoded = data.encode("utf-8")
        try:
            if pty_proc is not None:
                pty_proc.write(data)
            elif fd is not None:
                view = memoryview(encoded)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise OSError("escrita vazia no PTY")
                    view = view[written:]
            elif proc is not None and proc.stdin is not None:
                proc.stdin.write(encoded)
                proc.stdin.flush()
            else:
                self._fail(409, "not_running", "A execucao nao esta rodando.")
        except (OSError, ValueError):
            if not self._session_running_locked(rid, run):
                self._fail(409, "not_running", "A execucao nao esta rodando.")
            self._fail(500, "write_error", "Nao foi possivel escrever na sessao do agente.")

    def list_runs(self, raw_limit: Any = None, raw_active: Any = None) -> dict[str, Any]:
        limit = 20
        if raw_limit not in (None, ""):
            try:
                limit = int(raw_limit)
            except (TypeError, ValueError):
                self._fail(400, "invalid", "Limite invalido.")
        if limit < 1:
            self._fail(400, "invalid", "Limite invalido.")
        limit = min(limit, 100)
        active = str(raw_active or "").strip().lower() in ("1", "true", "yes", "on")
        runs = self._all_runs()
        if active:
            runs = [r for r in runs if r.get("status") == "running"]
        runs.sort(key=lambda r: str(r.get("updated_at") or ""), reverse=True)
        runs.sort(key=lambda r: 0 if r.get("status") == "running" else 1)
        return {"runs": runs[:limit]}

    def run_detail(self, rid: Any) -> dict[str, Any]:
        with self._lock:
            run = self._run_locked(rid)
            run_copy = _copy_run(run)
        run_id = run_copy["id"]
        try:
            raw = self._log_file(run_id).read_text(encoding="utf-8", errors="replace")
        except OSError:
            raw = ""
        log = _sanitize_log(raw)
        truncated = len(log) > MAX_LOG_CHARS
        if truncated:
            log = log[-MAX_LOG_CHARS:]
        return {"run": run_copy, "log": log, "truncated": truncated}

    def run_output(self, rid: Any, after: Any = None, wait: Any = "0") -> dict[str, Any]:
        try:
            index = int(after or 0)
        except (TypeError, ValueError):
            self._fail(400, "invalid", "Parametro after invalido.")
        if index < 0:
            self._fail(400, "invalid", "Parametro after invalido.")
        wants_wait = str(wait or "").strip().lower() in ("1", "true", "yes", "on")

        with self._cond:
            run = self._run_locked(rid)
            run_id = run["id"]
            buffer = self._buffers.get(run_id)
            if buffer is None:
                buffer = _BufferState()
                self._buffers[run_id] = buffer

            if wants_wait:
                deadline = time.monotonic() + POLL_WAIT
                while True:
                    current = self._runs.get(run_id)
                    if current is None or current.get("status") != "running":
                        break
                    if buffer.next != index:
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._cond.wait(remaining)

            run = self._runs.get(run_id)
            if run is None:
                self._fail(404, "not_found", "Execucao nao encontrada.")
            first = buffer.first
            end = buffer.next
            truncated = False
            if index < first:
                start = first
                truncated = True
            elif index > end:
                start = end
                truncated = True
            else:
                start = index
            available = buffer.text[start - first:] if start < end else ""
            data = available[:MAX_OUTPUT_CHUNK]
            next_cursor = start + len(data)
            running = run.get("status") == "running"
            return {
                "id": run_id,
                "status": run.get("status"),
                "running": running,
                "exit_code": run.get("exit_code"),
                "first": first,
                "next": next_cursor,
                "truncated": truncated,
                "data": data,
            }

    def input_run(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            body = {}
        raw_id = body.get("id")
        data = body.get("data")
        if not isinstance(data, str):
            self._fail(400, "invalid", "Os dados de entrada precisam ser texto.")
        if len(data) < 1 or len(data) > MAX_INPUT:
            self._fail(
                400, "invalid",
                f"Os dados de entrada precisam ter entre 1 e {MAX_INPUT} caracteres.",
            )
        with self._cond:
            run = self._run_locked(raw_id)
            self._write_session_locked(run["id"], data, run)
        return {"ok": True}

    def send_message(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            body = {}
        raw_id = body.get("id")
        text = body.get("text")
        if not isinstance(text, str):
            self._fail(400, "invalid", "Texto invalido.")
        trimmed = text.strip()
        if len(trimmed) < 1 or len(trimmed) > MAX_MESSAGE:
            self._fail(400, "invalid", f"A mensagem precisa ter entre 1 e {MAX_MESSAGE} caracteres.")
        with self._cond:
            run = self._run_locked(raw_id)
            rid = run["id"]
            self._write_session_locked(rid, trimmed + "\r", run)
            run["updated_at"] = _now_iso()
            run["error"] = None
            self._save_runs_locked()
            updated = _copy_run(run)
            self._cond.notify_all()
        return {"run": updated}

    def resize_run(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            body = {}
        raw_id = body.get("id")
        cols = self._clean_dimension(body.get("cols"), None, MIN_COLS, MAX_COLS, "cols")
        rows = self._clean_dimension(body.get("rows"), None, MIN_ROWS, MAX_ROWS, "rows")
        if cols is None or rows is None:
            self._fail(400, "invalid", "Informe cols e rows.")
        with self._cond:
            run = self._run_locked(raw_id)
            rid = run["id"]
            run["cols"] = cols
            run["rows"] = rows
            run["updated_at"] = _now_iso()
            self._save_runs_locked()
            fd = self._fds.get(rid)
            pty_proc = self._winptys.get(rid)
        if pty_proc is not None:
            try:
                pty_proc.setwinsize(rows, cols)
            except (OSError, TypeError):
                pass
        elif fd is not None and not IS_WINDOWS:
            try:
                fcntl.ioctl(
                    fd, termios.TIOCSWINSZ,
                    struct.pack("HHHH", rows, cols, 0, 0),
                )
            except OSError:
                pass
        return {"ok": True, "cols": cols, "rows": rows}

    def _clean_dimension(self, value: Any, default: int | None, low: int, high: int,
                         name: str) -> int | None:
        if value is None:
            return default
        if isinstance(value, bool) or not isinstance(value, int):
            self._fail(400, "invalid", f"{name} precisa ser um numero inteiro.")
        if not low <= value <= high:
            self._fail(400, "invalid", f"{name} precisa estar entre {low} e {high}.")
        return value

    def stop_run(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            body = {}
        raw_id = body.get("id")
        with self._cond:
            run = self._run_locked(raw_id)
            rid = run["id"]
            if run.get("status") != "running":
                return {"run": _copy_run(run)}
            self._stop_requested.add(rid)
            run["status"] = "stopped"
            run["updated_at"] = _now_iso()
            self._append_locked(rid, "\n[EasyWork] Sessao encerrada pelo usuario.\n")
            self._save_runs_locked()
            proc = self._procs.get(rid)
            pty_proc = self._winptys.get(rid)
            result = _copy_run(run)
            self._cond.notify_all()

        if proc is not None:
            if proc.poll() is None:
                self._signal_group(proc)
            threading.Thread(
                target=self._kill_after_grace,
                args=(proc,),
                daemon=True,
                name=f"agents-kill-{rid}",
            ).start()
        if pty_proc is not None:
            try:
                if pty_proc.isalive():
                    pty_proc.terminate()
            except (OSError, TypeError):
                pass
            threading.Thread(
                target=self._kill_winpty_after_grace,
                args=(pty_proc,),
                daemon=True,
                name=f"agents-kill-{rid}",
            ).start()
        return {"run": result}

    def shutdown(self) -> None:
        """Encerra todas as sessoes PTY/processos e threads (testes/desligamento)."""
        with self._cond:
            active = [
                rid for rid, run in self._runs.items()
                if run.get("status") == "running"
            ]
            for rid in active:
                self._stop_requested.add(rid)
                run = self._runs[rid]
                run["status"] = "stopped"
                run["updated_at"] = _now_iso()
            if active:
                try:
                    self._save_runs_locked()
                except OSError:
                    pass
            procs = list(self._procs.items())
            winptys = list(self._winptys.items())
            threads = list(self._threads.values())
            self._cond.notify_all()

        for _rid, proc in procs:
            if proc.poll() is None:
                self._signal_group(proc)
        for _rid, pty_proc in winptys:
            try:
                if pty_proc.isalive():
                    pty_proc.terminate()
            except (OSError, TypeError):
                pass

        for _rid, proc in procs:
            try:
                proc.wait(timeout=STOP_WAIT)
            except subprocess.TimeoutExpired:
                self._signal_group(proc, force=True)
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
        for _rid, pty_proc in winptys:
            deadline = time.monotonic() + STOP_WAIT
            while time.monotonic() < deadline:
                try:
                    if not pty_proc.isalive():
                        break
                except OSError:
                    break
                time.sleep(0.05)
            else:
                try:
                    pty_proc.terminate(force=True)
                except (OSError, TypeError):
                    pass

        for thread in threads:
            if thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=1.0)

        with self._cond:
            for rid in active:
                run = self._runs.get(rid)
                if run is not None and run.get("status") == "running":
                    run["status"] = "stopped"
            fds = list(self._fds.items())
            self._fds.clear()
            self._winptys.clear()
            self._procs.clear()
            self._threads.clear()
            self._stop_requested.clear()
            self._cond.notify_all()
        for _rid, fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass


def register(ctx):
    manager = AgentsManager(ctx)
    services = getattr(ctx, "services", None)
    if isinstance(services, dict):
        services["agents"] = manager

    def status(_req):
        return manager.get_status()

    def put_settings(req):
        return manager.save_settings(req.json or {})

    def get_repos(_req):
        return manager.get_repos()

    def post_repo(req):
        return manager.add_repo(req.json or {})

    def delete_repo(req):
        return manager.delete_repo(req.query.get("id"))

    def issues(req):
        return manager.search_issues(req)

    def issue(req):
        return manager.get_issue(req)

    def create_run(req):
        return manager.start_run(req.json or {}, refresh=bool(getattr(req, "refresh", False)))

    def list_runs(req):
        return manager.list_runs(req.query.get("limit"), req.query.get("active"))

    def detail_run(req):
        return manager.run_detail(req.query.get("id"))

    def output_run(req):
        return manager.run_output(
            req.query.get("id"),
            req.query.get("after"),
            req.query.get("wait", "0"),
        )

    def input_run(req):
        return manager.input_run(req.json or {})

    def message_run(req):
        return manager.send_message(req.json or {})

    def resize_run(req):
        return manager.resize_run(req.json or {})

    def stop_run(req):
        return manager.stop_run(req.json or {})

    return [
        Route("GET", "/status", status, "agents"),
        Route("PUT", "/settings", put_settings, "agents"),
        Route("GET", "/repos", get_repos, "agents"),
        Route("POST", "/repos", post_repo, "agents"),
        Route("DELETE", "/repos", delete_repo, "agents"),
        Route("GET", "/issues", issues, "agents"),
        Route("GET", "/issue", issue, "agents"),
        Route("POST", "/runs", create_run, "agents"),
        Route("GET", "/runs", list_runs, "agents"),
        Route("GET", "/runs/detail", detail_run, "agents"),
        Route("GET", "/runs/output", output_run, "agents"),
        Route("POST", "/runs/input", input_run, "agents"),
        Route("POST", "/runs/message", message_run, "agents"),
        Route("POST", "/runs/resize", resize_run, "agents"),
        Route("POST", "/runs/stop", stop_run, "agents"),
    ]
