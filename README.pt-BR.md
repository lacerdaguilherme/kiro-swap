# kiro-swap (`kswap`)

[English](README.md) · **Português**

Alterne entre suas contas **pessoal e corporativa** do [kiro-cli](https://kiro.dev/cli/) pela linha de comando, com um comando e sem navegador.

O `kswap` guarda os logins de várias contas do kiro-cli e troca a ativa quando você pedir. Outras ferramentas (Claude Code, Claude Desktop, scripts, uma IDE) continuam usando o `kiro-cli` já logado; quando os créditos de uma conta acabam, você roda `kswap switch` e a próxima chamada gasta os créditos de outra conta.

É inspirado no [**cswap**](https://github.com/realiti4/claude-swap) (claude-swap), o alternador de contas do Claude Code: o `kswap` segue os nomes de comandos e as flags dele, aplicados ao kiro-cli. Também aproveita o que o [Jahir575/kiro-swap](https://github.com/Jahir575/kiro-swap) e o [jjshoe/kiro-account-switcher](https://github.com/jjshoe/kiro-account-switcher) descobriram sobre onde o kiro-cli guarda o login. Nenhum código foi copiado deles.

> **Estado: alfa (0.3.0).** A fase 1 (troca) foi testada com contas reais de AWS IAM Identity Center, no Linux. A fase 2 traz `threshold`, `auto` e os experimentais `run`/`map`/`unmap`: tem testes automáticos com um kiro-cli falso, e o que não deu para provar sem uma conta real está marcado **[A MEDIR]** na seção [Experimental](#experimental-run-map-e-unmap). A 0.3.0 traz `exec`, `tui`/`watch`, completion de shell, criptografia opcional, os comandos experimentais do Kiro IDE e a tradução pt_BR. Veja as [Limitações](#limitações) e a [lista de tarefas](https://github.com/lacerdaguilherme/kiro-swap/wiki/To-do).

## Como funciona

O kiro-cli guarda o login em um arquivo SQLite (`~/.local/share/kiro-cli/data.sqlite3`). O `kswap` salva uma cópia das linhas de conta de cada login e, ao trocar, substitui **só essas linhas**, dentro de uma transação, e relê antes de confirmar. O login vivo é gravado de volta no slot dele antes (o kiro-cli renova o token sozinho; sem isso você perderia o token novo). Se o login vivo não pertence a nenhuma conta salva, ele vai para `kswap unclaimed` em vez de ser sobrescrito em silêncio. Não há shim, nem `KIRO_API_KEY`, nem banco com symlink.

## Requisitos

- Linux (x86_64 ou arm64; glibc ou musl), Python 3.10 ou mais novo e [uv](https://docs.astral.sh/uv/) (ou pipx). O pacote é Python puro e não tem dependências, então um único wheel serve a todas as arquiteturas.
- kiro-cli instalado e no `PATH`. Testado com contas reais na 3.13.0; para a 3.14.0 as chaves do banco que o kswap usa foram comparadas com a lista das observadas lá (`kirocli:odic:token`, `kirocli:odic:device-registration`, `auth.idc.*`, `api.codewhisperer.profile`; `telemetry-*` e `v3Launch.existingUser` nunca são tocadas), mas um login e uma troca completos na 3.14.0 não foram rodados. O kswap não compara número de versão.
- Veja [Plataformas](#plataformas) para macOS e Windows.

## Instalação

```bash
uv tool install kiro-swap
kswap --version
```

`kswap` e `kiro-swap` são o mesmo comando. Com pipx: `pipx install kiro-swap`. Para atualizar: `kswap upgrade`. Para a `main` ainda não lançada: `uv tool install git+https://github.com/lacerdaguilherme/kiro-swap`.

### Autocompletar no shell

```bash
eval "$(kswap completion bash)"     # bash: ponha no ~/.bashrc
eval "$(kswap completion zsh)"      # zsh: ponha no ~/.zshrc (depois do compinit)
kswap completion fish | source      # fish: ou salve como ~/.config/fish/completions/kswap.fish
```

Os scripts são gerados a partir do parser da linha de comando, então sempre batem com esta versão. Completam comandos, flags, os valores de `--strategy`, `--social` e `--license`, ações e chaves do `config`, arquivos em `export`, `import` e `map`, e **contas** (números, aliases e e-mails) onde o comando aceita uma: o script chama `kswap completion accounts`, que só lê o `sequence.json`. O script de bash é testado contra um bash de verdade; os de zsh e fish só têm a estrutura conferida (veja [Limitações](#limitações)).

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

**Em scripts e agentes.** Acrescente `--json` em `list`, `status`, `switch` e `auto`. A saída tem `schemaVersion: 1`; os erros são `{"schemaVersion":1,"error":{"type":"...","message":"..."}}`. Códigos de saída: `0` ok (inclui no-op, com `switched:false` e um `reason`), `1` erro, `2` uso inválido, `130` Ctrl-C.

**Quando o crédito acaba.** No kiro-cli 3.13.0, `kiro-cli chat --no-interactive` numa conta esgotada sai com código `1` e escreve `You've reached your monthly usage limit ... UsageLimitReachedError`. Deixe o `kswap auto` reagir a isso (abaixo), ou faça à mão:

```bash
# troca para a conta com mais créditos sobrando e chame o kiro-cli de novo
kswap switch --strategy best --json
```

**Ver e trocar pelo terminal: `kswap tui` e `kswap watch`.** O `kswap` sem argumentos num terminal (stdin e stdout são TTY) abre o `kswap tui`; onde o terminal não consegue desenhar o painel (`TERM` vazio ou `dumb`, menor que 40x8, sem `_curses`, stdin sem TTY) imprime a ajuda, e com o stdout fora de um terminal continua respondendo `no command given`; o `kswap tui` em si diz o que falta e sai com `1`. O `tui` lista cada conta com plano, créditos, percentual usado, data de reset, alias, limite (entre parênteses quando é o `autoswitch.threshold` e não o da própria conta) e observações (`disabled`, `exhausted`, `stale`...). Teclas: `cima`/`baixo` ou `j`/`k` movem, `Enter` troca para a conta sob o cursor, `r` lê os créditos de novo, `d` desabilita ou habilita, `a` liga ou desliga o `auto`, `w` abre o watch (`t` volta), `q` sai. O `kswap watch` é a mesma tabela como painel ao vivo, que lê os créditos de novo a cada `--interval` segundos (padrão 30) e é **somente leitura**: só `r` e `q` fazem algo, a menos que você o inicie com `--auto`. Com `--auto` (ou `a` no `tui`), cada leitura é precedida da mesma checagem do `kswap auto` (limite da própria conta, depois `autoswitch.threshold`; estratégia de `strategy.default`; o mesmo cooldown) e a troca que ela fizer aparece na linha de mensagem. Toda mudança passa pelo código dos comandos: o Enter é o `switch ACCOUNT` (o lock de arquivo, a recusa de conta em uso por um `kswap run`, o backup) e o `d` é `disable`/`enable`. Usa o módulo `curses` do Python, então não há nada a instalar; se o módulo faltar, `TERM` estiver vazio ou for `dumb`, não houver TTY ou o terminal for menor que 40x8, o kswap diz isso numa linha e sai com `1` (use `list` e `status` nesses casos). `Ctrl-C` e SIGTERM devolvem o terminal e saem com `130`. Enquanto o terminal é pequeno demais para mostrar a tabela, `Enter`, `d` e `a` não fazem nada (`r` e `q` continuam), então nenhuma conta muda sem ser vista.

**Repetir em outra conta: `kswap exec`.** `kswap exec -- chat --no-interactive "..."` roda o `kiro-cli` com esses argumentos no login vivo. Quando ele sai com `1` e `UsageLimitReachedError` no stderr, o kswap marca a conta como esgotada, troca com `--strategy best` (ou `next-available`) e roda os **mesmos argumentos** de novo, uma vez por conta que sobrou (uma conta que recusou não é tentada duas vezes, então sempre termina). O stdout e o stdin são seus, o stderr passa direto, e o código de saída é o da última execução. O `--resume` nunca é adicionado por você: os argumentos se repetem como você digitou. Pula uma conta que um `kswap run` está usando e, como o `auto` com conta esgotada, não espera o cooldown (a troca fica registrada, então um `auto` posterior espera a partir dela). Serve para scripts e `--no-interactive`; numa sessão de terminal use o `kiro-cli` puro ou o `kswap run`. Um arquivo comum como stdin vai ao comando como está (nada é lido antes) e volta ao offset inicial na nova tentativa, então a execução como a próxima conta lê o mesmo prompt. Um pipe não volta atrás: o `exec` **consome um stdin com pipe** (tudo, ou os primeiros 64 MiB, e o kswap avisa) mesmo que o kiro-cli não o leia, e o entrega de novo a cada execução; se um laço alimenta o `exec` por pipe, passe o prompt como argumento ou redirecione um arquivo. Um terminal fica por conta do comando.

**Trocar sozinho: `kswap auto`.** Lê o crédito da conta **ativa** direto do kiro-cli (nunca do cache) e troca quando o percentual **usado** chega ao limite, ou a conta está esgotada. O limite é, nesta ordem: `--threshold PCT`, o da própria conta (`kswap threshold CONTA PCT`) e a chave `autoswitch.threshold` (padrão 99). Uma candidata que já está no próprio limite, ou acima, não é escolhida.

```bash
kswap threshold trabalho 90                # sai da conta "trabalho" com 90% usado (40-99,9; --unset limpa)
kswap config set autoswitch.threshold 95   # o padrão das contas sem limite próprio
kswap auto --once --dry-run                # olha e não muda nada
kswap auto                                 # laço: confere a cada 60 s; Ctrl-C ou SIGTERM param
kswap auto --interval 120 --cooldown 600 --strategy next-available --json
```

`--once` sai com `0` se trocou (ou, com `--dry-run`, trocaria), `1` em erro, `2` quando não há nada a fazer e `3` quando está bloqueado (espera após troca, nenhuma conta para onde ir, uma candidata em uso por um `kswap run`, ou a própria conta ativa em uso por um `kswap run`: tirar o login vivo dali o mudaria debaixo desse run). Login vivo ausente ou de uma conta não gerenciada é erro (`1`). Depois de uma troca não há outra por `--cooldown` segundos (padrão 300; vale também entre execuções de `--once`), exceto quando a conta ativa está esgotada: o kiro-cli a recusa, então esperar só manteria você numa conta morta. Ctrl-C ou SIGTERM encerra o laço com `0`. As chaves `autoswitch.threshold`, `usage.cacheSeconds` e `strategy.default` são lidas uma vez, quando o `auto` começa (reinicie-o depois de `kswap config set`); o `kswap threshold` de cada conta é lido a cada checagem. O laço sobrevive a uma checagem que falha e avisa; com `--json` imprime um objeto por linha (`schemaVersion: 1`, campos `at`, `action`, `exitCode`, `reason`, `message`, `from`, `to`, `usedPercent`, `threshold`, `strategy`, `dryRun`, `warnings`). Um kiro-cli já aberto continua com o que carregou: o `auto` avisa com os PIDs, como o `switch`.

**Por que `--strategy best` funciona depois que o cache envelhece.** Uma conta inativa nunca é relida, então a leitura dela só fica mais velha. O crédito volta a zero na data `resets_on` da leitura e não antes; por isso `best` e `next-available` mantêm toda leitura que não estava esgotada (com o crédito que ela mostrava), mantêm uma esgotada de fora até `resets_on` passar (uma leitura esgotada sem data `resets_on` só vale enquanto é recente; depois a conta conta como desconhecida), e usam uma conta sem leitura só como último recurso. O `kswap switch` sem conta pula as contas em uso por um `kswap run`.

**Levar contas para outra máquina.** `kswap export arquivo.json` e `kswap import arquivo.json` (credenciais em texto puro, modo 0600, ou cifradas com `export --encrypt`; `export -` exige `--print-secrets` ou `--encrypt`; `import -` lê o arquivo da entrada padrão: `ssh outra kswap export - --print-secrets | kswap import -`). O formato está em [docs/formats.md](docs/formats.md).

`export --full` leva o que o export comum deixa de fora e que ainda faz sentido em outra máquina: as configurações que você definiu (`kswap config`), a última leitura de crédito de cada conta e o número da conta ativa (só informativo). O `import` não mexe nas configurações, a menos que você use `--with-settings`; aí ele aceita as configurações que você ainda não definiu aqui (`--force` também sobrescreve as que você definiu), nunca as `backups.*` (um arquivo de outra pessoa não decide por quanto tempo seus backups ficam), e um problema com as configurações é achado antes de gravar qualquer conta ou vira aviso depois delas e a leitura de crédito quando é mais nova que a do cache local. Nunca leva, por serem de uma máquina só: logins em `unclaimed`, `maps.json`, perfis do `kswap run`, backups e o cooldown do `auto`.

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
| `threshold [CONTA] [PCT]` | Percentual de crédito **usado** em que o `auto` sai da conta (40-99,9). Sem argumento lista; `--unset` limpa |
| `auto` | Sai da conta ativa no limite: `--once`, `--interval S`, `--threshold PCT`, `--cooldown S`, `--strategy best\|next-available`, `--dry-run`, `--json` |
| `tui`, `watch` | Painel no terminal (curses): `tui` lista as contas e troca, `watch` é um painel ao vivo só de leitura. `--interval S` (padrão 30), `--auto`. O `kswap` sem argumentos num terminal abre o `tui` |
| `completion bash\|zsh\|fish` | Imprime um script de autocompletar do shell |
| `exec -- ARGS` | Roda o kiro-cli no login vivo; em `UsageLimitReachedError` troca (`--strategy best\|next-available`) e roda os mesmos ARGS de novo, uma vez por conta que sobrou |
| `ide list\|status\|add\|switch\|remove` | **Experimental.** As contas da IDE do Kiro, um roster à parte: veja [Experimental: a IDE do Kiro](#experimental-a-ide-do-kiro-kswap-ide) |
| `run [CONTA] [-- ARGS]` | **Experimental.** Roda o kiro-cli como essa conta só neste processo |
| `map [CONTA [CAMINHO]]`, `unmap [CAMINHO]` | **Experimental.** Escolhe a conta que o `run` usa num diretório (sem argumento: lista) |
| `swap A B`, `move CONTA N` | Renumera as contas |
| `config` | `list`, `get`, `set`, `unset`, `path` para `usage.cacheSeconds`, `strategy.default`, `backups.keep`, `backups.mode`, `backups.maxAgeDays`, `autoswitch.threshold`, `ui.language` |
| `encryption enable\|disable\|status` | Criptografia em repouso **opcional** dos logins salvos: [veja abaixo](#opcional-criptografia-em-repouso) (`status --json`) |
| `export` / `import` | Leva contas entre máquinas. `import --force` guarda uma cópia de cada login sobrescrito em `unclaimed` (no máximo 5); recusa se isso apagasse cópias mais antigas, a menos que você use `--prune-unclaimed`; as configurações de um export completo só valem com `--with-settings` |
| `unclaimed` | Logins que nenhuma conta possuía quando foram substituídos (`--purge ID`) |
| `purge` | Apaga tudo que o kswap guarda (o login do kiro-cli fica); recusa um `KSWAP_HOME` que não é seu |
| `upgrade` | Atualiza com a ferramenta que instalou |

`CONTA` é número, alias ou e-mail. As grafias do cswap `--list`, `--status`, `--switch`, `--switch-to N`, `--add-account`, `--login` e `--remove-account N` também funcionam.

O kswap guarda seus dados em `~/.local/share/kiro-swap/` (mude com `KSWAP_HOME`): `sequence.json`, `credentials/`, `backups/`, `cache/`, `profiles/` e `maps.json` (do `run`).

## Idioma

O kswap fala inglês e português do Brasil (`pt_BR`): a ajuda, as tabelas, as perguntas, os avisos e os erros. O idioma é escolhido, nesta ordem, por:

1. a variável `KSWAP_LANG` (`en`, `pt_BR` ou `auto`);
2. a configuração `ui.language` (`auto`, o padrão, `en` ou `pt_BR`): `kswap config set ui.language pt_BR`;
3. o locale: `LC_ALL`, depois `LC_MESSAGES`, depois `LANG` (`pt_BR.UTF-8`, `pt_PT` e `pt` valem como português; `C`, `POSIX` e qualquer outro idioma valem como inglês). Um `KSWAP_LANG` (ou `ui.language`) que não seja `en`, `pt_BR`, `auto`, `C`, `POSIX` nem um locale `pt`/`en` é ignorado, como se fosse `auto`.

`auto` quer dizer "pergunte ao próximo". **Um script nunca vê diferença:** os documentos `--json` e os códigos de saída são os mesmos em qualquer idioma, e com `--json` as mensagens (o envelope de erro e os avisos no stderr) ficam em inglês. Em português a pergunta é `[s/N]` e aceita `s`, `sim`, `y` ou `yes`; em inglês só `y` ou `yes` valem como sim. Os comandos, as flags, as configurações e os nomes dos campos do `--json` nunca são traduzidos.

As mensagens são textos em inglês no código (`_("...")`, com marcadores nomeados como `{label}`) e um catálogo gettext, `src/kiro_swap/locales/pt_BR/LC_MESSAGES/kswap.po`, com o `.mo` compilado versionado ao lado (o `gettext` do Python, nada a instalar). `python tools/compile_messages.py` refaz o `.mo` sem precisar do `msgfmt`; `--update` acrescenta ao `.po` os textos novos e `--check` lista o que falta. Um teste falha quando o `.mo` está desatualizado, quando um texto marcado não tem tradução ou quando uma tradução muda um marcador. Um terminal que não consegue mostrar acento (um locale ASCII) recebe `?` no lugar, em vez de um erro.

## Opcional: criptografia em repouso

Desligada por padrão. Protege os logins que o kswap guarda (`credentials/`, `unclaimed/`) e os backups que o kswap faz (`backups/`) de quem lê o seu disco ou os seus backups, não de um processo rodando como você que também saiba a senha.

```bash
uv tool install 'kiro-swap[encryption]'     # ou: pipx install 'kiro-swap[encryption]'
export KSWAP_PASSPHRASE='uma senha longa'    # ou deixe o kswap guardar uma no chaveiro do desktop (veja abaixo)
kswap encryption enable
kswap encryption status     # ligada/desligada, de onde vem a senha, quantos arquivos estão cifrados
kswap encryption disable    # abre todos os arquivos de novo
```

- **Cifra.** AES-256-GCM (o pacote opcional `cryptography`, importado só quando preciso); a chave é uma chave de dados aleatória protegida por uma chave derivada da sua senha com scrypt (biblioteca padrão). Os arquivos cifrados são uma linha de JSON; o formato está em [docs/formats.md](docs/formats.md) (em inglês).
- **A senha nunca vai na linha de comando.** O kswap lê `KSWAP_PASSPHRASE` ou, se não houver, o chaveiro do desktop pelo `secret-tool` (libsecret), quando essa ferramenta existe. Se não houver nenhuma das duas ao rodar `enable`, mas houver um chaveiro, o kswap gera uma senha aleatória e a guarda no chaveiro (serviço `kiro-swap`; `secret-tool lookup service kiro-swap account default` mostra). Perdeu a senha, perdeu os logins cifrados; dá para logar de novo pelo kiro-cli. O kswap nunca passa `KSWAP_PASSPHRASE` ao kiro-cli (nem à ferramenta de upgrade) no ambiente que monta, e o `secret-tool` só é procurado nas entradas absolutas do `PATH`. Uma frase-senha com menos de 12 caracteres não sela um estado ou export novo (o que ela já selou continua abrindo), e um selo novo deriva a chave com scrypt N=2**17 (um arquivo pode pedir N até 2**18, 256 MiB, então um export hostil não consome mais que isso).
- **A migração é segura e reversível.** `enable` e `disable` convertem um arquivo por vez: a forma nova é escrita ao lado da antiga, relida e comparada, e só então a substitui. O `encryption.json` é escrito antes de cifrar o primeiro arquivo e removido depois de abrir o último, então uma falha no meio deixa uma mistura que todo comando ainda lê; rode o comando de novo para terminar, ou o oposto para voltar. Um backup conta como selado pelo que contém, não pelo nome; uma cópia em texto puro ou um marcador vazio que uma execução morta deixou (`.<nome>.new`, um `.enc` vazio, o arquivo de rascunho que o Python 3.10 monta) aparece no `status` e é removido pelo próximo `enable` ou `disable`; um arquivo selado que não abre é movido para `quarantine/` pelo `disable` (nada é apagado, e a saída diz); o `enable` se recusa a criar uma chave nova quando já há arquivos selados e o `encryption.json` sumiu.
- **Sem a senha** os comandos que precisam de um login param com código 1 e uma mensagem que cita `KSWAP_PASSPHRASE`; o `kswap auto` registra um tick de erro (código 1) e continua no laço. O `kswap encryption status` sai com 1 enquanto a criptografia está ligada e os dados não abrem. Sem o extra instalado, o `enable` para com o comando de instalação. Um arquivo simples danificado em `unclaimed/` aparece como `unreadable` e é o primeiro a sair; um arquivo selado que a chave não abre também aparece como `unreadable`, mas o limite de 5 nunca o apaga (e ele não conta nele); com o `encryption.json` ausente o comando para com "restore encryption.json" e não apaga nada.
- **Backups.** Com a criptografia ligada, cada backup é montado na memória e gravado como `backups/data-<stamp>.sqlite3.enc`: nenhuma cópia em claro do banco chega ao disco (a imagem inteira fica na memória por um instante; com um banco muito grande prefira `backups.mode accounts`). O `enable` cifra os backups que já existem e o `disable` abre de volta; a poda (`backups.keep`, `backups.maxAgeDays`) conta os dois tipos.
- **Export.** `kswap export arquivo.json --encrypt` cifra o export com a senha (`KSWAP_PASSPHRASE` ou o chaveiro), e `kswap import arquivo.json` percebe o arquivo cifrado e o abre com a mesma senha, então funciona numa máquina em que a criptografia em repouso está desligada. `export - --encrypt` não precisa de `--print-secrets`. O arquivo cifrado leva seus próprios parâmetros e sal do scrypt; senha errada não importa nada. A senha que o kswap guarda no chaveiro é aleatória: para abrir o export em outra máquina, leia-a com `secret-tool lookup service kiro-swap account default`, ou use uma `KSWAP_PASSPHRASE` sua.
- **As contas da IDE do Kiro** (`kswap ide`, experimental) seguem a mesma regra: os slots, os logins sem dono e os arquivos de login dentro dos backups também são cifrados (`ide/` na raiz de dados). Os arquivos da própria IDE em `~/.aws/sso/cache` não são do kswap e ficam como estão.
- **Perfis do `kswap run`.** O banco de um perfil do `run` é aberto pelo kiro-cli como SQLite comum, então não dá para cifrá-lo. Em vez disso, com a criptografia ligada, o login sai dele: depois de cada execução, quando o login (talvez renovado) já está a salvo no slot cifrado, o kswap remove as linhas de login do banco do perfil, e a próxima execução devolve o login do slot. O `enable` faz o mesmo nos perfis que já existem (salvando cada um no slot antes) e pula, com um aviso, o perfil cuja execução ainda está rodando. Durante uma execução, ou se ela foi morta, o perfil guarda o login em texto puro; o `kswap encryption status` conta esses perfis.
- **Não é cifrado, de propósito:** o banco do próprio kiro-cli (`data.sqlite3`) continua em texto puro, porque o kiro-cli o abre como SQLite comum, e o `sequence.json` também (e-mails e URLs de início, sem tokens). O login vivo no banco do kiro-cli fica exatamente tão exposto quanto antes.

## Experimental: `run`, `map` e `unmap`

`kswap run 2 -- chat` roda `kiro-cli chat` como a conta 2 **só nesse processo**; o login global não muda, então um terminal pode usar a conta pessoal enquanto outro usa a corporativa. `kswap map 2` (ou `kswap map 2 ~/trabalho/projeto`) faz da conta 2 a que o `kswap run` usa naquele diretório e abaixo dele, e `cd ~/trabalho/projeto && kswap run -- chat` dispensa a conta. `kswap map` lista os mapeamentos e `kswap unmap` remove um. Tudo depois de `--` vai ao kiro-cli sem mudança; o filho roda no seu diretório atual e o código de saída dele é o do comando.

Como funciona:

- O filho roda com `XDG_DATA_HOME` apontando para um perfil dessa conta no diretório do próprio kswap (`profiles/<id>/xdg`, modo 0700). O kiro-cli cria o banco do perfil sozinho, e então o kswap coloca o login salvo da conta. O perfil guarda uma cópia desse login entre as execuções (arquivos 0600).
- **Refresh tokens.** O kiro-cli renova o token enquanto roda, e o antigo pode deixar de valer. Quando o filho termina, o login renovado volta para o slot da conta, a menos que o slot já tenha um mais novo. Se uma execução foi morta, o token mais novo fica no perfil e é salvo no slot antes de qualquer leitura dele: pelo próximo `run` e também por `switch`, `auto` e `export` (o `export` só lê: leva o token mais novo e não muda nenhum slot). Um login que o slot recusa (outro tipo de token, validade ilegível) vai para `kswap unclaimed` em vez de ser sobrescrito. Um login sem registro de dispositivo (social, external idp) não se distingue do de outra conta, então `switch` e `export` nunca o tomam de um perfil. Se o perfil acabar logado em outra conta, esse login vai para `kswap unclaimed` e um aviso diz isso.
- **Nunca duas cópias do mesmo login.** A conta que tem o login **vivo** roda no login vivo, nunca numa cópia isolada. Enquanto um `run` está em andamento, `switch` para aquela conta, `switch` para fora dela quando ela tem o login vivo, `remove`, `purge` e `auto` a recusam (o `run` segura um lock que o kiro-cli herda, então ele dura enquanto o kiro-cli durar, mesmo que o kswap seja morto; o kernel o solta quando o último dos dois morre). O `kswap run` também recusa uma conta cujo slot não tem login. Um segundo `run` da mesma conta também é recusado.
- **Disco.** Num diretório de dados novo, o kiro-cli interativo (v3) extrai **656 MB** (medido na 3.13.0): `runtime/` 447 MB e `run/chat-cli-3.13.0` 209 MB, uma cópia do binário. O kswap liga o `runtime/` do perfil ao real com um symlink e faz hard link de `run/chat-cli-*` (o mesmo arquivo, no mesmo sistema de arquivos). Medido: o kiro-cli mantém os dois e não grava nada através deles; um `chat-cli` em symlink é trocado por uma cópia de 209 MB, um hard link não. Sem um runtime real para ligar, ou entre sistemas de arquivos, o kiro-cli extrai a própria cópia. `kiro-cli chat --no-interactive` (o motor v2, que o kswap usa para ler `/usage`) não extrai nada.
- `remove` apaga o perfil e os mapeamentos da conta (avisa se algum não puder ser apagado); `purge` apaga todos os perfis e o `maps.json`, e recusa enquanto um run está em andamento.

O que **não** foi provado sem uma conta real, tudo **[A MEDIR]**:

- Se um refresh no perfil invalida o refresh token mais antigo que ficou no slot (se o token é de uso único). A gravação de volta foi feita para o pior caso; a prova é o teste real de renovar e reutilizar.
- Se o `chat-cli-*` em hard link e o `runtime/` em symlink sobrevivem a uma atualização do kiro-cli (uma reescrita no lugar chegaria ao diretório de dados real; uma versão nova deve extrair para o `runtime/` em symlink, que também é compartilhado).
- Uma sessão interativa inteira com um login **real** num perfil. A extração foi medida com um login falso que o kiro-cli rejeitou; chat, ferramentas e servidores MCP num perfil não foram.
- Logins Google, GitHub e external-IdP num perfil (só IdC foi considerado), e macOS.
- O `HOME` continua o do usuário, então `~/.kiro` (configurações, agentes, sessões) e o modelo de busca de 88 MB do kiro-cli em `~/.semantic_search` são **compartilhados** por todos os perfis; que isso seja seguro não foi testado.
- Um kiro-cli iniciado pelo `run` aparece como kiro-cli em execução nos avisos do `switch`; como o kiro-cli se comporta com dois dividindo um perfil não foi medido, e por isso um segundo `run` da conta é recusado.

## Experimental: a IDE do Kiro (`kswap ide`)

> **Experimental, e sem teste com troca real na IDE.** Foi escrito a partir dos arquivos que a IDE deixa no Linux e é coberto por testes automatizados com uma pasta falsa; ninguém ainda entrou numa IDE do Kiro de verdade, rodou `kswap ide switch` e usou a IDE depois. Use com a IDE fechada e espere encontrar problemas.

A IDE do Kiro faz o login por conta própria, separado do kiro-cli, e por isso tem contas próprias aqui: `kswap ide list`, `status`, `add`, `switch [CONTA]` e `remove CONTA` (`ls` e `rm` também valem). O roster é separado do roster do kiro-cli (números e aliases próprios; o `kswap list` não o mostra), mas as regras são as mesmas: `CONTA` é um número ou um alias (os arquivos da IDE não têm e-mail), `ide add --alias NOME` dá nome a uma conta, `--slot N` escolhe o número (perguntando antes de sobrescrever outra), `--yes` pula a pergunta, `ide remove` do login que a IDE usa agora exige `--force-active`, `--json` vale em `list`, `status` e `switch`, e `ide switch` sem conta passa para a próxima.

```bash
# na IDE: entre com a primeira conta e depois
kswap ide add --alias trabalho
# entre de novo com a outra conta (a IDE troca os arquivos) e depois
kswap ide add --alias pessoal
kswap ide switch trabalho    # ou: kswap ide switch   (a próxima)
kswap ide status             # o login vivo da IDE, a conta dele, se a IDE está rodando
```

O que ele toca. A IDE guarda o login em `~/.aws/sso/cache`, uma pasta que outras ferramentas da AWS dividem. O kswap lê e escreve ali só estes arquivos, e nenhum outro `*.json`: `kiro-auth-token.json`, `kiro-connection.json`, o arquivo de registro `<clientIdHash>.json` que o token nomeia, e o mesmo para as variantes `-code` (`kiro-auth-token-code.json`, `kiro-connection-code.json`), tratadas como um segundo login da mesma conta. Uma conta salva é uma cópia desses arquivos em `~/.local/share/kiro-swap/ide/`.

Como a troca funciona, na ordem da troca do kiro-cli:

1. **Quem é dono do login vivo.** A IDE renova o token sozinha, então os arquivos vivos são mais novos que os salvos. O dono é a conta com a mesma prova: **start URL mais client id hash** (de `kiro-connection.json` e do token). Um login Google ou GitHub não tem registro de cliente, então não tem prova: só pertence a uma conta enquanto o slot dela guarda exatamente o mesmo refresh token. Duas contas com a mesma prova não provam nada, então ninguém é dono. Nada é adivinhado.
2. **Salvar de volta.** O login vivo é gravado primeiro no slot do dono, a menos que seja mais velho que o do slot, ilegível ou incompleto; nesse caso fica em `ide/unclaimed/` (no máximo 5, o mais antigo sai) em vez de se perder, e um aviso diz isso. Um login vivo que nenhuma conta possui **não** é sobrescrito: o `ide switch` avisa e não muda nada, e `--force` o guarda em `ide/unclaimed/` e troca (um arquivo de `unclaimed` tem o mesmo formato de um slot; ainda não há comando para listar ou restaurar).
3. **Trocar os arquivos.** Antes há um backup (`ide/backups/`, no mínimo os 5 mais novos; valem `backups.keep` e `backups.maxAgeDays`); cada arquivo é escrito por um temporário com modo 0600 e lido de volta; se algo falhar, todos voltam como estavam. Um symlink no caminho (a pasta ou um dos arquivos) é recusado. Os arquivos de login de uma variante que o destino não tem são removidos; arquivos de registro e todo o resto ficam em paz. O `amplitudeDeviceId` é um id da máquina, não da conta: nunca vai para um slot e o valor vivo é mantido.
4. **Avisar se a IDE está rodando.** Um processo chamado `kiro` (a IDE e seus auxiliares; `kiro-cli` é outro nome) faz o `ide switch` avisar com os PIDs: a IDE pode manter o login antigo na memória ou gravá-lo de volta. Feche e abra a IDE depois da troca. Esse nome não foi medido em todas as distribuições **[A MEDIR]**.

O que **não** foi provado: uma troca numa IDE de verdade (se ela lê os arquivos novos ao abrir, se uma IDE aberta regrava o token antigo, se o refresh token é de uso único), o que é a variante `-code` e se a IDE a usa, se o `clientIdHash` distingue dois usuários da mesma organização (se não distinguir, só um deles pode ser conta), macOS e Windows (só Linux; os caminhos são `~/.aws/sso/cache`) e o nome do processo da IDE. Os formatos estão em [docs/formats.md](docs/formats.md). Dois usuários do mesmo cliente do Kiro IDE têm a mesma prova de login, então ainda não podem ser duas contas: `ide add --alias bob` sobre a conta da alice (outro refresh token, outro alias) é recusado, e sempre que um slot está para ser sobrescrito por um login com outro refresh token (`ide add` de novo, ou o write-back de uma troca) o slot antigo é antes guardado em `ide/unclaimed/` e o id aparece, a menos que seja comprovadamente a renovação do mesmo login (mesma prova, `expiresAt` mais tarde): ela troca o slot em silêncio, então rotações nunca empurram logins de outros para fora do limite de 5.

**Kiro Crew** não está implementado. Ele não está instalado aqui, então nada foi observado. A documentação do Kiro diz que o Crew usa a conta do kiro-cli quando não tem login próprio; se isso estiver certo, o `kswap switch` já o cobre. É o que a documentação diz, **não verificado**.

## Plataformas

| Plataforma | Estado |
|---|---|
| **Linux** | Suportado. Desenvolvido no Ubuntu, com Python 3.12 e kiro-cli 3.13.0; a suíte de testes também roda no Python 3.10, 3.11, 3.13 e 3.14. |
| **Linux, sistemas mínimos** | O pacote é Python puro (um único wheel para x86_64 e arm64, glibc e musl). A suíte também rodou no Python 3.12 para musl (Alpine) em x86_64, sem o terminfo do sistema; **arm64 não foi executado**. O que um sistema mínimo pode não ter está tratado: sem `/proc` legível (os avisos de "há um kiro-cli rodando" ficam em silêncio), sem terminfo (o painel avisa e sai com `1`), locale `C`/`POSIX` ou ASCII (o acento sai como `?`, nunca um erro), usuário sem entrada de `HOME` (uma linha clara), sem variável `XDG_*` (vale o padrão do XDG), sistema de arquivos sem hard link, link simbólico ou `fsync` de diretório (o `run` só perde o atalho, as escritas continuam) e pasta sem permissão de escrita (os comandos de leitura continuam rodando). |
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

Não há dependências em tempo de execução (só a biblioteca padrão do Python). A ferramenta de build é o hatchling. Estrutura: `src/kiro_swap/` (um módulo por assunto: `kirodb` lê e troca as linhas de conta, `switcher` e `accounts` têm a lógica, `cli` é o parser, `autoswitch` é o `auto`, `runs` e `pathmap` são o `run`, `map` e `unmap`, `tuimodel`, `tuiloop`, `tuiapp` e `tuiscreen` são o painel: estado e texto, laço de teclas, ações e desenho com curses; `idefiles`, `idestore`, `ide` e `ideprint` são o `kswap ide`: os arquivos de login da IDE, o roster e os slots, as operações e a saída) e `tests/`.

**Os testes nunca tocam o seu login real.** Eles apontam `HOME`, `XDG_DATA_HOME` e `KSWAP_HOME` para um diretório temporário e usam um kiro-cli falso (`KSWAP_KIRO_CLI`). Ao experimentar à mão, faça o mesmo:

```bash
export KSWAP_HOME=$(mktemp -d) XDG_DATA_HOME=$(mktemp -d) KSWAP_KIRO_CLI=/caminho/do/kiro-cli-falso
```

Pull requests são bem-vindos; leia antes o [CONTRIBUTING.md](CONTRIBUTING.md) (em inglês). Escreva primeiro um teste que falha, mantenha a suíte verde e nunca ponha token, e-mail ou URL de SSO reais em código, testes ou mensagens de commit. O que mudou em cada versão está no [CHANGELOG.md](CHANGELOG.md); os formatos do arquivo de export e do `--json` estão em [docs/formats.md](docs/formats.md) (em inglês).

## Segurança

- Os logins salvos ficam em texto puro por padrão (arquivos 0600, diretórios 0700), como o próprio banco do kiro-cli. A [criptografia em repouso](#opcional-criptografia-em-repouso) é opcional (`kswap encryption enable`).
- **`backups/` guarda cópias do banco inteiro do kiro-cli**, não só do login: tokens (inclusive de contas que você removeu depois) e o histórico de conversas. Ficam no mínimo as 5 últimas (`backups.keep`). Trate como credencial; `kswap purge` apaga. Duas configurações deixam o backup menor e de vida mais curta (os padrões não mudam nada): `kswap config set backups.mode accounts` copia só as linhas do login (`auth_kv` e `state`, com as mesmas definições de tabela, então dá para ler com `sqlite3`) em vez do banco inteiro, e `kswap config set backups.maxAgeDays 30` apaga os backups com mais de 30 dias quando o próximo é feito, mesmo que sobrem menos de 5 (o novo é sempre mantido; `0`, o padrão, nunca expira). Um backup só de linhas restaura o login, não o histórico.
- O kswap nunca imprime token, refresh token nem segredo de cliente, nem com `--debug`.
- Se o `data.sqlite3` do kiro-cli for um symlink, o kswap lê mas recusa escrever, e diz como transformá-lo em arquivo real.
- O kswap recusa rodar como root fora de container (`KSWAP_ALLOW_ROOT=1` libera).

## Limitações

- Testado com contas AWS IAM Identity Center. Logins Google, GitHub e external-IdP têm prova de dono mais fraca e não foram testados.
- A troca não reinicia um kiro-cli em execução. Se um `kiro-cli acp` aberto relê o token depois da troca não foi medido; o `kswap switch` avisa com os PIDs.
- Uma queda de energia entre salvar o slot e salvar o `sequence.json`, quando a impressão digital do login muda, deixa os dois em desacordo por um instante: o kswap grava antes uma nota em `pending/` e o próximo comando (qualquer um, menos `help` e `upgrade`) acerta o `sequence.json` e avisa no stderr. Nada se perde.
- O `auto` lê o crédito da conta ativa e conta o reset no início do dia `resets_on`, em UTC; que o crédito volte mesmo nesse momento é [A MEDIR]. Ele não reinicia um kiro-cli em execução.
- Os scripts de zsh e fish são gerados e só têm a estrutura conferida; não foram executados num zsh ou fish de verdade.
- O `tui` e o `watch` leem o crédito da conta ativa pelo kiro-cli (alguns segundos) enquanto mostram "Reading..."; as teclas não respondem nesse instante. Foram testados num pseudo-terminal com um kiro-cli falso, não em todos os emuladores de terminal. Ainda não implementados: os outros comandos do cswap (`tokens`, `desktop`, `menubar`, ...). A IDE do Kiro tem suporte como experimento (`kswap ide`, sem teste com troca real; veja acima); o Kiro Crew não está implementado. Lista completa: [to-do](https://github.com/lacerdaguilherme/kiro-swap/wiki/To-do).

## Licença

[MIT](LICENSE).
