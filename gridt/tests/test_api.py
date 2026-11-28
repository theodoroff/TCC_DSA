from datetime import timedelta

from .conftest import FARIA_LIMA, PAULISTA, gerar_cnpj

SENHA = "senha-forte-123"


def entrar(client, email, senha=SENHA):
    r = client.post("/auth/login", json={"email": email, "senha": senha})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _cenario(client, limite=None, base="112223330001", email="gestor@cafe.com", consolidado=True):
    """Cliente + gestor (sem limite). Se `limite`, cria também um gerente com alçada."""
    cliente = client.post("/clientes", json={
        "cnpj": gerar_cnpj(base), "razao_social": "Rede Café SP", "faturamento_consolidado": consolidado,
        "responsavel": "Gestora Facilities", "email": email, "senha": SENHA,
    }).json()
    gestor = entrar(client, email)
    quem_abre = gestor
    if limite is not None:
        r = client.post(f"/clientes/{cliente['id']}/solicitantes", headers=gestor, json={
            "nome": "Gerente Paulista", "limite_centavos": limite, "email": f"gerente.{email}", "senha": SENHA})
        assert r.status_code == 201, r.text
        quem_abre = entrar(client, f"gerente.{email}")
    ativo = client.post(f"/clientes/{cliente['id']}/ativos", headers=gestor, json={
        "categoria": "HVAC", "descricao": "Split 36k BTU salão", "filial": "Paulista 1000",
        "lat": PAULISTA[0], "lng": PAULISTA[1]}).json()
    return cliente, gestor, quem_abre, ativo


def _tecnico(client, admin, base, lat, lng, certs=("CFT", "NR10", "NR35")):
    email = f"tec{base}@x.com"
    t = client.post("/tecnicos", json={"cnpj": gerar_cnpj(base), "nome": f"Téc {base}",
                                       "categorias": ["HVAC"], "email": email, "senha": SENHA}).json()
    h = entrar(client, email)
    for c in certs:
        client.post(f"/tecnicos/{t['id']}/certificacoes", headers=h,
                    json={"tipo": c, "numero": "123", "validade": "2028-01-01"})
    client.put(f"/tecnicos/{t['id']}/presenca", headers=h, json={"disponivel": True, "lat": lat, "lng": lng})
    t["h"] = h
    return t


def _abrir(client, h, ativo, urgencia="EMERGENCIAL", descricao="Ar parou"):
    r = client.post("/chamados", headers=h, json={"ativo_id": ativo["id"], "urgencia": urgencia, "descricao": descricao})
    assert r.status_code == 201, r.text
    return r.json()


def _executar(client, relogio, chamado_id, tec, cliente_h):
    h = tec["h"]
    assert client.post(f"/chamados/{chamado_id}/aceitar", headers=h).status_code == 200
    relogio.t += timedelta(minutes=40)
    r = client.post(f"/chamados/{chamado_id}/checkin", headers=h, json={"lat": PAULISTA[0], "lng": PAULISTA[1]})
    assert r.status_code == 200, r.text
    for tipo in ("ANTES", "DEPOIS"):
        relogio.t += timedelta(minutes=5)
        r = client.post(f"/chamados/{chamado_id}/evidencias", headers=h, json={
            "tipo": tipo, "url": f"s3://os/{chamado_id}/{tipo}.jpg", "lat": PAULISTA[0], "lng": PAULISTA[1],
            "capturada_em": relogio.t.isoformat(), "origem": "CAMERA"})
        assert r.status_code == 201, r.text
    otp = client.get(f"/chamados/{chamado_id}/otp", headers=cliente_h).json()["otp"]
    r = client.post(f"/chamados/{chamado_id}/concluir", headers=h,
                    json={"otp": otp, "laudo": "Limpeza e recarga de gás", "pecas": ["Capacitor 35uF"]})
    assert r.status_code == 200, r.text
    return r.json()


def test_fluxo_completo_da_os(client, relogio, admin):
    cliente, gestor, _, ativo = _cenario(client)
    sem_nr35 = _tecnico(client, admin, "222333440001", *PAULISTA, certs=("CFT", "NR10"))
    perto = _tecnico(client, admin, "333444550001", -23.5620, -46.6560)
    _tecnico(client, admin, "444555660001", *FARIA_LIMA)

    comp = client.get(f"/tecnicos/{sem_nr35['id']}/compliance", headers=sem_nr35["h"]).json()
    assert comp[0]["homologado"] is False and comp[0]["pendencias"] == ["NR35 ausente"]

    chamado = _abrir(client, gestor, ativo, descricao="Ar parou, salão a 30 °C")
    assert chamado["status"] == "ABERTO" and "otp" not in chamado
    ofertados = [o["tecnico_id"] for o in chamado["ofertas"]]
    assert sem_nr35["id"] not in ofertados and ofertados[0] == perto["id"]
    assert chamado["preco_centavos"] == round(35_000 * 1.35 * 1.6)

    os_ = _executar(client, relogio, chamado["id"], perto, gestor)
    pg = os_["pagamento"]
    assert os_["status"] == "CONCLUIDO" and pg["status_escrow"] == "RETIDO"
    assert pg["taxa_plataforma"] + pg["repasse_tecnico"] == pg["valor_cliente"]

    hist = client.get(f"/ativos/qr/{ativo['codigo_qr']}", headers=perto["h"]).json()
    assert hist["intervencoes"][0]["pecas"] == ["Capacitor 35uF"]

    fat = client.get(f"/clientes/{cliente['id']}/fatura", headers=gestor,
                     params={"inicio": "2026-12-01", "fim": "2026-12-31"}).json()
    assert fat["total_centavos"] == chamado["preco_centavos"]
    assert fat["filiais"][0]["filial"] == "Paulista 1000"
    assert [c["id"] for c in client.get(f"/clientes/{cliente['id']}/chamados", headers=gestor).json()] == [chamado["id"]]


def test_alcada_exige_aprovacao_do_gestor(client, admin):
    _, gestor, gerente, ativo = _cenario(client, limite=30_000)
    _tecnico(client, admin, "333444550001", *PAULISTA)

    chamado = _abrir(client, gerente, ativo, urgencia="MESMO_DIA", descricao="Pingando água")
    assert chamado["status"] == "AGUARDANDO_APROVACAO" and chamado["ofertas"] == []

    assert client.post(f"/chamados/{chamado['id']}/aprovar", headers=gerente).status_code == 403
    r = client.post(f"/chamados/{chamado['id']}/aprovar", headers=gestor)
    assert r.json()["status"] == "ABERTO" and len(r.json()["ofertas"]) == 1


def test_evidencias_bloqueiam_galeria_e_local_errado(client, relogio, admin):
    _, gestor, _, ativo = _cenario(client)
    t = _tecnico(client, admin, "333444550001", *PAULISTA)
    c = _abrir(client, gestor, ativo, urgencia="AGENDADO", descricao="Preventiva")
    client.post(f"/chamados/{c['id']}/aceitar", headers=t["h"])

    longe = client.post(f"/chamados/{c['id']}/checkin", headers=t["h"], json={"lat": FARIA_LIMA[0], "lng": FARIA_LIMA[1]})
    assert longe.status_code == 422
    client.post(f"/chamados/{c['id']}/checkin", headers=t["h"], json={"lat": PAULISTA[0], "lng": PAULISTA[1]})

    foto = {"tipo": "ANTES", "url": "x.jpg", "lat": PAULISTA[0], "lng": PAULISTA[1],
            "capturada_em": relogio.t.isoformat(), "origem": "GALERIA"}
    assert client.post(f"/chamados/{c['id']}/evidencias", headers=t["h"], json=foto).status_code == 422
    foto |= {"origem": "CAMERA", "capturada_em": (relogio.t - timedelta(days=1)).isoformat()}
    assert client.post(f"/chamados/{c['id']}/evidencias", headers=t["h"], json=foto).status_code == 422

    sem_fotos = client.post(f"/chamados/{c['id']}/concluir", headers=t["h"], json={"otp": "000000", "laudo": "ok"})
    assert sem_fotos.status_code == 422


def test_recusa_nao_penaliza_e_outro_aceita(client, admin):
    _, gestor, _, ativo = _cenario(client)
    a = _tecnico(client, admin, "333444550001", *PAULISTA)
    b = _tecnico(client, admin, "444555660001", *FARIA_LIMA)
    c = _abrir(client, gestor, ativo)
    assert client.post(f"/chamados/{c['id']}/recusar", headers=a["h"]).status_code == 204
    assert client.get(f"/tecnicos/{a['id']}/ofertas", headers=a["h"]).json() == []
    assert client.post(f"/chamados/{c['id']}/aceitar", headers=b["h"]).json()["status"] == "ATRIBUIDO"
    assert client.post(f"/chamados/{c['id']}/aceitar", headers=a["h"]).status_code == 409


def test_suporte_remoto_e_rematch(client, admin):
    _, gestor, _, ativo = _cenario(client)
    c = _abrir(client, gestor, ativo)
    assert c["nivel_contingencia"] == 3 and c["suporte_remoto"] is True

    _tecnico(client, admin, "333444550001", *PAULISTA)
    r = client.post(f"/chamados/{c['id']}/rematch", headers=gestor).json()
    assert r["nivel_contingencia"] == 0 and len(r["ofertas"]) == 1 and r["suporte_remoto"] is False


def test_garantia_paga_substituto_com_escrow(client, relogio, admin):
    _, gestor, _, ativo = _cenario(client)
    a = _tecnico(client, admin, "333444550001", *PAULISTA)
    c = _abrir(client, gestor, ativo, urgencia="AGENDADO", descricao="Preventiva")
    retencao = _executar(client, relogio, c["id"], a, gestor)["pagamento"]["retencao_escrow"]

    client.put(f"/tecnicos/{a['id']}/presenca", headers=a["h"], json={"disponivel": False, "lat": PAULISTA[0], "lng": PAULISTA[1]})
    b = _tecnico(client, admin, "444555660001", -23.5620, -46.6560)
    relogio.t += timedelta(days=10)
    gestor = entrar(client, "gestor@cafe.com")  # token de 7 dias expirou
    b["h"] = entrar(client, "tec444555660001@x.com")
    ret = client.post(f"/chamados/{c['id']}/garantia", headers=gestor, json={"descricao": "Voltou a pingar"}).json()
    assert ret["preco_centavos"] == 0 and ret["garantia_de_id"] == c["id"]
    assert [o["tecnico_id"] for o in ret["ofertas"]] == [b["id"]]

    os2 = _executar(client, relogio, ret["id"], b, gestor)
    assert os2["pagamento"]["repasse_tecnico"] == retencao
    assert client.get(f"/chamados/{c['id']}", headers=gestor).json()["pagamento"]["status_escrow"] == "USADO_EM_GARANTIA"

    relogio.t += timedelta(days=100)
    gestor = entrar(client, "gestor@cafe.com")
    assert client.post(f"/chamados/{c['id']}/garantia", headers=gestor, json={"descricao": "tarde"}).status_code == 409


def test_escrow_liberado_apos_prazo_so_pelo_admin(client, relogio, admin):
    _, gestor, _, ativo = _cenario(client)
    a = _tecnico(client, admin, "333444550001", *PAULISTA)
    c = _abrir(client, gestor, ativo, urgencia="AGENDADO", descricao="Preventiva")
    _executar(client, relogio, c["id"], a, gestor)

    assert client.post("/escrow/liberar", headers=gestor).status_code == 403
    relogio.t += timedelta(days=89)
    admin = entrar(client, "admin@gridt.com.br", "admin-senha-123")
    assert client.post("/escrow/liberar", headers=admin).json()["liberados"] == []
    relogio.t += timedelta(days=2)
    liberados = client.post("/escrow/liberar", headers=admin).json()["liberados"]
    assert len(liberados) == 1 and liberados[0]["status_escrow"] == "LIBERADO"


def test_cadastros_rejeitam_cnpj_invalido_e_email_repetido(client):
    base = {"razao_social": "X", "responsavel": "Y", "email": "a@b.com", "senha": SENHA}
    assert client.post("/clientes", json={**base, "cnpj": "11222333000180"}).status_code == 422
    assert client.post("/tecnicos", json={"cnpj": "123", "nome": "Y", "categorias": ["HVAC"],
                                          "email": "t@b.com", "senha": SENHA}).status_code == 422
    assert client.post("/clientes", json={**base, "cnpj": gerar_cnpj("112223330001")}).status_code == 201
    assert client.post("/clientes", json={**base, "cnpj": gerar_cnpj("998887770001")}).status_code == 409


# ---------- Acesso ----------

def test_sem_login_ou_senha_errada(client):
    _cenario(client)
    assert client.get("/clientes/1/ativos").status_code == 401
    assert client.get("/clientes/1/ativos", headers={"Authorization": "Bearer inventado"}).status_code == 401
    assert client.post("/auth/login", json={"email": "gestor@cafe.com", "senha": "errada!!"}).status_code == 401


def test_logout_invalida_token(client):
    _cenario(client)
    h = entrar(client, "gestor@cafe.com")
    assert client.get("/auth/eu", headers=h).json()["papel"] == "CLIENTE"
    client.post("/auth/logout", headers=h)
    assert client.get("/auth/eu", headers=h).status_code == 401


def test_token_expira(client, relogio):
    _cenario(client)
    h = entrar(client, "gestor@cafe.com")
    relogio.t += timedelta(days=8)
    assert client.get("/auth/eu", headers=h).status_code == 401


def test_cliente_nao_ve_dados_de_outro_cliente(client, admin):
    c1, g1, _, ativo1 = _cenario(client)
    c2, g2, _, _ = _cenario(client, base="556667770001", email="outro@loja.com")
    chamado = _abrir(client, g1, ativo1)

    assert client.get(f"/clientes/{c1['id']}/ativos", headers=g2).status_code == 403
    assert client.get(f"/clientes/{c1['id']}/fatura", headers=g2, params={"inicio": "2026-01-01", "fim": "2026-12-31"}).status_code == 403
    assert client.get(f"/chamados/{chamado['id']}", headers=g2).status_code == 403
    assert client.get(f"/chamados/{chamado['id']}/otp", headers=g2).status_code == 403
    assert client.get(f"/ativos/qr/{ativo1['codigo_qr']}", headers=g2).status_code == 403
    r = client.post("/chamados", headers=g2, json={"ativo_id": ativo1["id"], "urgencia": "AGENDADO", "descricao": "x"})
    assert r.status_code == 422


def test_tecnico_so_ve_o_que_foi_ofertado_e_nunca_o_otp(client, admin):
    _, gestor, _, ativo = _cenario(client)
    perto = _tecnico(client, admin, "333444550001", *PAULISTA)
    longe = _tecnico(client, admin, "444555660001", -23.70, -46.80)
    chamado = _abrir(client, gestor, ativo)

    assert client.get(f"/chamados/{chamado['id']}", headers=perto["h"]).status_code == 200
    assert client.get(f"/chamados/{chamado['id']}", headers=longe["h"]).status_code == 403
    assert client.get(f"/chamados/{chamado['id']}/otp", headers=perto["h"]).status_code == 403
    assert client.get(f"/ativos/qr/{ativo['codigo_qr']}", headers=perto["h"]).status_code == 403  # ainda não atribuído
    assert client.get(f"/tecnicos/{perto['id']}/ofertas", headers=longe["h"]).status_code == 403
    assert client.post(f"/chamados/{chamado['id']}/aceitar", headers=gestor).status_code == 403


def test_gerente_com_alcada_nao_cadastra_pessoas(client):
    cliente, _, gerente, _ = _cenario(client, limite=30_000)
    r = client.post(f"/clientes/{cliente['id']}/solicitantes", headers=gerente,
                    json={"nome": "Z", "limite_centavos": None, "email": "z@cafe.com", "senha": SENHA})
    assert r.status_code == 403


def test_parceiro_ancora_so_pelo_admin(client, admin):
    t = _tecnico(client, admin, "333444550001", *PAULISTA)
    assert client.patch(f"/admin/tecnicos/{t['id']}", headers=t["h"], json={"parceiro_ancora": True}).status_code == 403
    assert client.patch(f"/admin/tecnicos/{t['id']}", headers=admin, json={"parceiro_ancora": True}).json()["parceiro_ancora"]


def test_cotacao_antecipa_preco_e_alcada(client, admin):
    _, gestor, gerente, ativo = _cenario(client, limite=30_000)
    _tecnico(client, admin, "333444550001", *PAULISTA)
    corpo = {"ativo_id": ativo["id"], "urgencia": "MESMO_DIA", "descricao": "x"}
    cot = client.post("/chamados/cotacao", headers=gerente, json=corpo).json()
    assert cot["precisa_aprovacao"] is True and cot["tecnicos_disponiveis"] == 1
    aberto = client.post("/chamados", headers=gerente, json=corpo).json()
    assert aberto["preco_centavos"] == cot["preco_centavos"]
    assert aberto["ativo"]["descricao"] == "Split 36k BTU salão" and aberto["tecnico"] is None
    assert client.post("/chamados/cotacao", headers=gestor, json=corpo).json()["precisa_aprovacao"] is False


def test_portal_e_servido(client):
    assert client.get("/", follow_redirects=False).headers["location"] == "/portal/"
    r = client.get("/portal/")
    assert r.status_code == 200 and "Portal do Cliente" in r.text


# ---------- App do técnico ----------

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


def _foto(client, chamado_id, h, tipo, quando, corpo=JPEG, lat=PAULISTA[0], lng=PAULISTA[1]):
    return client.post(f"/chamados/{chamado_id}/evidencias/foto", headers={**h, "Content-Type": "image/jpeg"},
                       params={"tipo": tipo, "lat": lat, "lng": lng, "capturada_em": quando}, content=corpo)


def test_upload_de_foto_e_visualizacao_protegida(client, relogio, admin, tmp_path, monkeypatch):
    import gridt.main as gm
    monkeypatch.setattr(gm, "UPLOAD_DIR", tmp_path)
    _, gestor, _, ativo = _cenario(client)
    _, outro, _, _ = _cenario(client, base="556667770001", email="outro@loja.com")
    t = _tecnico(client, admin, "333444550001", *PAULISTA)
    c = _abrir(client, gestor, ativo, urgencia="AGENDADO")
    client.post(f"/chamados/{c['id']}/aceitar", headers=t["h"])
    client.post(f"/chamados/{c['id']}/checkin", headers=t["h"], json={"lat": PAULISTA[0], "lng": PAULISTA[1]})

    # Horário com fuso (como o navegador envia) é aceito; 11h em SP = 14h UTC.
    r = _foto(client, c["id"], t["h"], "ANTES", "2026-12-01T11:00:00-03:00")
    assert r.status_code == 201, r.text
    ev = r.json()
    assert client.get(f"/evidencias/{ev['id']}/foto", headers=gestor).content == JPEG
    assert client.get(f"/evidencias/{ev['id']}/foto", headers=outro).status_code == 403

    assert _foto(client, c["id"], t["h"], "DEPOIS", relogio.t.isoformat(), corpo=b"<html>").status_code == 415
    longe = _foto(client, c["id"], t["h"], "DEPOIS", relogio.t.isoformat(), lat=FARIA_LIMA[0], lng=FARIA_LIMA[1])
    assert longe.status_code == 422
    assert len(list(tmp_path.rglob("*.jpg"))) == 1  # a foto recusada não fica no disco


def test_tecnico_ve_quanto_recebe_e_local_do_equipamento(client, admin):
    _, gestor, _, ativo = _cenario(client)
    t = _tecnico(client, admin, "333444550001", *PAULISTA)
    c = _abrir(client, gestor, ativo, urgencia="AGENDADO")
    oferta = client.get(f"/tecnicos/{t['id']}/ofertas", headers=t["h"]).json()[0]
    assert oferta["repasse_estimado_centavos"] == c["preco_centavos"] - round(c["preco_centavos"] * 0.18)
    assert oferta["ativo"]["lat"] == PAULISTA[0]
    certs = client.get(f"/tecnicos/{t['id']}/certificacoes", headers=t["h"]).json()
    assert [x["tipo"] for x in certs] == ["CFT", "NR10", "NR35"]


def test_app_do_tecnico_e_servido(client):
    assert client.get("/tecnico/").status_code == 200
