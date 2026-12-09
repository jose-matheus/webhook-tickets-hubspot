"""
Integração Atendimento.Acme -> HubSpot (Tickets)
-----------------------------------------------------
Reproduz o fluxo que estava no Zapier:
  1. Recebe o webhook de "conversa resolvida" do atendimento.acme (Chatwoot)
  2. Calcula os tempos de SLA (mesma lógica do passo "Run Python")
  3. Cria o Ticket no HubSpot
  4. Associa o Ticket à Empresa (usando custom_attributes.id_empresa)
  5. Cria uma Nota (CRM Object) com o "Parecer do Analista" e associa ao Ticket

Antes de rodar:
  - pip install fastapi uvicorn httpx python-dotenv --break-system-packages
  - Defina a variável de ambiente HUBSPOT_TOKEN com o token do app privado do HubSpot
  - Defina WEBHOOK_TOKEN com um segredo longo e configure o webhook do Chatwoot como
    .../webhook/atendimento?token=<WEBHOOK_TOKEN>  (ou envie o cabeçalho X-Webhook-Token)
  - Ajuste os nomes internos das propriedades customizadas (marcados com TODO)
    conferindo em: GET https://api.hubapi.com/crm/v3/properties/tickets
"""

import hmac
import os
import logging
from typing import Any, Optional

import httpx
from fastapi import FastAPI, Request, HTTPException
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("acme-hubspot")

app = FastAPI(title="Acme -> HubSpot Ticket Integration")

HUBSPOT_TOKEN = os.environ.get("HUBSPOT_TOKEN", "")
HUBSPOT_BASE_URL = "https://api.hubapi.com"

# Pipeline/Stage padrão usados no fluxo (vistos no Zap: pipeline "0", stage "4")
DEFAULT_PIPELINE = "0"
DEFAULT_PIPELINE_STAGE = "4"

# associationTypeId padrão da HubSpot
ASSOC_TICKET_TO_COMPANY = 26
# "Association 228" era um tipo customizado visto no Zapier para Note -> Ticket.
# Confirme o número certo da sua conta em:
# GET /crm/v4/associations/notes/tickets/labels  (ou gerencie em Configurações > Objetos > Associações)
ASSOC_NOTE_TO_TICKET = 228  # TODO: confirmar esse valor na sua conta


# ---------- Utilidades de SLA (mesma lógica do "Run Python" do Zapier) ----------

def to_int(v: Any) -> int:
    try:
        return int(v) if v not in (None, "") else 0
    except (TypeError, ValueError):
        return 0


def format_mmss(total_seconds: int) -> str:
    sign = "-" if total_seconds < 0 else ""
    total_seconds = abs(total_seconds)
    minutos = total_seconds // 60
    segundos = total_seconds % 60
    return f"{sign}{minutos} minutos e {segundos} segundos"


def calcular_slas(sla: dict) -> dict:
    sla_frt_total = to_int(sla.get("sla_frt_total"))
    sla_frt_restante = to_int(sla.get("sla_frt_remaining"))
    sla_nrt_total = to_int(sla.get("sla_nrt_total"))
    sla_nrt_restante = to_int(sla.get("sla_nrt_remaining"))
    sla_rt_total = to_int(sla.get("sla_rt_total"))
    sla_rt_restante = to_int(sla.get("sla_rt_remaining"))

    return {
        "sla_frt": format_mmss(sla_frt_total - sla_frt_restante),
        "sla_nrt": format_mmss(sla_nrt_total - sla_nrt_restante),
        "sla_rt": format_mmss(sla_rt_total - sla_rt_restante),
    }


# ---------- Cliente HTTP para a API do HubSpot ----------

async def hubspot_request(method: str, path: str, json_body: Any) -> dict:
    if not HUBSPOT_TOKEN:
        raise RuntimeError("HUBSPOT_TOKEN não configurado no ambiente.")

    headers = {
        "Authorization": f"Bearer {HUBSPOT_TOKEN}",
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.request(
            method, f"{HUBSPOT_BASE_URL}{path}", headers=headers, json=json_body
        )
    if resp.status_code >= 400:
        logger.error("Erro HubSpot [%s %s]: %s", method, path, resp.text)
        resp.raise_for_status()
    return resp.json()


async def criar_ticket(payload: dict, slas: dict) -> str:
    """Cria o ticket e devolve o hs_object_id criado."""
    custom_attrs = payload.get("custom_attributes", {}) or {}
    meta = payload.get("meta", {}) or {}
    team = meta.get("team", {}) or {}
    messages = payload.get("messages") or [{}]
    first_message = messages[0]

    properties = {
        "subject": custom_attrs.get("assunto", f"Atendimento #{payload.get('id')}"),
        "hs_pipeline": DEFAULT_PIPELINE,
        "hs_pipeline_stage": DEFAULT_PIPELINE_STAGE,
        "source_type": "WHATSAPP",  # "Ticket information: Source" no Zap

        # --- Propriedades personalizadas (nomes internos confirmados via
        # GET /crm/v3/properties/tickets em 12/11) ---
        "atendimento_link": custom_attrs.get("link_do_atendimento", ""),
        "content": (
            f"{custom_attrs.get('assunto', '')} com status igual a {payload.get('status', '')}"
        ),
        "descricao_ticket": custom_attrs.get("descricao", ""),
        "etapa_ticket": custom_attrs.get("etapa", ""),
        "feature_ticket": custom_attrs.get("feature", ""),
        "plataforma": custom_attrs.get("plataforma", ""),
        "produto_ticket": custom_attrs.get("produto", ""),
        "situacao_ticket": custom_attrs.get("situacao", ""),
        "time_ticket": team.get("name", ""),
        # "acme_conversation_id": removido — não existe propriedade
        # equivalente cadastrada no HubSpot ainda. Crie uma propriedade
        # de ticket (ex: "ID da conversa Acme") e reative esta linha
        # com o nome interno correto, se quiser guardar esse dado.

        # --- SLAs calculados (equivalente ao passo "Run Python") ---
        "sla_frt": slas["sla_frt"],
        "sla_nrt": slas["sla_nrt"],
        "sla_rt": slas["sla_rt"],
    }

    # remove campos vazios para não sobrescrever com string vazia à toa
    properties = {k: v for k, v in properties.items() if v not in (None, "")}

    body = {"properties": properties}
    result = await hubspot_request("POST", "/crm/v3/objects/tickets", body)
    ticket_id = result["id"]
    logger.info("Ticket criado: %s", ticket_id)
    return ticket_id


async def associar_empresa(ticket_id: str, id_empresa: str) -> None:
    """Associa o ticket à empresa (associationTypeId 26 = Ticket -> Company)."""
    body = [
        {"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": ASSOC_TICKET_TO_COMPANY}
    ]
    await hubspot_request(
        "PUT",
        f"/crm/v4/objects/tickets/{ticket_id}/associations/companies/{id_empresa}",
        body,
    )
    logger.info("Ticket %s associado à empresa %s", ticket_id, id_empresa)


async def criar_nota(ticket_id: str, parecer: str) -> None:
    """Cria uma Note no HubSpot e já associa ao ticket."""
    if not parecer:
        return

    body = {
        "properties": {
            "hs_note_body": parecer,
            "hs_timestamp": None,  # será preenchido abaixo
        },
        "associations": [
            {
                "to": {"id": ticket_id},
                "types": [
                    {
                        "associationCategory": "HUBSPOT_DEFINED",
                        # TODO: confirme o associationTypeId de Note -> Ticket
                        # na sua conta (visto como "Association 228" no Zapier).
                        "associationTypeId": ASSOC_NOTE_TO_TICKET,
                    }
                ],
            }
        ],
    }
    import time

    body["properties"]["hs_timestamp"] = int(time.time() * 1000)

    await hubspot_request("POST", "/crm/v3/objects/notes", body)
    logger.info("Nota criada e associada ao ticket %s", ticket_id)


# ---------- Endpoint do Webhook ----------

def token_valido(request: Request) -> bool:
    """O webhook só aceita chamadas com o segredo certo (na URL ou no cabeçalho).
    Sem WEBHOOK_TOKEN configurado, recusa tudo: melhor parado do que aberto."""
    esperado = os.environ.get("WEBHOOK_TOKEN", "")
    if not esperado:
        return False
    recebido = request.headers.get("x-webhook-token") or request.query_params.get("token") or ""
    return hmac.compare_digest(recebido.encode(), esperado.encode())


@app.post("/webhook/atendimento")
async def webhook_atendimento(request: Request):
    if not token_valido(request):
        raise HTTPException(status_code=401, detail="token inválido")
    payload = await request.json()

    # Só processa eventos de conversa resolvida
    if payload.get("event") != "automation_event.conversation_resolved":
        return {"status": "ignored", "reason": "evento não é conversation_resolved"}

    applied_sla = payload.get("applied_sla", {}) or {}
    sla_input = {
        "sla_frt_total": applied_sla.get("sla_first_response_time_threshold"),
        "sla_frt_remaining": applied_sla.get("sla_frt_remaining"),
        "sla_nrt_total": applied_sla.get("sla_next_response_time_threshold"),
        "sla_nrt_remaining": applied_sla.get("sla_nrt_remaining"),
        "sla_rt_total": applied_sla.get("sla_resolution_time_threshold"),
        "sla_rt_remaining": applied_sla.get("sla_rt_remaining"),
    }
    slas = calcular_slas(sla_input)

    try:
        ticket_id = await criar_ticket(payload, slas)

        meta_sender = (payload.get("meta", {}) or {}).get("sender", {}) or {}
        id_empresa = (meta_sender.get("custom_attributes", {}) or {}).get("id_empresa")
        if id_empresa:
            await associar_empresa(ticket_id, str(id_empresa))
        else:
            logger.warning("Payload sem id_empresa — ticket %s ficou sem empresa associada.", ticket_id)

        custom_attrs = payload.get("custom_attributes", {}) or {}
        parecer = custom_attrs.get("parecer_do_analista", "")
        await criar_nota(ticket_id, parecer)

    except httpx.HTTPStatusError as e:
        logger.exception("Falha ao processar webhook da Acme")
        raise HTTPException(status_code=502, detail=f"Erro HubSpot: {e.response.text}")

    return {"status": "ok", "hubspot_ticket_id": ticket_id}


@app.get("/health")
async def health():
    return {"status": "ok"}
