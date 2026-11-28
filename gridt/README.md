# gridT — núcleo do sistema (v0.1)

Backend da plataforma de manutenção B2B sob demanda descrita no PRD v1.1. Implementa as
regras de negócio que sustentam a tese: precificação dinâmica, match com contingência,
compliance do técnico, OS digital com evidências, split com escrow e faturamento consolidado.

## Rodar

```bash
cd gridt
pip install -r requirements.txt
uvicorn gridt.main:app --reload        # API em http://localhost:8000/docs
python -m scripts.seed                 # dados de demonstração (outro terminal)
pytest                                 # 19 testes
```

O banco padrão é SQLite (`gridt.db`). Para Postgres: `GRIDT_DATABASE_URL=postgresql+psycopg://...`.

## Ciclo de uma OS

```
Cliente abre chamado (ativo via QR) ──► preço dinâmico ──► acima da alçada? ──► aprovação
                                                   │
                                                   ▼
             match: nível 0 raio base → 1 transbordo (+bônus) → 2 parceiro âncora → 3 suporte remoto
                                                   │
Técnico aceita (recusa sem penalidade) ──► check-in GPS (≤300 m) ──► fotos antes/depois (só câmera,
no local, no horário) ──► OTP do cliente ──► CONCLUÍDO ──► split + escrow de 90 dias
                                                   │
                     garantia ≤90 dias: preço zero, técnico original primeiro;
                     se outro atender, recebe a retenção do original
```

## Onde está cada regra do PRD

| PRD | Código |
| --- | --- |
| Precificação dinâmica (Módulo C) | `gridt/domain/pricing.py` |
| Matriz de contingência (seção 5) | `gridt/domain/matching.py` |
| Onboarding e compliance, CNPJ, NRs, CFT/CREA (Módulo B, risco 3) | `gridt/domain/compliance.py` |
| Split, take rate, seguro RC, escrow (risco 2, seção 12) | `gridt/domain/payments.py` |
| Alçadas, OS digital, evidências, OTP, garantia, fatura | `gridt/services.py` |
| Histórico por ativo via QR Code (moat) | `GET /ativos/qr/{codigo}` |

Parâmetros (base por categoria, fatores, raios, take rate 18%, retenção 8%) ficam no topo de
cada módulo de `domain/`: são a "tabela v1" do piloto e devem ser calibrados com OS reais.

## Ainda não feito (próximos passos)

1. **Autenticação e perfis** (cliente, técnico, admin). Hoje qualquer chamada vê tudo, inclusive o OTP.
2. **Integração de pagamento** (Asaas: subcontas e split) e **NFS-e** (técnico e plataforma).
3. **Upload real de fotos** (S3) com marca d'água; hoje só se registra a URL e os metadados.
4. **Notificações** de oferta ao técnico (push/WhatsApp) e expiração de ofertas.
5. **Apps**: portal do cliente (web) e app do técnico (React Native/Flutter) sobre esta API.
6. **LGPD**: retenção e anonimização de evidências, mascaramento de rostos (PRD seção 11).
7. Distância por rota (Google Maps/Mapbox) no lugar da linha reta.
