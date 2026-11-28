from datetime import timedelta

from .conftest import FARIA_LIMA, PAULISTA, gerar_cnpj


def _cenario(client, limite=None):
    cliente = client.post(
        "/clientes", json={"cnpj": gerar_cnpj("112223330001"), "razao_social": "Rede Café SP", "faturamento_consolidado": True}
    ).json()
    gerente = client.post(
        f"/clientes/{cliente['id']}/solicitantes", json={"nome": "Gerente Paulista", "limite_centavos": limite}
    ).json()
    ativo = client.post(
        f"/clientes/{cliente['id']}/ativos",
        json={"categoria": "HVAC", "descricao": "Split 36k BTU salão", "filial": "Paulista 1000", "lat": PAULISTA[0], "lng": PAULISTA[1]},
    ).json()
    return cliente, gerente, ativo


def _tecnico(client, base, lat, lng, certs=("CFT", "NR10", "NR35")):
    t = client.post("/tecnicos", json={"cnpj": gerar_cnpj(base), "nome": f"Téc {base}", "categorias": ["HVAC"]}).json()
    for c in certs:
        client.post(f"/tecnicos/{t['id']}/certificacoes", json={"tipo": c, "numero": "123", "validade": "2028-01-01"})
    client.put(f"/tecnicos/{t['id']}/presenca", json={"disponivel": True, "lat": lat, "lng": lng})
    return t


def _executar(client, relogio, chamado_id, tecnico_id):
    assert client.post(f"/chamados/{chamado_id}/aceitar", json={"tecnico_id": tecnico_id}).status_code == 200
    relogio.t += timedelta(minutes=40)
    r = client.post(f"/chamados/{chamado_id}/checkin", json={"tecnico_id": tecnico_id, "lat": PAULISTA[0], "lng": PAULISTA[1]})
    assert r.status_code == 200, r.text
    for tipo in ("ANTES", "DEPOIS"):
        relogio.t += timedelta(minutes=5)
        r = client.post(
            f"/chamados/{chamado_id}/evidencias",
            json={"tecnico_id": tecnico_id, "tipo": tipo, "url": f"s3://os/{chamado_id}/{tipo}.jpg",
                  "lat": PAULISTA[0], "lng": PAULISTA[1], "capturada_em": relogio.t.isoformat(), "origem": "CAMERA"},
        )
        assert r.status_code == 201, r.text
    otp = client.get(f"/chamados/{chamado_id}/otp").json()["otp"]
    r = client.post(
        f"/chamados/{chamado_id}/concluir",
        json={"tecnico_id": tecnico_id, "otp": otp, "laudo": "Limpeza e recarga de gás", "pecas": ["Capacitor 35uF"]},
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_fluxo_completo_da_os(client, relogio):
    cliente, gerente, ativo = _cenario(client)
    sem_nr35 = _tecnico(client, "222333440001", *PAULISTA, certs=("CFT", "NR10"))
    perto = _tecnico(client, "333444550001", -23.5620, -46.6560)
    _tecnico(client, "444555660001", *FARIA_LIMA)

    comp = client.get(f"/tecnicos/{sem_nr35['id']}/compliance").json()
    assert comp[0]["homologado"] is False and comp[0]["pendencias"] == ["NR35 ausente"]

    r = client.post("/chamados", json={"solicitante_id": gerente["id"], "ativo_id": ativo["id"],
                                       "urgencia": "EMERGENCIAL", "descricao": "Ar parou, salão a 30 °C"})
    assert r.status_code == 201
    chamado = r.json()
    assert chamado["status"] == "ABERTO"
    assert "otp" not in chamado
    ofertados = [o["tecnico_id"] for o in chamado["ofertas"]]
    assert sem_nr35["id"] not in ofertados and ofertados[0] == perto["id"]
    assert chamado["preco_centavos"] == round(35_000 * 1.35 * 1.6)

    os_ = _executar(client, relogio, chamado["id"], perto["id"])
    assert os_["status"] == "CONCLUIDO"
    pg = os_["pagamento"]
    assert pg["taxa_plataforma"] + pg["repasse_tecnico"] == pg["valor_cliente"]
    assert pg["status_escrow"] == "RETIDO"

    hist = client.get(f"/ativos/qr/{ativo['codigo_qr']}").json()
    assert hist["intervencoes"][0]["pecas"] == ["Capacitor 35uF"]

    fat = client.get(f"/clientes/{cliente['id']}/fatura", params={"inicio": "2026-12-01", "fim": "2026-12-31"}).json()
    assert fat["total_centavos"] == chamado["preco_centavos"]
    assert fat["filiais"][0]["filial"] == "Paulista 1000"


def test_alcada_exige_aprovacao(client):
    cliente, gerente, ativo = _cenario(client, limite=30_000)
    _tecnico(client, "333444550001", *PAULISTA)
    diretor = client.post(f"/clientes/{cliente['id']}/solicitantes", json={"nome": "Diretor", "limite_centavos": None}).json()

    chamado = client.post("/chamados", json={"solicitante_id": gerente["id"], "ativo_id": ativo["id"],
                                             "urgencia": "MESMO_DIA", "descricao": "Pingando água"}).json()
    assert chamado["status"] == "AGUARDANDO_APROVACAO" and chamado["ofertas"] == []

    r = client.post(f"/chamados/{chamado['id']}/aprovar", json={"aprovador_id": gerente["id"]})
    assert r.status_code == 403
    r = client.post(f"/chamados/{chamado['id']}/aprovar", json={"aprovador_id": diretor["id"]})
    assert r.json()["status"] == "ABERTO" and len(r.json()["ofertas"]) == 1


def test_evidencias_bloqueiam_galeria_e_local_errado(client, relogio):
    _, gerente, ativo = _cenario(client)
    t = _tecnico(client, "333444550001", *PAULISTA)
    c = client.post("/chamados", json={"solicitante_id": gerente["id"], "ativo_id": ativo["id"],
                                       "urgencia": "AGENDADO", "descricao": "Preventiva"}).json()
    client.post(f"/chamados/{c['id']}/aceitar", json={"tecnico_id": t["id"]})

    longe = client.post(f"/chamados/{c['id']}/checkin", json={"tecnico_id": t["id"], "lat": FARIA_LIMA[0], "lng": FARIA_LIMA[1]})
    assert longe.status_code == 422
    client.post(f"/chamados/{c['id']}/checkin", json={"tecnico_id": t["id"], "lat": PAULISTA[0], "lng": PAULISTA[1]})

    foto = {"tecnico_id": t["id"], "tipo": "ANTES", "url": "x.jpg", "lat": PAULISTA[0], "lng": PAULISTA[1],
            "capturada_em": relogio.t.isoformat(), "origem": "GALERIA"}
    assert client.post(f"/chamados/{c['id']}/evidencias", json=foto).status_code == 422
    foto["origem"] = "CAMERA"
    foto["capturada_em"] = (relogio.t - timedelta(days=1)).isoformat()
    assert client.post(f"/chamados/{c['id']}/evidencias", json=foto).status_code == 422

    sem_fotos = client.post(f"/chamados/{c['id']}/concluir", json={"tecnico_id": t["id"], "otp": "000000", "laudo": "ok"})
    assert sem_fotos.status_code == 422


def test_recusa_nao_penaliza_e_outro_aceita(client):
    _, gerente, ativo = _cenario(client)
    a = _tecnico(client, "333444550001", *PAULISTA)
    b = _tecnico(client, "444555660001", *FARIA_LIMA)
    c = client.post("/chamados", json={"solicitante_id": gerente["id"], "ativo_id": ativo["id"],
                                       "urgencia": "EMERGENCIAL", "descricao": "Parou"}).json()
    assert client.post(f"/chamados/{c['id']}/recusar", json={"tecnico_id": a["id"]}).status_code == 204
    assert client.get(f"/tecnicos/{a['id']}/ofertas").json() == []
    assert client.post(f"/chamados/{c['id']}/aceitar", json={"tecnico_id": b["id"]}).json()["status"] == "ATRIBUIDO"
    assert client.post(f"/chamados/{c['id']}/aceitar", json={"tecnico_id": a["id"]}).status_code == 409


def test_suporte_remoto_e_rematch(client):
    _, gerente, ativo = _cenario(client)
    c = client.post("/chamados", json={"solicitante_id": gerente["id"], "ativo_id": ativo["id"],
                                       "urgencia": "EMERGENCIAL", "descricao": "Parou"}).json()
    assert c["nivel_contingencia"] == 3 and c["suporte_remoto"] is True

    _tecnico(client, "333444550001", *PAULISTA)
    r = client.post(f"/chamados/{c['id']}/rematch").json()
    assert r["nivel_contingencia"] == 0 and len(r["ofertas"]) == 1 and r["suporte_remoto"] is False


def test_garantia_paga_substituto_com_escrow_e_escrow_libera_em_90_dias(client, relogio):
    _, gerente, ativo = _cenario(client)
    a = _tecnico(client, "333444550001", *PAULISTA)
    c = client.post("/chamados", json={"solicitante_id": gerente["id"], "ativo_id": ativo["id"],
                                       "urgencia": "AGENDADO", "descricao": "Preventiva"}).json()
    os1 = _executar(client, relogio, c["id"], a["id"])
    retencao = os1["pagamento"]["retencao_escrow"]

    # Técnico original fica indisponível; outro assume o retorno.
    client.put(f"/tecnicos/{a['id']}/presenca", json={"disponivel": False, "lat": PAULISTA[0], "lng": PAULISTA[1]})
    b = _tecnico(client, "444555660001", -23.5620, -46.6560)
    relogio.t += timedelta(days=10)
    ret = client.post(f"/chamados/{c['id']}/garantia", json={"descricao": "Voltou a pingar"}).json()
    assert ret["preco_centavos"] == 0 and ret["garantia_de_id"] == c["id"]
    assert [o["tecnico_id"] for o in ret["ofertas"]] == [b["id"]]
    assert client.get(f"/tecnicos/{b['id']}/ofertas").json()[0]["id"] == ret["id"]

    os2 = _executar(client, relogio, ret["id"], b["id"])
    assert os2["pagamento"]["repasse_tecnico"] == retencao
    assert client.get(f"/chamados/{c['id']}").json()["pagamento"]["status_escrow"] == "USADO_EM_GARANTIA"

    relogio.t += timedelta(days=100)
    assert client.post("/escrow/liberar").json() == []
    assert client.post(f"/chamados/{c['id']}/garantia", json={"descricao": "tarde"}).status_code == 409


def test_escrow_liberado_apos_prazo(client, relogio):
    _, gerente, ativo = _cenario(client)
    a = _tecnico(client, "333444550001", *PAULISTA)
    c = client.post("/chamados", json={"solicitante_id": gerente["id"], "ativo_id": ativo["id"],
                                       "urgencia": "AGENDADO", "descricao": "Preventiva"}).json()
    _executar(client, relogio, c["id"], a["id"])
    relogio.t += timedelta(days=89)
    assert client.post("/escrow/liberar").json() == []
    relogio.t += timedelta(days=2)
    liberados = client.post("/escrow/liberar").json()
    assert len(liberados) == 1 and liberados[0]["status_escrow"] == "LIBERADO"


def test_cadastros_rejeitam_cnpj_invalido(client):
    assert client.post("/clientes", json={"cnpj": "11222333000180", "razao_social": "X"}).status_code == 422
    assert client.post("/tecnicos", json={"cnpj": "123", "nome": "Y", "categorias": ["HVAC"]}).status_code == 422
