"""Integracao da extensao Agentes nativa com canvas, Issue Viewer e docs.

Testes estaticos: nao sobem servidor nem acessam a rede.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENTS_DIR = ROOT / "modules" / "agents"
AGENTS_UI = AGENTS_DIR / "ui"
VENDOR = AGENTS_UI / "vendor"
VIEWER_UI = ROOT / "modules" / "issue-viewer" / "ui"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def readme_agents_section() -> str:
    text = read(ROOT / "README.md")
    start = text.index("### `agents`")
    rest = text[start + len("### `agents`"):]
    match = re.search(r"\n#{2,3} ", rest)
    return rest[: match.start()] if match else rest


def security_agents_section() -> str:
    text = read(ROOT / "SECURITY.md")
    start = text.index("## Agentes")
    rest = text[start:].split("\n", 1)[1]
    match = re.search(r"\n## ", rest)
    return rest[: match.start()] if match else rest


class AgentsCanvasWidgetTests(unittest.TestCase):
    def test_global_js_registers_canvas_widget(self):
        js = read(AGENTS_UI / "global.js")
        self.assertIn('__easyworkCanvasExt["agents"]', js)
        self.assertIn('label: "Agentes"', js)
        self.assertIn('group: "Agentes"', js)
        self.assertIn('color: "#f2c94c"', js)
        self.assertIn('icon: "select"', js)
        self.assertIn("defaults:", js)
        self.assertIn("normalize", js)
        self.assertIn("build", js)
        self.assertIn("inspector:", js)
        self.assertIn("onRemove:", js)
        self.assertIn("api.onCleanup", js)

    def test_global_js_uses_runs_api_and_run_links(self):
        js = read(AGENTS_UI / "global.js")
        self.assertIn("/runs", js)
        self.assertIn("limit=8", js)
        self.assertIn("/agents?run=", js)
        self.assertIn('href: "/agents"', js)
        self.assertIn("Abrir Agentes", js)
        self.assertIn("Atualizar", js)
        self.assertIn("Tentar de novo", js)
        self.assertIn("Nenhuma execução ainda.", js)
        self.assertIn("visibilitychange", js)
        self.assertIn("POLL_MS = 5000", js)
        # Sem construcao de HTML por string; DOM montado com h().
        self.assertNotRegex(js, r"\.innerHTML\s*=")
        self.assertNotRegex(js, r"\binnerHTML\b")
        self.assertIn('from "/web/ui.js"', js)

    def test_global_js_pointerdown_only_primary_button(self):
        js = read(AGENTS_UI / "global.js")
        match = re.search(
            r'root\.addEventListener\("pointerdown".*?\}\);',
            js,
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        block = match.group(0)
        self.assertIn("e.button !== 0", block)
        self.assertIn("stopPropagation()", block)
        self.assertIn("api.select()", block)

    def test_global_css_exists_and_uses_canvas_tokens(self):
        css_path = AGENTS_UI / "global.css"
        self.assertTrue(css_path.is_file())
        js = read(AGENTS_UI / "global.js")
        self.assertIn("/modules/agents/ui/global.css", js)
        self.assertIn('data-ew-css="agents-widget"', js)
        css = read(css_path)
        self.assertIn(".cv-ext-agents", css)
        self.assertIn("--cv-text", css)
        self.assertIn("var(--text", css)


class AgentsVendorTests(unittest.TestCase):
    def test_xterm_vendor_files_exist(self):
        for name in (
            "xterm.js",
            "xterm.css",
            "xterm-addon-fit.js",
            "LICENSE",
        ):
            with self.subTest(name=name):
                path = VENDOR / name
                self.assertTrue(path.is_file(), path)
                self.assertGreater(path.stat().st_size, 0)


class AgentsAssetPathsTests(unittest.TestCase):
    def test_static_asset_paths_resolve_to_files(self):
        # As URLs referenciadas nos scripts correspondem a arquivos servidos em /modules/<id>/ui/.
        for rel in (
            "modules/agents/ui/global.js",
            "modules/agents/ui/global.css",
            "modules/issue-viewer/ui/viewer.js",
            "modules/issue-viewer/ui/viewer.css",
        ):
            with self.subTest(path=rel):
                self.assertTrue((ROOT / rel).is_file(), rel)

        agent_js = read(AGENTS_UI / "global.js")
        self.assertIn("/modules/agents/ui/global.css", agent_js)
        viewer_js = read(VIEWER_UI / "viewer.js")
        self.assertIn("/modules/issue-viewer/ui/viewer.css", viewer_js)
        self.assertIn('CSS_ID = "issue-viewer-css"', viewer_js)


class AgentsIssueViewerTests(unittest.TestCase):
    def test_viewer_links_issue_to_agents_page(self):
        js = read(VIEWER_UI / "viewer.js")
        self.assertIn("/agents?issue=", js)
        self.assertIn("encodeURIComponent(repo)", js)
        self.assertIn("encodeURIComponent(number)", js)
        self.assertIn('class: "iv-agentes"', js)
        self.assertIn('"data-link": ""', js)
        self.assertIn("Abrir no Agentes", js)
        # O link fica no cabecalho do drawer, antes do botao de fechar.
        top = js[js.index('class: "iv-top"'):js.index("resizeHandle);")]
        self.assertIn("iv-agentes", top)
        self.assertIn("close(false)", top)
        self.assertLess(top.index("iv-agentes"), top.index("closeBtn"))

    def test_viewer_css_styles_agents_link(self):
        css = read(VIEWER_UI / "viewer.css")
        self.assertIn(".iv-agentes", css)
        self.assertIn(".iv-agentes:hover", css)
        self.assertIn(".iv-agentes:focus-visible", css)


class AgentsNativeDocsTests(unittest.TestCase):
    def _assert_native_terms(self, text, label):
        lower = text.lower()
        for needle in (
            "nativo",
            "pty",
            "xterm",
            "opencode",
            "cursor-agent",
            "claude",
            "issues",
            "issue homes",
            "~/.easywork/agents",
        ):
            with self.subTest(section=label, needle=needle):
                self.assertIn(needle, lower)

    def test_readme_and_security_mention_native_agents(self):
        readme_section = readme_agents_section()
        self._assert_native_terms(readme_section, "README")
        for needle in ("LOCAL", "HML", "Issue Viewer", "canvas", "docs/AGENTS.md"):
            with self.subTest(section="README", needle=needle):
                self.assertIn(needle, readme_section)

        security_section = security_agents_section()
        self._assert_native_terms(security_section, "SECURITY")
        for needle in ("LOCAL", "HML"):
            with self.subTest(section="SECURITY", needle=needle):
                self.assertIn(needle, security_section)

    def test_agents_guide_covers_native_workflow_and_security(self):
        doc_path = ROOT / "docs" / "AGENTS.md"
        self.assertTrue(doc_path.is_file())
        doc = read(doc_path)
        self._assert_native_terms(doc, "docs/AGENTS.md")
        for needle in (
            "https://github.com/b-boldrin/abc-workflow",
            "workspace",
            "Issue Orchestrator",
            "worktrees",
            "LOCAL",
            "HML",
            "dev.sh",
            "workspace_root",
            "default_agent",
            "Issues",
            "Execucoes",
            "Repositorios",
            "Sessoes",
            "Issue Viewer",
            "canvas",
            "sessoes PTY",
            "logs",
            "somente leitura",
            "merge",
            "pywinpty",
            "encerradas",
            "orquestracao",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, doc)


class AgentsNoExternalOrchestratorTests(unittest.TestCase):
    def _forbidden_pattern(self):
        # Montado em runtime para que este proprio teste nao contenha o termo.
        term = "or" + "ca"
        return re.compile(rf"(?<![a-z]){term}(?![a-z])|/{term}", re.IGNORECASE)

    def _assert_clean(self, label, text, pattern):
        matches = pattern.findall(text)
        self.assertEqual(matches, [], f"referencia proibida em {label}")

    def test_no_external_orchestrator_references_in_extension_and_docs(self):
        pattern = self._forbidden_pattern()

        for path in sorted(AGENTS_DIR.rglob("*")):
            if not path.is_file():
                continue
            parts = set(path.parts)
            if "__pycache__" in parts or path.suffix in {".pyc", ".pyo", ".png", ".jpg", ".gif"}:
                continue
            try:
                raw = path.read_bytes()
                if b"\x00" in raw:
                    continue
                text = raw.decode("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            rel = path.relative_to(ROOT)
            with self.subTest(path=str(rel)):
                self._assert_clean(str(rel), text, pattern)

        docs = read(ROOT / "docs" / "AGENTS.md")
        with self.subTest(path="docs/AGENTS.md"):
            self._assert_clean("docs/AGENTS.md", docs, pattern)

        with self.subTest(path="README.md#agents"):
            self._assert_clean("README.md (agents)", readme_agents_section(), pattern)

        with self.subTest(path="SECURITY.md#Agentes"):
            self._assert_clean("SECURITY.md (Agentes)", security_agents_section(), pattern)

        test_source = Path(__file__).read_text(encoding="utf-8")
        with self.subTest(path="tests/test_agents_integration.py"):
            self._assert_clean("tests/test_agents_integration.py", test_source, pattern)


if __name__ == "__main__":
    unittest.main()
