"""Popula um banco de demonstração do piloto (HVAC, Paulista/Faria Lima).

Uso: python -m scripts.seed [URL]   (com o servidor rodando; padrão http://localhost:8000)

Logins criados (senha de todos: demo-gridt-2026):
  gestor@cafedemo.com.br    cliente, gestor sem limite de alçada
  gerente@cafedemo.com.br   cliente, alçada de R$ 600
  climatec@demo.com.br      técnico (e frio@ / ancora@)
"""

import sys

import httpx

API = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
SENHA = "demo-gridt-2026"


def cnpj(base12: str) -> str:
    pesos1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]

    def dv(p, w):
        r = sum(int(n) * k for n, k in zip(p, w)) % 11
        return "0" if r < 2 else str(11 - r)

    d1 = dv(base12, pesos1)
    return base12 + d1 + dv(base12 + d1, [6] + pesos1)


def entrar(c: httpx.Client, email: str) -> dict:
    token = c.post("/auth/login", json={"email": email, "senha": SENHA}).raise_for_status().json()["token"]
    return {"Authorization": f"Bearer {token}"}


def main():
    with httpx.Client(base_url=API) as c:
        cli = c.post("/clientes", json={
            "cnpj": cnpj("100000000001"), "razao_social": "Rede Café Paulista (demo)",
            "faturamento_consolidado": True, "responsavel": "Ana (Facilities)",
            "email": "gestor@cafedemo.com.br", "senha": SENHA}).raise_for_status().json()
        gestor = entrar(c, "gestor@cafedemo.com.br")
        c.post(f"/clientes/{cli['id']}/solicitantes", headers=gestor, json={
            "nome": "Bruno (gerente de loja)", "limite_centavos": 60_000,
            "email": "gerente@cafedemo.com.br", "senha": SENHA}).raise_for_status()

        ativos = [
            ("Split 36k BTU salão", "Paulista 1000", -23.5614, -46.6559),
            ("Câmara fria cozinha", "Paulista 1000", -23.5614, -46.6559),
            ("Cassete 24k BTU", "Faria Lima 3500", -23.5868, -46.6823),
        ]
        criados = []
        for desc, filial, lat, lng in ativos:
            a = c.post(f"/clientes/{cli['id']}/ativos", headers=gestor, json={
                "categoria": "HVAC", "descricao": desc, "filial": filial, "lat": lat, "lng": lng}).raise_for_status().json()
            criados.append(a)
            print(f"Ativo {a['id']} '{desc}' QR={a['codigo_qr']}")

        for base, nome, email, lat, lng in [
            ("200000000001", "Climatec MEI", "climatec@demo.com.br", -23.5600, -46.6580),
            ("300000000001", "Frio Total ME", "frio@demo.com.br", -23.5850, -46.6800),
            ("400000000001", "Ar Âncora Serviços", "ancora@demo.com.br", -23.6200, -46.7000),
        ]:
            t = c.post("/tecnicos", json={"cnpj": cnpj(base), "nome": nome, "categorias": ["HVAC"],
                                          "email": email, "senha": SENHA}).raise_for_status().json()
            h = entrar(c, email)
            for tipo in ("CFT", "NR10", "NR35"):
                c.post(f"/tecnicos/{t['id']}/certificacoes", headers=h,
                       json={"tipo": tipo, "numero": "DEMO", "validade": "2028-12-31"}).raise_for_status()
            conta = c.post(f"/tecnicos/{t['id']}/conta-recebimento", headers=h, json={
                "celular": "11999990000", "faturamento_mensal_centavos": 800_000, "endereco": "Av. Paulista",
                "numero": "1000", "bairro": "Bela Vista", "cep": "01310-100"})
            if conta.status_code not in (200, 503):  # 503 = gateway desligado: financeiro manual
                conta.raise_for_status()
            c.put(f"/tecnicos/{t['id']}/presenca", headers=h,
                  json={"disponivel": True, "lat": lat, "lng": lng}).raise_for_status()
            print(f"Técnico {t['id']} {nome} <{email}>")

        ch = c.post("/chamados", headers=entrar(c, "gerente@cafedemo.com.br"), json={
            "ativo_id": criados[0]["id"], "urgencia": "EMERGENCIAL",
            "descricao": "Ar parou no horário de almoço"}).raise_for_status().json()
        print(f"Chamado {ch['id']}: R$ {ch['preco_centavos'] / 100:.2f}, status {ch['status']}")
        print(f"\nPortal: {API}/portal/   API: {API}/docs   Senha: {SENHA}")


if __name__ == "__main__":
    main()
