"""Montagem do split de uma cobrança (PRD, risco 2 e seção 12).

Uma cobrança pode cobrir uma OS (cliente avulso) ou várias (fatura mensal
consolidada). O dinheiro se divide em três destinos:

  técnico      repasse imediato de cada OS, somado por carteira
  escrow       retenção de garantia (8%), numa subconta separada da gridT
  gridT        o que sobra: a taxa de intermediação, de onde saem as tarifas
               do gateway e o seguro de RC

A gridT nunca recebe no próprio caixa o dinheiro do técnico nem a retenção.
"""

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class ItemCobranca:
    carteira_tecnico: str
    valor_cliente: int
    repasse_imediato: int
    retencao_escrow: int


@dataclass(frozen=True)
class DestinoSplit:
    carteira: str
    centavos: int


@dataclass(frozen=True)
class PlanoCobranca:
    valor_total: int
    destinos: list[DestinoSplit]
    fica_com_plataforma: int


# O split incide sobre o valor líquido. Reservamos para a tarifa do gateway a maior entre as
# formas de pagamento (cartão à vista: ~3% + R$ 0,49; boleto e Pix: ~R$ 2). Conferir a tabela
# de tarifas da conta antes de produção.
TARIFA_PERCENTUAL_MAX = Decimal("0.05")
TARIFA_FIXA_MAX = 300  # centavos


def tarifa_maxima(total: int) -> int:
    return int(total * TARIFA_PERCENTUAL_MAX) + TARIFA_FIXA_MAX


def reais(centavos: int) -> Decimal:
    return (Decimal(centavos) / 100).quantize(Decimal("0.01"))


def montar(itens: list[ItemCobranca], carteira_escrow: str) -> PlanoCobranca:
    if not itens:
        raise ValueError("cobrança sem itens")
    por_carteira: dict[str, int] = {}
    for item in itens:
        por_carteira[item.carteira_tecnico] = por_carteira.get(item.carteira_tecnico, 0) + item.repasse_imediato
    retencao = sum(i.retencao_escrow for i in itens)
    if retencao:
        por_carteira[carteira_escrow] = por_carteira.get(carteira_escrow, 0) + retencao

    total = sum(i.valor_cliente for i in itens)
    destinos = [DestinoSplit(c, v) for c, v in sorted(por_carteira.items()) if v > 0]
    plataforma = total - sum(d.centavos for d in destinos)
    if plataforma < tarifa_maxima(total):
        raise ValueError(
            f"margem da plataforma (R$ {reais(plataforma)}) não cobre a tarifa do gateway; "
            "o split seria bloqueado por divergência"
        )
    return PlanoCobranca(total, destinos, plataforma)
