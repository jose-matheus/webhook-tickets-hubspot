"""Testes do webhook. As chamadas ao HubSpot são substituídas por uma função falsa,
então nada sai da máquina e não é preciso token."""
import pytest
from fastapi.testclient import TestClient

import app as webhook


@pytest.fixture
def chamadas(monkeypatch):
    registro = []

    async def hubspot_falso(method, path, json_body):
        registro.append((method, path, json_body))
        if path == "/crm/v3/objects/tickets":
            return {"id": "T1"}
        return {}

    monkeypatch.setattr(webhook, "hubspot_request", hubspot_falso)
    return registro


SEGREDO = "segredo-de-teste-com-tamanho-razoavel"


@pytest.fixture
def cliente(monkeypatch):
    monkeypatch.setenv("WEBHOOK_TOKEN", SEGREDO)
    return TestClient(webhook.app, headers={"X-Webhook-Token": SEGREDO})


def test_sem_token_ou_token_errado_da_401(monkeypatch, chamadas):
    monkeypatch.setenv("WEBHOOK_TOKEN", SEGREDO)
    anonimo = TestClient(webhook.app)
    assert anonimo.post("/webhook/atendimento", json=payload()).status_code == 401
    assert anonimo.post("/webhook/atendimento?token=errado", json=payload()).status_code == 401
    assert chamadas == []


def test_token_na_url_funciona(monkeypatch, chamadas):
    monkeypatch.setenv("WEBHOOK_TOKEN", SEGREDO)
    resposta = TestClient(webhook.app).post(f"/webhook/atendimento?token={SEGREDO}", json=payload())
    assert resposta.status_code == 200


def test_sem_segredo_configurado_recusa_tudo(monkeypatch, chamadas):
    monkeypatch.delenv("WEBHOOK_TOKEN", raising=False)
    resposta = TestClient(webhook.app).post("/webhook/atendimento", json=payload(),
                                            headers={"X-Webhook-Token": ""})
    assert resposta.status_code == 401


def payload(**extra):
    base = {
        "event": "automation_event.conversation_resolved",
        "id": 42,
        "status": "resolved",
        "custom_attributes": {
            "assunto": "Dúvida sobre integração",
            "descricao": "Cliente não recebia leads",
            "produto": "Website",
            "parecer_do_analista": "Token expirado; gerado novo.",
        },
        "meta": {
            "team": {"name": "Suporte N1"},
            "sender": {"custom_attributes": {"id_empresa": 999}},
        },
        "applied_sla": {
            "sla_first_response_time_threshold": 600,
            "sla_frt_remaining": 150,
            "sla_next_response_time_threshold": 1200,
            "sla_nrt_remaining": 1300,
            "sla_resolution_time_threshold": 3600,
            "sla_rt_remaining": 0,
        },
    }
    base.update(extra)
    return base


def test_formatar_tempo():
    assert webhook.format_mmss(450) == "7 minutos e 30 segundos"
    assert webhook.format_mmss(-100) == "-1 minutos e 40 segundos"
    assert webhook.format_mmss(0) == "0 minutos e 0 segundos"


def test_calcular_slas_trata_vazios_como_zero():
    slas = webhook.calcular_slas({"sla_frt_total": "600", "sla_frt_remaining": None, "sla_nrt_total": "abc"})
    assert slas["sla_frt"] == "10 minutos e 0 segundos"
    assert slas["sla_nrt"] == "0 minutos e 0 segundos"
    assert slas["sla_rt"] == "0 minutos e 0 segundos"


def test_health(cliente):
    assert cliente.get("/health").json() == {"status": "ok"}


def test_ignora_eventos_que_nao_sao_conversa_resolvida(cliente, chamadas):
    resposta = cliente.post("/webhook/atendimento", json={"event": "message_created"})
    assert resposta.json()["status"] == "ignored"
    assert chamadas == []


def test_fluxo_completo_cria_ticket_associa_empresa_e_cria_nota(cliente, chamadas):
    resposta = cliente.post("/webhook/atendimento", json=payload())

    assert resposta.status_code == 200
    assert resposta.json() == {"status": "ok", "hubspot_ticket_id": "T1"}
    assert [c[:2] for c in chamadas] == [
        ("POST", "/crm/v3/objects/tickets"),
        ("PUT", "/crm/v4/objects/tickets/T1/associations/companies/999"),
        ("POST", "/crm/v3/objects/notes"),
    ]

    propriedades = chamadas[0][2]["properties"]
    assert propriedades["subject"] == "Dúvida sobre integração"
    assert propriedades["time_ticket"] == "Suporte N1"
    # FRT: 600 - 150 = 450 s; NRT estourado: 1200 - 1300 = -100 s; RT: 3600 s
    assert propriedades["sla_frt"] == "7 minutos e 30 segundos"
    assert propriedades["sla_nrt"] == "-1 minutos e 40 segundos"
    assert propriedades["sla_rt"] == "60 minutos e 0 segundos"
    # campos vazios não vão para o HubSpot
    assert "feature_ticket" not in propriedades

    nota = chamadas[2][2]
    assert nota["properties"]["hs_note_body"] == "Token expirado; gerado novo."
    assert nota["associations"][0]["to"] == {"id": "T1"}


def test_sem_empresa_e_sem_parecer_so_cria_o_ticket(cliente, chamadas):
    dados = payload(meta={"team": {}, "sender": {}})
    dados["custom_attributes"].pop("parecer_do_analista")

    resposta = cliente.post("/webhook/atendimento", json=dados)

    assert resposta.status_code == 200
    assert [c[1] for c in chamadas] == ["/crm/v3/objects/tickets"]


def test_erro_do_hubspot_vira_502(cliente, monkeypatch):
    import httpx

    async def hubspot_com_erro(method, path, json_body):
        requisicao = httpx.Request(method, "https://api.hubapi.com" + path)
        resposta = httpx.Response(400, request=requisicao, text='{"message":"Property values were not valid"}')
        raise httpx.HTTPStatusError("400", request=requisicao, response=resposta)

    monkeypatch.setattr(webhook, "hubspot_request", hubspot_com_erro)

    resposta = cliente.post("/webhook/atendimento", json=payload())

    assert resposta.status_code == 502
    assert "Property values were not valid" in resposta.json()["detail"]
