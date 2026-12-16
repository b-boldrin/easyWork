# EasyWork

Cockpit local e modular para desenvolvimento com GitHub: board de Projects, fila de PRs para revisar e agente de leitura que monta rascunho de review — sem guardar credencial e sem publicar nada sem confirmacao.

- Servidor Python (stdlib), UI em JS puro, sem build.
- Modulos e submodulos ligam/desligam na interface.
- Tema escuro por padrao.

```bash
./easywork                  # http://127.0.0.1:8787
PYTHONPATH=server python3 -m unittest discover -s tests
```

Licenca [MIT](LICENSE).  
**Contribuir:** [CONTRIBUTING.md](CONTRIBUTING.md) · **Como o sistema deve ser / nada privado no codigo:** [docs/PRINCIPIOS.md](docs/PRINCIPIOS.md) · **Criar extensao:** [docs/MODULES.md](docs/MODULES.md)

## Requisitos

| Ferramenta | Para que |
|---|---|
| Python 3.10+ | servidor e testes |
| [GitHub CLI](https://cli.github.com/) | GitHub via `gh auth` (sem token no app) |
| `claude` (opcional) | submodulo **Revisar** do `pr-review` |
| Provedor de IA compativel com OpenAI (opcional) | revisar sem `claude`, via API ([AI-PROVIDERS.md](docs/AI-PROVIDERS.md)) |

```bash
gh auth login
gh auth refresh -h github.com -s read:project   # modulos de GitHub Projects
```

A tela **Conexoes** mostra escopos faltando e o comando para corrigir.

## Primeira execucao

1. `./easywork`
2. **Conexoes** — confirme `gh` logado.
3. **Board** — escolha organizacao (lista do `gh`) e Project.
4. **Pedidos de review** — ajuste janela de dias em **Configurar** ou no seletor do topo.

Estado local (org, project, modulos ligados): `~/.easywork/state.json` — **nao versionar**.

## Aplicativo desktop

Da para usar sem navegador e sem Python instalado, com um executavel portatil
que sobe o mesmo servidor local e abre a mesma interface numa janela nativa.

- Baixe `EasyWork-windows-x64.zip` ou `EasyWork-linux-x64.zip` no **Release**
  mais recente (criado automaticamente a cada push na `main` como `v0.1.x`),
  descompacte e execute `EasyWork`.
- Para gerar localmente: `pip install -r requirements-desktop.txt` e
  `python -m PyInstaller easywork.spec --noconfirm`.
- Detalhes, fallback para navegador e troubleshooting:
  [docs/DESKTOP.md](docs/DESKTOP.md).

## Onde fica o que

| O que | Onde |
|---|---|
| Login GitHub | `gh` (keyring) — o EasyWork nao le nem grava token |
| Estado | `~/.easywork/state.json` |
| Execucoes do agente | `~/.easywork/runs/` |
| Codigo | este repositorio |

Variaveis: `EASYWORK_PORT`, `EASYWORK_HOME`, `EASYWORK_REPOS`, `EASYWORK_SKILLS`, `EASYWORK_CLAUDE` — ver [CONTRIBUTING.md](CONTRIBUTING.md).

## Modulos incluidos

### `github-projects`

Views do GitHub Project (tabela ou quadro), filtros por status e responsavel, paginacao.

Config: organizacao + numero do Project. Sem padrao no codigo — cada instalacao escolhe a sua.

Extensoes de recurso ligadas ao board:

| Extensao | Funcao |
|---|---|
| `perfectview` | pacote com Board Cache, E4EbyE, Board Sort, Card View, BestOrder (ordem configuravel) e 4Speed (Ctrl+K) |
| `issue-viewer` | painel lateral com detalhe, PRs, branches e historico da issue |
| `pegasus-cursor` | cursor do site inteiro com cor e Rainbow Mode |
| `enchance-animations` | movimento sutil em modais, drawer, botoes e entradas ocasionais (respeita reduced motion) |
| `my-grid` | edicao da ordem da navbar esquerda com arrastar-e-soltar e salvar |
| `terminals` | **Scripts**: monta fluxos de comandos em sequencia, roda varios ao mesmo tempo, acompanha os logs lado a lado e lista os fluxos no canvas |
| `orquestrator` | terminal interativo no canvas: shell completo com prompt, `cd`, variaveis de ambiente e programas |

Cada recurso do `perfectview` e um submodulo independente na aba **Extensoes**.

### `temas`

Aba **Temas** para escolher e personalizar o tema da aplicacao, com variantes Discord,
Meia-noite e cor de acento. A escolha fica salva em `~/.easywork/themes.json`.
Com a extensao ligada, o rodape troca o menu **Integracoes** e o botao **Alternar tema**
por atalhos de icones (Extensoes, Conexoes e Temas); sem ela, o rodape volta ao menu
e ao botao originais, com o tema claro/escuro salvo em `easywork.theme`.
Ver [docs/TEMAS.md](docs/TEMAS.md).


### `ai-providers`

Servico compartilhado de IA compativel com OpenAI (OpenAI, DeepSeek, OpenRouter, Groq ou URL
propria). Sem aba no menu: configure em **Extensoes → Provedores de IA → Configurar**. A chave
fica local em `~/.easywork/state.json` (0600) ou em `EASYWORK_AI_KEY`, que tem precedencia.
Detalhes e trade-off: [docs/AI-PROVIDERS.md](docs/AI-PROVIDERS.md).

### `pr-review`

| Submodulo | Padrao | Funcao |
|---|---|---|
| `queue` | ligado | PRs que pedem sua review (janela de dias configuravel) |
| `draft` | ligado | Roda skill no `claude` ou em provedor externo, relatorio + RCs como rascunho |
| `pending` | desligado | Cria review **pendente** no GitHub apos confirmacao |

O agente usa `--permission-mode dontAsk` com allowlist de leitura. No modo externo nao ha
ferramentas: o prompt leva a skill e o diff. Review publicado/aprovado continua no GitHub
("Finish your review").

### `my-prs`

Aba **Meus PRs** (grupo Revisoes): seus pull requests separados em abertos, drafts, mergeados
e fechados. Backend `GET /prs`, somente leitura.

### `daily`

Aba **Daily** (grupo Dia a dia): escreve a daily em secoes (ontem, hoje, impedimento), adiciona
linhas e copia tudo; `@` referencia issues (ex.: `@Issue 2039`). As dailies ficam salvas por dia
em `~/.easywork/daily/<YYYY-MM-DD>.json`, com navegacao entre datas e historico; o localStorage
funciona como cache. Backend `GET/PUT /day`, `GET /days` e `GET /search`; org/repo opcionais na config.

### `agents`

Aba **Agentes** (grupo Agentes): gerenciamento **nativo** de issues do fluxo
[ABC](https://github.com/b-boldrin/abc-workflow) e de agentes locais
(`opencode`, `cursor-agent`, `claude`) via sessoes PTY, terminal xterm
embutido e logs persistentes. Abas **Issues**, **Execucoes**, **Repositorios**
e **Sessoes**; integra o **Issue Viewer** (botao **Agentes** no drawer da
issue) e oferece um **widget no canvas** com as execucoes recentes atualizado a
cada 5s. Config: `workspace_root`, `org`, `repo` e `default_agent`; workspace ABC com
repositorios LOCAL/HML; issue homes em `<abc>/issues`; logs em
`~/.easywork/agents`. Roda CLIs locais com os
privilegios do usuario, nao edita os repositorios base e nao faz merge de PRs.
Guia completo: [docs/AGENTS.md](docs/AGENTS.md).

## Estrutura

```
easywork                  launcher
server/easywork/          nucleo (HTTP, registry, gh, agente, ghwrite)
web/                      SPA (router, tema, ui.js)
modules/<id>/             modulos (manifest, backend.py, ui/)
docs/                     guia de modulos + template
tests/                    unittest (FakeGh, fake_claude)
```

## Criar ou alterar um modulo

Guia completo: [docs/MODULES.md](docs/MODULES.md). Template: [docs/module-template/](docs/module-template/).

Resumo:

1. `modules/<id>/manifest.json` — `config`, `submodules`, `github_scopes`.
2. `backend.py` — `register(ctx) -> [Route(...)]`.
3. `ui/main.js` — `export async function mount(el, ctx)`.
4. Reinicie `./easywork`; ative em **Modulos**.

Modulos sao codigo de confianca (Python/JS locais). Leia [SECURITY.md](SECURITY.md).

## Seguranca (nucleo)

- Bind `127.0.0.1`; checagem de `Host`; CSP `script-src 'self'`.
- REST somente GET; GraphQL somente `query`.
- Escritas oficiais: review pendente em `ghwrite.py`, com modal de confirmacao.
- UI sem `innerHTML` para conteudo do GitHub.

## Publicar no GitHub

Este diretorio e um projeto standalone. Sugestao:

```bash
cd easywork
git init
git add .
git commit -m "Initial release"
gh repo create easywork --public --source=. --remote=origin
git push -u origin main
```

Use um repositorio **novo** so com esta pasta (nao misture com outros projetos no mesmo repo).

## Roadmap (aberto)

- Modulos extras (deploy, status de time, etc.)
- Pasta `~/.easywork/modules` para extensoes sem conflito de merge
- Submit de review pelo app (hoje de proposito so no GitHub)