"""Split de pagamento e fundo de garantia (PRD, risco 2 e seção 12).

O cliente paga o valor total. A plataforma fica só com o take rate (e emite NF
apenas dele); o seguro de RC embutido sai do take. Do repasse ao técnico, uma
fração fica retida em escrow por 90 dias para cobrir reatendimentos.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

TAKE_RATE = 0.18
SEGURO_RC_POR_OS = 490  # centavos, custo variável por OS (cotar com seguradora)
RETENCAO_ESCROW = 0.08
GARANTIA_DIAS = 90


@dataclass(frozen=True)
class Split:
    valor_cliente: int
    taxa_plataforma: int
    seguro_rc: int
    receita_liquida_plataforma: int
    repasse_tecnico: int
    retencao_escrow: int
    repasse_imediato: int
    liberacao_escrow_em: datetime


def calcular_split(valor_cliente: int, concluido_em: datetime) -> Split:
    if valor_cliente < 0:
        raise ValueError("valor negativo")
    taxa = round(valor_cliente * TAKE_RATE)
    seguro = SEGURO_RC_POR_OS if valor_cliente > 0 else 0
    repasse = valor_cliente - taxa
    retencao = round(repasse * RETENCAO_ESCROW)
    return Split(
        valor_cliente=valor_cliente,
        taxa_plataforma=taxa,
        seguro_rc=seguro,
        receita_liquida_plataforma=taxa - seguro,
        repasse_tecnico=repasse,
        retencao_escrow=retencao,
        repasse_imediato=repasse - retencao,
        liberacao_escrow_em=concluido_em + timedelta(days=GARANTIA_DIAS),
    )
