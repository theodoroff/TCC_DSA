"""Gateway de pagamento (Asaas, API v3).

Este é o único arquivo que conhece o Asaas: endereços, nomes de campos, status e eventos.
O resto do sistema fala com `Gateway` em termos próprios (centavos, StatusCobranca).

ATENÇÃO: escrito sem acesso à documentação oficial (docs.asaas.com estava bloqueado na
rede de desenvolvimento). Antes de produção, validar contra o sandbox cada ponto marcado
com `VALIDAR`: rotas, nomes de campos, status, eventos e o cabeçalho do webhook.

Configuração por variáveis de ambiente (sem elas, o gateway fica desligado e o sistema
funciona como antes, com o financeiro feito à mão):
  GRIDT_ASAAS_API_KEY          chave da conta principal da gridT
  GRIDT_ASAAS_URL              padrão: sandbox
  GRIDT_ASAAS_ESCROW_WALLET    walletId da subconta de escrow (recebe as retenções)
  GRIDT_ASAAS_ESCROW_API_KEY   chave da subconta de escrow (faz as liberações)
  GRIDT_ASAAS_WEBHOOK_TOKEN    token configurado no webhook do Asaas
  GRIDT_VENCIMENTO_DIAS        prazo da cobrança avulsa (padrão 3)
"""

import hmac
import os
from dataclasses import dataclass
from datetime import date
from typing import Protocol

import httpx

from .domain.cobranca import DestinoSplit, reais
from .domain.enums import StatusCobranca

URL_SANDBOX = "https://api-sandbox.asaas.com/v3"  # VALIDAR
URL_PRODUCAO = "https://api.asaas.com/v3"  # VALIDAR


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


def configurado() -> bool:
    return Config.do_ambiente() is not None


@dataclass(frozen=True)
class CobrancaCriada:
    id: str
    status: StatusCobranca
    link: str | None


@dataclass(frozen=True)
class EventoPagamento:
    cobranca_gateway_id: str
    status: StatusCobranca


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
    def transferir_do_escrow(self, carteira: str, centavos: int, descricao: str) -> str: ...
    def criar_subconta(self, dados: DadosSubconta) -> str: ...
    def ler_webhook(self, cabecalhos: dict[str, str], corpo: dict) -> EventoPagamento | None: ...


# ---------- Asaas ----------

# Status da cobrança no Asaas → status na gridT. VALIDAR a lista completa no sandbox.
STATUS_ASAAS = {
    "PENDING": StatusCobranca.PENDENTE,
    "CONFIRMED": StatusCobranca.CONFIRMADA,  # cartão aprovado, dinheiro ainda não caiu
    "RECEIVED": StatusCobranca.PAGA,
    "RECEIVED_IN_CASH": StatusCobranca.PAGA,
    "OVERDUE": StatusCobranca.VENCIDA,
    "REFUNDED": StatusCobranca.ESTORNADA,
}

# Eventos de webhook → status. Outros eventos são aceitos e ignorados. VALIDAR.
EVENTOS_ASAAS = {
    "PAYMENT_CONFIRMED": StatusCobranca.CONFIRMADA,
    "PAYMENT_RECEIVED": StatusCobranca.PAGA,
    "PAYMENT_OVERDUE": StatusCobranca.VENCIDA,
    "PAYMENT_REFUNDED": StatusCobranca.ESTORNADA,
    "PAYMENT_DELETED": StatusCobranca.CANCELADA,
}

CABECALHO_WEBHOOK = "asaas-access-token"  # VALIDAR


class Asaas:
    def __init__(self, config: Config, transporte: httpx.BaseTransport | None = None):
        self.carteira_escrow = config.carteira_escrow
        self.dias_vencimento = config.dias_vencimento
        self._token_webhook = config.token_webhook
        base = {"base_url": config.url, "timeout": 20.0, "transport": transporte}
        cab = {"User-Agent": "gridT/0.4", "Content-Type": "application/json"}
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
        corpo = {
            "customer": cliente_id,
            "billingType": "UNDEFINED",  # o cliente escolhe Pix, boleto ou cartão na página do Asaas
            "value": float(reais(valor_centavos)),
            "dueDate": vencimento.isoformat(),
            "description": descricao[:500],
            "externalReference": referencia,
            "split": [{"walletId": d.carteira, "fixedValue": float(reais(d.centavos))} for d in destinos],
        }
        r = self._post(self._http, "/payments", corpo)
        return CobrancaCriada(r["id"], STATUS_ASAAS.get(r.get("status"), StatusCobranca.PENDENTE), r.get("invoiceUrl"))

    def transferir_do_escrow(self, carteira, centavos, descricao):
        r = self._post(self._http_escrow, "/transfers",
                       {"value": float(reais(centavos)), "walletId": carteira, "description": descricao[:200]})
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
        # A chave da subconta (apiKey) não é guardada: a gridT só precisa da carteira para o split.
        return r["walletId"]

    def ler_webhook(self, cabecalhos, corpo):
        recebido = cabecalhos.get(CABECALHO_WEBHOOK, "")
        if not hmac.compare_digest(recebido.encode(), self._token_webhook.encode()):
            raise PermissionError("token do webhook inválido")
        status = EVENTOS_ASAAS.get(corpo.get("event", ""))
        pagamento = corpo.get("payment") or {}
        if status is None or not pagamento.get("id"):
            return None
        return EventoPagamento(pagamento["id"], status)


def do_ambiente() -> Gateway | None:
    config = Config.do_ambiente()
    return Asaas(config) if config else None
