"""Integração com o gateway, usando um Asaas falso que recebe as requisições reais do cliente HTTP."""

import json
from datetime import timedelta

import httpx
import pytest

from gridt.domain import cobranca as plano
from gridt.gateway import Asaas, Config, ConfigFiscal
from gridt.main import app, obter_gateway

from .conftest import FARIA_LIMA, PAULISTA, gerar_cnpj
from .test_api import SENHA, _abrir, _cenario, _executar, entrar

TOKEN_WEBHOOK = "segredo-do-webhook"


class AsaasFalso:
    def __init__(self):
        self.requisicoes: list[tuple[str, str, dict]] = []  # (chave, rota, corpo)
        self.fora_do_ar = False
        self._n = 0

    def _id(self, prefixo):
        self._n += 1
        return f"{prefixo}_{self._n:04d}"

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if self.fora_do_ar:
            raise httpx.ConnectError("fora do ar")
        corpo = json.loads(req.content or b"{}")
        rota = req.url.path.removeprefix("/v3")
        self.requisicoes.append((req.headers["access_token"], rota, corpo))
        if rota == "/customers":
            return httpx.Response(200, json={"id": self._id("cus")})
        if rota == "/payments":
            if sum(s["fixedValue"] for s in corpo["split"]) > corpo["value"]:
                return httpx.Response(400, json={"errors": [{"description": "split maior que o valor"}]})
            pid = self._id("pay")
            return httpx.Response(200, json={"id": pid, "status": "PENDING", "invoiceUrl": f"https://pague.exemplo/{pid}"})
        if rota == "/transfers":
            self.ultima_transferencia = self._id("tra")
            return httpx.Response(200, json={"id": self.ultima_transferencia, "status": "DONE"})
        if rota == "/invoices":
            self.ultima_nota = self._id("inv")
            return httpx.Response(200, json={"id": self.ultima_nota, "status": "SCHEDULED"})
        if rota == "/accounts":
            return httpx.Response(200, json={"walletId": self._id("wal"), "apiKey": "nao-guardar"})
        return httpx.Response(404, json={"errors": [{"description": "rota desconhecida"}]})

    def de(self, rota):
        return [(k, c) for k, r, c in self.requisicoes if r == rota]


@pytest.fixture
def asaas(client, monkeypatch):
    falso = AsaasFalso()
    config = Config(api_key="chave-principal", url="https://asaas.teste/v3", carteira_escrow="wal_escrow",
                    chave_escrow="chave-escrow", token_webhook=TOKEN_WEBHOOK)
    fiscal = ConfigFiscal("10.05", "Intermediação de negócios", iss=5.0)
    gw = Asaas(config, transporte=httpx.MockTransport(falso), fiscal=fiscal)
    falso.gw = gw
    app.dependency_overrides[obter_gateway] = lambda: gw
    monkeypatch.setattr("gridt.gateway.configurado", lambda: True)
    return falso


def _tecnico_com_conta(client, base, lat, lng):
    email = f"tec{base}@x.com"
    t = client.post("/tecnicos", json={"cnpj": gerar_cnpj(base), "nome": f"Téc {base}",
                                       "categorias": ["HVAC"], "email": email, "senha": SENHA}).json()
    h = entrar(client, email)
    for c in ("CFT", "NR10", "NR35"):
        client.post(f"/tecnicos/{t['id']}/certificacoes", headers=h, json={"tipo": c, "numero": "1", "validade": "2028-01-01"})
    comp = client.get(f"/tecnicos/{t['id']}/compliance", headers=h).json()
    assert comp[0]["pendencias"] == ["Conta de recebimento não cadastrada"]
    r = client.post(f"/tecnicos/{t['id']}/conta-recebimento", headers=h, json={
        "celular": "11999990000", "faturamento_mensal_centavos": 800_000, "endereco": "Rua A",
        "numero": "10", "bairro": "Bela Vista", "cep": "01310-100"})
    assert r.status_code == 200, r.text
    assert client.get(f"/tecnicos/{t['id']}/compliance", headers=h).json()[0]["homologado"] is True
    client.put(f"/tecnicos/{t['id']}/presenca", headers=h, json={"disponivel": True, "lat": lat, "lng": lng})
    return t | {"h": h, "carteira": r.json()["carteira_id"]}


_seq = iter(range(1, 10_000))


def _webhook(client, evento, recurso_id, token=TOKEN_WEBHOOK, evento_id=None):
    chave = "transfer" if evento.startswith("TRANSFER_") else "payment"
    corpo = {"id": evento_id or f"evt_{next(_seq)}", "event": evento, chave: {"id": recurso_id}}
    return client.post("/webhooks/asaas", headers={"asaas-access-token": token}, json=corpo)


def _gateway_id(client, gestor):
    return client.get("/clientes/1/cobrancas", headers=gestor).json()[0]["link_pagamento"].rsplit("/", 1)[1]


def _informar_nota(client, tec, numero="123"):
    nota = client.get(f"/tecnicos/{tec['id']}/notas", headers=tec["h"]).json()[0]
    r = client.post(f"/notas/{nota['id']}/informar", headers=tec["h"], json={"numero": numero})
    assert r.status_code == 200, r.text
    return r.json()


def _os_paga(client, relogio, asaas):
    """Cliente avulso, técnico com conta, OS concluída e cobrança paga."""
    _, gestor, _, ativo = _cenario(client, consolidado=False)
    tec = _tecnico_com_conta(client, "333444550001", *PAULISTA)
    c = _abrir(client, gestor, ativo, urgencia="AGENDADO")
    os_ = _executar(client, relogio, c["id"], tec, gestor)
    _webhook(client, "PAYMENT_RECEIVED", _gateway_id(client, gestor))
    return gestor, tec, c, os_


# ---------- Plano de split (puro) ----------

def test_split_soma_por_carteira_e_separa_escrow():
    itens = [plano.ItemCobranca("wal_a", 50_000, 37_720, 3_280),
             plano.ItemCobranca("wal_b", 30_000, 22_632, 1_968),
             plano.ItemCobranca("wal_a", 10_000, 7_544, 656)]
    p = plano.montar(itens, "wal_escrow")
    assert p.valor_total == 90_000
    assert {d.carteira: d.centavos for d in p.destinos} == {"wal_a": 45_264, "wal_b": 22_632, "wal_escrow": 5_904}
    assert p.fica_com_plataforma == 90_000 - 45_264 - 22_632 - 5_904
    assert str(plano.reais(45_264)) == "452.64"


# ---------- Fluxo com o gateway ----------

def test_os_avulsa_gera_cobranca_com_split_e_webhook_concilia(client, relogio, admin, asaas):
    _, gestor, _, ativo = _cenario(client, consolidado=False)
    tec = _tecnico_com_conta(client, "333444550001", *PAULISTA)
    assert asaas.de("/accounts")[0][1]["cpfCnpj"] == tec["cnpj"]

    c = _abrir(client, gestor, ativo, urgencia="AGENDADO")
    os_ = _executar(client, relogio, c["id"], tec, gestor)
    pg = os_["pagamento"]

    chave, cobranca = asaas.de("/payments")[0]
    assert chave == "chave-principal" and cobranca["billingType"] == "UNDEFINED"
    assert cobranca["value"] == c["preco_centavos"] / 100
    assert cobranca["externalReference"] == f"OS-{c['id']}"
    assert {s["walletId"]: s["fixedValue"] for s in cobranca["split"]} == {
        tec["carteira"]: pg["repasse_imediato"] / 100, "wal_escrow": pg["retencao_escrow"] / 100}

    cob = client.get("/clientes/1/cobrancas", headers=gestor).json()[0]
    assert cob["status"] == "PENDENTE" and cob["link_pagamento"].startswith("https://pague.exemplo/")
    assert cob["chamados"] == [c["id"]]

    assert _webhook(client, "PAYMENT_RECEIVED", "pay_x", token="errado").status_code == 401
    gateway_id = cob["link_pagamento"].rsplit("/", 1)[1]
    assert _webhook(client, "PAYMENT_CREATED", gateway_id).json()["resultado"] == "ignorado"
    assert _webhook(client, "PAYMENT_RECEIVED", gateway_id).status_code == 200
    _webhook(client, "PAYMENT_OVERDUE", gateway_id)  # atrasado: não pode desfazer o pagamento
    assert client.get("/clientes/1/cobrancas", headers=gestor).json()[0]["status"] == "PAGA"
    _informar_nota(client, tec)

    # 90 dias depois, a retenção sai do escrow (com a chave da subconta de escrow) para o técnico.
    relogio.t += timedelta(days=91)
    admin = entrar(client, "admin@gridt.com.br", "admin-senha-123")
    r = client.post("/escrow/liberar", headers=admin).json()
    assert r["transferencias_feitas"] == 1 and len(r["liberados"]) == 1
    chave, transf = asaas.de("/transfers")[0]
    assert chave == "chave-escrow"
    assert transf == {"value": pg["retencao_escrow"] / 100, "walletId": tec["carteira"],
                      "externalReference": "gridT-PG-1"}  # id interno do pagamento da OS
    assert client.post("/escrow/liberar", headers=admin).json()["transferencias_feitas"] == 0  # não repete


def test_retencao_nao_sai_do_escrow_se_cliente_nao_pagou(client, relogio, admin, asaas):
    _, gestor, _, ativo = _cenario(client, consolidado=False)
    tec = _tecnico_com_conta(client, "333444550001", *PAULISTA)
    c = _abrir(client, gestor, ativo, urgencia="AGENDADO")
    _executar(client, relogio, c["id"], tec, gestor)
    relogio.t += timedelta(days=91)
    admin = entrar(client, "admin@gridt.com.br", "admin-senha-123")
    r = client.post("/escrow/liberar", headers=admin).json()
    assert len(r["liberados"]) == 1 and r["transferencias_feitas"] == 0 and asaas.de("/transfers") == []


def test_gateway_fora_do_ar_nao_impede_a_os_e_permite_reenvio(client, relogio, admin, asaas):
    _, gestor, _, ativo = _cenario(client, consolidado=False)
    tec = _tecnico_com_conta(client, "333444550001", *PAULISTA)
    c = _abrir(client, gestor, ativo, urgencia="AGENDADO")
    asaas.fora_do_ar = True
    assert _executar(client, relogio, c["id"], tec, gestor)["status"] == "CONCLUIDO"

    cob = client.get("/admin/cobrancas", headers=admin, params={"status": "ERRO_ENVIO"}).json()
    assert len(cob) == 1 and "indisponível" in cob[0]["erro"]

    asaas.fora_do_ar = False
    r = client.post(f"/admin/cobrancas/{cob[0]['id']}/reenviar", headers=admin).json()
    assert r["status"] == "PENDENTE" and r["erro"] is None
    assert client.post(f"/admin/cobrancas/{cob[0]['id']}/reenviar", headers=admin).status_code == 409


def test_fatura_consolidada_uma_cobranca_com_split_de_varios_tecnicos(client, relogio, admin, asaas):
    cliente = client.post("/clientes", json={
        "cnpj": gerar_cnpj("778889990001"), "razao_social": "Rede Grande", "faturamento_consolidado": True,
        "responsavel": "Gestor", "email": "gestor@rede.com", "senha": SENHA}).json()
    gestor = entrar(client, "gestor@rede.com")
    ativo = client.post(f"/clientes/{cliente['id']}/ativos", headers=gestor, json={
        "categoria": "HVAC", "descricao": "Split", "filial": "Paulista", "lat": PAULISTA[0], "lng": PAULISTA[1]}).json()
    a = _tecnico_com_conta(client, "333444550001", *PAULISTA)
    b = _tecnico_com_conta(client, "444555660001", *FARIA_LIMA)

    c1 = _abrir(client, gestor, ativo, urgencia="AGENDADO")
    os1 = _executar(client, relogio, c1["id"], a, gestor)
    client.put(f"/tecnicos/{a['id']}/presenca", headers=a["h"], json={"disponivel": False, "lat": 0, "lng": 0})
    c2 = _abrir(client, gestor, ativo, urgencia="MESMO_DIA")
    os2 = _executar(client, relogio, c2["id"], b, gestor)
    assert asaas.de("/payments") == []  # consolidado: nada é cobrado na conclusão

    r = client.post("/admin/cobrancas/fechar-mes", headers=admin, json={"cliente_id": cliente["id"], "mes": "2026-12"})
    assert r.status_code == 201, r.text
    assert sorted(r.json()["chamados"]) == [c1["id"], c2["id"]]
    _, cob = asaas.de("/payments")[0]
    assert cob["value"] == (c1["preco_centavos"] + c2["preco_centavos"]) / 100
    p1, p2 = os1["pagamento"], os2["pagamento"]
    assert {s["walletId"]: s["fixedValue"] for s in cob["split"]} == {
        a["carteira"]: p1["repasse_imediato"] / 100, b["carteira"]: p2["repasse_imediato"] / 100,
        "wal_escrow": (p1["retencao_escrow"] + p2["retencao_escrow"]) / 100}

    again = client.post("/admin/cobrancas/fechar-mes", headers=admin, json={"cliente_id": cliente["id"], "mes": "2026-12"})
    assert again.status_code == 409  # as OS já estão faturadas


def test_garantia_por_outro_tecnico_e_paga_pelo_escrow_depois_que_o_cliente_paga(client, relogio, admin, asaas):
    _, gestor, _, ativo = _cenario(client, consolidado=False)
    a = _tecnico_com_conta(client, "333444550001", *PAULISTA)
    c = _abrir(client, gestor, ativo, urgencia="AGENDADO")
    retencao = _executar(client, relogio, c["id"], a, gestor)["pagamento"]["retencao_escrow"]

    client.put(f"/tecnicos/{a['id']}/presenca", headers=a["h"], json={"disponivel": False, "lat": 0, "lng": 0})
    b = _tecnico_com_conta(client, "444555660001", -23.5620, -46.6560)
    ret = client.post(f"/chamados/{c['id']}/garantia", headers=gestor, json={"descricao": "Voltou"}).json()
    _executar(client, relogio, ret["id"], b, gestor)
    assert len(asaas.de("/payments")) == 1  # reatendimento não gera cobrança

    r = client.post("/escrow/liberar", headers=admin).json()
    assert r["transferencias_feitas"] == 0  # cliente ainda não pagou a OS original

    gateway_id = client.get("/clientes/1/cobrancas", headers=gestor).json()[0]["link_pagamento"].rsplit("/", 1)[1]
    _webhook(client, "PAYMENT_RECEIVED", gateway_id)
    assert client.post("/escrow/liberar", headers=admin).json()["transferencias_feitas"] == 1
    _, transf = asaas.de("/transfers")[0]
    assert transf["walletId"] == b["carteira"] and transf["value"] == retencao / 100


def test_rotas_do_gateway_sem_configuracao(client, admin):
    assert client.post("/webhooks/asaas", json={}).status_code == 503
    assert client.post("/admin/cobrancas/fechar-mes", headers=admin, json={"cliente_id": 1, "mes": "2026-12"}).status_code == 503



# ---------- Conciliação conforme a documentação do Asaas ----------

def test_evento_repetido_e_processado_uma_vez(client, relogio, asaas):
    gestor, _, _, _ = _os_paga(client, relogio, asaas)
    gid = _gateway_id(client, gestor)
    assert _webhook(client, "PAYMENT_REFUNDED", gid, evento_id="evt_dup").json()["resultado"] == "atualizado"
    assert _webhook(client, "PAYMENT_REFUNDED", gid, evento_id="evt_dup").json()["resultado"] == "repetido"


def test_chargeback_depois_de_paga_segura_o_escrow(client, relogio, asaas):
    gestor, _, _, _ = _os_paga(client, relogio, asaas)
    gid = _gateway_id(client, gestor)
    _webhook(client, "PAYMENT_CHARGEBACK_REQUESTED", gid)
    assert client.get("/clientes/1/cobrancas", headers=gestor).json()[0]["status"] == "CONTESTADA"
    _webhook(client, "PAYMENT_OVERDUE", gid)  # fora de ordem: ignorado
    assert client.get("/clientes/1/cobrancas", headers=gestor).json()[0]["status"] == "CONTESTADA"

    relogio.t += timedelta(days=91)
    admin = entrar(client, "admin@gridt.com.br", "admin-senha-123")
    tec_h = entrar(client, "tec333444550001@x.com")
    _informar_nota(client, {"id": 1, "h": tec_h})
    assert client.post("/escrow/liberar", headers=admin).json()["transferencias_feitas"] == 0

    _webhook(client, "PAYMENT_RECEIVED", gid)  # disputa vencida pela gridT
    assert client.post("/escrow/liberar", headers=admin).json()["transferencias_feitas"] == 1


def test_transferencia_que_falha_volta_para_a_fila(client, relogio, asaas):
    gestor, tec, _, _ = _os_paga(client, relogio, asaas)
    _informar_nota(client, tec)
    relogio.t += timedelta(days=91)
    admin = entrar(client, "admin@gridt.com.br", "admin-senha-123")
    assert client.post("/escrow/liberar", headers=admin).json()["transferencias_feitas"] == 1
    r = _webhook(client, "TRANSFER_FAILED", asaas.ultima_transferencia)
    assert r.json()["resultado"] == "transferencia_reaberta"
    assert client.post("/escrow/liberar", headers=admin).json()["transferencias_feitas"] == 1
    assert len(asaas.de("/transfers")) == 2


def test_alerta_de_split_bloqueado_aparece_na_cobranca(client, relogio, asaas):
    gestor, _, _, _ = _os_paga(client, relogio, asaas)
    _webhook(client, "PAYMENT_SPLIT_DIVERGENCE_BLOCK", _gateway_id(client, gestor))
    cob = client.get("/clientes/1/cobrancas", headers=gestor).json()[0]
    assert cob["status"] == "PAGA" and "divergência" in cob["erro"]


def test_split_sem_margem_para_a_tarifa_nao_e_enviado():
    item = plano.ItemCobranca("wal_a", 1_000, 950, 0)  # gridT ficaria com R$ 0,50
    try:
        plano.montar([item], "wal_escrow")
    except ValueError as e:
        assert "tarifa" in str(e)
    else:
        raise AssertionError("deveria recusar")



# ---------- Notas fiscais ----------

def test_pagamento_gera_nota_da_gridt_e_pendencia_do_tecnico(client, relogio, asaas):
    gestor, tec, c, os_ = _os_paga(client, relogio, asaas)
    pg = os_["pagamento"]

    _, nf = asaas.de("/invoices")[0]
    assert nf["customer"].startswith("cus_") and nf["value"] == pg["taxa_plataforma"] / 100
    assert nf["municipalServiceCode"] == "10.05" and nf["taxes"]["iss"] == 5.0
    assert nf["externalReference"].startswith("NF-")

    notas = client.get("/clientes/1/notas", headers=gestor).json()
    assert {n["tipo"]: n["status"] for n in notas} == {"PLATAFORMA": "AGENDADA", "SERVICO": "AGUARDANDO_EMISSAO"}
    assert sum(n["valor_centavos"] for n in notas) == c["preco_centavos"]  # notas somam o que o cliente pagou

    # Webhook repetido de pagamento não duplica notas.
    _webhook(client, "PAYMENT_RECEIVED", _gateway_id(client, gestor))
    assert len(client.get("/clientes/1/notas", headers=gestor).json()) == 2 and len(asaas.de("/invoices")) == 1

    # A prefeitura autoriza a nota da gridT.
    body = {"id": "evt_auth", "event": "INVOICE_AUTHORIZED",
            "invoice": {"id": asaas.ultima_nota, "number": "4521", "pdfUrl": "https://nf.exemplo/4521.pdf"}}
    r = client.post("/webhooks/asaas", headers={"asaas-access-token": TOKEN_WEBHOOK}, json=body)
    assert r.json()["resultado"] == "nota_atualizada"
    inv = next(n for n in client.get("/clientes/1/notas", headers=gestor).json() if n["tipo"] == "PLATAFORMA")
    assert (inv["status"], inv["numero"], inv["pdf_url"]) == ("AUTORIZADA", "4521", "https://nf.exemplo/4521.pdf")


def test_tecnico_recebe_dados_para_emitir_e_informa_a_nota(client, relogio, admin, asaas):
    gestor, tec, c, os_ = _os_paga(client, relogio, asaas)
    nota = client.get(f"/tecnicos/{tec['id']}/notas", headers=tec["h"]).json()[0]
    assert nota["tomador"]["razao_social"] == "Rede Café SP" and nota["tomador"]["email"] == "gestor@cafe.com"
    assert nota["codigo_servico_sugerido"] == "14.01"
    assert nota["valor_centavos"] == os_["pagamento"]["repasse_tecnico"]
    assert f"OS #{c['id']}" in nota["descricao"]

    assert client.post(f"/notas/{nota['id']}/informar", headers=gestor, json={"numero": "1"}).status_code == 403
    ruim = client.post(f"/notas/{nota['id']}/informar", headers=tec["h"], json={"numero": "1", "chave_acesso": "123"})
    assert ruim.status_code == 422

    # Sem a nota do técnico, a retenção não sai do escrow.
    relogio.t += timedelta(days=91)
    admin = entrar(client, "admin@gridt.com.br", "admin-senha-123")
    tec["h"] = entrar(client, "tec333444550001@x.com")
    assert client.post("/escrow/liberar", headers=admin).json()["transferencias_feitas"] == 0
    r = client.post(f"/notas/{nota['id']}/informar", headers=tec["h"], json={"numero": "77", "chave_acesso": "3" * 50})
    assert r.json()["status"] == "AUTORIZADA" and r.json()["chave_acesso"] == "3" * 50
    assert client.post("/escrow/liberar", headers=admin).json()["transferencias_feitas"] == 1


def test_sem_dados_fiscais_a_nota_da_gridt_espera_e_pode_ser_reenviada(client, relogio, admin, asaas):
    fiscal = asaas.gw.fiscal
    asaas.gw.fiscal = None
    gestor, _, _, _ = _os_paga(client, relogio, asaas)
    pend = client.get("/admin/notas", headers=admin, params={"status": "SEM_CONFIGURACAO"}).json()
    assert len(pend) == 1 and asaas.de("/invoices") == []

    asaas.gw.fiscal = fiscal
    r = client.post(f"/admin/notas/{pend[0]['id']}/reenviar", headers=admin).json()
    assert r["status"] == "AGENDADA" and len(asaas.de("/invoices")) == 1
    assert client.post(f"/admin/notas/{pend[0]['id']}/reenviar", headers=admin).status_code == 409
