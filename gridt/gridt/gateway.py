"""Gateway de pagamento (Asaas, API v3).

Este é o único arquivo que conhece o Asaas: endereços, nomes de campos, status e eventos.
O resto do sistema fala com `Gateway` em termos próprios (centavos, StatusCobranca).

Conferido com a documentação oficial (docs.asaas.com, páginas atualizadas entre ago e nov/2026):
autenticação, cliente, cobrança com split, subconta, transferência entre contas Asaas e
webhooks. Pontos que só o sandbox confirma estão marcados com `VALIDAR NO SANDBOX`.

Configuração por variáveis de ambiente (sem elas, o gateway fica desligado e o sistema
funciona como antes, com o financeiro feito à mão):
  GRIDT_ASAAS_API_KEY          chave da conta principal da gridT ($aact_hmlg_... no sandbox)
  GRIDT_ASAAS_URL              padrão: sandbox
  GRIDT_ASAAS_ESCROW_WALLET    walletId da subconta de escrow (recebe as retenções)
  GRIDT_ASAAS_ESCROW_API_KEY   chave da subconta de escrow (faz as liberações)
  GRIDT_ASAAS_WEBHOOK_TOKEN    authToken cadastrado nos webhooks da conta principal e do escrow
  GRIDT_VENCIMENTO_DIAS        prazo da cobrança avulsa (padrão 3)

Dados fiscais da nota da gridT (sem eles, a nota da taxa fica em SEM_CONFIGURACAO). Definir
com a contabilidade: o código de serviço e as alíquotas dependem do município e do regime.
  GRIDT_NF_CODIGO_SERVICO      código do serviço municipal (ex.: item da LC 116 de intermediação)
  GRIDT_NF_NOME_SERVICO        nome do serviço municipal
  GRIDT_NF_ISS                 alíquota de ISS em % (ex.: 5)
  GRIDT_NF_PIS, _COFINS, _CSLL, _INSS, _IR   alíquotas em % (padrão 0, como no Simples Nacional)
  GRIDT_NF_RETER_ISS           "1" se o tomador retém o ISS (padrão não)
"""

import hmac
import os
from dataclasses import dataclass
from datetime import date
from typing import Literal, Protocol

import httpx

from .domain.cobranca import DestinoSplit, reais
from .domain.enums import StatusCobranca, StatusNota

URL_SANDBOX = "https://api-sandbox.asaas.com/v3"
URL_PRODUCAO = "https://api.asaas.com/v3"


class ErroGateway(Exception):
    """Falha ao falar com o gateway. A operação de negócio segue; a cobrança fica para reenvio."""


@dataclass(frozen=True)
class Config:
    api_key: str
    url: str
    carteira_escrow: str
    chave_escrow: str
    token_webhook: str
    dias_vencimento: int = 3

    @classmethod
    def do_ambiente(cls) -> "Config | None":
        e = os.environ
        chaves = ("GRIDT_ASAAS_API_KEY", "GRIDT_ASAAS_ESCROW_WALLET", "GRIDT_ASAAS_ESCROW_API_KEY", "GRIDT_ASAAS_WEBHOOK_TOKEN")
        if not all(e.get(k) for k in chaves):
            return None
        return cls(
            api_key=e["GRIDT_ASAAS_API_KEY"],
            url=e.get("GRIDT_ASAAS_URL", URL_SANDBOX),
            carteira_escrow=e["GRIDT_ASAAS_ESCROW_WALLET"],
            chave_escrow=e["GRIDT_ASAAS_ESCROW_API_KEY"],
            token_webhook=e["GRIDT_ASAAS_WEBHOOK_TOKEN"],
            dias_vencimento=int(e.get("GRIDT_VENCIMENTO_DIAS", "3")),
        )


@dataclass(frozen=True)
class ConfigFiscal:
    codigo_servico: str
    nome_servico: str
    iss: float
    pis: float = 0.0
    cofins: float = 0.0
    csll: float = 0.0
    inss: float = 0.0
    ir: float = 0.0
    reter_iss: bool = False

    @classmethod
    def do_ambiente(cls) -> "ConfigFiscal | None":
        e = os.environ
        if not all(e.get(k) for k in ("GRIDT_NF_CODIGO_SERVICO", "GRIDT_NF_NOME_SERVICO", "GRIDT_NF_ISS")):
            return None
        pct = lambda k: float(e.get(k, "0").replace(",", "."))  # noqa: E731
        return cls(e["GRIDT_NF_CODIGO_SERVICO"], e["GRIDT_NF_NOME_SERVICO"], pct("GRIDT_NF_ISS"),
                   pct("GRIDT_NF_PIS"), pct("GRIDT_NF_COFINS"), pct("GRIDT_NF_CSLL"), pct("GRIDT_NF_INSS"),
                   pct("GRIDT_NF_IR"), e.get("GRIDT_NF_RETER_ISS") == "1")


def configurado() -> bool:
    return Config.do_ambiente() is not None


@dataclass(frozen=True)
class CobrancaCriada:
    id: str
    status: StatusCobranca
    link: str | None


@dataclass(frozen=True)
class NotaAgendada:
    id: str
    status: StatusNota


@dataclass(frozen=True)
class Evento:
    """Notificação já traduzida. `id` vem do gateway e se repete em reenvios (entrega "at least once")."""

    id: str
    tipo: Literal["COBRANCA", "TRANSFERENCIA", "ALERTA_COBRANCA", "NOTA"]
    recurso_id: str
    status: StatusCobranca | None = None  # para COBRANCA
    transferencia_falhou: bool = False  # para TRANSFERENCIA
    mensagem: str | None = None
    status_nota: StatusNota | None = None  # para NOTA
    numero: str | None = None
    pdf_url: str | None = None


@dataclass(frozen=True)
class DadosSubconta:
    nome: str
    email: str
    cnpj: str
    tipo_empresa: str  # MEI, LIMITED, INDIVIDUAL, ASSOCIATION
    celular: str
    faturamento_mensal_centavos: int
    endereco: str
    numero: str
    bairro: str
    cep: str


class Gateway(Protocol):
    carteira_escrow: str
    dias_vencimento: int

    def criar_cliente(self, nome: str, cnpj: str, email: str | None, referencia: str) -> str: ...
    def criar_cobranca(self, cliente_id: str, valor_centavos: int, vencimento: date, descricao: str,
                       referencia: str, destinos: list[DestinoSplit]) -> CobrancaCriada: ...
    def transferir_do_escrow(self, carteira: str, centavos: int, referencia: str) -> str: ...
    def criar_subconta(self, dados: DadosSubconta) -> str: ...
    def emitir_nota(self, cliente_id: str, valor_centavos: int, descricao: str, observacoes: str,
                    referencia: str, data: date) -> NotaAgendada: ...
    def ler_webhook(self, cabecalhos: dict[str, str], corpo: dict) -> Evento | None: ...


# ---------- Asaas ----------

STATUS_ASAAS = {
    "PENDING": StatusCobranca.PENDENTE,
    "AWAITING_RISK_ANALYSIS": StatusCobranca.PENDENTE,
    "CONFIRMED": StatusCobranca.CONFIRMADA,  # pago, saldo ainda não disponível (ex.: cartão)
    "RECEIVED": StatusCobranca.PAGA,
    "RECEIVED_IN_CASH": StatusCobranca.PAGA,
    "OVERDUE": StatusCobranca.VENCIDA,
    "REFUND_REQUESTED": StatusCobranca.CONTESTADA,
    "REFUND_IN_PROGRESS": StatusCobranca.CONTESTADA,
    "CHARGEBACK_REQUESTED": StatusCobranca.CONTESTADA,
    "CHARGEBACK_DISPUTE": StatusCobranca.CONTESTADA,
    "AWAITING_CHARGEBACK_REVERSAL": StatusCobranca.CONTESTADA,
    "REFUNDED": StatusCobranca.ESTORNADA,
}

EVENTOS_COBRANCA = {
    "PAYMENT_CONFIRMED": StatusCobranca.CONFIRMADA,
    "PAYMENT_RECEIVED": StatusCobranca.PAGA,
    "PAYMENT_OVERDUE": StatusCobranca.VENCIDA,
    "PAYMENT_REFUND_IN_PROGRESS": StatusCobranca.CONTESTADA,
    "PAYMENT_CHARGEBACK_REQUESTED": StatusCobranca.CONTESTADA,
    "PAYMENT_CHARGEBACK_DISPUTE": StatusCobranca.CONTESTADA,
    "PAYMENT_AWAITING_CHARGEBACK_REVERSAL": StatusCobranca.CONTESTADA,
    "PAYMENT_REFUNDED": StatusCobranca.ESTORNADA,
    "PAYMENT_DELETED": StatusCobranca.CANCELADA,
}

# Eventos que pedem atenção de alguém, sem mudar o status da cobrança.
ALERTAS_COBRANCA = {
    "PAYMENT_SPLIT_DIVERGENCE_BLOCK": "Split bloqueado por divergência: corrigir em até 2 dias úteis",
    "PAYMENT_SPLIT_DIVERGENCE_BLOCK_FINISHED": "Bloqueio de split encerrado sem correção: splits cancelados",
    "PAYMENT_SPLIT_CANCELLED": "Um split da cobrança foi cancelado",
    "PAYMENT_PARTIALLY_REFUNDED": "Cobrança estornada parcialmente",
    "PAYMENT_RESTORED": "Cobrança restaurada no Asaas sem split: o repasse não será automático",
}

# Transferência que não aconteceu: o job diário tenta de novo.
EVENTOS_TRANSFERENCIA_FALHA = {"TRANSFER_FAILED", "TRANSFER_CANCELLED"}

# Notas fiscais: status e eventos.
STATUS_NOTA_ASAAS = {
    "SCHEDULED": StatusNota.AGENDADA,
    "SYNCHRONIZED": StatusNota.AGENDADA,
    "AUTHORIZED": StatusNota.AUTORIZADA,
    "ERROR": StatusNota.ERRO,
    "CANCELED": StatusNota.CANCELADA,
}
EVENTOS_NOTA = {
    "INVOICE_SYNCHRONIZED": StatusNota.AGENDADA,
    "INVOICE_AUTHORIZED": StatusNota.AUTORIZADA,
    "INVOICE_ERROR": StatusNota.ERRO,
    "INVOICE_CANCELED": StatusNota.CANCELADA,
}

CABECALHO_WEBHOOK = "asaas-access-token"


class Asaas:
    def __init__(self, config: Config, transporte: httpx.BaseTransport | None = None,
                 fiscal: ConfigFiscal | None = None):
        self.fiscal = fiscal
        self.carteira_escrow = config.carteira_escrow
        self.dias_vencimento = config.dias_vencimento
        self._token_webhook = config.token_webhook
        base = {"base_url": config.url, "timeout": 20.0, "transport": transporte}
        # User-Agent é obrigatório para contas criadas a partir de 13/06/2024.
        cab = {"User-Agent": "gridT", "Content-Type": "application/json"}
        self._http = httpx.Client(headers={**cab, "access_token": config.api_key}, **base)
        self._http_escrow = httpx.Client(headers={**cab, "access_token": config.chave_escrow}, **base)

    def _post(self, cliente: httpx.Client, rota: str, corpo: dict) -> dict:
        try:
            r = cliente.post(rota, json=corpo)
        except httpx.HTTPError as e:
            raise ErroGateway(f"Asaas indisponível: {e.__class__.__name__}") from e
        if r.status_code >= 400:
            try:
                erros = "; ".join(x.get("description", "") for x in r.json().get("errors", []))
            except ValueError:
                erros = ""
            raise ErroGateway(f"Asaas recusou ({r.status_code}): {erros or r.text[:200]}")
        return r.json()

    def criar_cliente(self, nome, cnpj, email, referencia):
        corpo = {"name": nome, "cpfCnpj": cnpj, "externalReference": referencia}
        if email:
            corpo["email"] = email
        return self._post(self._http, "/customers", corpo)["id"]

    def criar_cobranca(self, cliente_id, valor_centavos, vencimento, descricao, referencia, destinos):
        # Split exige habilitação prévia na conta principal (Integrações > Segurança > Habilitar Split).
        corpo = {
            "customer": cliente_id,
            "billingType": "UNDEFINED",  # o cliente escolhe Pix, boleto ou cartão na fatura do Asaas
            "value": float(reais(valor_centavos)),
            "dueDate": vencimento.isoformat(),
            "description": descricao[:500],
            "externalReference": referencia,
            "split": [{"walletId": d.carteira, "fixedValue": float(reais(d.centavos))} for d in destinos],
        }
        r = self._post(self._http, "/payments", corpo)
        return CobrancaCriada(r["id"], STATUS_ASAAS.get(r.get("status"), StatusCobranca.PENDENTE), r.get("invoiceUrl"))

    def transferir_do_escrow(self, carteira, centavos, referencia):
        # VALIDAR NO SANDBOX: transferência entre duas subcontas da gridT (o Asaas exige "vínculo"
        # entre as contas) e se a validação de saque por token deixa a transferência pendente.
        r = self._post(self._http_escrow, "/transfers",
                       {"value": float(reais(centavos)), "walletId": carteira, "externalReference": referencia})
        if r.get("status") in {"FAILED", "CANCELLED"}:
            raise ErroGateway(f"Transferência recusada: {r.get('failReason') or r['status']}")
        return r["id"]

    def criar_subconta(self, dados):
        r = self._post(self._http, "/accounts", {
            "name": dados.nome,
            "email": dados.email,
            "cpfCnpj": dados.cnpj,
            "companyType": dados.tipo_empresa,
            "mobilePhone": dados.celular,
            "incomeValue": float(reais(dados.faturamento_mensal_centavos)),
            "address": dados.endereco,
            "addressNumber": dados.numero,
            "province": dados.bairro,
            "postalCode": dados.cep,
        })
        # A chave da subconta (accessToken) não é guardada: a gridT só precisa da carteira para o split.
        return r["walletId"]

    def emitir_nota(self, cliente_id, valor_centavos, descricao, observacoes, referencia, data):
        """NFS-e avulsa ao cliente (campo `customer`), sem alterar o valor da cobrança."""
        if self.fiscal is None:
            raise ErroGateway("Dados fiscais da gridT não configurados (GRIDT_NF_*)")
        f = self.fiscal
        r = self._post(self._http, "/invoices", {
            "customer": cliente_id,
            "serviceDescription": descricao[:2000],
            "observations": observacoes[:500],
            "externalReference": referencia,
            "value": float(reais(valor_centavos)),
            "deductions": 0,
            "effectiveDate": data.isoformat(),
            "municipalServiceId": None,
            "municipalServiceCode": f.codigo_servico,
            "municipalServiceName": f.nome_servico,
            "taxes": {"retainIss": f.reter_iss, "iss": f.iss, "pis": f.pis, "cofins": f.cofins,
                      "csll": f.csll, "inss": f.inss, "ir": f.ir},
        })
        return NotaAgendada(r["id"], STATUS_NOTA_ASAAS.get(r.get("status"), StatusNota.AGENDADA))

    def ler_webhook(self, cabecalhos, corpo):
        recebido = cabecalhos.get(CABECALHO_WEBHOOK, "")
        if not hmac.compare_digest(recebido.encode(), self._token_webhook.encode()):
            raise PermissionError("token do webhook inválido")
        evento_id, nome = corpo.get("id"), corpo.get("event", "")
        if not evento_id:
            return None
        if nome.startswith("TRANSFER_"):
            transf = corpo.get("transfer") or {}
            if not transf.get("id") or nome not in EVENTOS_TRANSFERENCIA_FALHA | {"TRANSFER_DONE"}:
                return None
            return Evento(evento_id, "TRANSFERENCIA", transf["id"],
                          transferencia_falhou=nome in EVENTOS_TRANSFERENCIA_FALHA,
                          mensagem=transf.get("failReason") or nome)
        if nome.startswith("INVOICE_"):
            nota = corpo.get("invoice") or {}
            if not nota.get("id") or nome not in EVENTOS_NOTA:
                return None
            return Evento(evento_id, "NOTA", nota["id"], status_nota=EVENTOS_NOTA[nome],
                          numero=nota.get("number"), pdf_url=nota.get("pdfUrl"),
                          mensagem=nota.get("statusDescription"))
        pagamento = (corpo.get("payment") or {}).get("id")
        if not pagamento:
            return None
        if nome in EVENTOS_COBRANCA:
            return Evento(evento_id, "COBRANCA", pagamento, status=EVENTOS_COBRANCA[nome])
        if nome in ALERTAS_COBRANCA:
            return Evento(evento_id, "ALERTA_COBRANCA", pagamento, mensagem=ALERTAS_COBRANCA[nome])
        return None


def do_ambiente() -> Gateway | None:
    config = Config.do_ambiente()
    return Asaas(config, fiscal=ConfigFiscal.do_ambiente()) if config else None
