import hashlib
import math
import re
import secrets
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from contabil.models import ContaContabil
from contabil.services import (
    COD_BENEFICIOS_PESSOAL,
    COD_DECIMO_TERCEIRO_FERIAS,
    COD_ENCARGOS_FGTS_INSS,
    COD_SALARIOS_ADM,
    COD_SALARIOS_OPERACIONAL,
    obter_conta,
)
from financeiro.models import ContaPagar
from financeiro.services import cancelar_conta_pagar, criar_lancamento_avulso

from .models import (
    BatidaPonto,
    FolhaPonto,
    Funcionario,
    LancamentoRH,
    LocalTrabalho,
    RegistroPonto,
)

SETORES_ADMINISTRATIVOS = {
    Funcionario.SetorEmpresa.ADMINISTRATIVO,
    Funcionario.SetorEmpresa.FINANCEIRO,
}


def conta_contabil_para_lancamento_rh(lancamento: LancamentoRH) -> ContaContabil:
    """Mapeia o lançamento de RH para a conta contábil da DRE conforme tipo e setor."""
    tipo = lancamento.tipo
    if tipo in (
        LancamentoRH.TipoLancamento.FOLHA,
        LancamentoRH.TipoLancamento.ADIANTAMENTO,
    ):
        if lancamento.funcionario.setor in SETORES_ADMINISTRATIVOS:
            return obter_conta(COD_SALARIOS_ADM)
        return obter_conta(COD_SALARIOS_OPERACIONAL)

    if tipo in (
        LancamentoRH.TipoLancamento.DECIMO_TERCEIRO,
        LancamentoRH.TipoLancamento.FERIAS,
    ):
        return obter_conta(COD_DECIMO_TERCEIRO_FERIAS)

    if tipo in (
        LancamentoRH.TipoLancamento.FGTS,
        LancamentoRH.TipoLancamento.INSS,
    ):
        return obter_conta(COD_ENCARGOS_FGTS_INSS)

    return obter_conta(COD_BENEFICIOS_PESSOAL)


def confirmar_lancamento_rh(
    lancamento: LancamentoRH,
    *,
    usuario=None,
) -> LancamentoRH:
    """
    Confirma um lançamento de RH, criando automaticamente a Conta a Pagar
    correspondente e o lançamento contábil na DRE da competência (mês/ano).
    """
    with transaction.atomic():
        lanc = (
            LancamentoRH.objects.select_for_update(of=("self",))
            .select_related("funcionario")
            .get(pk=lancamento.pk)
        )
        if lanc.status != LancamentoRH.StatusLancamento.ABERTO:
            raise ValidationError(
                f"O lançamento de RH #{lanc.pk} não pode ser confirmado pois está "
                f"com status '{lanc.get_status_display()}'."
            )
        if lanc.valor_liquido <= 0:
            raise ValidationError("O valor líquido do lançamento deve ser maior que zero.")

        responsavel = usuario or lanc.usuario
        conta_contabil = conta_contabil_para_lancamento_rh(lanc)
        data_competencia = date(lanc.competencia_ano, lanc.competencia_mes, 1)

        descricao_conta = (
            f"{lanc.get_tipo_display()} - {lanc.funcionario.nome} "
            f"({lanc.competencia_label})"
        )
        obs_financeiro = (
            f"Setor: {lanc.funcionario.get_setor_display()} | "
            f"Cargo: {lanc.funcionario.cargo}"
        )
        if lanc.observacao:
            obs_financeiro = f"{obs_financeiro} | {lanc.observacao}"

        contas_geradas = criar_lancamento_avulso(
            descricao=descricao_conta[:255],
            valor=lanc.valor_liquido,
            conta_contabil=conta_contabil,
            documento_referencia=f"RH-{lanc.pk}-{lanc.competencia_mes:02d}{lanc.competencia_ano}",
            categoria=ContaPagar.CategoriaDespesa.RH,
            forma_pagamento=lanc.forma_pagamento,
            pago_a_vista=lanc.pago_a_vista,
            data_emissao=data_competencia,
            primeiro_vencimento=lanc.data_vencimento,
            data_pagamento_programado=lanc.data_vencimento,
            quantidade_parcelas=1,
            observacao=obs_financeiro,
            usuario=responsavel,
        )

        lanc.conta_pagar = contas_geradas[0]
        lanc.status = LancamentoRH.StatusLancamento.CONFIRMADO
        campos = ["conta_pagar", "status", "atualizado_em"]
        if responsavel and lanc.usuario_id is None:
            lanc.usuario = responsavel
            campos.append("usuario")
        lanc.save(update_fields=campos)
        return lanc


def cancelar_lancamento_rh(
    lancamento: LancamentoRH,
    *,
    usuario=None,
) -> LancamentoRH:
    """Cancela um lançamento de RH, cancelando a Conta a Pagar e estornando a DRE."""
    with transaction.atomic():
        lanc = (
            LancamentoRH.objects.select_for_update(of=("self",))
            .select_related("conta_pagar")
            .get(pk=lancamento.pk)
        )
        if lanc.status == LancamentoRH.StatusLancamento.CANCELADO:
            raise ValidationError(f"O lançamento de RH #{lanc.pk} já está cancelado.")

        if lanc.conta_pagar_id and lanc.conta_pagar.status != ContaPagar.StatusConta.CANCELADA:
            cancelar_conta_pagar(lanc.conta_pagar, usuario=usuario or lanc.usuario)

        lanc.status = LancamentoRH.StatusLancamento.CANCELADO
        lanc.save(update_fields=["status", "atualizado_em"])
        return lanc


def gerar_folha_mensal_lote(
    *,
    ano: int,
    mes: int,
    data_vencimento_folha: date,
    incluir_fgts: bool = True,
    data_vencimento_fgts: date | None = None,
    forma_pagamento: str = ContaPagar.FormaPagamento.PIX,
    usuario=None,
) -> list[LancamentoRH]:
    """
    Gera e confirma em lote a Folha de Pagamento (e opcionalmente o FGTS de 8%)
    para todos os funcionários ativos que ainda não possuem lançamento na competência.
    """
    funcionarios = list(Funcionario.objects.filter(ativo=True).order_by("nome"))
    if not funcionarios:
        raise ValidationError("Cadastre ao menos um funcionário ativo antes de gerar a folha.")

    venc_fgts = data_vencimento_fgts or data_vencimento_folha
    criados = []

    with transaction.atomic():
        for func in funcionarios:
            ja_tem_folha = LancamentoRH.objects.filter(
                funcionario=func,
                tipo=LancamentoRH.TipoLancamento.FOLHA,
                competencia_ano=ano,
                competencia_mes=mes,
            ).exclude(status=LancamentoRH.StatusLancamento.CANCELADO).exists()

            if not ja_tem_folha:
                lanc_folha = LancamentoRH.objects.create(
                    funcionario=func,
                    tipo=LancamentoRH.TipoLancamento.FOLHA,
                    competencia_ano=ano,
                    competencia_mes=mes,
                    valor_bruto=func.salario_base,
                    data_vencimento=data_vencimento_folha,
                    forma_pagamento=forma_pagamento,
                    usuario=usuario,
                )
                confirmar_lancamento_rh(lanc_folha, usuario=usuario)
                criados.append(lanc_folha)

            if incluir_fgts:
                ja_tem_fgts = LancamentoRH.objects.filter(
                    funcionario=func,
                    tipo=LancamentoRH.TipoLancamento.FGTS,
                    competencia_ano=ano,
                    competencia_mes=mes,
                ).exclude(status=LancamentoRH.StatusLancamento.CANCELADO).exists()

                if not ja_tem_fgts:
                    lanc_fgts = LancamentoRH.objects.create(
                        funcionario=func,
                        tipo=LancamentoRH.TipoLancamento.FGTS,
                        competencia_ano=ano,
                        competencia_mes=mes,
                        valor_bruto=func.fgts_mensal_estimado,
                        data_vencimento=venc_fgts,
                        forma_pagamento=ContaPagar.FormaPagamento.BOLETO,
                        observacao="Guia FGTS (8% sobre salário base)",
                        usuario=usuario,
                    )
                    confirmar_lancamento_rh(lanc_fgts, usuario=usuario)
                    criados.append(lanc_fgts)

    if not criados:
        raise ValidationError(
            f"Todos os funcionários ativos já possuem folha/FGTS lançados para {mes:02d}/{ano}."
        )
    return criados


def gerar_decimo_terceiro_lote(
    *,
    ano: int,
    mes: int,
    percentual: Decimal,
    data_vencimento: date,
    forma_pagamento: str = ContaPagar.FormaPagamento.PIX,
    descricao_parcela: str = "13º Salário",
    usuario=None,
) -> list[LancamentoRH]:
    """Gera e confirma em lote o 13º Salário (ex.: 50% 1ª parcela ou 100% integral)."""
    funcionarios = list(Funcionario.objects.filter(ativo=True).order_by("nome"))
    if not funcionarios:
        raise ValidationError("Cadastre ao menos um funcionário ativo antes de gerar o 13º.")

    pct = Decimal(percentual)
    if pct <= 0 or pct > Decimal("100"):
        raise ValidationError("O percentual do 13º deve estar entre 1% e 100%.")

    criados = []
    with transaction.atomic():
        for func in funcionarios:
            valor_13 = ((func.salario_base * pct) / Decimal("100")).quantize(
                Decimal("0.01")
            )
            lanc = LancamentoRH.objects.create(
                funcionario=func,
                tipo=LancamentoRH.TipoLancamento.DECIMO_TERCEIRO,
                competencia_ano=ano,
                competencia_mes=mes,
                valor_bruto=valor_13,
                data_vencimento=data_vencimento,
                forma_pagamento=forma_pagamento,
                observacao=f"{descricao_parcela} ({pct:.0f}% do salário base)",
                usuario=usuario,
            )
            confirmar_lancamento_rh(lanc, usuario=usuario)
            criados.append(lanc)
    return criados


def calcular_horas_registro(
    entrada: time | None,
    saida: time | None,
    intervalo_minutos: int = 60,
) -> Decimal:
    """Calcula a duração líquida em horas decimais entre entrada e saída (suporta virada de dia)."""
    if not entrada or not saida:
        return Decimal("0.00")
    base = date(2000, 1, 1)
    dt_ent = datetime.combine(base, entrada)
    dt_sai = datetime.combine(base, saida)
    if dt_sai <= dt_ent:
        dt_sai += timedelta(days=1)
    minutos_brutos = int((dt_sai - dt_ent).total_seconds() // 60)
    minutos_liquidos = max(0, minutos_brutos - max(0, int(intervalo_minutos or 0)))
    return (Decimal(minutos_liquidos) / Decimal("60")).quantize(Decimal("0.01"))


def _jornada_diaria_funcionario(funcionario: Funcionario) -> Decimal:
    if funcionario.horario_entrada and funcionario.horario_saida:
        horas = calcular_horas_registro(
            funcionario.horario_entrada,
            funcionario.horario_saida,
            intervalo_minutos=60,
        )
        if horas > 0:
            return horas
    return funcionario.jornada_diaria_padrao


def recalcular_folha_ponto(
    folha_ponto: FolhaPonto,
    *,
    recalcular_pelos_registros: bool = False,
) -> FolhaPonto:
    """
    Calcula o salário proporcional às horas trabalhadas no mês, horas extras
    (50% e 100%) e descontos por faltas/atrasos com base no salário do funcionário.
    """
    with transaction.atomic():
        fp = (
            FolhaPonto.objects.select_for_update(of=("self",))
            .select_related("funcionario")
            .get(pk=folha_ponto.pk)
        )
        if fp.status != FolhaPonto.StatusFolha.ABERTA:
            raise ValidationError("Folha de ponto já lançada não pode ser recalculada.")

        func = fp.funcionario
        if recalcular_pelos_registros:
            registros = list(fp.registros.order_by("data"))
            jornada_dia = _jornada_diaria_funcionario(func)
            horas_normais_tot = Decimal("0.00")
            extras_50_tot = Decimal("0.00")
            extras_100_tot = Decimal("0.00")
            faltas_tot = Decimal("0.00")

            for reg in registros:
                if reg.falta:
                    faltas_tot += jornada_dia
                    continue
                if reg.feriado_ou_domingo:
                    extras_100_tot += reg.horas_dia
                    continue
                if reg.horas_dia > jornada_dia:
                    horas_normais_tot += jornada_dia
                    extras_50_tot += reg.horas_dia - jornada_dia
                else:
                    horas_normais_tot += reg.horas_dia

            fp.horas_trabalhadas = horas_normais_tot.quantize(Decimal("0.01"))
            fp.horas_extras_50 = extras_50_tot.quantize(Decimal("0.01"))
            fp.horas_extras_100 = extras_100_tot.quantize(Decimal("0.01"))
            fp.horas_falta = faltas_tot.quantize(Decimal("0.01"))

        if fp.horas_previstas <= 0:
            raise ValidationError("As horas mensais previstas devem ser maiores que zero.")

        salario_base = func.salario_base.quantize(Decimal("0.01"))
        valor_hora = (salario_base / fp.horas_previstas).quantize(Decimal("0.0001"))

        # Se o usuário informou um total bruto de horas acima do previsto sem separar extras,
        # separa automaticamente o excedente como hora extra 50%.
        horas_normais = fp.horas_trabalhadas
        extras_50 = fp.horas_extras_50
        if horas_normais > fp.horas_previstas and extras_50 == Decimal("0.00"):
            extras_50 = (horas_normais - fp.horas_previstas).quantize(Decimal("0.01"))
            horas_normais = fp.horas_previstas
            fp.horas_trabalhadas = horas_normais
            fp.horas_extras_50 = extras_50

        if horas_normais == fp.horas_previstas:
            valor_salario_horas = salario_base
        else:
            valor_salario_horas = (horas_normais * valor_hora).quantize(Decimal("0.01"))

        valor_ex_50 = (extras_50 * valor_hora * Decimal("1.50")).quantize(Decimal("0.01"))
        valor_ex_100 = (fp.horas_extras_100 * valor_hora * Decimal("2.00")).quantize(
            Decimal("0.01")
        )
        valor_extras = (valor_ex_50 + valor_ex_100).quantize(Decimal("0.01"))
        valor_descontos = (fp.horas_falta * valor_hora).quantize(Decimal("0.01"))
        total_apurado = max(
            Decimal("0.00"),
            (valor_salario_horas + valor_extras - valor_descontos).quantize(Decimal("0.01")),
        )

        fp.salario_base_referencia = salario_base
        fp.valor_hora = valor_hora
        fp.valor_salario_horas = valor_salario_horas
        fp.valor_extras = valor_extras
        fp.valor_descontos_falta = valor_descontos
        fp.valor_total_apurado = total_apurado
        fp.save()
        return fp


def criar_ou_atualizar_folha_ponto(
    *,
    funcionario: Funcionario,
    ano: int,
    mes: int,
    horas_trabalhadas: Decimal,
    horas_previstas: Decimal | None = None,
    horas_extras_50: Decimal = Decimal("0.00"),
    horas_extras_100: Decimal = Decimal("0.00"),
    horas_falta: Decimal = Decimal("0.00"),
    observacao: str = "",
    usuario=None,
) -> FolhaPonto:
    """Cria ou atualiza a folha de ponto da competência e calcula o salário apurado."""
    with transaction.atomic():
        fp = FolhaPonto.objects.filter(
            funcionario=funcionario,
            competencia_ano=ano,
            competencia_mes=mes,
        ).first()

        if fp is not None and fp.status != FolhaPonto.StatusFolha.ABERTA:
            raise ValidationError(
                f"A folha de ponto de {funcionario.nome} ({mes:02d}/{ano}) já foi lançada."
            )

        divisor = (
            Decimal(horas_previstas).quantize(Decimal("0.01"))
            if horas_previstas is not None
            else funcionario.horas_mensais_padrao
        )
        if fp is None:
            fp = FolhaPonto.objects.create(
                funcionario=funcionario,
                competencia_ano=ano,
                competencia_mes=mes,
                horas_previstas=divisor,
                horas_trabalhadas=Decimal(horas_trabalhadas).quantize(Decimal("0.01")),
                horas_extras_50=Decimal(horas_extras_50).quantize(Decimal("0.01")),
                horas_extras_100=Decimal(horas_extras_100).quantize(Decimal("0.01")),
                horas_falta=Decimal(horas_falta).quantize(Decimal("0.01")),
                observacao=(observacao or "").strip(),
                usuario=usuario,
            )
        else:
            fp.horas_previstas = divisor
            fp.horas_trabalhadas = Decimal(horas_trabalhadas).quantize(Decimal("0.01"))
            fp.horas_extras_50 = Decimal(horas_extras_50).quantize(Decimal("0.01"))
            fp.horas_extras_100 = Decimal(horas_extras_100).quantize(Decimal("0.01"))
            fp.horas_falta = Decimal(horas_falta).quantize(Decimal("0.01"))
            fp.observacao = (observacao or "").strip()
            fp.save()

        return recalcular_folha_ponto(fp, recalcular_pelos_registros=False)


def adicionar_registro_ponto(
    folha_ponto: FolhaPonto,
    *,
    data_registro: date,
    entrada: time | None = None,
    saida: time | None = None,
    intervalo_minutos: int = 60,
    feriado_ou_domingo: bool = False,
    falta: bool = False,
    observacao: str = "",
) -> RegistroPonto:
    """Registra um dia no espelho de ponto e recalcula automaticamente a folha do mês."""
    if folha_ponto.status != FolhaPonto.StatusFolha.ABERTA:
        raise ValidationError("Não é possível alterar registros de uma folha já lançada.")

    if data_registro.year != folha_ponto.competencia_ano or data_registro.month != folha_ponto.competencia_mes:
        raise ValidationError(
            f"A data deve pertencer à competência {folha_ponto.competencia_label}."
        )

    horas_dia = (
        Decimal("0.00")
        if falta
        else calcular_horas_registro(entrada, saida, intervalo_minutos)
    )
    if not falta and horas_dia <= 0:
        raise ValidationError(
            "Informe entrada e saída válidas (ou marque Falta para o dia)."
        )

    with transaction.atomic():
        registro, _ = RegistroPonto.objects.update_or_create(
            folha_ponto=folha_ponto,
            data=data_registro,
            defaults={
                "entrada": None if falta else entrada,
                "saida": None if falta else saida,
                "intervalo_minutos": 0 if falta else max(0, int(intervalo_minutos or 0)),
                "feriado_ou_domingo": False if falta else feriado_ou_domingo,
                "falta": falta,
                "horas_dia": horas_dia,
                "observacao": (observacao or "").strip(),
            },
        )
        recalcular_folha_ponto(folha_ponto, recalcular_pelos_registros=True)
        return registro


def lancar_folha_ponto_no_financeiro(
    folha_ponto: FolhaPonto,
    *,
    data_vencimento: date,
    incluir_fgts: bool = True,
    data_vencimento_fgts: date | None = None,
    forma_pagamento: str = ContaPagar.FormaPagamento.PIX,
    pago_a_vista: bool = False,
    usuario=None,
) -> FolhaPonto:
    """
    Transforma a folha de ponto calculada em lançamento oficial de Folha de Pagamento
    (e opcionalmente FGTS de 8% sobre o total apurado), gerando Contas a Pagar e
    contabilizando automaticamente na DRE do setor do funcionário.
    """
    with transaction.atomic():
        fp = (
            FolhaPonto.objects.select_for_update(of=("self",))
            .select_related("funcionario")
            .get(pk=folha_ponto.pk)
        )
        if fp.status != FolhaPonto.StatusFolha.ABERTA:
            raise ValidationError("Esta folha de ponto já foi lançada no financeiro.")

        fp = recalcular_folha_ponto(fp, recalcular_pelos_registros=False)
        if fp.valor_total_apurado <= 0:
            raise ValidationError(
                "O salário total apurado na folha de ponto deve ser maior que zero."
            )

        responsavel = usuario or fp.usuario
        obs_folha = (
            f"Apurado via Folha de Ponto #{fp.pk}: "
            f"{fp.horas_trabalhadas}h normais (R$ {fp.valor_hora:.2f}/h), "
            f"{fp.horas_extras_50}h extras 50%, {fp.horas_extras_100}h extras 100%, "
            f"{fp.horas_falta}h faltas."
        )
        if fp.observacao:
            obs_folha = f"{obs_folha} {fp.observacao}"

        # Se valor_salario_horas for 0 (ex.: só extras), usa valor_total_apurado no bruto
        if fp.valor_salario_horas > 0:
            bruto = fp.valor_salario_horas
            acresc = fp.valor_extras
            desc = fp.valor_descontos_falta
        else:
            bruto = fp.valor_total_apurado
            acresc = Decimal("0.00")
            desc = Decimal("0.00")

        lanc_folha = LancamentoRH.objects.create(
            funcionario=fp.funcionario,
            tipo=LancamentoRH.TipoLancamento.FOLHA,
            competencia_ano=fp.competencia_ano,
            competencia_mes=fp.competencia_mes,
            valor_bruto=bruto,
            acrescimos=acresc,
            descontos=desc,
            data_vencimento=data_vencimento,
            forma_pagamento=forma_pagamento,
            pago_a_vista=pago_a_vista,
            observacao=obs_folha,
            usuario=responsavel,
        )
        confirmar_lancamento_rh(lanc_folha, usuario=responsavel)

        lanc_fgts = None
        if incluir_fgts and fp.fgts_apurado > 0:
            lanc_fgts = LancamentoRH.objects.create(
                funcionario=fp.funcionario,
                tipo=LancamentoRH.TipoLancamento.FGTS,
                competencia_ano=fp.competencia_ano,
                competencia_mes=fp.competencia_mes,
                valor_bruto=fp.fgts_apurado,
                data_vencimento=data_vencimento_fgts or data_vencimento,
                forma_pagamento=ContaPagar.FormaPagamento.BOLETO,
                pago_a_vista=False,
                observacao=f"FGTS (8%) apurado sobre Folha de Ponto #{fp.pk} (base R$ {fp.valor_total_apurado:.2f}).",
                usuario=responsavel,
            )
            confirmar_lancamento_rh(lanc_fgts, usuario=responsavel)

        fp.lancamento_folha = lanc_folha
        fp.lancamento_fgts = lanc_fgts
        fp.status = FolhaPonto.StatusFolha.LANCADA
        fp.save(
            update_fields=[
                "lancamento_folha",
                "lancamento_fgts",
                "status",
                "atualizado_em",
            ]
        )
        return fp


def _somente_digitos(texto: str) -> str:
    return re.sub(r"\D+", "", texto or "")


def identificar_funcionario_ponto(identificador: str) -> Funcionario:
    """Localiza funcionário ativo pelo PIN do ponto ou pelo CPF (com ou sem máscara)."""
    bruto = (identificador or "").strip()
    if not bruto:
        raise ValidationError("Informe o CPF ou o PIN do funcionário para registrar o ponto.")

    func = Funcionario.objects.filter(ativo=True, pin_ponto=bruto).first()
    if func is not None:
        return func

    digitos = _somente_digitos(bruto)
    if digitos:
        func = Funcionario.objects.filter(ativo=True, cpf=bruto).first()
        if func is not None:
            return func
        for candidato in Funcionario.objects.filter(ativo=True):
            if _somente_digitos(candidato.cpf) == digitos:
                return candidato

    raise ValidationError(
        "Funcionário não encontrado ou inativo. Verifique o CPF ou PIN informado."
    )


def _batidas_do_dia(funcionario: Funcionario, data_local: date) -> list[BatidaPonto]:
    inicio = timezone.make_aware(datetime.combine(data_local, time.min))
    fim = timezone.make_aware(datetime.combine(data_local, time.max))
    return list(
        BatidaPonto.objects.filter(
            funcionario=funcionario,
            data_hora__range=(inicio, fim),
        ).order_by("data_hora", "id")
    )


def proxima_batida_sugerida(funcionario: Funcionario, data_local: date) -> str:
    """Determina a próxima marcação lógica do dia para o funcionário."""
    batidas = _batidas_do_dia(funcionario, data_local)
    tipos_ja_batidos = [b.tipo for b in batidas]
    if not tipos_ja_batidos:
        return BatidaPonto.TipoBatida.ENTRADA
    ultimo = tipos_ja_batidos[-1]
    if ultimo == BatidaPonto.TipoBatida.ENTRADA:
        return BatidaPonto.TipoBatida.SAIDA_INTERVALO
    if ultimo == BatidaPonto.TipoBatida.SAIDA_INTERVALO:
        return BatidaPonto.TipoBatida.RETORNO_INTERVALO
    return BatidaPonto.TipoBatida.SAIDA


def _sincronizar_batidas_com_folha_ponto(
    funcionario: Funcionario,
    data_local: date,
) -> RegistroPonto:
    """
    Consolida as batidas do relógio de ponto no RegistroPonto daquele dia e
    recalcula automaticamente as horas e o salário apurado na FolhaPonto do mês.
    """
    fp, _ = FolhaPonto.objects.get_or_create(
        funcionario=funcionario,
        competencia_ano=data_local.year,
        competencia_mes=data_local.month,
        defaults={
            "horas_previstas": funcionario.horas_mensais_padrao,
            "salario_base_referencia": funcionario.salario_base,
        },
    )
    if fp.status != FolhaPonto.StatusFolha.ABERTA:
        raise ValidationError(
            f"A folha de ponto de {fp.competencia_label} já foi fechada e lançada no financeiro."
        )

    batidas = _batidas_do_dia(funcionario, data_local)
    entrada_dt = None
    saida_int_dt = None
    retorno_int_dt = None
    saida_dt = None

    for b in batidas:
        dt_loc = timezone.localtime(b.data_hora)
        if b.tipo == BatidaPonto.TipoBatida.ENTRADA and entrada_dt is None:
            entrada_dt = dt_loc
        elif b.tipo == BatidaPonto.TipoBatida.SAIDA_INTERVALO and saida_int_dt is None:
            saida_int_dt = dt_loc
        elif b.tipo == BatidaPonto.TipoBatida.RETORNO_INTERVALO:
            retorno_int_dt = dt_loc
        elif b.tipo == BatidaPonto.TipoBatida.SAIDA:
            saida_dt = dt_loc

    intervalo_min = 0
    if saida_int_dt and retorno_int_dt and retorno_int_dt > saida_int_dt:
        intervalo_min = int((retorno_int_dt - saida_int_dt).total_seconds() // 60)

    entrada_t = entrada_dt.time().replace(second=0, microsecond=0) if entrada_dt else None
    saida_t = saida_dt.time().replace(second=0, microsecond=0) if saida_dt else None
    horas_dia = (
        calcular_horas_registro(entrada_t, saida_t, intervalo_min)
        if entrada_t and saida_t
        else Decimal("0.00")
    )

    registro_existente = RegistroPonto.objects.filter(
        folha_ponto=fp,
        data=data_local,
    ).first()
    eh_domingo_ou_feriado = (
        registro_existente.feriado_ou_domingo
        if registro_existente is not None
        else (data_local.weekday() == 6)
    )

    registro, _ = RegistroPonto.objects.update_or_create(
        folha_ponto=fp,
        data=data_local,
        defaults={
            "entrada": entrada_t,
            "saida": saida_t,
            "intervalo_minutos": intervalo_min,
            "feriado_ou_domingo": eh_domingo_ou_feriado,
            "falta": False,
            "horas_dia": horas_dia,
            "observacao": "Registrado pelo Relógio de Ponto",
        },
    )

    recalcular_folha_ponto(fp, recalcular_pelos_registros=True)
    return registro


def registrar_batida_ponto(
    *,
    identificador: str = "",
    funcionario: Funcionario | None = None,
    tipo: str = "",
    metodo_validacao: str = BatidaPonto.MetodoValidacao.PIN_CPF,
    confianca_biometria: Decimal | None = None,
    foto_registro: str = "",
    ip_origem: str | None = None,
    latitude: Decimal | None = None,
    longitude: Decimal | None = None,
    precisao_gps_metros: Decimal | None = None,
    distancia_empresa_metros: Decimal | None = None,
    local_trabalho: LocalTrabalho | None = None,
    observacao: str = "",
    agora: datetime | None = None,
) -> BatidaPonto:
    """
    Registra uma marcação oficial no Relógio de Ponto (com hora do servidor,
    proteção anti-duplicidade e código de autenticação) e atualiza a Folha de Ponto.
    """
    momento = agora or timezone.now()
    momento_local = timezone.localtime(momento)
    data_local = momento_local.date()

    with transaction.atomic():
        if funcionario is not None:
            if not funcionario.ativo:
                raise ValidationError("Funcionário inativo não pode registrar ponto.")
            func = funcionario
        else:
            func = identificar_funcionario_ponto(identificador)

        # Proteção contra clique duplo (< 60 segundos)
        ultima = (
            BatidaPonto.objects.filter(funcionario=func)
            .order_by("-data_hora", "-id")
            .first()
        )
        if ultima is not None:
            diff = abs((momento - ultima.data_hora).total_seconds())
            if diff < 60:
                raise ValidationError(
                    "Ponto já registrado há menos de 1 minuto para este funcionário. "
                    "Aguarde antes de registrar novamente."
                )

        tipo_final = (tipo or "").strip()
        if not tipo_final:
            tipo_final = proxima_batida_sugerida(func, data_local)
        elif tipo_final not in BatidaPonto.TipoBatida.values:
            raise ValidationError("Tipo de batida inválido.")

        batidas_hoje = _batidas_do_dia(func, data_local)
        if tipo_final == BatidaPonto.TipoBatida.ENTRADA and any(
            b.tipo == BatidaPonto.TipoBatida.ENTRADA for b in batidas_hoje
        ):
            raise ValidationError(
                "A Entrada de hoje já foi registrada para este funcionário."
            )

        payload_hash = f"{func.pk}|{func.cpf}|{tipo_final}|{metodo_validacao}|{momento.isoformat()}"
        codigo_auth = hashlib.sha256(payload_hash.encode("utf-8")).hexdigest()[:12].upper()

        batida = BatidaPonto.objects.create(
            funcionario=func,
            tipo=tipo_final,
            metodo_validacao=metodo_validacao,
            data_hora=momento,
            codigo_autenticacao=codigo_auth,
            ip_origem=ip_origem,
            latitude=latitude,
            longitude=longitude,
            precisao_gps_metros=precisao_gps_metros,
            distancia_empresa_metros=distancia_empresa_metros,
            local_trabalho=local_trabalho,
            confianca_biometria=confianca_biometria,
            foto_registro=foto_registro or "",
            observacao=(observacao or "").strip(),
        )

        registro = _sincronizar_batidas_com_folha_ponto(func, data_local)
        batida.registro_ponto = registro
        batida.save(update_fields=["registro_ponto"])
        return batida


def autenticar_funcionario_app(cpf: str, senha: str) -> Funcionario:
    """
    Autentica no App Meu Ponto exclusivamente um funcionário ativo já cadastrado
    no sistema principal da empresa, usando CPF + Senha do App (hash seguro).
    """
    digitos_cpf = _somente_digitos(cpf)
    senha_limpa = (senha or "").strip()
    if not digitos_cpf or not senha_limpa:
        raise ValidationError("Informe seu CPF e sua senha de acesso ao App.")

    candidato = None
    for f in Funcionario.objects.filter(ativo=True):
        if _somente_digitos(f.cpf) == digitos_cpf:
            candidato = f
            break

    if candidato is None:
        raise ValidationError("CPF ou senha inválidos.")

    if not candidato.possui_senha_app:
        raise ValidationError(
            "Senha de acesso ao App ainda não foi criada no seu cadastro. Solicite ao RH."
        )

    if not candidato.verificar_senha_app(senha_limpa):
        raise ValidationError("CPF ou senha inválidos.")

    return candidato


def calcular_distancia_metros(
    lat1: float | Decimal,
    lon1: float | Decimal,
    lat2: float | Decimal,
    lon2: float | Decimal,
) -> Decimal:
    """Calcula a distância geodésica entre duas coordenadas em metros (fórmula de Haversine)."""
    r_terra = 6371000.0
    phi1 = math.radians(float(lat1))
    phi2 = math.radians(float(lat2))
    d_phi = math.radians(float(lat2) - float(lat1))
    d_lambda = math.radians(float(lon2) - float(lon1))

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    metros = r_terra * c
    return Decimal(f"{metros:.2f}")


def validar_localizacao_empresa(
    latitude: Decimal,
    longitude: Decimal,
    *,
    ip_origem: str | None = None,
) -> tuple[LocalTrabalho, Decimal]:
    """
    Verifica se as coordenadas GPS do celular estão dentro do raio permitido de
    pelo menos um LocalTrabalho ativo da empresa (e valida Wi-Fi se configurado).
    """
    if not (Decimal("-90") <= latitude <= Decimal("90")) or not (
        Decimal("-180") <= longitude <= Decimal("180")
    ):
        raise ValidationError("Coordenadas GPS inválidas recebidas do aparelho.")

    locais = list(LocalTrabalho.objects.filter(ativo=True))
    if not locais:
        raise ValidationError(
            "A empresa ainda não configurou a localização autorizada no ERP. Solicite ao RH."
        )

    melhor_local = None
    menor_distancia = None
    for local in locais:
        dist = calcular_distancia_metros(
            latitude, longitude, local.latitude, local.longitude
        )
        if menor_distancia is None or dist < menor_distancia:
            menor_distancia = dist
            melhor_local = local

    if melhor_local is None or menor_distancia is None:
        raise ValidationError("Não foi possível validar sua localização.")

    if menor_distancia > Decimal(melhor_local.raio_metros):
        raise ValidationError(
            f"Fora da área da empresa: você está a {menor_distancia:.0f} m de "
            f"'{melhor_local.nome}' (máximo permitido: {melhor_local.raio_metros} m). "
            f"Aproxime-se do local de trabalho para bater o ponto."
        )

    ips_autorizados = melhor_local.lista_ips_autorizados
    if ips_autorizados and (ip_origem or "").strip() not in ips_autorizados:
        raise ValidationError(
            f"Conecte-se ao Wi-Fi autorizado de '{melhor_local.nome}' para registrar o ponto."
        )

    return melhor_local, menor_distancia


def registrar_batida_ponto_app(
    funcionario: Funcionario,
    *,
    latitude: Decimal,
    longitude: Decimal,
    precisao_gps: Decimal | None = None,
    tipo: str = "",
    foto_registro: str = "",
    ip_origem: str | None = None,
    observacao: str = "",
    agora: datetime | None = None,
) -> BatidaPonto:
    """Registra batida pelo App Web Instalável validando geofencing GPS e selfie (se exigida)."""
    local, distancia = validar_localizacao_empresa(
        latitude,
        longitude,
        ip_origem=ip_origem,
    )

    if local.exigir_selfie and not (foto_registro or "").strip():
        raise ValidationError(
            f"O local '{local.nome}' exige uma selfie no momento da batida de ponto."
        )

    obs_final = (observacao or "").strip()
    if not obs_final:
        obs_final = f"App GPS — {local.nome} ({distancia:.0f}m)"

    return registrar_batida_ponto(
        funcionario=funcionario,
        tipo=tipo,
        metodo_validacao=BatidaPonto.MetodoValidacao.APP_GPS,
        foto_registro=foto_registro or "",
        ip_origem=ip_origem,
        latitude=latitude.quantize(Decimal("0.000001")),
        longitude=longitude.quantize(Decimal("0.000001")),
        precisao_gps_metros=(
            precisao_gps.quantize(Decimal("0.01"))
            if precisao_gps is not None
            else None
        ),
        distancia_empresa_metros=distancia,
        local_trabalho=local,
        observacao=obs_final[:150],
        agora=agora,
    )
