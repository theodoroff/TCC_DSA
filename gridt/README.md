# gridT — núcleo do sistema (v0.1)

Backend da plataforma de manutenção B2B sob demanda descrita no PRD v1.1. Implementa as
regras de negócio que sustentam a tese: precificação dinâmica, match com contingência,
compliance do técnico, OS digital com evidências, split com escrow e faturamento consolidado.

## Rodar

```bash
cd gridt
pip install -r requirements.txt
export GRIDT_ADMIN_EMAIL=voce@gridt.com.br GRIDT_ADMIN_SENHA='troque-esta-senha'
uvicorn gridt.main:app --reload        # portal: http://localhost:8000  ·  API: /docs
python -m scripts.seed                 # dados de demonstração (outro terminal)
pytest                                 # testes
```

O banco padrão é SQLite (`gridt.db`). Para Postgres: `GRIDT_DATABASE_URL=postgresql+psycopg://...`.
O admin é criado na primeira subida a partir das duas variáveis acima.

Logins da demonstração (senha `demo-gridt-2026`): `gestor@cafedemo.com.br` (gestor, sem
alçada), `gerente@cafedemo.com.br` (alçada de R$ 600), `climatec@demo.com.br` (técnico).

## Portal do cliente (`/portal`)

Página única, sem build. Chamados com filtro e atualização a cada 15 s; novo chamado com
cotação ao vivo (preço detalhado, técnicos disponíveis, aviso de alçada); aprovação pelo
gestor; código de conclusão (OTP); garantia; equipamentos com histórico por QR; fatura mensal
por filial pronta para imprimir; equipe e alçadas (só o gestor).

## App do técnico (`/tecnico`)

Página web para celular (abre no navegador, sem loja de apps). Liga e desliga a
disponibilidade (envia o GPS a cada minuto enquanto disponível); ofertas com quanto o técnico
recebe, distância e recusa sem penalidade; serviço passo a passo: abrir no mapa, check-in por
GPS, fotos de antes e depois pela câmera com marca d'água gravada na imagem (OS, data, hora,
GPS, técnico), laudo, peças e código do cliente; histórico do equipamento; perfil com
homologação por categoria e cadastro de certificações.

As fotos ficam em `GRIDT_UPLOAD_DIR` (padrão `uploads/`) e só são servidas a quem pode ver a OS.
Limitação conhecida: no navegador não dá para garantir que a foto veio da câmera; o app recusa
arquivos com mais de 5 minutos e o servidor valida horário e local. A garantia forte vem com o
app nativo.

## Financeiro (Asaas)

Sem as variáveis abaixo o gateway fica desligado e o sistema funciona com financeiro manual.

```bash
export GRIDT_ASAAS_API_KEY=...            # conta principal da gridT
export GRIDT_ASAAS_URL=https://api-sandbox.asaas.com/v3   # padrão; em produção, api.asaas.com
export GRIDT_ASAAS_ESCROW_WALLET=...      # walletId da subconta de escrow
export GRIDT_ASAAS_ESCROW_API_KEY=...     # chave da subconta de escrow
export GRIDT_ASAAS_WEBHOOK_TOKEN=...      # o mesmo token cadastrado no webhook do Asaas
```

Como o dinheiro anda:

| Momento | O que acontece |
| --- | --- |
| Técnico se cadastra | abre a subconta dele pelo app (ou o admin informa um walletId existente); sem conta, não é homologado |
| OS concluída (cliente avulso) | cobrança da OS, vencimento em 3 dias, cliente escolhe Pix, boleto ou cartão |
| Fim do mês (cliente consolidado) | `POST /admin/cobrancas/fechar-mes`: uma cobrança com todas as OS |
| Cliente paga | o split do Asaas manda o repasse a cada técnico e a retenção à subconta de escrow; a gridT fica com a taxa |
| Webhook `/webhooks/asaas` | marca a cobrança como paga, vencida, estornada ou cancelada |
| Job diário `POST /escrow/liberar` | após 90 dias, transfere a retenção do escrow ao técnico; em garantia feita por outro, paga o substituto. Só move dinheiro de cobrança paga |
| Asaas fora do ar | a OS conclui normalmente; a cobrança fica em `ERRO_ENVIO` e sai com `POST /admin/cobrancas/{id}/reenviar` |

**Antes de cobrar clientes reais**, validar no sandbox os pontos marcados `VALIDAR` em
`gridt/gateway.py`. O código foi escrito sem acesso à documentação oficial, que estava bloqueada
na rede de desenvolvimento:
- [ ] URL do sandbox e cabeçalhos (`access_token`, `User-Agent`)
- [ ] criação de cliente, cobrança com `split` (`walletId` + `fixedValue`) e o campo `invoiceUrl`
- [ ] criação de subconta (`/accounts`, campos obrigatórios e `walletId` na resposta)
- [ ] transferência entre contas Asaas por `walletId` usando a chave da subconta de escrow
- [ ] nomes dos eventos de webhook, cabeçalho `asaas-access-token` e status `CONFIRMED`/`RECEIVED`
- [ ] tarifas do Asaas cabem na taxa da gridT em Pix, boleto e cartão

## Perfis e acesso

| Perfil | Como nasce | Pode |
| --- | --- | --- |
| Cliente gestor | `POST /clientes` (cadastro público) | tudo da própria empresa, cadastrar solicitantes, aprovar qualquer valor |
| Cliente solicitante | criado pelo gestor | abrir chamados; acima da alçada vão para aprovação |
| Técnico | `POST /tecnicos` (cadastro público) | ver e aceitar só o que lhe foi ofertado; nunca vê o OTP |
| Admin | variáveis de ambiente | liberar escrow, marcar parceiro âncora |

Login por `POST /auth/login` → token Bearer de 7 dias (o banco guarda só o hash; senha com scrypt).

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

1. **App nativo** (React Native) para o técnico: câmera garantida, push e GPS em segundo plano.
2. **NFS-e**: nota do serviço emitida em nome do técnico e nota da taxa pela gridT.
3. **Armazenamento das fotos em nuvem** (S3) no lugar do disco local; upload de documentos das certificações.
4. **Notificações** de oferta ao técnico (push/WhatsApp) e expiração de ofertas.
5. **Conta**: recuperação de senha por e-mail, troca de senha e limite de tentativas de login.
6. **LGPD**: retenção e anonimização de evidências, mascaramento de rostos (PRD seção 11).
7. Distância por rota (Google Maps/Mapbox) no lugar da linha reta.
