# Agentes (`agents`)

A extensao **Agentes** e a aba `/agents` do EasyWork para gerenciar issues e
agentes locais (`opencode`, `cursor-agent` e `claude`) por um terminal
integrado, seguindo o fluxo de trabalho do
[abc-workflow](https://github.com/b-boldrin/abc-workflow).

O papel de orquestracao e de sessoes e implementado **nativamente pelo
EasyWork**: ele abre sessoes PTY persistentes, renderiza o terminal com xterm
no proprio app, grava logs em disco e oferece controle direto de foco e
entrada. Nao e necessario instalar nem configurar nenhum app externo de
orquestracao — tudo roda dentro do EasyWork com os CLIs locais que voce ja
usa.

Ela nasce **desligada**. Ligue em **Extensoes → Agentes** (e, se quiser o
atalho no drawer de issues, tambem o **Issue Viewer**) e reinicie o EasyWork
se a aba nao aparecer na barra lateral (grupo **Agentes**, rota `/agents`).

## Integracao com o workflow ABC

O fluxo do ABC usa um workspace local (normalmente chamado `abc`) com uma
pasta de **issue homes** em `<abc>/issues` (uma pasta por issue, com contexto e
arquivos de trabalho). O **Issue Orchestrator** e o prompt/papel que coordena as
tarefas da issue e os repositorios envolvidos; cada issue home recebe o agente
local na sua pasta `issues/<n>`, onde o agente pode criar worktrees e trabalhar
sem tocar nos repositorios base.

Dentro do workspace convivem os repositorios **LOCAL** e **HML** (por exemplo,
pastas de desenvolvimento local e de homologacao). O `dev.sh` de cada
repositorio sobe o ambiente local. Os logs de execucao ficam fora dos
repositorios, em `~/.easywork/agents`. Os repositorios base sao usados apenas
para leitura pela extensao: o agente atua no espaco de trabalho/worktree
proprio da execucao (a issue home).

O EasyWork detecta automaticamente o workspace `abc` (e os repositorios LOCAL
e HML dentro dele) quando `workspace_root` esta vazio; o caminho tambem pode
ser informado na configuracao.

## Como usar

1. Ligue as extensoes **Agentes** e **Issue Viewer** (em **Extensoes**).
2. Abra a aba **Agentes** (`/agents`). O workspace `abc` e detectado
   automaticamente; se necessario, ajuste o caminho em **Configurar**.
3. Navegue pelas abas:

- **Issues** — lista as issues da org/repo configurados, com filtros de
  busca/estado e o botao para abrir o **Issue Viewer**. O botao **Rodar agente**
  pede um objetivo e inicia o CLI do agente escolhido na pasta `issues/<n>` da
  issue home com o prompt do Issue Orchestrator; na Fase 1 a interface pausa e
  aguarda confirmacao antes de prosseguir. Aceita
  `?issue=<repo>&number=<n>` para abrir direto numa issue.
- **Execucoes** — acompanhamento das execucoes (status, agente, issue, tempo)
  com **terminal ao vivo** renderizado por xterm, envio de **mensagem rapida**
  para a sessao, botao **parar**, **copiar log** e alternancia para o **log em
  texto**. Aceita `?run=<id>` para abrir direto uma execucao.
- **Repositorios** — **scan** do disco local para LOCAL/HML, leitura de
  `.env`/`_localVars` e cadastro/remocao de repositorios custom. A deteccao so
  le o disco local.
- **Sessoes** — visao compacta das **sessoes nativas** ativas e recentes (PTY
  do EasyWork), com o estado de cada uma e acao para **abrir o terminal**.

### Deep links

- `/agents` — abre a aba Agentes.
- `/agents?issue=<repo>&number=<n>` — abre a issue no contexto da extensao;
  usado pelo botao **Agentes** do Issue Viewer.
- `/agents?run=<id>` — abre uma execucao especifica em **Execucoes**; usado
  pelas linhas do widget do canvas.

## Configuracao

Em **Extensoes → Agentes → Configurar**:

| Campo | Para que serve |
|---|---|
| `workspace_root` | caminho do workspace `abc` no disco; vazio = detectar automaticamente |
| `org` | organizacao padrao do GitHub para listar issues |
| `repo` | repositorio padrao `owner/repo` |
| `default_agent` | agente local usado por padrao: `opencode`, `cursor-agent` ou `claude` (vazio = automatico) |

Os agentes sao **detectados** no PATH (`opencode`, `cursor-agent`, `claude`).
Cada um roda com o comando adequado: o `opencode` recebe `--prompt`; o
`cursor-agent` e o `claude` recebem o prompt como argumento/entrada conforme o
CLI. A sessao e uma **PTY persistente**: o processo continua ativo enquanto a
execucao roda, o terminal pode ser reatachado e a entrada/saida e gravada nos
logs.

## Dados, logs e estado

- Configuracao e estado local ficam em `~/.easywork/state.json` (como nas
  demais extensoes).
- Sessoes, logs brutos e o log em texto das execucoes ficam em
  `~/.easywork/agents`; a fila geral de runs do nucleo continua em
  `~/.easywork/runs/`.
- Issue homes ficam no workspace, em `<abc>/issues`.
- Prompts e contexto da issue sao enviados ao CLI do agente escolhido.
- O estado das sessoes (ativa/encerrada, status da execucao) e mantido pelo
  proprio EasyWork e pode ser consultado na aba **Sessoes** e via API.

A API da extensao fica em `/api/m/agents`, com `GET /runs` (lista de execucoes;
`?limit=8&active=1` filtra/limita) usada tambem pelo widget do canvas.

## Integracoes

### Issue Viewer

Com o **issue-viewer** ligado, o drawer de qualquer issue mostra o botao
**Agentes** no topo. Ele abre `/agents?issue=<repo>&number=<n>` na rota SPA e
fecha o drawer, levando direto ao contexto daquela issue.

### Widget no canvas

Com a extensao ligada, o canvas registra o bloco **Agentes** (`kind: "agents"`)
em `window.__easyworkCanvasExt`. O widget:

- busca `GET /api/m/agents/runs?limit=8` e mostra execucoes ativas primeiro,
  depois as recentes;
- mostra pill de status (rodando, concluído, erro, parado), issue `repo#n`,
  agente e tempo desde a ultima atualizacao;
- cada linha abre `/agents?run=<id>` e o cabecalho abre `/agents`;
- atualiza sozinho a cada 5s, pausando quando a aba fica oculta ou o bloco
  sai do DOM;
- tem os estados carregando, vazio ("Nenhuma execução ainda.") e erro com
  **Tentar de novo**.

O visual usa os tokens `--cv-*` do canvas com fallback para o tema, entao
acompanha claro/escuro.

### Dashboard

O widget e o atalho para `/agents` convivem com o dashboard do EasyWork; as
execucoes recentes tambem aparecem na fila geral de runs do nucleo.

## Seguranca e limitacoes

- A extensao **executa CLIs locais** (`opencode`, `cursor-agent`, `claude`
  etc.) com os privilegios do seu usuario. Nao ha sandbox: confie nos CLIs e
  nos prompts que voce rodar.
- Nao e necessario instalar/configurar app externo de orquestracao; as sessoes
  PTY, o terminal xterm e os logs sao nativos do EasyWork.
- Os **repositorios base sao somente leitura** para a extensao: o agente atua
  no worktree/issue home da execucao.
- A extensao **nao faz merge de PRs** nem publica mudancas no GitHub por conta
  propria; revisao, commit, push e merge continuam sendo acoes suas (ou do
  agente, dentro do fluxo que voce configurar).
- Os logs ficam locais em `~/.easywork/agents` e podem conter trechos de
  codigo, prompts e saida dos comandos — trate-os como dados sensiveis. Cada
  execucao mantem o log bruto do terminal e uma versao em texto.
- No **Windows** o terminal usa `pywinpty` quando disponivel e cai para um
  pipe/PTY alternativo quando nao esta presente, com as mesmas limitacoes de
  interatividade.
- As sessoes sao encerradas ao fechar o EasyWork ou sair da execucao; a
  extensao limpa os processos filhos ao desligar.
