# kiro-swap (`kswap`)

[English](README.md) · **Português**

Alterne entre suas contas **pessoal e corporativa** do [kiro-cli](https://kiro.dev/cli/) pela linha de comando, com um comando e sem navegador.

O `kswap` guarda os logins de várias contas do kiro-cli e troca a ativa quando você pedir. Outras ferramentas (Claude Code, Claude Desktop, scripts, uma IDE) continuam usando o `kiro-cli` já logado; quando os créditos de uma conta acabam, você roda `kswap switch` e a próxima chamada gasta os créditos de outra conta.

É inspirado no [**cswap**](https://github.com/realiti4/claude-swap) (claude-swap), o alternador de contas do Claude Code: o `kswap` segue os nomes de comandos e as flags dele, aplicados ao kiro-cli. Também aproveita o que o [Jahir575/kiro-swap](https://github.com/Jahir575/kiro-swap) e o [jjshoe/kiro-account-switcher](https://github.com/jjshoe/kiro-account-switcher) descobriram sobre onde o kiro-cli guarda o login. Nenhum código foi copiado deles.

> **Estado: alfa (0.1.0.dev0).** A fase 1 está pronta e foi testada com contas reais de AWS IAM Identity Center, no Linux. Veja as [Limitações](#limitações) e a [lista de tarefas](https://github.com/lacerdaguilherme/kiro-swap/wiki/To-do).

## Como funciona

O kiro-cli guarda o login em um arquivo SQLite (`~/.local/share/kiro-cli/data.sqlite3`). O `kswap` salva uma cópia das linhas de conta de cada login e, ao trocar, substitui **só essas linhas**, dentro de uma transação, e relê antes de confirmar. O login vivo é gravado de volta no slot dele antes (o kiro-cli renova o token sozinho; sem isso você perderia o token novo). Se o login vivo não pertence a nenhuma conta salva, ele vai para `kswap unclaimed` em vez de ser sobrescrito em silêncio. Não há shim, nem `KIRO_API_KEY`, nem banco com symlink.

## Requisitos

- Linux, Python 3.12 ou mais novo e [uv](https://docs.astral.sh/uv/) (ou pipx).
- kiro-cli instalado e no `PATH` (testado com a 3.13.0).
- Veja [Plataformas](#plataformas) para macOS e Windows.

## Instalação

```bash
uv tool install git+https://github.com/lacerdaguilherme/kiro-swap
kswap --version
```

`kswap` e `kiro-swap` são o mesmo comando. Com pipx: `pipx install git+https://github.com/lacerdaguilherme/kiro-swap`. Para atualizar: `kswap upgrade`.

## Primeiros passos

1. **Registre a conta em que você está logado.** Faça o login normal e salve:

   ```bash
   kiro-cli login
   kswap add --alias trabalho
   ```

2. **Adicione as outras contas** sem mexer no login vivo. O `kswap login` roda o kiro-cli em um perfil temporário e salva o resultado:

   ```bash
   kswap login --identity-provider https://SUA-ORG.awsapps.com/start --region us-east-2 --alias pessoal
   ```

   > O navegador reaproveita a sessão da AWS que já está aberta e pode logar de novo no mesmo usuário. Acrescente `--use-device-flow`, abra a URL que o kiro-cli mostrar em uma **janela anônima ou outro perfil do navegador** e entre com o outro usuário. Faça um login por vez.

3. **Liste e troque:**

   ```bash
   kswap list                     # contas, créditos e qual está ativa
   kswap switch pessoal           # por alias, número ou e-mail
   kswap switch                   # rotaciona para a próxima conta
   kswap switch --strategy best   # a conta com mais créditos sobrando
   kswap status                   # o login vivo, a conta dele e dados do kiro-cli
   ```

   O crédito de uma conta que não está ativa aparece como `stale` (a última leitura). Ele atualiza enquanto a conta está ativa (`kswap list --refresh`).

## Formas de usar

**À mão.** `kswap list`, `kswap switch N`. Renomeie um alias quando quiser com `kswap alias N novo-nome`.

**Em scripts e agentes.** Acrescente `--json` em `list`, `status` e `switch`. A saída tem `schemaVersion: 1`; os erros são `{"schemaVersion":1,"error":{"type":"...","message":"..."}}`. Códigos de saída: `0` ok (inclui no-op, com `switched:false` e um `reason`), `1` erro, `2` uso inválido, `130` Ctrl-C.

**Quando o crédito acaba.** No kiro-cli 3.13.0, `kiro-cli chat --no-interactive` numa conta esgotada sai com código `1` e escreve `You've reached your monthly usage limit ... UsageLimitReachedError`. Hoje você reage a isso por conta própria; `kswap run` e `kswap auto` (fase 2) vão fazer isso por você.

```bash
# troca para a conta com mais créditos sobrando e chame o kiro-cli de novo
kswap switch --strategy best --json
```

**Levar contas para outra máquina.** `kswap export arquivo.json` e `kswap import arquivo.json` (credenciais em texto puro, modo 0600; `export -` exige `--print-secrets`).

### Comandos

| Comando | O que faz |
|---|---|
| `list` (`ls`) | Contas, créditos e a ativa. `--refresh` lê o crédito agora; `--usable-first` reordena |
| `status` | Login vivo, conta dona e dados do kiro-cli |
| `switch [CONTA]` | Troca o login. Sem conta: rotaciona, ou `--strategy best\|next-available`. `--require-idle` recusa com o kiro-cli aberto; `--force` pula a gravação de volta do login vivo |
| `add` | Salva o login vivo como conta (repetir atualiza, preservando alias e prioridade) |
| `login [CONTA]` | Loga pelo kiro-cli sem tocar no login vivo (`--identity-provider`, `--region`, `--license`, `--social`, `--use-device-flow`, `--alias`) |
| `remove` (`rm`) | Apaga a conta e o login guardado (`--yes`; a ativa pede `--force-active`) |
| `disable` / `enable` | Tira ou devolve a conta da rotação |
| `alias`, `priority` | Alias (minúsculo, não numérico) e prioridade 0-1000 |
| `swap A B`, `move CONTA N` | Renumera as contas |
| `config` | `list`, `get`, `set`, `unset`, `path` para `usage.cacheSeconds`, `strategy.default`, `backups.keep` |
| `export` / `import` | Leva contas entre máquinas |
| `unclaimed` | Logins que nenhuma conta possuía quando foram substituídos (`--purge ID`) |
| `purge` | Apaga tudo que o kswap guarda (o login do kiro-cli fica) |
| `upgrade` | Atualiza com a ferramenta que instalou |

`CONTA` é número, alias ou e-mail. As grafias do cswap `--list`, `--status`, `--switch`, `--switch-to N`, `--add-account`, `--login` e `--remove-account N` também funcionam.

O kswap guarda seus dados em `~/.local/share/kiro-swap/` (mude com `KSWAP_HOME`): `sequence.json`, `credentials/`, `backups/`, `cache/`.

## Plataformas

| Plataforma | Estado |
|---|---|
| **Linux** | Suportado. Desenvolvido e testado no Ubuntu, com Python 3.12 e kiro-cli 3.13.0. |
| **macOS** | **Não testado.** O kswap supõe que o kiro-cli guarda os dados em `~/.local/share/kiro-cli`; não foi verificado se isso vale no macOS. Ele também lê `/proc` para achar um kiro-cli em execução, e o macOS não tem, então esse aviso não funcionaria. |
| **Windows** | **Não roda.** O código importa `fcntl` e usa `os.geteuid`, `signal.SIGHUP`, `O_NOFOLLOW` e `/proc`, que só existem em Unix. Um port está na [lista de tarefas](https://github.com/lacerdaguilherme/kiro-swap/wiki/To-do). |
| **WSL** | Roda como Linux, mas só enxerga um kiro-cli instalado **dentro** do WSL, não um instalado no Windows. Não testado. |

## Desenvolvimento

```bash
git clone https://github.com/lacerdaguilherme/kiro-swap
cd kiro-swap

uv run --python 3.12 --with pytest --with pytest-cov pytest --cov=src/kiro_swap -q   # roda os testes
uv run --python 3.12 kswap --help                                                     # roda a partir do código
uv tool install --editable .                                                          # kswap no PATH, a partir desta pasta
```

Não há dependências em tempo de execução (só a biblioteca padrão do Python). A ferramenta de build é o hatchling. Estrutura: `src/kiro_swap/` (um módulo por assunto: `kirodb` lê e troca as linhas de conta, `switcher` e `accounts` têm a lógica, `cli` é o parser) e `tests/`.

**Os testes nunca tocam o seu login real.** Eles apontam `HOME`, `XDG_DATA_HOME` e `KSWAP_HOME` para um diretório temporário e usam um kiro-cli falso (`KSWAP_KIRO_CLI`). Ao experimentar à mão, faça o mesmo:

```bash
export KSWAP_HOME=$(mktemp -d) XDG_DATA_HOME=$(mktemp -d) KSWAP_KIRO_CLI=/caminho/do/kiro-cli-falso
```

Pull requests são bem-vindos. Escreva primeiro um teste que falha, mantenha a suíte verde e nunca ponha token, e-mail ou URL de SSO reais em código, testes ou mensagens de commit.

## Segurança

- Os logins salvos ficam em texto puro (arquivos 0600, diretórios 0700), como o próprio banco do kiro-cli. Ainda não há cifra.
- **`backups/` guarda cópias do banco inteiro do kiro-cli**, não só do login: tokens (inclusive de contas que você removeu depois) e o histórico de conversas. Ficam no mínimo as 5 últimas (`backups.keep`). Trate como credencial; `kswap purge` apaga.
- O kswap nunca imprime token, refresh token nem segredo de cliente, nem com `--debug`.
- Se o `data.sqlite3` do kiro-cli for um symlink, o kswap lê mas recusa escrever, e diz como transformá-lo em arquivo real.
- O kswap recusa rodar como root fora de container (`KSWAP_ALLOW_ROOT=1` libera).

## Limitações

- Testado com contas AWS IAM Identity Center. Logins Google, GitHub e external-IdP têm prova de dono mais fraca e não foram testados.
- A troca não reinicia um kiro-cli em execução. Se um `kiro-cli acp` aberto relê o token depois da troca não foi medido; o `kswap switch` avisa com os PIDs.
- Uma queda de energia entre salvar o slot e salvar o `sequence.json`, quando a impressão digital do login muda, deixa os dois em desacordo (nada se perde; o erro manda rodar `kswap add` ou `kswap login N`).
- Ainda não implementados: `auto`, `threshold`, `run`, `map`, `unmap`, `tui`, `watch`, `export --full`, `import -`. Kiro IDE e Kiro Crew estão planejados. Lista completa: [to-do](https://github.com/lacerdaguilherme/kiro-swap/wiki/To-do).

## Licença

[MIT](LICENSE).
