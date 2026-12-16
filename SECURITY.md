# Seguranca

O EasyWork e um app **local** (`127.0.0.1`). Nao foi feito para ficar exposto na internet.

## Credenciais

- O EasyWork **nao armazena token** do GitHub. Tudo passa pelo `gh auth` da sua maquina.
- Nao commite `~/.easywork/state.json` (config de modulos, org, project). Esta no `.gitignore` se voce copiar o state para dentro do repo por engano.

## Nucleo vs modulos

- O **nucleo** limita leitura no GitHub (REST so GET; GraphQL so `query`) e a unica escrita oficial e review **pendente** via `ghwrite.py`, com confirmacao na UI.
- **Modulos** sao Python e JavaScript arbitrarios carregados do disco. Eles rodam com os privilegios do seu usuario. Um modulo malicioso pode chamar `subprocess`, ler arquivos ou usar o `gh` diretamente.
- Instale so modulos em que voce confia. Modulos de terceiros devem ser lidos antes de ligar.

## Agente de revisao (`pr-review` / `draft`)

- O `claude` roda com `--permission-mode dontAsk` e ferramentas limitadas a leitura (ver README).
- O modulo `pending` so cria review pendente apos confirmacao; nao aprova nem publica sozinho.

## Reportar vulnerabilidade

Abra um issue privado ou envie um e-mail ao mantenedor do fork. Descreva passos para reproduzir e impacto. Evite detalhes de exploit publico antes de um fix, se preferir coordenacao privada.

## Agentes (`agents`)

A extensao **Agentes** executa CLIs locais de agentes (`opencode`, `cursor-agent`, `claude` etc.) via PTY nativo e terminal xterm embutido, com os privilegios do seu usuario, para trabalhar em issues do fluxo ABC. Os prompts e o contexto da issue sao enviados ao agente escolhido; issue homes ficam em `<abc>/issues` e os logs (bruto e em texto) em `~/.easywork/agents`. Os repositorios base (LOCAL/HML) nao sao editados pela extensao (o agente atua no espaco de trabalho da execucao) e a extensao nao mergeia PRs. As sessoes PTY sao encerradas ao fechar o app; a extensao nao sandboxa os processos nem as acoes do agente.

## Scripts (`terminals`)

A extensao **Scripts** (id `terminals`) executa fluxos de comandos locais arbitrarios (`bash -lc`) com os privilegios do seu usuario. Cada fluxo e uma sequencia de passos; varios fluxos podem rodar ao mesmo tempo e os logs ficam em `~/.easywork/terminals/flows/`. Ela e desligada por padrao e so deve ser ativada com fluxos que voce mesmo escreveu ou revisou. O app continua em `127.0.0.1`, com CSRF nas acoes de escrita, mas nao sandboxa os processos.
