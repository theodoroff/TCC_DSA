from enum import IntEnum, StrEnum


class Categoria(StrEnum):
    HVAC = "HVAC"
    ELETRICA = "ELETRICA"
    SDAI = "SDAI"  # detecção e alarme de incêndio
    CFTV = "CFTV"
    BMS = "BMS"  # automação predial


class Urgencia(StrEnum):
    EMERGENCIAL = "EMERGENCIAL"
    MESMO_DIA = "MESMO_DIA"
    AGENDADO = "AGENDADO"


class Complexidade(StrEnum):
    BAIXA = "BAIXA"
    MEDIA = "MEDIA"
    ALTA = "ALTA"


class Certificacao(StrEnum):
    NR10 = "NR10"  # segurança em instalações elétricas
    NR35 = "NR35"  # trabalho em altura
    CFT = "CFT"  # registro de técnico industrial
    CREA = "CREA"


class StatusChamado(StrEnum):
    AGUARDANDO_APROVACAO = "AGUARDANDO_APROVACAO"
    ABERTO = "ABERTO"
    ATRIBUIDO = "ATRIBUIDO"
    EM_ATENDIMENTO = "EM_ATENDIMENTO"
    CONCLUIDO = "CONCLUIDO"
    CANCELADO = "CANCELADO"


class NivelContingencia(IntEnum):
    MATCH_NORMAL = 0
    TRANSBORDO = 1
    PARCEIRO_ANCORA = 2
    SUPORTE_REMOTO = 3


class TipoEvidencia(StrEnum):
    ANTES = "ANTES"
    DEPOIS = "DEPOIS"


class StatusEscrow(StrEnum):
    RETIDO = "RETIDO"
    LIBERADO = "LIBERADO"
    USADO_EM_GARANTIA = "USADO_EM_GARANTIA"


class Papel(StrEnum):
    ADMIN = "ADMIN"
    CLIENTE = "CLIENTE"
    TECNICO = "TECNICO"


class StatusCobranca(StrEnum):
    AGUARDANDO_ENVIO = "AGUARDANDO_ENVIO"
    ERRO_ENVIO = "ERRO_ENVIO"
    PENDENTE = "PENDENTE"
    CONFIRMADA = "CONFIRMADA"  # cartão aprovado, ainda não liquidado
    PAGA = "PAGA"
    CONTESTADA = "CONTESTADA"  # estorno em andamento ou chargeback
    VENCIDA = "VENCIDA"
    ESTORNADA = "ESTORNADA"
    CANCELADA = "CANCELADA"


class TipoNota(StrEnum):
    PLATAFORMA = "PLATAFORMA"  # taxa de intermediação, emitida pela gridT
    SERVICO = "SERVICO"  # serviço técnico, emitida pelo técnico (MEI/PJ)


class StatusNota(StrEnum):
    AGUARDANDO_EMISSAO = "AGUARDANDO_EMISSAO"  # plataforma: falta enviar; técnico: falta emitir
    SEM_CONFIGURACAO = "SEM_CONFIGURACAO"  # dados fiscais da gridT não configurados
    ERRO_ENVIO = "ERRO_ENVIO"
    AGENDADA = "AGENDADA"  # enviada ao gateway, aguardando a prefeitura
    AUTORIZADA = "AUTORIZADA"
    ERRO = "ERRO"  # recusada pela prefeitura
    CANCELADA = "CANCELADA"
