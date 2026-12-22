# kiro-swap (`kswap`)

Troca de conta do **kiro-cli** pela linha de comando, no estilo do [`cswap`](https://github.com/realiti4/claude-swap) (claude-swap) para o Claude Code.

Você registra várias contas uma vez. Depois, `kswap switch` troca o login ativo do kiro-cli, sem abrir o kiro-cli e sem navegador, para que outra ferramenta (Claude Code, Claude Desktop, um script, uma IDE) passe a gastar os créditos da outra conta.

> Estado: **v0.1 em desenvolvimento**. Cobre o kiro-cli com contas de **IAM Identity Center (SSO)**. Ainda não cobre o Kiro IDE (previsto para a v2) nem o Kiro Crew (v3). Veja [O que ainda não existe](#o-que-ainda-não-existe).

## Como funciona

O kiro-cli guarda o login em um SQLite (`~/.local/share/kiro-cli/data.sqlite3`). O `kswap` guarda uma cópia das linhas de login de cada conta e, ao trocar, **troca só essas linhas**, dentro de uma transação, e confere a leitura de volta antes de confirmar. Nada de shim, variável `KIRO_API_KEY` nem symlink do banco.

- O login vivo é salvo de volta no slot da conta dona **antes** de ser trocado (o kiro-cli renova o token sozinho; sem isso você perderia o token novo). A dona só é gravada se foi provada (impressão digital do `client_id` ou e-mail + start URL) e se o token não é mais velho que o do slot.
- Sem dona provada, nada muda (`unmanaged-account`). Com `--force`, o login vivo é guardado em `unclaimed` em vez de se perder.
- Uma cópia do banco inteiro é feita antes de cada troca (ver [Segurança](#segurança)).

## Instalação

Requer Python 3.12+ e [uv](https://docs.astral.sh/uv/).

```bash
uv tool install git+https://github.com/lacerdaguilherme/kiro-swap
kswap --version
```

Os comandos `kswap` e `kiro-swap` são equivalentes. Para atualizar: `kswap upgrade`.

## Uso rápido

```bash
kiro-cli login                # faça o login normal da conta 1
kswap add --alias trabalho    # registra o login vivo como conta 1

kswap login --identity-provider https://d-xxxxxxxxxx.awsapps.com/start --region us-east-1 --alias pessoal
                              # loga a conta 2 em um perfil temporário, SEM mexer no login vivo

kswap list                    # contas, créditos e qual está ativa
kswap switch pessoal          # troca por alias, número ou e-mail
kswap switch                  # rotaciona para a próxima conta
kswap switch --strategy best  # escolhe pela maior reserva de crédito (veja Limitações)
kswap status                  # login vivo, conta dona, versão do kiro-cli
```

Para agentes: `list --json`, `status --json` e `switch --json` devolvem objetos com `schemaVersion: 1`. Erros com `--json` saem como `{"schemaVersion":1,"error":{"type":"...","message":"..."}}`.

## Comandos

| Comando | O que faz |
|---|---|
| `list` (`ls`) | Contas, créditos e a ativa. `--refresh` lê o crédito agora; `--usable-first` reordena |
| `status` | O login vivo, a conta dona e dados do kiro-cli |
| `switch [CONTA]` | Troca o login. Sem conta: rotaciona, ou usa `--strategy best\|next-available` |
| `add` | Salva o login vivo como conta (repetir atualiza e preserva alias, prioridade etc.) |
| `login [CONTA]` | Faz o login em perfil temporário e grava o slot, sem tocar no login vivo |
| `remove` (`rm`) | Apaga a conta e o login guardado (`--yes`; a conta logada pede `--force-active`) |
| `disable` / `enable` | Tira ou devolve a conta da rotação (continua válida como alvo explícito) |
| `alias`, `priority` | Alias (minúsculo, não numérico) e prioridade 0–1000 |
| `swap A B`, `move CONTA N` | Troca os números (uma escrita atômica de `sequence.json`) |
| `config` | `list`, `get`, `set`, `unset`, `path` do `settings.json` |
| `export` / `import` | Move contas entre máquinas. `export -` exige `--print-secrets` |
| `unclaimed` | Logins que nenhuma conta possuía quando foram substituídos (`--purge ID`) |
| `purge` | Apaga tudo que o kswap guarda (o login do kiro-cli não é tocado) |
| `upgrade` | Atualiza com o `uv tool` ou `pipx` que instalou |

`CONTA` é número, alias ou e-mail. As grafias do cswap (`--switch`, `--list`, `--add-account`, `--remove-account`...) também funcionam. Códigos de saída: `0` sucesso (inclui no-op com `reason`), `1` erro, `2` uso inválido, `130` Ctrl-C.

Todo no-op sai com código 0, `switched: false` e um `reason`: `already-active`, `only-one-account`, `no-valid-target`, `candidates-exhausted`, `unmanaged-account`.

## Segurança

- Os logins ficam em **texto puro** em `~/.local/share/kiro-swap/credentials/` (arquivos 0600, diretórios 0700), como o próprio kiro-cli faz com o banco dele. Não há cifra na v0.1.
- **Os backups guardam o banco inteiro do kiro-cli**, não só o login: tokens, inclusive de contas que você já removeu, e o histórico de conversas. Ficam em `backups/` (0600), no mínimo as 5 últimas. `kswap purge` apaga tudo. Trate essa pasta como credencial.
- O kswap nunca imprime token, refresh token nem segredo de cliente, nem em `--debug`. O `export -` só escreve credenciais no terminal com `--print-secrets`.
- Se o `data.sqlite3` do kiro-cli for um **symlink**, o kswap lê, mas recusa escrever e mostra o comando exato para transformá-lo em arquivo real.
- Se o kiro-cli estiver aberto durante a troca, o kswap avisa com os PIDs (`--require-idle` recusa). Se um kiro-cli em execução passa a usar a conta nova **não foi medido**.
- Roda como root só dentro de container.

## Limitações conhecidas

Coisas que dependem de medir o kiro-cli real e **não** foram afirmadas:

- **Crédito:** o primeiro número de `/usage` (`10000 / 10000`) é o **usado**. Confirmado com 3 contas reais (kiro-cli 3.13.0) e pela tela de uso do próprio Kiro (`10,000 used / 10,000 covered in plan`). `list --json` publica `used`, `limit`, `percent`, `remaining` e `exhausted`.
- **Sinal de esgotamento (medido):** `kiro-cli chat --no-interactive` numa conta esgotada sai com **código 1** e escreve em stderr `Error: You've reached your monthly usage limit. Please return next month to continue building. ... (code -32000): {"errorType":"UsageLimitReachedError", ...}`. Conta com crédito sai com código 0. A troca automática ao esgotar (`kswap auto`) fica para a fase 2.
- O crédito de uma conta **inativa** só se atualiza quando ela é a ativa (`list --refresh`); as outras aparecem como `stale` com a idade da última leitura.
- Se o refresh token do kiro-cli é de uso único e se o `kiro-cli acp` aberto relê o token depois da troca.
- Uma queda de energia entre gravar o slot e salvar `sequence.json`, quando a impressão digital muda, deixa os dois em desacordo (nada se perde); o erro diz o reparo (`kswap add` ou `kswap login N`).
- Testado com contas IAM Identity Center. Logins Google/GitHub/external-idp (sem impressão digital) têm prova de dono mais fraca.

## O que ainda não existe

Fase 2: `auto`, `threshold`, `run`, `map`/`unmap`. Fase 3: `tui`, `watch`. v2: Kiro IDE. v3: Kiro Crew. Esses comandos hoje terminam com erro de uso claro (código 2).

## Desenvolvimento

```bash
uvx --python 3.12 --with pytest-cov pytest --cov=src/kiro_swap -q
```

Os testes usam HOME, SQLite e um kiro-cli **falsos** em diretórios temporários; nunca tocam o seu login real. O desenho está em `.context/docs/02-elaboration/cp-analysis-design.md`.

## Licença

MIT. Inspirado em [realiti4/claude-swap](https://github.com/realiti4/claude-swap), [Jahir575/kiro-swap](https://github.com/Jahir575/kiro-swap) e [jjshoe/kiro-account-switcher](https://github.com/jjshoe/kiro-account-switcher) (no estudo de como o kiro-cli guarda o login; nenhum código foi copiado).
