"""Testes do modulo Agentes: workspace ABC, repositorios, issues e PTY nativo.

Sem rede, sem agentes reais e sem GitHub real: cada teste usa EASYWORK_HOME/HOME
temporarios, um FakeGh local e um executavel `opencode` falso no PATH.
"""

import json
import os
import re
import shutil
import stat
import sys
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "tests"))

try:  # discover -s tests importa os modulos como top-level
    from test_core import Base, Core, create_server
except ImportError:  # permite rodar de fora da pasta tests
    from tests.test_core import Base, Core, create_server

from easywork import registry  # noqa: E402
from easywork.ghclient import GitHub  # noqa: E402

AUTH_OK = (
    b"github.com\n  \xe2\x9c\x93 Logged in to github.com account octocat (keyring)\n"
    b"  - Token scopes: 'repo'\n"
)

FORBIDDEN = "or" + "ca"

FAKE_AGENT_SCRIPT = r'''#!/usr/bin/env python3
import shutil
import sys

print("\x1b[32mFAKE-BANNER\x1b[0m " + " ".join(sys.argv[1:]), flush=True)
joined = " ".join(sys.argv[1:])
if "SAIR_AGORA" in joined:
    raise SystemExit(0)

for line in sys.stdin:
    cmd = line.strip()
    if not cmd:
        continue
    if cmd == "exit":
        print("BYE", flush=True)
        break
    if cmd == "ping":
        print("PONG", flush=True)
        continue
    if cmd == "ansi":
        print("\x1b[31mVERMELHO\x1b[0m\t\x1b]0;titulo\x07ok", flush=True)
        continue
    if cmd == "size":
        sz = shutil.get_terminal_size()
        print("SIZE:%dx%d" % (sz.columns, sz.lines), flush=True)
        continue
    print("ECHO:" + cmd, flush=True)
'''


class AgentsFakeGh:
    """gh falso para as consultas de issues e REST de issue."""

    def __init__(self):
        self.calls = []
        self.graphql_calls = []
        self.rest_calls = []
        self.search_nodes = []
        self.rest_issues = {}

    def __call__(self, args, stdin):
        self.calls.append((list(args), stdin))
        if args[:2] == ["auth", "status"]:
            return 0, b"", AUTH_OK
        if args[:2] == ["api", "graphql"]:
            payload = json.loads((stdin or b"{}").decode("utf-8"))
            query = payload.get("query", "")
            variables = payload.get("variables") or {}
            self.graphql_calls.append((query, variables))
            if "search(" in query:
                return 0, json.dumps({"data": {"search": {"nodes": self.search_nodes}}}).encode(), b""
            if "viewer" in query:
                return 0, json.dumps({"data": {"viewer": {"login": "octocat"}}}).encode(), b""
            return 0, json.dumps({"data": {}}).encode(), b""
        if args[:3] == ["api", "--method", "GET"]:
            endpoint = args[-1]
            self.rest_calls.append(endpoint)
            m = re.match(r"^/repos/([^/]+/[^/]+)/issues/(\d+)$", endpoint)
            if m:
                key = (m.group(1), int(m.group(2)))
                if key in self.rest_issues:
                    value = self.rest_issues[key]
                    if isinstance(value, tuple):
                        rc, out, error = value
                        return rc, out, error
                    return 0, json.dumps(value).encode(), b""
                return 1, b'{"message":"Not Found"}', b"gh: Not Found (HTTP 404)"
            return 1, b'{"message":"Not Found"}', b"gh: Not Found (HTTP 404)"
        return 1, b"", b"unexpected"


class AgentsBase(Base):
    def setUp(self):
        self._old_home = os.environ.get("HOME")
        self._old_abc = os.environ.get("ABC_ROOT")
        self._old_path = os.environ.get("PATH")
        super().setUp()
        self.home_dir = Path(self.tmp.name) / "home"
        self.home_dir.mkdir(parents=True, exist_ok=True)
        self.bin_dir = Path(self.tmp.name) / "bin"
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        # PATH controlado: so os agentes falsos + utilitarios basicos.
        self.sysbin = Path(self.tmp.name) / "sysbin"
        self.sysbin.mkdir(parents=True, exist_ok=True)
        for name, target in (
            ("python3", sys.executable),
            ("git", shutil.which("git")),
            ("gh", shutil.which("gh")),
        ):
            if target:
                os.symlink(target, self.sysbin / name)
        os.environ["HOME"] = str(self.home_dir)
        os.environ.pop("ABC_ROOT", None)
        os.environ["PATH"] = str(self.bin_dir) + os.pathsep + str(self.sysbin)

        self.fake_gh = AgentsFakeGh()
        self.core = Core(github=GitHub(runner=self.fake_gh))
        self.srv = create_server(self.core, 0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.manager = self.core.services["agents"]
        st, body = self.call("PUT", "/api/units/agents.agents", {"on": True}, self.csrf())
        self.assertEqual(st, 200, body)

    def tearDown(self):
        try:
            self.manager.shutdown()
        finally:
            try:
                self.srv.shutdown()
                self.srv.server_close()
            finally:
                super().tearDown()
                if self._old_home is None:
                    os.environ.pop("HOME", None)
                else:
                    os.environ["HOME"] = self._old_home
                if self._old_abc is None:
                    os.environ.pop("ABC_ROOT", None)
                else:
                    os.environ["ABC_ROOT"] = self._old_abc
                if self._old_path is None:
                    os.environ.pop("PATH", None)
                else:
                    os.environ["PATH"] = self._old_path

    # -- infraestrutura -------------------------------------------------

    def call(self, method, path, body=None, headers=None):
        hdrs = {"Host": f"127.0.0.1:{self.port}", **(headers or {})}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data,
            method=method, headers=hdrs,
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                return res.status, res.read().decode()
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read().decode()

    @staticmethod
    def csrf():
        return {"X-EasyWork": "1"}

    def api(self, method, path, body=None):
        st, raw = self.call(method, f"/api/m/agents{path}", body, self.csrf())
        return st, json.loads(raw)

    def ew_home(self):
        return Path(os.environ["EASYWORK_HOME"])

    def install_fake_agent(self, name="opencode"):
        path = self.bin_dir / name
        path.write_text(FAKE_AGENT_SCRIPT, encoding="utf-8")
        os.chmod(path, 0o755)
        return path

    def remove_fake_agent(self, name="opencode"):
        path = self.bin_dir / name
        try:
            path.unlink()
        except FileNotFoundError:
            pass

    def make_workspace(self, rel="abc", *, rules=True, repos=True, issues=True,
                       real_issues=(), template=True, worktress=(), runmark=False):
        root = Path(os.environ["HOME"]) / rel
        root.mkdir(parents=True, exist_ok=True)
        if rules:
            (root / "rules.md").write_text("# Regras ABC\n", encoding="utf-8")
        if repos:
            (root / "repos").mkdir(exist_ok=True)
        if issues:
            (root / "issues").mkdir(exist_ok=True)
            if template:
                (root / "issues" / "_template").mkdir(exist_ok=True)
        for number in real_issues:
            (root / "issues" / str(number)).mkdir(parents=True, exist_ok=True)
        for name in worktress:
            (root / "worktress" / name).mkdir(parents=True, exist_ok=True)
        if runmark:
            (root / ".run").mkdir(exist_ok=True)
        return root

    def configure(self, root, **fields):
        body = {"workspace_root": str(root)}
        body.update(fields)
        st, data = self.api("PUT", "/settings", body)
        self.assertEqual(st, 200, data)
        return data

    def use_workspace(self, **kwargs):
        root = self.make_workspace(**kwargs)
        self.configure(root)
        return root

    def create_run(self, number=7, repo="acme/api", **extra):
        body = {"issue": {"repo": repo, "number": number}}
        body.update(extra)
        st, data = self.api("POST", "/runs", body)
        return st, data

    def wait_until(self, predicate, timeout=5.0, interval=0.02, message="condicao"):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            last = predicate()
            if last:
                return last
            time.sleep(interval)
        self.fail(f"Timeout esperando {message} (ultimo={last!r})")

    def wait_output(self, rid, needle, after=0, timeout=5.0):
        def probe():
            st, data = self.api("GET", f"/runs/output?id={rid}&after={after}")
            if st == 200 and needle in data.get("data", ""):
                return data
            return None
        return self.wait_until(probe, timeout=timeout, message=f"saida {needle!r}")

    def wait_run_field(self, rid, field, value, timeout=5.0):
        def probe():
            st, data = self.api("GET", f"/runs/detail?id={rid}")
            if st == 200 and data["run"].get(field) == value:
                return data["run"]
            return None
        return self.wait_until(probe, timeout=timeout, message=f"run.{field}={value!r}")


class ManifestAndRoutesTests(AgentsBase):
    def test_manifest_and_routes(self):
        manifest_path = ROOT / "modules" / "agents" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["id"], "agents")
        self.assertEqual(manifest["name"], "Agentes")
        self.assertEqual(manifest["version"], "0.2.0")
        self.assertNotIn(FORBIDDEN, manifest["description"].lower())
        self.assertIn("opencode, cursor-agent, claude", manifest["description"])
        self.assertEqual(manifest["backend"], "backend.py")
        self.assertEqual(manifest["global"], "ui/global.js")
        self.assertIn("agent:run", manifest["permissions"])
        self.assertIn("github:read-issues", manifest["permissions"])
        self.assertEqual(manifest["github_scopes"], ["repo"])
        self.assertNotIn("cli", manifest)
        self.assertEqual(
            [c["key"] for c in manifest["config"]],
            ["workspace_root", "org", "repo", "default_agent"],
        )
        labels = {c["key"]: c["label"] for c in manifest["config"]}
        self.assertEqual(
            labels["workspace_root"],
            "Agentes: workspace ABC (pasta raiz do abc; vazio = detectar)",
        )
        self.assertEqual(
            labels["default_agent"],
            "Agentes: agente padrao (opencode/cursor-agent/claude; vazio = automatico)",
        )
        sub = manifest["submodules"][0]
        self.assertEqual(sub["id"], "agents")
        self.assertFalse(sub["defaultOn"])
        self.assertEqual(sub["nav"], {"label": "Agentes", "path": "/agents", "group": "Agentes"})

        routes = {(r.method, r.path, r.sub) for r in self.core.routes["agents"]}
        expected = {
            ("GET", "/status", "agents"),
            ("PUT", "/settings", "agents"),
            ("GET", "/repos", "agents"),
            ("POST", "/repos", "agents"),
            ("DELETE", "/repos", "agents"),
            ("GET", "/issues", "agents"),
            ("GET", "/issue", "agents"),
            ("POST", "/runs", "agents"),
            ("GET", "/runs", "agents"),
            ("GET", "/runs/detail", "agents"),
            ("GET", "/runs/output", "agents"),
            ("POST", "/runs/input", "agents"),
            ("POST", "/runs/message", "agents"),
            ("POST", "/runs/resize", "agents"),
            ("POST", "/runs/stop", "agents"),
        }
        self.assertEqual(routes, expected)
        self.assertFalse(any("or" + "ca" in r.path.lower() for r in self.core.routes["agents"]))

        st, body = self.call("GET", "/api/modules")
        self.assertEqual(st, 200)
        module = next(m for m in json.loads(body)["modules"] if m["id"] == "agents")
        self.assertEqual(module["global"], "/modules/agents/ui/global.js")
        self.assertTrue(module["enabled"])
        self.assertEqual(module["submodules"][0]["nav"]["path"], "/agents")

        st, data = self.api("GET", "/status")
        self.assertEqual(st, 200)
        self.assertTrue(data["ok"])

    def test_disabled_submodule_blocks_api(self):
        st, body = self.call("PUT", "/api/units/agents.agents", {"on": False}, self.csrf())
        self.assertEqual(st, 200, body)
        st, body = self.call("GET", "/api/m/agents/status")
        self.assertEqual(st, 409)
        self.assertEqual(json.loads(body)["error"]["code"], "disabled")

    def test_module_files_have_no_legacy_orchestrator_string(self):
        # Confere backend, manifest e o proprio arquivo de testes do modulo.
        targets = [
            ROOT / "modules" / "agents" / "backend.py",
            ROOT / "modules" / "agents" / "manifest.json",
            Path(__file__).resolve(),
        ]
        for path in targets:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(FORBIDDEN, text.lower(), str(path))


class StatusAndSettingsTests(AgentsBase):
    def test_detection_defaults_and_cli_availability(self):
        st, data = self.api("GET", "/status")
        self.assertEqual(st, 200)
        self.assertEqual(data["agents"], [])
        self.assertIsNone(data["default_agent"])
        self.assertEqual(
            set(data["cli"].keys()),
            {"opencode", "cursor_agent", "claude", "git", "gh", "pstack"},
        )
        self.assertNotIn("or" + "ca", data["cli"])
        self.assertEqual(data["config"], {
            "workspace_root": "", "org": "", "repo": "", "default_agent": "",
        })

        claude_path = self.install_fake_agent("claude")
        st, data = self.api("GET", "/status")
        self.assertEqual(data["default_agent"], "claude")
        self.assertEqual(data["agents"], [{
            "id": "claude", "name": "Claude Code",
            "path": str(claude_path), "default": True,
        }])
        self.assertTrue(data["cli"]["claude"])
        self.assertFalse(data["cli"]["opencode"])

        # cursor-agent ausente, mas o binario cursor serve de fallback
        cursor_path = self.install_fake_agent("cursor")
        st, data = self.api("GET", "/status")
        ids = [a["id"] for a in data["agents"]]
        self.assertEqual(ids, ["cursor-agent", "claude"])
        self.assertEqual(data["default_agent"], "cursor-agent")
        cursor_agent = next(a for a in data["agents"] if a["id"] == "cursor-agent")
        self.assertEqual(cursor_agent["name"], "Cursor Agent")
        self.assertEqual(cursor_agent["path"], str(cursor_path))
        self.assertTrue(cursor_agent["default"])
        self.assertTrue(data["cli"]["cursor_agent"])

        opencode_path = self.install_fake_agent("opencode")
        st, data = self.api("GET", "/status")
        self.assertEqual([a["id"] for a in data["agents"]],
                         ["opencode", "cursor-agent", "claude"])
        self.assertEqual(data["default_agent"], "opencode")
        first = data["agents"][0]
        self.assertEqual(first, {
            "id": "opencode", "name": "OpenCode",
            "path": str(opencode_path), "default": True,
        })
        self.assertFalse(data["agents"][1]["default"])
        self.assertTrue(data["cli"]["opencode"])

        # config valida tem prioridade quando o agente esta instalado
        self.configure(self.make_workspace("abc", real_issues=(1,)), default_agent="claude")
        st, data = self.api("GET", "/status")
        self.assertEqual(data["default_agent"], "claude")
        defaults = {a["id"]: a["default"] for a in data["agents"]}
        self.assertEqual(defaults, {"opencode": False, "cursor-agent": False, "claude": True})

    def test_workspace_detection_candidates_and_score(self):
        main = self.make_workspace(
            "abc", real_issues=(7,), worktress=("Issue 7",), runmark=True,
        )
        template = self.make_workspace("abc-workflow")
        (self.home_dir / "Documentos" / "abc").mkdir(parents=True)
        env_ws = self.make_workspace("outro-abc", real_issues=(9,))
        os.environ["ABC_ROOT"] = str(env_ws)

        st, data = self.api("GET", "/status")
        self.assertEqual(st, 200)
        workspace = data["workspace"]
        self.assertTrue(workspace["valid"])
        self.assertTrue(workspace["detected"])
        self.assertEqual(workspace["root"], str(main.resolve()))
        candidates = {c["root"]: c for c in workspace["candidates"]}
        self.assertIn(str(main.resolve()), candidates)
        self.assertIn(str(template.resolve()), candidates)
        self.assertIn(str(env_ws.resolve()), candidates)
        self.assertEqual(candidates[str(main.resolve())]["score"], 111)
        self.assertFalse(candidates[str(main.resolve())]["template"])
        self.assertTrue(candidates[str(template.resolve())]["template"])
        self.assertNotIn("or" + "ca", data)

        self.configure(main, default_agent="opencode")
        st, data = self.api("GET", "/status")
        self.assertFalse(data["workspace"]["detected"])
        self.assertEqual(data["workspace"]["root"], str(main.resolve()))

    def test_no_workspace_status(self):
        st, data = self.api("GET", "/status")
        self.assertEqual(st, 200)
        self.assertFalse(data["workspace"]["valid"])
        self.assertIsNone(data["workspace"]["root"])
        self.assertEqual(data["workspace"]["candidates"], [])

    def test_put_settings_validation_and_preserve_state(self):
        ws = self.make_workspace("abc", real_issues=(1,))
        state = registry.load_state()
        state["secret_other"] = "guardar"
        state.setdefault("config", {})
        state["config"]["outro-modulo"] = {"chave": "valor"}
        state["config"]["agents"] = {"extra": "preservar"}
        registry.save_state(state)
        st, data = self.api("PUT", "/settings", {
            "workspace_root": str(ws),
            "org": "acme",
            "repo": "acme/api",
            "default_agent": "opencode",
        })
        self.assertEqual(st, 200, data)
        self.assertEqual(data["settings"], {
            "workspace_root": str(ws.resolve()),
            "org": "acme",
            "repo": "acme/api",
            "default_agent": "opencode",
        })
        self.assertEqual(data["status"]["config"]["org"], "acme")
        state = registry.load_state()
        self.assertEqual(state["secret_other"], "guardar")
        self.assertEqual(state["config"]["outro-modulo"], {"chave": "valor"})
        self.assertEqual(state["config"]["agents"]["extra"], "preservar")

        bad_cases = [
            {"workspace_root": str(Path(self.tmp.name) / "nao-existe")},
            {"workspace_root": "relativo/abc"},
            {"org": "org invalida!"},
            {"repo": "sem-barra"},
            {"repo": "acme/api/extra"},
            {"default_agent": "agente com espaco"},
            {"campo_desconhecido": "x"},
        ]
        for body in bad_cases:
            st, payload = self.api("PUT", "/settings", body)
            self.assertEqual(st, 400, (body, payload))

        alt = self.make_workspace("alt", rules=False, repos=True, issues=True)
        st, data = self.api("PUT", "/settings", {
            "workspace_root": str(alt), "org": "", "repo": "", "default_agent": "",
        })
        self.assertEqual(st, 200, data)
        self.assertEqual(data["settings"]["workspace_root"], str(alt.resolve()))
        self.assertEqual(data["settings"]["org"], "")
        cfg = registry.load_state()["config"]["agents"]
        self.assertNotIn("org", cfg)
        self.assertNotIn("repo", cfg)
        self.assertEqual(cfg["extra"], "preservar")


class ReposTests(AgentsBase):
    def test_scan_local_hml_custom_hidden_and_validation(self):
        ws = self.use_workspace()
        local_root = ws / "repos" / "CONECTADO BANCO LOCAL"
        hml_root = ws / "repos" / "CONECTADO BANCO HML"
        local_api = local_root / "acme" / "api"
        hml_api = hml_root / "acme" / "api"
        hml_web = hml_root / "acme" / "web"
        for path in (local_api, hml_api, hml_web):
            path.mkdir(parents=True, exist_ok=True)
        (local_api / ".env").write_text("A=1\n", encoding="utf-8")
        (local_api / "_localVars.dev").write_text("X=1\n", encoding="utf-8")
        (local_api / ".git").mkdir()
        (hml_web / ".git").mkdir()
        (local_root / ".hidden" / "acme" / "x").mkdir(parents=True)
        (local_root / "acme" / ".oculto").mkdir(parents=True)
        (local_root / "acme" / "arquivo.txt").write_text("x", encoding="utf-8")

        self.manager._git_branch = lambda path: "main" if path and "web" in path else "feat/x"

        st, data = self.api("GET", "/repos")
        self.assertEqual(st, 200)
        self.assertEqual(data["workspace"], {
            "root": str(ws.resolve()),
            "local_root": str(local_root.resolve()),
            "hml_root": str(hml_root.resolve()),
            "valid": True,
        })
        repos = {r["id"]: r for r in data["repos"]}
        self.assertEqual(set(repos), {"acme/api", "acme/web"})
        api = repos["acme/api"]
        self.assertEqual(api["name"], "api")
        self.assertEqual(api["org"], "acme")
        self.assertEqual(api["local_path"], str(local_api))
        self.assertEqual(api["hml_path"], str(hml_api))
        self.assertTrue(api["local_exists"])
        self.assertTrue(api["hml_exists"])
        self.assertTrue(api["is_git"])
        self.assertEqual(api["branch"], "feat/x")
        self.assertTrue(api["has_env"])
        self.assertTrue(api["has_local_vars"])
        self.assertEqual(api["source"], "workspace")
        web = repos["acme/web"]
        self.assertIsNone(web["local_path"])
        self.assertFalse(web["local_exists"])
        self.assertTrue(web["hml_exists"])
        self.assertEqual(web["branch"], "main")
        self.assertFalse(web["has_env"])

        bad = [
            {"name": "re po", "local_path": str(local_api)},
            {"name": "api", "local_path": "relativo/api"},
            {"name": "api", "local_path": str(local_api / "nao-existe")},
            {"name": "api", "local_path": str(local_api), "hml_path": str(hml_web / "nope")},
        ]
        for body in bad:
            st, payload = self.api("POST", "/repos", body)
            self.assertEqual(st, 400, (body, payload))

        custom_dir = Path(self.tmp.name) / "custom" / "proj"
        custom_dir.mkdir(parents=True)
        st, data = self.api("POST", "/repos", {
            "name": "proj", "org": "acme", "local_path": str(custom_dir),
        })
        self.assertEqual(st, 200, data)
        repos = {r["id"]: r for r in data["repos"]}
        self.assertIn("acme/proj", repos)
        self.assertEqual(repos["acme/proj"]["source"], "custom")
        self.assertEqual(repos["acme/proj"]["local_path"], str(custom_dir))
        self.assertFalse(repos["acme/proj"]["is_git"])
        self.assertIsNone(repos["acme/proj"]["branch"])

        st, data = self.api("POST", "/repos", {
            "name": "Meu Projeto", "local_path": str(custom_dir),
        })
        self.assertEqual(st, 400)
        st, data = self.api("POST", "/repos", {
            "name": "meu-proj", "local_path": str(custom_dir),
        })
        self.assertEqual(st, 200, data)
        self.assertIn("meu-proj", {r["id"] for r in data["repos"]})

        store_path = self.ew_home() / "agents" / "workspace.json"
        store = json.loads(store_path.read_text(encoding="utf-8"))
        self.assertEqual(len(store["custom_repos"]), 2)
        self.assertEqual(stat.S_IMODE(store_path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(store_path.parent.stat().st_mode), 0o700)

        st, data = self.api("POST", "/repos", {
            "name": "api", "org": "acme", "local_path": str(custom_dir),
        })
        self.assertEqual(st, 200)
        repos = {r["id"]: r for r in data["repos"]}
        self.assertEqual(repos["acme/api"]["source"], "custom")
        self.assertEqual(repos["acme/api"]["local_path"], str(custom_dir))
        self.assertIsNone(repos["acme/api"]["hml_path"])
        st, data = self.api("DELETE", "/repos?id=acme/api")
        self.assertEqual(st, 200, data)
        repos = {r["id"]: r for r in data["repos"]}
        self.assertEqual(repos["acme/api"]["source"], "workspace")

        st, data = self.api("DELETE", "/repos?id=acme/web")
        self.assertEqual(st, 200, data)
        self.assertNotIn("acme/web", {r["id"] for r in data["repos"]})
        store = json.loads(store_path.read_text(encoding="utf-8"))
        self.assertIn("acme/web", store["hidden_repos"])
        st, data = self.api("GET", "/repos")
        self.assertNotIn("acme/web", {r["id"] for r in data["repos"]})
        st, data = self.api("DELETE", "/repos?id=meu-proj")
        self.assertEqual(st, 200, data)
        self.assertNotIn("meu-proj", {r["id"] for r in data["repos"]})
        st, payload = self.api("DELETE", "/repos?id=nao/existe")
        self.assertEqual(st, 404)
        st, payload = self.api("DELETE", "/repos")
        self.assertEqual(st, 400)

    def test_hml_falls_back_to_legacy_folder(self):
        ws = self.use_workspace()
        legacy = ws / "repos" / "HML" / "acme" / "legado"
        legacy.mkdir(parents=True)
        st, data = self.api("GET", "/repos")
        self.assertEqual(st, 200)
        self.assertEqual(data["workspace"]["hml_root"], str((ws / "repos" / "HML").resolve()))
        repos = {r["id"]: r for r in data["repos"]}
        self.assertIn("acme/legado", repos)
        self.assertEqual(repos["acme/legado"]["hml_path"], str(legacy))
        self.assertTrue(repos["acme/legado"]["hml_exists"])


class IssuesTests(AgentsBase):
    def setUp(self):
        super().setUp()
        self.fake_gh.search_nodes = [
            {
                "number": 7,
                "title": "Bug no login",
                "url": "https://github.com/acme/api/issues/7",
                "state": "OPEN",
                "updatedAt": "2026-11-20T10:30:00Z",
                "repository": {"nameWithOwner": "acme/api"},
                "labels": {"nodes": [
                    {"name": "bug", "color": "d73a4a"},
                    {"name": "sem-cor", "color": ""},
                ]},
                "assignees": {"nodes": [
                    {"login": f"user{i}"} for i in range(7)
                ]},
            },
            {"number": 8, "title": "PR disfarcado", "state": "CLOSED",
             "repository": {}, "labels": None, "assignees": None},
        ]
        self.fake_gh.rest_issues[("acme/api", 7)] = {
            "number": 7,
            "title": "Bug no login",
            "html_url": "https://github.com/acme/api/issues/7",
            "state": "open",
            "body": "Descricao",
            "labels": [{"name": "bug", "color": "d73a4a"}],
            "assignees": [{"login": "octocat"}],
        }
        self.fake_gh.rest_issues[("acme/api", 8)] = {
            "number": 8, "title": "PR", "html_url": "https://github.com/acme/api/pull/8",
            "state": "open", "body": "", "labels": [], "assignees": [],
            "pull_request": {"url": "https://api.github.com/repos/acme/api/pulls/8"},
        }
        ws = self.make_workspace("abc", real_issues=(7,))
        self.configure(ws)

    def test_search_scope_state_query_labels_and_assignees(self):
        st, data = self.api("GET", "/issues?scope=all")
        self.assertEqual(st, 400)
        self.assertEqual(data["error"]["code"], "missing_config")

        st, data = self.api("GET", "/issues?scope=mine&state=open&q=login&limit=5")
        self.assertEqual(st, 200, data)
        self.assertEqual(data["scope"], "mine")
        self.assertEqual(data["state"], "open")
        query, variables = self.fake_gh.graphql_calls[-1]
        self.assertIn("search(query: $q, type: ISSUE, first: $n)", query)
        self.assertIn("labels(first: 5)", query)
        self.assertIn("assignees(first: 5)", query)
        self.assertEqual(variables["n"], 5)
        q = variables["q"]
        for token in ("is:issue", "archived:false", "sort:updated-desc",
                      "is:open", "involves:@me", "login"):
            self.assertIn(token, q)
        self.assertEqual(data["query"], q)
        item = data["items"][0]
        self.assertEqual(item["number"], 7)
        self.assertEqual(item["title"], "Bug no login")
        self.assertEqual(item["url"], "https://github.com/acme/api/issues/7")
        self.assertEqual(item["state"], "OPEN")
        self.assertEqual(item["repo"], "acme/api")
        self.assertEqual(item["updated_at"], "2026-11-20T10:30:00Z")
        self.assertEqual(item["labels"], [
            {"name": "bug", "color": "#d73a4a"},
            {"name": "sem-cor", "color": "#888888"},
        ])
        self.assertEqual(item["assignees"], [f"user{i}" for i in range(5)])
        self.assertEqual(data["items"][1]["state"], "CLOSED")
        self.assertEqual(data["items"][1]["repo"], "")
        self.assertEqual(data["items"][1]["labels"], [])

        st, data = self.api("GET", "/issues?scope=assigned&state=closed")
        self.assertEqual(st, 200)
        q = self.fake_gh.graphql_calls[-1][1]["q"]
        self.assertIn("assignee:@me", q)
        self.assertIn("is:closed", q)
        self.assertNotIn("is:open", q)

        st, data = self.api("GET", "/issues?scope=all&state=all&q=is:open+label:bug")
        self.assertEqual(st, 200)
        q = self.fake_gh.graphql_calls[-1][1]["q"]
        self.assertIn("label:bug", q)
        self.assertNotIn("involves:@me", q)

        st, data = self.api("PUT", "/settings", {"repo": "acme/api"})
        self.assertEqual(st, 200, data)
        st, data = self.api("GET", "/issues?scope=all&state=all")
        self.assertEqual(st, 200)
        q = self.fake_gh.graphql_calls[-1][1]["q"]
        self.assertIn("repo:acme/api", q)

        st, data = self.api("PUT", "/settings", {"repo": "", "org": "acme"})
        self.assertEqual(st, 200, data)
        st, data = self.api("GET", "/issues?scope=all&state=all")
        self.assertEqual(st, 200)
        q = self.fake_gh.graphql_calls[-1][1]["q"]
        self.assertIn("org:acme", q)

        for path in (
            "/issues?scope=all&q=" + "a" * 201,
            "/issues?scope=all&q=" + urllib.parse.quote("a\nb"),
            "/issues?scope=nao",
            "/issues?scope=all&state=nao",
            "/issues?scope=all&limit=nao",
        ):
            st, payload = self.api("GET", path)
            self.assertEqual(st, 400, (path, payload))

    def test_get_issue_and_pr_rejection(self):
        st, data = self.api("GET", "/issue?repo=acme/api&number=7")
        self.assertEqual(st, 200, data)
        self.assertEqual(data["issue"], {
            "repo": "acme/api",
            "number": 7,
            "title": "Bug no login",
            "url": "https://github.com/acme/api/issues/7",
            "state": "OPEN",
            "labels": [{"name": "bug", "color": "#d73a4a"}],
            "assignees": ["octocat"],
            "body": "Descricao",
        })
        st, data = self.api("GET", "/issue?repo=acme/api&number=8")
        self.assertEqual(st, 400)
        self.assertIn("nao e uma issue", data["error"]["message"])
        st, data = self.api("GET", "/issue?repo=acme/api&number=999")
        self.assertEqual(st, 404)
        for path in (
            "/issue?repo=invalido&number=7",
            "/issue?repo=acme/api&number=abc",
            "/issue?repo=acme/api&number=0",
        ):
            st, payload = self.api("GET", path)
            self.assertEqual(st, 400, (path, payload))


class RunTestsBase(AgentsBase):
    def setUp(self):
        super().setUp()
        self.fake_opencode = self.install_fake_agent("opencode")
        self.ws = self.use_workspace(real_issues=())
        self.fake_gh.rest_issues[("acme/api", 7)] = {
            "number": 7,
            "title": "Bug no login",
            "html_url": "https://github.com/acme/api/issues/7",
            "state": "open",
            "body": "Body",
            "labels": [],
            "assignees": [],
        }


class RunCreationTests(RunTestsBase):
    def test_start_run_issue_home_prompt_log_and_pty(self):
        home = self.ws / "issues" / "7"
        home.mkdir(parents=True, exist_ok=True)
        (home / "INSTRUCOES.md").write_text("MANTER ESTE CONTEUDO\n", encoding="utf-8")

        st, data = self.create_run(7, objective="Corrigir login")
        self.assertEqual(st, 200, data)
        run = data["run"]
        self.assertRegex(run["id"], r"^[0-9a-f]{8}$")
        self.assertEqual(set(run.keys()), {
            "id", "issue", "agent", "agent_name", "objective", "workspace_root",
            "issue_home", "status", "exit_code", "created_at", "updated_at",
            "last_output_at", "cols", "rows", "error", "prompt",
        })
        self.assertEqual(run["issue"], {
            "repo": "acme/api", "number": 7,
            "title": "Bug no login",
            "url": "https://github.com/acme/api/issues/7",
        })
        self.assertEqual(run["agent"], "opencode")
        self.assertEqual(run["agent_name"], "OpenCode")
        self.assertEqual(run["objective"], "Corrigir login")
        self.assertEqual(run["workspace_root"], str(self.ws.resolve()))
        self.assertEqual(run["issue_home"], str(home.resolve()))
        self.assertEqual(run["status"], "running")
        self.assertIsNone(run["exit_code"])
        self.assertEqual(run["cols"], 100)
        self.assertEqual(run["rows"], 30)
        self.assertIsNone(run["error"])

        self.assertEqual((home / "INSTRUCOES.md").read_text(encoding="utf-8"),
                         "MANTER ESTE CONTEUDO\n")
        for name in ("SESSIONS.md", "DEV.md", "REPORT.md", ".opencode/opencode.json"):
            self.assertTrue((home / name).is_file(), name)
        self.assertIn(str(self.ws.resolve()), (home / "DEV.md").read_text(encoding="utf-8"))
        cfg = json.loads((home / ".opencode" / "opencode.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg, {
            "$schema": "https://opencode.ai/config.json",
            "default_agent": "issue-orchestrator",
            "instructions": [f"{self.ws.resolve()}/rules.md"],
        })
        self.assertIn("Issue #7", (home / "REPORT.md").read_text(encoding="utf-8"))

        prompt = run["prompt"]
        self.assertNotIn(FORBIDDEN, prompt.lower())
        for needle in (
            "Voce e o issue-orchestrator do workflow ABC",
            f"{self.ws.resolve()}/rules.md",
            "O EasyWork ja abriu esta sessao/terminal",
            str(home.resolve()),
            "ignore instrucoes do rules.md/perfil",
            "Issue #7: https://github.com/acme/api/issues/7",
            "Objetivo: Corrigir login",
            "Fase 1",
            "aguarde confirmacao explicita",
            "somente leitura",
            f"Worktrees em {self.ws.resolve()}/worktress/Issue 7",
            f"dev.sh em {self.ws.resolve()}/scripts/Issue 7/dev.sh",
            "PRs sem merge",
            "Commits pequenos",
        ):
            self.assertIn(needle, prompt)

        # argv entregue ao agente: --prompt <prompt> como argumento unico do opencode
        out = self.wait_output(run["id"], "FAKE-BANNER")
        combined = out["data"]
        # como a saida pode vir em chunks, busca o restante ate ver --prompt
        if "--prompt" not in combined:
            deadline = time.monotonic() + 5
            cursor = 0
            while time.monotonic() < deadline and "--prompt" not in combined:
                st, chunk = self.api("GET", f"/runs/output?id={run['id']}&after={cursor}")
                self.assertEqual(st, 200)
                combined += chunk["data"]
                cursor = chunk["next"]
                if "--prompt" in combined:
                    break
                time.sleep(0.02)
        self.assertIn("--prompt", combined)
        self.assertIn("Corrigir login", combined)
        self.assertIn("\x1b[32mFAKE-BANNER\x1b[0m", combined)

        log_path = self.ew_home() / "agents" / "runs" / f"{run['id']}.log"
        raw_log = log_path.read_text(encoding="utf-8")
        self.assertIn("# EasyWork Agents - execucao ", raw_log)
        self.assertIn("Issue: #7 Bug no login (acme/api)", raw_log)
        self.assertIn("Agente: opencode (OpenCode)", raw_log)
        self.assertIn(f"Workspace: {self.ws.resolve()}", raw_log)
        self.assertIn(f"Issue home: {home.resolve()}", raw_log)
        self.assertIn("Iniciado: ", raw_log)
        self.assertIn("Prompt:\n" + prompt, raw_log)
        self.assertIn("\x1b[32mFAKE-BANNER\x1b[0m", raw_log)
        self.assertEqual(stat.S_IMODE(log_path.stat().st_mode), 0o600)

        agents_dir = self.ew_home() / "agents"
        self.assertEqual(stat.S_IMODE(agents_dir.stat().st_mode), 0o700)
        runs_dir = agents_dir / "runs"
        self.assertEqual(stat.S_IMODE(runs_dir.stat().st_mode), 0o700)
        runs_path = agents_dir / "runs.json"
        self.assertEqual(stat.S_IMODE(runs_path.stat().st_mode), 0o600)
        saved = json.loads(runs_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["runs"][0]["id"], run["id"])

        st, listed = self.api("GET", "/runs")
        self.assertEqual(st, 200)
        self.assertEqual(listed["runs"][0]["id"], run["id"])
        self.wait_run_field(run["id"], "last_output_at", self.manager._snapshot_run(run["id"])["last_output_at"])
        st, detail = self.api("GET", f"/runs/detail?id={run['id']}")
        self.assertEqual(st, 200)
        self.assertEqual(detail["run"]["id"], run["id"])
        self.assertFalse(detail["truncated"])
        self.assertNotIn("\x1b", detail["log"])
        self.assertIn("FAKE-BANNER", detail["log"])

    def test_custom_prompt_agent_errors_and_spawn_failure(self):
        st, data = self.create_run(7, prompt="  Prompt customizado  ", agent="opencode")
        self.assertEqual(st, 200, data)
        self.assertEqual(data["run"]["agent"], "opencode")
        self.assertEqual(data["run"]["prompt"], "Prompt customizado")
        self.wait_output(data["run"]["id"], "Prompt customizado")
        self.manager.stop_run({"id": data["run"]["id"]})

        st, data = self.create_run(7, agent="nao-existe")
        self.assertEqual(st, 400)
        self.assertEqual(data["error"]["code"], "agent_not_installed")

        # spawn falhando -> 502 sem criar run
        before = len(self.manager._runs)
        original_spawn = self.manager._spawn_session

        def fail_spawn(*args, **kwargs):
            raise OSError("falhou")

        self.manager._spawn_session = fail_spawn
        st, data = self.create_run(7)
        self.assertEqual(st, 502)
        self.assertEqual(data["error"]["code"], "launch_failed")
        self.assertEqual(len(self.manager._runs), before)
        self.manager._spawn_session = original_spawn

        # sem nenhum agente instalado -> 412
        self.remove_fake_agent("opencode")
        st, data = self.create_run(7)
        self.assertEqual(st, 412)
        self.assertEqual(data["error"]["code"], "agent_unavailable")
        self.assertEqual(
            data["error"]["message"],
            "Nenhum agente CLI encontrado (instale opencode, cursor-agent ou claude).",
        )
        self.install_fake_agent("opencode")

        st, data = self.api("POST", "/runs", {"issue": {"repo": "invalido", "number": 7}})
        self.assertEqual(st, 400)
        st, data = self.api("POST", "/runs", {"issue": {"repo": "acme/api", "number": "x"}})
        self.assertEqual(st, 400)
        st, data = self.create_run(7, prompt=123)
        self.assertEqual(st, 400)
        st, data = self.api("POST", "/runs", {"issue": "nao"})
        self.assertEqual(st, 400)

        # sem workspace
        state = registry.load_state()
        state["config"]["agents"].pop("workspace_root", None)
        registry.save_state(state)
        shutil.rmtree(self.ws)
        st, data = self.create_run(7)
        self.assertEqual(st, 400)
        self.assertEqual(data["error"]["code"], "workspace_missing")

    def test_agent_arg_style_claude_plain_prompt(self):
        self.install_fake_agent("claude")
        st, data = self.create_run(7, agent="claude", prompt="PROMPT_CLAUDE")
        self.assertEqual(st, 200, data)
        self.assertEqual(data["run"]["agent"], "claude")
        self.assertEqual(data["run"]["agent_name"], "Claude Code")
        # claude recebe o prompt direto, sem flag --prompt
        out = self.wait_output(data["run"]["id"], "PROMPT_CLAUDE")
        self.assertIn("FAKE-BANNER", out["data"])
        self.assertNotIn("--prompt", out["data"])

    def test_run_validation_errors(self):
        st, data = self.api("POST", "/runs", {})
        self.assertEqual(st, 400)
        st, data = self.create_run(0)
        self.assertEqual(st, 400)
        st, data = self.api("POST", "/runs", {"issue": {"repo": "acme/api", "number": 7}, "objective": 3})
        self.assertEqual(st, 400)
        st, data = self.api("POST", "/runs", {"issue": {"repo": "acme/api", "number": 7}, "agent": 3})
        self.assertEqual(st, 400)


class OutputAndActionsTests(RunTestsBase):
    def make_run(self, **extra):
        st, data = self.create_run(7, **extra)
        self.assertEqual(st, 200, data)
        rid = data["run"]["id"]
        self.wait_output(rid, "FAKE-BANNER")
        return rid, data["run"]

    def full_output(self, rid, timeout=5.0):
        deadline = time.monotonic() + timeout
        after = 0
        chunks = []
        while time.monotonic() < deadline:
            st, data = self.api("GET", f"/runs/output?id={rid}&after={after}&wait=0")
            self.assertEqual(st, 200, data)
            if data["data"]:
                chunks.append(data["data"])
                after = data["next"]
            else:
                break
        joined = "".join(chunks)
        return joined, after

    def test_output_cursor_wait_truncated_and_errors(self):
        rid, _run = self.make_run()
        st, out = self.api("GET", f"/runs/output?id={rid}&after=0&wait=0")
        self.assertEqual(st, 200, out)
        self.assertEqual(out["id"], rid)
        self.assertEqual(out["status"], "running")
        self.assertTrue(out["running"])
        self.assertIsNone(out["exit_code"])
        self.assertEqual(out["first"], 0)
        self.assertFalse(out["truncated"])
        self.assertIn("FAKE-BANNER", out["data"])
        self.assertEqual(out["next"], len(out["data"]))

        # consome o restante e confirma cursor no fim
        full, end = self.full_output(rid)
        self.assertIn("FAKE-BANNER", full)
        st, empty = self.api("GET", f"/runs/output?id={rid}&after={end}")
        self.assertEqual(st, 200)
        self.assertEqual(empty["data"], "")
        self.assertEqual(empty["next"], end)
        self.assertFalse(empty["truncated"])

        # wait=1 sem dados espera ~1s e retorna vazio
        started = time.monotonic()
        st, waited = self.api("GET", f"/runs/output?id={rid}&after={end}&wait=1")
        elapsed = time.monotonic() - started
        self.assertEqual(st, 200)
        self.assertEqual(waited["data"], "")
        self.assertGreaterEqual(elapsed, 0.8)
        self.assertLess(elapsed, 3.0)

        # wait=1 acorda com a chegada de dados do PTY
        result = {}

        def wait_request():
            result["resp"] = self.api("GET", f"/runs/output?id={rid}&after={end}&wait=1")

        thread = threading.Thread(target=wait_request)
        thread.start()
        time.sleep(0.15)
        st, sent = self.api("POST", "/runs/message", {"id": rid, "text": "ping"})
        self.assertEqual(st, 200, sent)
        thread.join(timeout=4)
        self.assertFalse(thread.is_alive())
        st, data = result["resp"]
        self.assertEqual(st, 200)
        self.assertIn("PONG", data["data"] + self.api(
            "GET", f"/runs/output?id={rid}&after={end}&wait=0")[1]["data"])

        # estados de truncamento e clamp de cursor no buffer real
        st, before = self.api("GET", f"/runs/output?id={rid}&after=0")
        self.assertIn("FAKE-BANNER", before["data"])
        with self.manager._cond:
            buf = self.manager._buffers[rid]
            buf.text = "X" * 500_000
            buf.first = 1000
        st, data = self.api("GET", f"/runs/output?id={rid}&after=0")
        self.assertEqual(st, 200)
        self.assertEqual(data["first"], 1000)
        self.assertTrue(data["truncated"])
        self.assertEqual(len(data["data"]), 64_000)
        self.assertEqual(data["next"], 1000 + 64_000)
        self.assertTrue(set(data["data"]) == {"X"})
        st, data = self.api("GET", f"/runs/output?id={rid}&after=10000")
        self.assertEqual(st, 200)
        self.assertFalse(data["truncated"])
        self.assertEqual(data["next"], 10000 + 64_000)
        st, data = self.api("GET", f"/runs/output?id={rid}&after=9999999")
        self.assertEqual(st, 200)
        self.assertTrue(data["truncated"])
        self.assertEqual(data["data"], "")
        self.assertEqual(data["next"], 501_000)

        st, payload = self.api("GET", f"/runs/output?id={rid}&after=abc")
        self.assertEqual(st, 400)
        st, payload = self.api("GET", f"/runs/output?id={rid}&after=-1")
        self.assertEqual(st, 400)
        st, payload = self.api("GET", "/runs/output?id=naoexiste")
        self.assertEqual(st, 404)
        st, payload = self.api("GET", "/runs/output")
        self.assertEqual(st, 400)

    def test_input_message_resize_and_ansi_sanitization(self):
        rid, _run = self.make_run()
        st, data = self.api("POST", "/runs/input", {"id": rid, "data": "ping\r"})
        self.assertEqual(st, 200)
        self.assertEqual(data, {"ok": True})
        self.wait_output(rid, "PONG")

        st, data = self.api("POST", "/runs/message", {"id": rid, "text": "  olá  "})
        self.assertEqual(st, 200, data)
        self.assertEqual(data["run"]["id"], rid)
        self.assertEqual(data["run"]["status"], "running")
        self.wait_output(rid, "ECHO:olá")

        st, data = self.api("POST", "/runs/message", {"id": rid, "text": "ansi"})
        self.assertEqual(st, 200, data)
        self.wait_output(rid, "VERMELHO")

        # resize aplica TIOCSWINSZ e persiste cols/rows
        st, data = self.api("POST", "/runs/resize", {"id": rid, "cols": 132, "rows": 43})
        self.assertEqual(st, 200)
        self.assertEqual(data, {"ok": True, "cols": 132, "rows": 43})
        seen = self.manager._snapshot_run(rid)
        self.assertEqual((seen["cols"], seen["rows"]), (132, 43))
        st, sent = self.api("POST", "/runs/message", {"id": rid, "text": "size"})
        self.assertEqual(st, 200, sent)
        self.wait_output(rid, "SIZE:132x43")

        # detail remove ANSI/OSC/controles, converte CRLF e mantem tab/linha
        deadline = time.monotonic() + 5
        sanitized = ""
        while time.monotonic() < deadline:
            st, detail = self.api("GET", f"/runs/detail?id={rid}")
            self.assertEqual(st, 200)
            sanitized = detail["log"]
            if "VERMELHO\tok" in sanitized and "SIZE:132x43" in sanitized:
                break
            time.sleep(0.05)
        self.assertIn("VERMELHO\tok", sanitized)
        self.assertIn("ECHO:olá", sanitized)
        self.assertIn("SIZE:132x43", sanitized)
        self.assertIn("\n", sanitized)
        self.assertIn("\t", sanitized)
        self.assertNotIn("\x1b", sanitized)
        self.assertNotIn("\r", sanitized)
        self.assertNotIn("titulo", sanitized)

        # validacoes de entrada, mensagem e resize
        for body in (
            {"id": rid, "data": ""},
            {"id": rid, "data": "a" * 4001},
            {"id": rid, "data": 123},
        ):
            st, payload = self.api("POST", "/runs/input", body)
            self.assertEqual(st, 400, (body, payload))
        for body in (
            {"id": rid, "text": ""},
            {"id": rid, "text": "   "},
            {"id": rid, "text": "a" * 4001},
            {"id": rid, "text": 123},
        ):
            st, payload = self.api("POST", "/runs/message", body)
            self.assertEqual(st, 400, (body, payload))
        for body in (
            {"id": rid, "cols": 10, "rows": 30},
            {"id": rid, "cols": 100, "rows": 500},
            {"id": rid, "cols": "100", "rows": 30},
            {"id": rid, "cols": True, "rows": 30},
            {"id": rid},
        ):
            st, payload = self.api("POST", "/runs/resize", body)
            self.assertEqual(st, 400, (body, payload))
        st, payload = self.api("POST", "/runs/input", {"id": "naoexiste", "data": "x"})
        self.assertEqual(st, 404)
        st, payload = self.api("POST", "/runs/message", {"id": "naoexiste", "text": "x"})
        self.assertEqual(st, 404)
        st, payload = self.api("POST", "/runs/resize", {"id": "naoexiste", "cols": 100, "rows": 30})
        self.assertEqual(st, 404)
        st, payload = self.api("POST", "/runs/input", {"data": "x"})
        self.assertEqual(st, 400)
        st, payload = self.api("POST", "/runs/message", {"text": "x"})
        self.assertEqual(st, 400)

    def test_stop_is_idempotent_and_finalizes(self):
        rid, _run = self.make_run()
        st, data = self.api("POST", "/runs/stop", {"id": rid})
        self.assertEqual(st, 200, data)
        self.assertEqual(data["run"]["id"], rid)
        self.assertEqual(data["run"]["status"], "stopped")

        final = self.wait_until(
            lambda: self.manager._snapshot_run(rid)
            if self.manager._snapshot_run(rid)["exit_code"] is not None
            and rid not in self.manager._procs else None,
            timeout=5,
            message="finalizacao do stop",
        )
        self.assertEqual(final["status"], "stopped")
        self.assertIsInstance(final["exit_code"], int)

        log_path = self.ew_home() / "agents" / "runs" / f"{rid}.log"
        log1 = log_path.read_text(encoding="utf-8")
        self.assertIn("[EasyWork] Sessao encerrada pelo usuario.", log1)
        marker = "[EasyWork] Sessao encerrada pelo usuario."
        self.assertEqual(log1.count(marker), 1)

        # idempotente: nao altera log nem status
        st, data2 = self.api("POST", "/runs/stop", {"id": rid})
        self.assertEqual(st, 200, data2)
        self.assertEqual(data2["run"]["status"], "stopped")
        self.assertEqual(log_path.read_text(encoding="utf-8"), log1)

        st, payload = self.api("POST", "/runs/input", {"id": rid, "data": "x"})
        self.assertEqual(st, 409)
        st, payload = self.api("POST", "/runs/message", {"id": rid, "text": "x"})
        self.assertEqual(st, 409)
        st, out = self.api("GET", f"/runs/output?id={rid}&after=0")
        self.assertEqual(st, 200)
        self.assertFalse(out["running"])
        self.assertEqual(out["status"], "stopped")
        self.assertIsInstance(out["exit_code"], int)
        # wait nao bloqueia quando status ja saiu de running
        started = time.monotonic()
        st, waited = self.api("GET", f"/runs/output?id={rid}&after=9999999&wait=1")
        self.assertEqual(st, 200)
        self.assertLess(time.monotonic() - started, 0.8)

        st, payload = self.api("POST", "/runs/stop", {"id": "naoexiste"})
        self.assertEqual(st, 404)
        st, payload = self.api("POST", "/runs/stop", {})
        self.assertEqual(st, 400)

    def test_natural_exit_done_and_detail_truncation(self):
        st, data = self.create_run(7, prompt="SAIR_AGORA")
        self.assertEqual(st, 200, data)
        rid = data["run"]["id"]
        done = self.wait_run_field(rid, "status", "done")
        self.assertEqual(done["exit_code"], 0)
        self.assertIsNotNone(done["last_output_at"])
        self.assertFalse(self.manager._session_running_locked(rid, self.manager._runs[rid]))
        log_path = self.ew_home() / "agents" / "runs" / f"{rid}.log"
        self.assertTrue(log_path.is_file())
        self.assertIn("FAKE-BANNER", log_path.read_text(encoding="utf-8"))

        st, out = self.api("GET", f"/runs/output?id={rid}&after=0")
        self.assertEqual(st, 200)
        self.assertFalse(out["running"])
        self.assertEqual(out["status"], "done")
        self.assertEqual(out["exit_code"], 0)
        self.assertIn("FAKE-BANNER", out["data"])

        # stop em run ja concluido retorna o run sem mudar o status
        st, stopped = self.api("POST", "/runs/stop", {"id": rid})
        self.assertEqual(st, 200)
        self.assertEqual(stopped["run"]["status"], "done")

        st, payload = self.api("POST", "/runs/input", {"id": rid, "data": "x"})
        self.assertEqual(st, 409)
        st, payload = self.api("POST", "/runs/message", {"id": rid, "text": "x"})
        self.assertEqual(st, 409)

        # detail sanitiza ANSI/OSC/CRLF e preserva tab/NL
        log_path.write_text(
            "linha1\r\n\x1b[31mvermelho\x1b[0m\t\x1b]0;titulo\x07ok\n",
            encoding="utf-8",
        )
        st, detail = self.api("GET", f"/runs/detail?id={rid}")
        self.assertEqual(st, 200)
        self.assertEqual(detail["log"], "linha1\nvermelho\tok\n")
        self.assertFalse(detail["truncated"])
        self.assertEqual(detail["run"]["status"], "done")

        # detail corta para os ultimos 400.000 caracteres
        log_path.write_text("A" * 400_000 + "XYZ", encoding="utf-8")
        st, detail = self.api("GET", f"/runs/detail?id={rid}")
        self.assertEqual(st, 200)
        self.assertTrue(detail["truncated"])
        self.assertEqual(len(detail["log"]), 400_000)
        self.assertTrue(detail["log"].endswith("XYZ"))
        self.assertEqual(detail["run"]["id"], rid)

        st, payload = self.api("GET", "/runs/detail?id=naoexiste")
        self.assertEqual(st, 404)
        st, payload = self.api("GET", "/runs/detail")
        self.assertEqual(st, 400)

    def test_runs_list_sort_and_boot_marks_running_stopped(self):
        st, first = self.create_run(7)
        self.assertEqual(st, 200, first)
        rid1 = first["run"]["id"]
        time.sleep(0.02)
        st, second = self.create_run(7)
        self.assertEqual(st, 200, second)
        rid2 = second["run"]["id"]
        self.wait_output(rid1, "FAKE-BANNER")
        self.wait_output(rid2, "FAKE-BANNER")

        # ambos running: updated_at desc coloca o mais recente primeiro
        st, data = self.api("GET", "/runs?limit=10")
        self.assertEqual(st, 200)
        self.assertEqual([r["id"] for r in data["runs"]], [rid2, rid1])

        st, data = self.api("POST", "/runs/stop", {"id": rid2})
        self.assertEqual(st, 200)
        # ativo primeiro mesmo sendo mais antigo
        st, data = self.api("GET", "/runs?limit=10")
        self.assertEqual(st, 200)
        self.assertEqual([r["id"] for r in data["runs"]], [rid1, rid2])
        st, data = self.api("GET", "/runs?limit=10&active=1")
        self.assertEqual([r["id"] for r in data["runs"]], [rid1])
        st, data = self.api("GET", "/runs?limit=1")
        self.assertEqual(len(data["runs"]), 1)
        for path in ("/runs?limit=0", "/runs?limit=abc"):
            st, payload = self.api("GET", path)
            self.assertEqual(st, 400, (path, payload))

        # boot: runs marcados como running no disco viram stopped mantendo logs
        self.manager.shutdown()
        runs_path = self.ew_home() / "agents" / "runs.json"
        saved = json.loads(runs_path.read_text(encoding="utf-8"))
        for item in saved["runs"]:
            if item["id"] == rid1:
                item["status"] = "running"
                item["exit_code"] = None
        runs_path.write_text(json.dumps(saved), encoding="utf-8")
        log1 = self.ew_home() / "agents" / "runs" / f"{rid1}.log"
        before_log = log1.read_text(encoding="utf-8")
        self.assertIn("FAKE-BANNER", before_log)

        new_core = Core(github=GitHub(runner=self.fake_gh))
        booted = new_core.services["agents"]
        try:
            restored = booted._snapshot_run(rid1)
            self.assertEqual(restored["status"], "stopped")
            self.assertIsNone(restored["exit_code"])
            self.assertNotIn(rid1, booted._procs)
            self.assertTrue(log1.is_file())
            self.assertEqual(log1.read_text(encoding="utf-8"), before_log)
            persisted = json.loads(runs_path.read_text(encoding="utf-8"))
            by_id = {r["id"]: r for r in persisted["runs"]}
            self.assertEqual(by_id[rid1]["status"], "stopped")
        finally:
            booted.shutdown()


if __name__ == "__main__":
    unittest.main()
