# Controle Interno de Processos — PGM

Sistema Django para controle interno de processos administrativos da
Procuradoria do Município, com dois módulos independentes:

- **Procuradoria Fazendária** (PROCSEFOP)
- **Procuradoria Geral**

Funciona offline em uma máquina servidora da rede interna, com backup
automático para um repositório Git privado.

### Recursos principais

- Cadastro, edição e detalhamento de processos por módulo, com situação,
  pareceres, procuradores, destinos e observações.
- Listagens com filtros por busca, ano, situação, procurador, destino,
  assunto, tipo de parecer e **range de datas** (recebimento ou
  distribuição).
- **Exportação CSV/XLSX** com os filtros aplicados (botões na listagem
  e na página de relatório).
- **Dashboard inicial** com cards por módulo, contadores por situação e
  últimos processos cadastrados.
- **Página de relatório por módulo** (`/painel/relatorios/...`) com
  KPIs, distribuição mensal dos últimos 12 meses (gráfico de barras) e
  top 5 procuradores, assuntos, destinos e tipos de parecer.
- **Busca global** no cabeçalho: encontra processos pelo número (ou
  observação/apenso) nos dois módulos.
- Tema claro/escuro/automático com persistência por cookie.

---

## Stack

- Python 3.13 + Django 6
- SQLite (banco local padrão; cópia espelhada no Git como backup) ou
  **PostgreSQL/Supabase** opcional (ver "Migração opcional para PostgreSQL")
- Bootstrap-like CSS próprio com tokens (tema claro/escuro automático ou manual)
- Waitress para servir em produção no Windows

---

## Instalação inicial (na máquina servidora)

1. Clone o projeto e entre na pasta:

   ```powershell
   git clone <URL-do-projeto> controle_interno
   cd controle_interno
   ```

2. Crie um virtualenv (recomendado) e instale as dependências:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

3. Copie o `.env.example` para `.env` e edite os valores:

   ```powershell
   copy .env.example .env
   notepad .env
   ```

   Itens importantes para produção:
   - `DJANGO_SECRET_KEY=<chave-aleatoria>` (gere uma com
     `python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"`)
   - `DJANGO_DEBUG=false`
   - `DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,<IP-da-maquina-na-rede>`
   - `DJANGO_CSRF_TRUSTED_ORIGINS=http://<IP-da-maquina>:8088`

4. Aplique as migrations e crie o superusuário inicial:

   ```powershell
   python manage.py migrate
   python manage.py createsuperuser
   ```

5. (Opcional) Importe a aba do ano corrente das planilhas legadas:

   ```powershell
   python manage.py importar_planilhas `
       --fazendaria "CONTROLE DE PA - PROCSEFOP 2021-22 (Recuperado) - Copia.xlsx" `
       --geral "001 - Controle Interno de Processos copia.xlsm"
   ```

   Use `--dry-run` para pré-visualizar sem gravar.

---

## Servir o sistema na rede interna

### Para uso diário

```powershell
.\scripts\runserver.bat
```

Esse script roda o `waitress` em `0.0.0.0:8088`. Os outros usuários da rede
acessam em `http://NOME-DA-MAQUINA:8088/` ou `http://IP-DA-MAQUINA:8088/`.

### Modo desenvolvimento

```powershell
python manage.py runserver 127.0.0.1:8088
```

Atenção: no Windows, a porta `8000` costuma estar reservada — use `8088`.

---

## Cadastros e autenticação

- O **superusuário** (criado pelo `createsuperuser`) acessa `/admin/` para:
  - cadastrar usuários (procuradores/secretárias que vão entrar no sistema);
  - cadastrar **Procuradores**, **Setores** (destinos), **Assuntos** e
    **Tipos de parecer**.
- Os tipos de parecer são pré-criados automaticamente na primeira importação
  com os códigos da planilha (`D`, `P`, `Pd`, `Pi`, `R`).
- Cada Procurador/Assunto pertence a um módulo (`fazendaria`, `geral` ou
  `ambos`); só aparece no formulário do módulo correspondente.

Para criar um usuário comum manualmente:

```powershell
python manage.py createsuperuser
# ou
python manage.py shell -c "from django.contrib.auth.models import User; User.objects.create_user('nome', password='troque')"
```

---

## Backup automático para o GitHub

O comando `backup_git`:

1. Clona (1ª vez) ou puxa atualizações do repositório configurado.
2. Gera um dump JSON do banco em
   `procuradoria/backups/db-YYYY-MM-DD-HHMMSS.json` (um arquivo por execução,
   carimbado com data e hora).
3. Copia o arquivo `db.sqlite3` para o repo de backup.
4. Faz commit + push se houver mudanças (não cria commit vazio).

### Pré-requisitos

- O Git deve estar instalado e disponível no `PATH` (`git --version`).
- Configure as credenciais do repositório uma única vez:

  ```powershell
  git config --global credential.helper manager
  ```

  Na primeira execução, o Windows abrirá uma tela pedindo o **Personal Access
  Token (PAT)** do GitHub. Gere o token em
  https://github.com/settings/tokens com permissão `repo` para o repositório
  privado e cole quando solicitado. As credenciais ficam armazenadas no
  Credential Manager.

- O repositório de destino é configurado em `.env` via `BACKUP_GIT_REMOTE`
  (padrão: `https://github.com/DanielRangel27/backups.git`).

### Rodar manualmente

```powershell
python manage.py backup_git           # commit + push
python manage.py backup_git --no-push  # commit local apenas
```

### Agendar (Windows)

1. Edite `scripts\backup.bat` e ajuste `PROJECT_DIR` para o caminho real do
   projeto.
2. Abra o **Agendador de Tarefas** do Windows → **Criar Tarefa Básica**.
3. Configure:
   - **Nome**: "Backup Controle Interno PGM"
   - **Disparador**: "Diariamente, às 18:00" (ou frequência desejada)
   - **Ação**: "Iniciar um programa"
     - Programa: `C:\Users\pgm-a\controle_interno\scripts\backup.bat`
     - Iniciar em: `C:\Users\pgm-a\controle_interno`
4. Em "Configurações", marque "Executar com privilégios mais altos" e "Iniciar
   a tarefa apenas se o computador estiver conectado à rede".

Os logs do `.bat` aparecem no histórico da tarefa do Agendador.

---

## Restaurar backup

> **ATENÇÃO**: o restore **substitui o banco atual**. Pare o servidor
> (`runserver.bat`) antes de executar e avise os usuários da rede interna.

O script `scripts\restore.bat` é o ponto único de restauração. Ele é
**interativo**, pede confirmação explícita (digitar `CONFIRMAR`) e sempre
salva uma cópia de segurança do `db.sqlite3` atual em
`backups_local\db-pre-restore-<timestamp>.sqlite3` antes de qualquer
mudança — assim é possível reverter caso algo dê errado.

### Modos suportados

| Modo | O que faz | Quando usar |
| --- | --- | --- |
| **SQLite** | Copia o `db.sqlite3` do repositório de backup por cima do banco atual. | Restore rápido, fiel ao último estado capturado. |
| **JSON** | Roda `migrate` → `flush` → `loaddata <dump>`. | Útil quando o schema mudou ou quando quiser carregar um dump específico (por data e horário). |

### Pré-requisitos

- O `_backup_repo` precisa existir localmente. Se ainda não foi clonado,
  rode `scripts\backup.bat` ao menos uma vez antes do restore.
- `python` e `git` precisam estar no `PATH`.
- Pare o servidor (`Ctrl+C` no terminal do `runserver.bat` ou finalizar a
  tarefa correspondente).

### Como rodar

```powershell
.\scripts\restore.bat
```

O script irá:

1. Atualizar o `_backup_repo` (`git fetch` + `git pull --ff-only`).
2. Pedir o **modo** (1 = SQLite, 2 = JSON).
3. Listar os arquivos disponíveis e pedir para escolher o **mais recente**
   ou **informar nome/caminho** específico.
4. Mostrar um resumo da operação e aguardar `CONFIRMAR`.
5. Criar o snapshot de segurança do banco atual.
6. Executar o restore conforme o modo escolhido.
7. Imprimir o caminho do snapshot e os próximos passos.

### Como reverter um restore

Se o sistema apresentar problemas após o restore:

1. Pare o servidor.
2. Copie o snapshot de volta sobre o banco atual:

   ```powershell
   copy /Y backups_local\db-pre-restore-<timestamp>.sqlite3 db.sqlite3
   ```

3. Reinicie o servidor com `scripts\runserver.bat`.

### Checklist pós-restore

- [ ] Servidor reiniciado (`scripts\runserver.bat`).
- [ ] Login OK com um usuário existente (lembre-se: o `flush` do modo
      JSON apaga e recria todos os usuários conforme o dump).
- [ ] Listagens dos módulos Fazendária e Geral abrem com dados.
- [ ] Dashboard exibe os contadores corretos.
- [ ] Snapshot pré-restore preservado em `backups_local\` por alguns dias.

---

## Instalação como programa (servidor + estações)

Além de rodar em uma única máquina servidora, o sistema pode ser instalado
como um **programa do Windows** em cada computador. Cada máquina roda o app
localmente em `http://localhost:8088` (funciona **offline**, sem depender da
rede) e, quando há internet, sincroniza os dados com as outras máquinas
através do mesmo repositório Git privado usado no backup.

### Papéis

- **Servidor**: escuta em `0.0.0.0:8088` (continua acessível na rede local
  quando a rede está boa) e serve como referência.
- **Estação**: escuta em `127.0.0.1:8088` (uso local) e sincroniza com o
  servidor. Se a rede cair, a estação continua funcionando com os dados
  locais e envia as alterações quando a conexão voltar.

Cada máquina tem um `SYNC_NODE_ID` único (padrão: nome da máquina) para que
os snapshots de um nó nunca sobrescrevam os de outro.

### Gerar o instalador (uma vez, na máquina de build)

```powershell
# 1. Monta a pasta distribuível (copia o app e baixa as dependências offline).
powershell -ExecutionPolicy Bypass -File packaging\prepare_bundle.ps1

# 2. Baixe o nssm.exe (https://nssm.cc/) e copie para:
#    packaging\dist\ControleInterno\nssm.exe

# 3. Compile o instalador com o Inno Setup:
iscc packaging\inno_setup.iss
```

O resultado é `ControleInterno-Setup.exe`. Ao executá-lo em cada máquina, o
assistente pergunta o **papel** (servidor/estação), o **NODE_ID**, a **URL
do repositório de backup** e o **banco de dados** (SQLite padrão ou o modo
avançado PostgreSQL + Supabase). O instalador então:

1. cria um ambiente virtual local e instala as dependências (offline);
2. gera o `.env` com os parâmetros escolhidos (incluindo `DB_ENGINE` e, no
   modo avançado, os dados de conexão PostgreSQL/Supabase);
3. aplica as migrations e coleta os arquivos estáticos;
4. registra o serviço do Windows `ControleInterno` (via NSSM) que sobe o
   Waitress no boot;
5. cria um atalho "Controle Interno PGM", uma tarefa agendada de
   sincronização Git a cada 15 minutos e, no modo avançado com URL do
   Supabase, uma tarefa de sync com o hub a cada 1 minuto.

---

## Sincronização entre máquinas

Cada nó publica um snapshot do próprio banco em
`procuradoria/nodes/<NODE_ID>/` no repositório de backup e lê os snapshots
dos outros nós para mesclar as mudanças.

### Como o merge funciona

O comando usa o campo `atualizado_em` de cada registro e o horário do último
sync para decidir:

- registro que só existe em outro nó → **importado**;
- registro alterado só remotamente → **versão remota aplicada**;
- registro alterado só localmente → **mantido** (e enviado no push);
- registro alterado nos **dois lados** → vira um **conflito** para resolução
  manual (o banco local nunca é sobrescrito automaticamente).

### Rodar o sync

```powershell
python manage.py sync_git                 # mescla, registra conflitos e faz push
python manage.py sync_git --dry-run       # apenas relata; não altera nada
python manage.py sync_git --resolve-all-local    # resolve conflitos mantendo o local
python manage.py sync_git --resolve-all-remote   # resolve aplicando o remoto
```

Sem conexão, o sync grava o commit localmente e envia quando a internet
voltar (mesma lógica offline do `backup_git`).

### Resolver conflitos na interface

A página `/painel/sincronizacao/` (apenas staff) mostra o status do nó, um
botão "Sincronizar agora" e a lista de conflitos com comparação lado a lado
(campo a campo). Para cada conflito é possível **Manter local** ou **Aplicar
remota**. O cabeçalho exibe um contador de conflitos pendentes.

### Agendamento (Windows)

O instalador cria a tarefa `ControleInterno-Sync`. Em instalações manuais,
use `scripts\sync.bat` no Agendador de Tarefas (a cada 15 minutos, marcando
"Iniciar apenas se o computador estiver conectado à rede").

### Limitações (MVP)

- A sincronização **não é em tempo real**: há uma janela entre execuções.
- **Exclusões não são propagadas**: um registro apagado em um nó não é
  removido dos outros (evita perda de dados por engano).
- **Usuários** (`auth.User`) não entram no merge; crie os logins em cada
  máquina ou centralize no servidor.

---

## Migração opcional para PostgreSQL / Supabase

O sistema roda em **SQLite por padrão** e nada muda até você optar por
PostgreSQL. A migração é incremental e reversível: o banco de origem nunca é
apagado, e todo o fluxo de backup/restore por Git continua disponível.

### Por que migrar

- **Usuários centralizados** (mesmo login em todas as máquinas) quando o hub
  Supabase é usado.
- **Sincronização mais rápida** (segundos em vez de 15 minutos) quando online.
- Mesmo motor de banco no servidor e nas estações, simplificando backup.

Mantém-se o requisito **offline**: cada máquina continua com um banco local
(SQLite ou PostgreSQL) e sincroniza quando a rede volta.

### Antes de começar (proteção dos dados)

Execute em **todas** as máquinas antes de qualquer mudança:

```powershell
python manage.py backup_git
copy db.sqlite3 backups_local\db-manual-<data>.sqlite3
```

Confirme também que cada máquina tem um `SYNC_NODE_ID` único no `.env` e
anote os usuários existentes em cada computador.

### Configurar o banco

O motor é escolhido pela variável `DB_ENGINE` no `.env` (padrão: `sqlite`):

```env
DB_ENGINE=postgres
DB_HOST=127.0.0.1        # ou o host do Supabase
DB_PORT=5432
DB_NAME=controle_interno
DB_USER=postgres
DB_PASSWORD=troque
DB_SSLMODE=require       # use "require" no Supabase; "prefer" em Postgres local
```

Instale o driver (já incluso em `requirements.txt`):

```powershell
pip install "psycopg[binary]"
```

### Migrar os dados (SQLite -> PostgreSQL)

1. Mantenha `DB_ENGINE=sqlite` no `.env` e preencha as variáveis `DB_*` acima
   apontando para o PostgreSQL/Supabase de destino.
2. Confira as contagens da origem sem alterar nada:

   ```powershell
   python manage.py migrate_db_engine --dry-run
   ```

3. Execute a migração (faz backup automático do `db.sqlite3` em
   `backups_local\` e valida as contagens origem vs destino):

   ```powershell
   python manage.py migrate_db_engine --source sqlite --target postgres
   ```

4. Só depois de as contagens conferirem, troque para `DB_ENGINE=postgres` no
   `.env` e reinicie o servidor.

### Rollback

Como a origem é preservada, basta voltar `DB_ENGINE=sqlite` no `.env`
(e, se necessário, restaurar a cópia em `backups_local\`) e reiniciar.

### Piloto recomendado (servidor primeiro)

Migre **apenas o servidor** para PostgreSQL/Supabase e valide login, cadastro
de processos, auditoria, relatórios e exportações. As estações seguem em
SQLite com o `sync_git` atual enquanto o piloto dura. Depois, migre estação
por estação (uma de cada vez, com backup antes de cada uma).

### Migração das estações (uma de cada vez)

Para cada estação, com backup antes de começar:

```powershell
python manage.py backup_git
copy db.sqlite3 backups_local\db-pre-postgres-<NODE_ID>.sqlite3

# subir o PostgreSQL local (se ainda não estiver rodando) e migrar os dados
python manage.py migrate_db_engine --source sqlite --target postgres

# no .env: DB_ENGINE=postgres, SUPABASE_SYNC_ENABLED=true e
# SUPABASE_SYNC_FALLBACK_GIT=true (mantenha o fallback por algumas semanas)
```

Valide o funcionamento offline (desconecte a rede, cadastre um processo,
reconecte e confira que a fila pendente zera e o registro aparece no hub).
Só passe para a próxima estação depois de 1 a 2 ciclos de sync sem incidentes.

### Sincronização com o Supabase (hub central)

Depois de o banco estar em PostgreSQL, é possível ligar a sincronização com o
Supabase, que roda **em paralelo** ao `sync_git` (que permanece como rede de
segurança). Configure no `.env`:

```env
SUPABASE_SYNC_ENABLED=true
SUPABASE_DB_URL=postgresql://user:senha@host:5432/postgres
SUPABASE_SYNC_INTERVAL_SECONDS=60
SUPABASE_SYNC_FALLBACK_GIT=true
```

Rode manualmente com `python manage.py sync_supabase` (ou agende
`scripts\sync_supabase.bat`). Com `SUPABASE_SYNC_ENABLED=false` (padrão) nada
muda. Enquanto `SUPABASE_SYNC_FALLBACK_GIT=true`, qualquer falha com o Supabase
cai automaticamente no sync via Git.

O merge com o Supabase compara registros por **chave de negócio**
(`numero_processo`+`ano`, `nome`, `codigo`, `username`), o que evita conflitos e
duplicatas causados por IDs diferentes entre máquinas. Usuários (`auth.User`)
entram nesse sync (casados por `username`), então o mesmo login passa a existir
em todas as máquinas. Conflitos reais continuam aparecendo na página
`/painel/sincronizacao/`, agora com um cartão de status do Supabase e a fila de
alterações pendentes.

### Consolidação (após tudo estável)

Quando todas as máquinas estiverem migradas e validadas por algumas semanas:

- reduza `SUPABASE_SYNC_INTERVAL_SECONDS` (ex.: 30) para sync quase imediato;
- após ~30 dias sem o fallback ser acionado, é possível definir
  `SUPABASE_SYNC_FALLBACK_GIT=false`;
- desligue o sync Git entre nós por estação com `SYNC_ENABLED=false`.

**Nunca remova** o `backup_git` (backup diário na nuvem Git), o `dumpdata`, o
`scripts\restore.bat` nem o comando `migrate_db_engine`: são a última rede de
segurança. Para restaurar um banco PostgreSQL, use a opção **[3] Postgres** do
`scripts\restore.bat` (via `pg_restore` do arquivo `db.dump`) ou a opção
**[2] JSON**, que funciona nos dois motores.

---

## Estrutura do projeto

```
controle_interno/
├── controle_interno/   # settings + urls raiz
├── core/               # cadastros (Procurador, Setor, Assunto, TipoParecer),
│   ├── services/       # git_backup (backup) + sync_git (sync multi-nó via Git)
│   │                   # + sync_supabase (hub central) + db (motor de banco)
│   ├── management/commands/  # backup_git, sync_git, sync_supabase, migrate_db_engine
│                       # autenticação, base template, importadores e backup
├── fazendaria/         # módulo Fazendária (modelo + CBVs + templates próprios)
├── geral/              # módulo Geral (idem)
├── packaging/          # instalador Windows (Inno Setup, NSSM, scripts .ps1)
├── scripts/
│   ├── backup.bat      # backup para Agendador de Tarefas
│   ├── sync.bat        # sincronização entre nós (Git) para Agendador de Tarefas
│   ├── sync_supabase.bat  # sincronização com o hub Supabase (Agendador)
│   ├── restore.bat     # restauracao interativa (SQLite, JSON ou Postgres)
│   └── runserver.bat   # script para servir via waitress
├── requirements.txt
├── .env.example
└── manage.py
```

---

## Testes

```powershell
python manage.py test
```

A suíte cobre:

- todos os parsers de importação das planilhas (variações reais de 2026);
- services e forms de cada módulo (filtros, validações, permissões por módulo);
- comando `backup_git` (clone, dump, commit, push, idempotência);
- exportação CSV/XLSX (cabeçalhos, anexos, formato XLSX abrindo no openpyxl);
- relatórios por módulo (KPIs, distribuição mensal, top procuradores/assuntos);
- busca global cross-módulo.

Total: **80 testes**.

---

## Solução de problemas

**"You don't have permission to access that port" ao usar 8000**
A porta 8000 é reservada em algumas instalações do Windows. Use `8088` (já
configurada nos scripts).

**Backup falha com `could not read Username for 'https://github.com'`**
Configure o credential manager (ver seção "Pré-requisitos" acima) e rode
`git ls-remote https://github.com/DanielRangel27/backups.git` uma vez para
salvar o PAT.

**Tema escuro não persiste**
O tema é salvo em cookie. Se o navegador rejeita cookies do site, a escolha
volta para "auto" a cada acesso.

**Como redefinir senha de um usuário**
```powershell
python manage.py changepassword <username>
```

---

## Atalhos no app

| O que | Onde |
| --- | --- |
| Dashboard inicial com últimos cadastros | `/painel/` |
| Relatório Fazendária (KPIs + barras) | `/painel/relatorios/fazendaria/` |
| Relatório Geral (KPIs + barras) | `/painel/relatorios/geral/` |
| Busca global por número de processo | barra no topo (ou `/painel/buscar/?q=...`) |
| Listagem Fazendária com filtros | `/fazendaria/` |
| Listagem Geral com filtros | `/geral/` |
| Exportar listagem filtrada (CSV) | botão "CSV" no topo de cada lista |
| Exportar listagem filtrada (XLSX) | botão "XLSX" no topo de cada lista |
| Cadastros mestres (admin) | `/admin/` (apenas staff) |
| Sincronização entre máquinas e conflitos | `/painel/sincronizacao/` (apenas staff) |
