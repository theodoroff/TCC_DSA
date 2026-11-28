"""Onboarding e compliance do técnico (PRD, Módulo B e risco 3).

Um técnico só recebe chamados de uma categoria se tiver CNPJ válido e todas as
certificações exigidas para ela dentro da validade.
"""

from dataclasses import dataclass
from datetime import date

from .enums import Categoria, Certificacao

# Registro profissional: basta um dos dois.
REGISTRO_PROFISSIONAL = {Certificacao.CFT, Certificacao.CREA}

CERTIFICACOES_EXIGIDAS: dict[Categoria, set[Certificacao]] = {
    Categoria.HVAC: {Certificacao.NR10, Certificacao.NR35},
    Categoria.ELETRICA: {Certificacao.NR10},
    Categoria.SDAI: {Certificacao.NR10, Certificacao.NR35},
    Categoria.CFTV: {Certificacao.NR10, Certificacao.NR35},
    Categoria.BMS: {Certificacao.NR10},
}


@dataclass(frozen=True)
class CertificacaoValida:
    tipo: Certificacao
    validade: date


def somente_digitos(texto: str) -> str:
    return "".join(c for c in texto if c.isdigit())


def cnpj_valido(cnpj: str) -> bool:
    d = somente_digitos(cnpj)
    if len(d) != 14 or d == d[0] * 14:
        return False

    def digito(parcial: str, pesos: list[int]) -> str:
        resto = sum(int(n) * p for n, p in zip(parcial, pesos)) % 11
        return "0" if resto < 2 else str(11 - resto)

    pesos1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    dv1 = digito(d[:12], pesos1)
    dv2 = digito(d[:12] + dv1, [6] + pesos1)
    return d[12:] == dv1 + dv2


def pendencias(
    cnpj: str,
    certificacoes: list[CertificacaoValida],
    categoria: Categoria,
    hoje: date,
) -> list[str]:
    """Lista o que impede o técnico de atender a categoria. Vazia = homologado."""
    faltas: list[str] = []
    if not cnpj_valido(cnpj):
        faltas.append("CNPJ inválido")

    vigentes = {c.tipo for c in certificacoes if c.validade >= hoje}
    vencidas = {c.tipo for c in certificacoes if c.validade < hoje} - vigentes

    if not vigentes & REGISTRO_PROFISSIONAL:
        faltas.append("Registro profissional (CFT ou CREA) ausente ou vencido")
    for exigida in sorted(CERTIFICACOES_EXIGIDAS[categoria]):
        if exigida not in vigentes:
            situacao = "vencida" if exigida in vencidas else "ausente"
            faltas.append(f"{exigida.value} {situacao}")
    return faltas
