"""Popula um banco de demonstração do piloto (HVAC, Paulista/Faria Lima).

Uso: python -m scripts.seed   (com o servidor rodando em http://localhost:8000)
"""

import sys

import httpx

API = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"


def cnpj(base12: str) -> str:
    pesos1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]

    def dv(p, w):
        r = sum(int(n) * k for n, k in zip(p, w)) % 11
        return "0" if r < 2 else str(11 - r)

    d1 = dv(base12, pesos1)
    return base12 + d1 + dv(base12 + d1, [6] + pesos1)


def main():
    with httpx.Client(base_url=API) as c:
        cli = c.post("/clientes", json={"cnpj": cnpj("100000000001"), "razao_social": "Rede Café Paulista (demo)",
                                        "faturamento_consolidado": True}).raise_for_status().json()
        gerente = c.post(f"/clientes/{cli['id']}/solicitantes",
                         json={"nome": "Gerente de loja", "limite_centavos": 60_000}).raise_for_status().json()
        c.post(f"/clientes/{cli['id']}/solicitantes", json={"nome": "Facilities (sem limite)", "limite_centavos": None})
        ativos = [
            ("Split 36k BTU salão", "Paulista 1000", -23.5614, -46.6559),
            ("Câmara fria cozinha", "Paulista 1000", -23.5614, -46.6559),
            ("Cassete 24k BTU", "Faria Lima 3500", -23.5868, -46.6823),
        ]
        ids = []
        for desc, filial, lat, lng in ativos:
            a = c.post(f"/clientes/{cli['id']}/ativos", json={"categoria": "HVAC", "descricao": desc,
                                                              "filial": filial, "lat": lat, "lng": lng}).raise_for_status().json()
            ids.append(a)
            print(f"Ativo {a['id']} '{desc}' QR={a['codigo_qr']}")

        tecnicos = [
            ("200000000001", "Climatec MEI", -23.5600, -46.6580, False),
            ("300000000001", "Frio Total ME", -23.5850, -46.6800, False),
            ("400000000001", "Ar Âncora Serviços", -23.6200, -46.7000, True),
        ]
        for base, nome, lat, lng, ancora in tecnicos:
            t = c.post("/tecnicos", json={"cnpj": cnpj(base), "nome": nome, "categorias": ["HVAC"],
                                          "parceiro_ancora": ancora}).raise_for_status().json()
            for tipo in ("CFT", "NR10", "NR35"):
                c.post(f"/tecnicos/{t['id']}/certificacoes", json={"tipo": tipo, "numero": "DEMO", "validade": "2028-12-31"})
            c.put(f"/tecnicos/{t['id']}/presenca", json={"disponivel": True, "lat": lat, "lng": lng})
            print(f"Técnico {t['id']} {nome}")

        ch = c.post("/chamados", json={"solicitante_id": gerente["id"], "ativo_id": ids[0]["id"],
                                       "urgencia": "EMERGENCIAL", "descricao": "Ar parou no horário de almoço"}).raise_for_status().json()
        print(f"Chamado {ch['id']}: R$ {ch['preco_centavos'] / 100:.2f}, status {ch['status']}, "
              f"ofertado a {[o['tecnico_id'] for o in ch['ofertas']]}")
        print(f"\nExplore em {API}/docs")


if __name__ == "__main__":
    main()
