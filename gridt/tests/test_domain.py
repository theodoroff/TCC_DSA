from datetime import date, datetime

from gridt.domain import compliance, matching, payments, pricing
from gridt.domain.enums import Categoria, Certificacao, Complexidade, NivelContingencia, Urgencia
from gridt.domain.geo import distancia_km

from .conftest import FARIA_LIMA, PAULISTA, gerar_cnpj

COMERCIAL = datetime(2026, 12, 1, 14, 0)  # terça 11h SP
NOITE = datetime(2026, 12, 2, 1, 0)  # terça 22h SP
SABADO = datetime(2026, 12, 5, 14, 0)


def test_distancia_paulista_faria_lima():
    assert 3.5 < distancia_km(*PAULISTA, *FARIA_LIMA) < 4.2


def test_preco_base_horario_comercial():
    p = pricing.calcular_preco(Categoria.HVAC, Complexidade.BAIXA, Urgencia.AGENDADO, COMERCIAL)
    assert p.total == 35_000 and p.fator_horario == 1.0


def test_preco_emergencial_noturno_com_deslocamento_e_bonus():
    p = pricing.calcular_preco(
        Categoria.HVAC, Complexidade.MEDIA, Urgencia.EMERGENCIAL, NOITE, distancia_km=9, bonus_pct=0.10
    )
    servico = round(35_000 * 1.35 * 1.6 * 1.3)
    assert p.deslocamento == 1_000  # 4 km acima da franquia × R$ 2,50
    assert p.bonus_transbordo == round(servico * 0.10)
    assert p.total == servico + 1_000 + round(servico * 0.10)


def test_fim_de_semana_e_fora_do_horario():
    assert pricing.fora_do_horario_comercial(SABADO)
    assert not pricing.fora_do_horario_comercial(COMERCIAL)


def test_cnpj():
    assert compliance.cnpj_valido(gerar_cnpj("112223330001"))
    assert compliance.cnpj_valido("11.222.333/0001-81")
    assert not compliance.cnpj_valido("11222333000180")
    assert not compliance.cnpj_valido("00000000000000")


def test_pendencias_de_compliance():
    hoje = date(2026, 12, 1)
    cnpj = gerar_cnpj("112223330001")
    certs = [
        compliance.CertificacaoValida(Certificacao.CFT, date(2027, 1, 1)),
        compliance.CertificacaoValida(Certificacao.NR10, date(2026, 6, 1)),  # vencida
    ]
    faltas = compliance.pendencias(cnpj, certs, Categoria.HVAC, hoje)
    assert faltas == ["NR10 vencida", "NR35 ausente"]

    certs += [
        compliance.CertificacaoValida(Certificacao.NR10, date(2027, 6, 1)),
        compliance.CertificacaoValida(Certificacao.NR35, date(2027, 6, 1)),
    ]
    assert compliance.pendencias(cnpj, certs, Categoria.HVAC, hoje) == []


def _tec(id_, lat, lng, ancora=False, disponivel=True, cats=(Categoria.HVAC,)):
    return matching.TecnicoDisponivel(id_, lat, lng, frozenset(cats), disponivel, ancora)


def test_match_normal_ordena_por_distancia():
    tecs = [_tec(1, *FARIA_LIMA), _tec(2, -23.5620, -46.6560), _tec(3, *PAULISTA, cats=(Categoria.CFTV,))]
    r = matching.encontrar(Categoria.HVAC, Urgencia.EMERGENCIAL, *PAULISTA, tecs)
    assert r.nivel == NivelContingencia.MATCH_NORMAL
    assert [c.tecnico_id for c in r.candidatos] == [2, 1]


def test_transbordo_amplia_raio_com_bonus():
    longe = _tec(1, -23.6300, -46.6559)  # ~7,6 km ao sul
    r = matching.encontrar(Categoria.HVAC, Urgencia.EMERGENCIAL, *PAULISTA, [longe])
    assert r.nivel == NivelContingencia.TRANSBORDO and r.raio_km == 10 and r.bonus_pct == 0.10


def test_parceiro_ancora_e_suporte_remoto():
    ancora = _tec(9, -23.7000, -46.6559, ancora=True)  # ~15 km
    r = matching.encontrar(Categoria.HVAC, Urgencia.EMERGENCIAL, *PAULISTA, [ancora])
    assert r.nivel == NivelContingencia.PARCEIRO_ANCORA

    r = matching.encontrar(Categoria.HVAC, Urgencia.EMERGENCIAL, *PAULISTA, [_tec(1, *PAULISTA, disponivel=False)])
    assert r.nivel == NivelContingencia.SUPORTE_REMOTO and r.candidatos == []


def test_garantia_prioriza_tecnico_original():
    tecs = [_tec(1, *PAULISTA), _tec(2, *FARIA_LIMA)]
    r = matching.encontrar(Categoria.HVAC, Urgencia.AGENDADO, *PAULISTA, tecs, tecnico_garantia_id=2)
    assert [c.tecnico_id for c in r.candidatos] == [2]


def test_split_e_escrow():
    s = payments.calcular_split(50_000, COMERCIAL)
    assert s.taxa_plataforma == 9_000
    assert s.repasse_tecnico == 41_000
    assert s.retencao_escrow == 3_280
    assert s.repasse_imediato == 37_720
    assert s.receita_liquida_plataforma == 9_000 - payments.SEGURO_RC_POR_OS
    assert (s.liberacao_escrow_em - COMERCIAL).days == 90
    assert s.taxa_plataforma + s.repasse_tecnico == s.valor_cliente


def test_proxima_execucao_da_rotina_diaria():
    from datetime import UTC

    from gridt.tarefas import proxima_execucao

    # 08:00 UTC = 05:00 em Brasília: roda hoje às 06:00.
    assert proxima_execucao(datetime(2026, 12, 1, 8, 0, tzinfo=UTC)).isoformat() == "2026-12-01T06:00:00-03:00"
    # 09:30 UTC = 06:30 em Brasília: já passou, fica para amanhã.
    assert proxima_execucao(datetime(2026, 12, 1, 9, 30, tzinfo=UTC)).isoformat() == "2026-12-02T06:00:00-03:00"
