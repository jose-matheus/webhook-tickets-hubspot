# Webhook de atendimento → tickets no HubSpot

API em **Python + FastAPI**, publicada na **Vercel**, que transforma cada atendimento encerrado na
plataforma de suporte (Chatwoot) em um **ticket no HubSpot**, com tempos de SLA calculados,
empresa associada e o parecer do analista como nota. Substituiu um fluxo do Zapier.

> Projeto real, feito no trabalho. Nome da empresa (aqui "Acme"), domínios (`exemplo.com.br`), ids e nomes de pessoas foram trocados por valores de exemplo.

## Como funciona

1. O Chatwoot chama `POST /webhook/atendimento` quando uma conversa é resolvida.
2. A API ignora qualquer outro evento.
3. Calcula os três SLAs da conversa (primeira resposta, próxima resposta e resolução) a partir do
   limite configurado e do tempo que sobrou, no formato "X minutos e Y segundos". Valor negativo
   indica SLA estourado.
4. Cria o ticket no HubSpot com assunto, descrição, produto, etapa, time, link do atendimento e os SLAs.
   Campos vazios não são enviados, para não apagar dados.
5. Associa o ticket à empresa (`id_empresa` vindo do contato).
6. Cria uma nota com o parecer do analista, já associada ao ticket.
7. Se o HubSpot recusar algo, responde `502` com a mensagem do HubSpot, para aparecer no log do Chatwoot.

```
Chatwoot ──webhook──► FastAPI (Vercel) ──► HubSpot: ticket ─► associação com empresa ─► nota
```

## Rotas

| Método | Rota | O que faz |
|---|---|---|
| POST | `/webhook/atendimento` | recebe o evento do Chatwoot |
| GET | `/health` | verificação de funcionamento |

## Configuração

| Variável | O que é |
|---|---|
| `HUBSPOT_TOKEN` | token de app privado do HubSpot com escrita em tickets e notas |
| `WEBHOOK_TOKEN` | segredo que o Chatwoot envia em `?token=` na URL do webhook (ou no cabeçalho `X-Webhook-Token`). Sem ele configurado, o webhook recusa todas as chamadas |

O token é comparado em tempo constante (`hmac.compare_digest`), e chamadas sem ele recebem `401`.

## Como rodar

Requisitos: Python 3.11+.

```bash
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt uvicorn
export HUBSPOT_TOKEN=...                             # PowerShell: $env:HUBSPOT_TOKEN = "..."
export WEBHOOK_TOKEN=um-segredo-longo
uvicorn app:app --reload
```

Deploy: `vercel --prod` (a Vercel detecta o `app` FastAPI em `app.py`).

## Testes

```bash
pytest
```

10 testes: token ausente, errado ou não configurado (401), token na URL, cálculo de SLA, eventos
ignorados, fluxo completo, atendimento sem empresa e sem parecer, e erro do HubSpot virando 502. As chamadas ao HubSpot são simuladas; nenhum token é necessário.
