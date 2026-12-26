# PnW Unaligned Nation Monitor & Recruiter

Script independente e leve para **Politics & War** que monitora periodicamente as **nações mais recentes sem aliança** via GraphQL API v3 (`orderBy: ID DESC`, paginado com limite seguro) e envia mensagens automáticas de boas-vindas/recrutamento via API v1 (`/api/send-message/`).

Funciona em **loop Python puro no terminal** (sem precisar de Discord) ou com **log opcional em embeds no Discord** caso `DISCORD_TOKEN` e `ANNOUNCE_CHANNEL_ID` sejam preenchidos.

## Funcionalidades

- Consulta assíncrona (`aiohttp`) das nações mais recentes ordenadas por `ID DESC`, filtrando apenas nações sem aliança (`NOALLIANCE`) e fora de *vacation mode*.
- **Discord opcional:**
  - Se `DISCORD_TOKEN` estiver vazio, roda como loop Python puro no terminal, sem tentar conectar ao Discord.
  - Se `DISCORD_TOKEN` e `ANNOUNCE_CHANNEL_ID` estiverem preenchidos, envia um embed de log no Discord para cada nação processada.
- Envio de mensagem in-game via API v1 (`POST https://politicsandwar.com/api/send-message/?key={PNW_API_KEY}`) com suporte aos placeholders `%leader%` e `%nation%`.
- Proteções de segurança embutidas:
  - `state.json` com escrita atômica e **seed silencioso** no primeiro boot (não dispara mensagens retroativas para nações que já existiam antes de ligar o script).
  - `ENABLE_INGAME_DM=false` como trava inicial de *dry-run*.
  - Filtros `MIN_CITIES`, `MAX_CITIES` (`0` = sem limite), `IGNORE_NATION_ID` (padrão `6`), `MAX_MESSAGES_PER_CYCLE` (padrão `5`) e `SEND_DELAY_SECONDS` (padrão `2.0`).

## Instalação

Requer Python 3.10+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

> Se for rodar apenas em modo terminal (sem Discord), apenas `aiohttp` e `python-dotenv` são necessários.

## Configuração

Copie `.env.example` para `.env` (ou edite o `.env` existente) e preencha suas configurações:

```env
PNW_API_KEY=sua_chave_api_pnw
DISCORD_TOKEN=
ANNOUNCE_CHANNEL_ID=
POLL_INTERVAL_SECONDS=300
MIN_CITIES=0
MAX_CITIES=0
MAX_MESSAGES_PER_CYCLE=5
IGNORE_NATION_ID=6
ENABLE_INGAME_DM=false
SEND_DELAY_SECONDS=2.0
WELCOME_SUBJECT=Welcome to Politics & War, %leader%!
WELCOME_MESSAGE=Hello %leader%,\n\nWelcome to Politics & War! We saw %nation% is unaligned and would love to help you grow.
```

### Variáveis

| Variável | Obrigatória | Padrão | Descrição |
| --- | --- | --- | --- |
| `PNW_API_KEY` | Sim | — | Chave da API do Politics & War (leitura GraphQL v3 e envio v1). |
| `DISCORD_TOKEN` | Não | vazio | Se vazio, roda em loop puro no terminal sem Discord. |
| `ANNOUNCE_CHANNEL_ID` | Não | vazio | ID do canal/thread do Discord para embeds de log (usado junto com `DISCORD_TOKEN`). |
| `POLL_INTERVAL_SECONDS` | Não | `300` | Intervalo entre ciclos de consulta em segundos (mínimo `30`). |
| `MIN_CITIES` | Não | `0` | Mínimo de cidades exigido (`0` = sem mínimo). |
| `MAX_CITIES` | Não | `0` | Máximo de cidades permitido (`0` = sem limite; ex.: `3` para iniciantes). |
| `MAX_MESSAGES_PER_CYCLE` | Não | `5` | Máximo de nações notificadas por ciclo (`0` = ilimitado). As excedentes ficam para o próximo ciclo. |
| `IGNORE_NATION_ID` | Não | `6` | ID ou lista separada por vírgula de nações ignoradas (ex.: `6,12345`). |
| `ENABLE_INGAME_DM` | Não | `false` | Trava de segurança: enquanto `false`, apenas registra `[DRY-RUN]` no log. |
| `SEND_DELAY_SECONDS` | Não | `2.0` | Pausa em segundos entre envios consecutivos no mesmo ciclo. |
| `WELCOME_SUBJECT` | Para envio | vazio | Assunto da mensagem in-game (aceita `%leader%` e `%nation%`). |
| `WELCOME_MESSAGE` | Para envio | vazio | Corpo da mensagem in-game (aceita `%leader%`, `%nation%` e `\n` para quebras de linha). |

## Teste seguro (Dry-Run)

Mantenha `ENABLE_INGAME_DM=false` e execute:

```bash
python3 bot.py
```

- No **primeiro boot** (sem `state.json`), o script grava silenciosamente as nações recentes atuais e o `baseline_max_id` em `state.json`, sem enviar mensagens retroativas.
- Nos ciclos seguintes, novas nações sem aliança que passarem nos filtros geram um log `[DRY-RUN]` no terminal (e embed no Discord, se configurado) sem enviar DMs reais.

## Ativando envios reais in-game

Quando os logs estiverem corretos:

1. Preencha `WELCOME_SUBJECT` e `WELCOME_MESSAGE` no `.env`.
2. Altere `ENABLE_INGAME_DM=true` no `.env`.
3. Reinicie `python3 bot.py`.
