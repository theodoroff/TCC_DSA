# gridT — núcleo do sistema (v0.1)

Backend da plataforma de manutenção B2B sob demanda descrita no PRD v1.1. Implementa as
regras de negócio que sustentam a tese: precificação dinâmica, match com contingência,
compliance do técnico, OS digital com evidências, split com escrow e faturamento consolidado.

## Rodar (desenvolvimento)

```bash
cd gridt
pip install -r requirements-dev.txt
export GRIDT_ADMIN_EMAIL=voce@gridt.com.br GRIDT_ADMIN_SENHA='troque-esta-senha'
uvicorn gridt.main:app --reload        # portal: http://localhost:8000  ·  API: /docs
python -m scripts.seed                 # dados de demonstração (outro terminal)
pytest                                 # testes (SQLite em memória)
GRIDT_TESTE_DATABASE_URL=postgresql://usuario:senha@localhost/gridt_teste pytest   # contra Postgres
```

Em desenvolvimento o banco é SQLite (`gridt.db`) e as tabelas são criadas na hora. Com Postgres,
o esquema vem das migrações: `alembic upgrade head`. Ao mudar um modelo, gere a migração com
`alembic revision --autogenerate -m "descrição"` e revise o arquivo antes de versionar.

Logins da demonstração (senha `demo-gridt-2026`): `gestor@cafedemo.com.br` (gestor, sem
alçada), `gerente@cafedemo.com.br` (alçada de R$ 600), `climatec@demo.com.br` (técnico).

## Colocar no ar

O sistema sobe com `docker compose` em qualquer servidor Linux. Para o piloto, um VPS de 2 vCPU e
2 GB de RAM **em São Paulo** basta e mantém os dados no Brasil (LGPD).

| Serviço | O que faz |
| --- | --- |
| `caddy` | HTTPS automático (Let's Encrypt), cabeçalhos de segurança, redireciona HTTP para HTTPS |
| `api` | aplica as migrações e sobe a API, o portal (`/portal`) e o app do técnico (`/tecnico`) |
| `tarefas` | rotina diária às 06:00 (Brasília): libera retenções vencidas e transfere do escrow |
| `db` | Postgres 16, dados num volume |
| `backup` | `pg_dump` diário em `./backups`, mantém 14 dias |

Passo a passo:
1. Contratar o VPS (Ubuntu) e instalar o Docker: `curl -fsSL https://get.docker.com | sh`.
2. No DNS do domínio, criar um registro `A` (ex.: `app.gridt.com.br`) apontando para o IP do VPS.
   Liberar as portas 80 e 443 no firewall do provedor.
3. Copiar a pasta `gridt/` para o servidor (ou `git clone` do repositório).
4. `cp .env.exemplo .env` e preencher: domínio, senha do Postgres (`openssl rand -base64 32`), e-mail
   e senha do primeiro admin. Asaas e dados fiscais podem ficar em branco no início.
5. `docker compose up -d --build`. Em um minuto o portal está em `https://<domínio>/portal/` e o
   app do técnico em `https://<domínio>/tecnico/`.
6. Conferir: `docker compose ps` (tudo `Up`, a `api` como `healthy`) e `https://<domínio>/saude`.
7. No Asaas, cadastrar o webhook `https://<domínio>/webhooks/asaas` (ver a seção Financeiro).

Operação:
- Atualizar: `git pull && docker compose up -d --build` (as migrações rodam sozinhas na subida).
- Logs: `docker compose logs -f api` (ou `tarefas`, `caddy`).
- Rodar a rotina diária na hora: `docker compose exec tarefas python -m gridt.tarefas diaria`.
- Backups: copie `./backups` para fora do servidor (outro provedor ou armazenamento de objetos).
  Restaurar: `gunzip -c backups/<arquivo>.sql.gz | docker compose exec -T db psql -U gridt gridt`
  num banco vazio.
- As fotos das OS ficam no volume `fotos`; inclua-o na cópia de segurança do servidor.

Testado localmente com a pilha completa: migrações no Postgres, HTTPS e cabeçalhos pelo Caddy,
redirecionamento de HTTP, login, rotina diária, backup e restauração num banco novo, e
persistência após reinício.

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

A integração foi conferida com a documentação oficial (docs.asaas.com, nov/2026): cabeçalhos
`access_token` e `User-Agent`, URLs, cliente, cobrança com `split` (`walletId` + `fixedValue`),
subconta, transferência por `walletId`, eventos de webhook com `id` para idempotência e o
cabeçalho `asaas-access-token`.

**Configuração na conta Asaas (sandbox primeiro):**
1. Habilitar o Split na conta principal: Integrações > Segurança > Habilitar Split (confirmação por SMS).
   Sem isso toda cobrança com split é recusada (`invalid_action`).
2. Criar a subconta de escrow (`POST /v3/accounts`) e guardar o `walletId` e a chave dela.
   Não usar a "Conta Escrow" nativa do Asaas: ela retém 100% do recebimento da subconta até o fim
   da garantia, e o técnico ficaria 90 dias sem receber. Aqui só os 8% vão para o escrow.
3. Cadastrar o webhook `https://<domínio>/webhooks/asaas`, com o mesmo `authToken`, na conta
   principal (eventos `PAYMENT_*`) e na subconta de escrow (eventos `TRANSFER_*`).

**Só o sandbox confirma** (marcados `VALIDAR NO SANDBOX` em `gridt/gateway.py`):
- [ ] transferência da subconta de escrow para a subconta do técnico (o Asaas exige "vínculo" entre as contas)
- [ ] se a validação de saque por token deixa essas transferências pendentes; se sim, configurar o
      mecanismo de validação de saque via webhook
- [ ] tarifas reais da conta: o envio reserva até 5% + R$ 3 do valor para a tarifa, porque o split
      incide sobre o valor líquido e um split acima dele é bloqueado

Cobrança contestada (estorno em andamento ou chargeback) segura a retenção no escrow até a
disputa acabar. Cobrança excluída e restaurada no Asaas perde o split: o sistema registra o alerta
na cobrança e o repasse dela precisa ser feito à mão.

## Notas fiscais

Cada cobrança paga gera duas notas, que somadas dão o valor pago pelo cliente:

| Nota | Emitente | Valor | Como sai |
| --- | --- | --- | --- |
| Taxa de intermediação | gridT | soma das taxas da cobrança | automática pelo Asaas (`POST /v3/invoices`, avulsa ao cliente); status chega por webhook `INVOICE_*` |
| Serviço técnico | cada técnico | repasse + retenção dele | o técnico emite no Emissor Nacional de NFS-e com os dados que o app mostra e informa o número |

A retenção de 8% só sai do escrow depois que o técnico informa a nota daquele serviço.

Por que o técnico emite a própria nota: emitir pela API em nome da subconta dele exige usar a
chave de API da subconta, e o Asaas só mantém essas chaves para operações enquadradas como
**BaaS** ou subcontas de filiais com o mesmo prefixo de CNPJ. A mesma regra vale para a chave da
**subconta de escrow**: depois do período de avaliação, ela precisa desse enquadramento ou de uma
filial da gridT. Conversa comercial com o Asaas antes de produção.

**Definir com a contabilidade antes de produção** (configurado por `GRIDT_NF_*`, ver `gridt/gateway.py`):
- [ ] código de serviço da nota da gridT (intermediação) e alíquotas no regime da empresa
- [ ] código sugerido ao técnico (`14.01`, manutenção de máquinas e equipamentos) e se MEI pode prestar cada categoria
- [ ] se a nota do técnico deve ser pelo repasse (modelo atual) ou pelo valor cheio do serviço

Sem os dados fiscais configurados, a nota da gridT fica em `SEM_CONFIGURACAO` e sai depois com
`POST /admin/notas/{id}/reenviar`.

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
2. **Enquadramento BaaS no Asaas**: emitir a nota do técnico automaticamente e manter a chave do escrow.
3. **Armazenamento das fotos em nuvem** (S3) no lugar do disco local; upload de documentos das certificações.
4. **Notificações** de oferta ao técnico (push/WhatsApp) e expiração de ofertas.
5. **Conta**: recuperação de senha por e-mail, troca de senha e limite de tentativas de login.
6. **LGPD**: retenção e anonimização de evidências, mascaramento de rostos (PRD seção 11).
7. Distância por rota (Google Maps/Mapbox) no lugar da linha reta.
8. **Monitoramento**: alerta se `/saude` falhar e se o backup do dia não for gerado; e-mail
   transacional (recuperação de senha, aviso de cobrança).
