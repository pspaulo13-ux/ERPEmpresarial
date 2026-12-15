import base64
import json
import os
import secrets
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from contabil.services import MESES_PT
from financeiro.models import ContaPagar

from .biometria import (
    autenticar_batida_facial,
    autenticar_batida_webauthn,
    cadastrar_credencial_webauthn,
    cadastrar_facial_usb,
    detectar_dispositivos_usb_locais,
    gerar_challenge_webauthn,
)
from .models import (
    BatidaPonto,
    CredencialBiometrica,
    FolhaPonto,
    Funcionario,
    LancamentoRH,
    RegistroPonto,
)
from .services import (
    adicionar_registro_ponto,
    cancelar_lancamento_rh,
    confirmar_lancamento_rh,
    criar_ou_atualizar_folha_ponto,
    gerar_decimo_terceiro_lote,
    gerar_folha_mensal_lote,
    lancar_folha_ponto_no_financeiro,
    recalcular_folha_ponto,
    registrar_batida_ponto,
)


def _parse_decimal(valor: str, padrao: Decimal | None = None) -> Decimal:
    texto = (valor or "").strip().replace(",", ".")
    if not texto:
        if padrao is not None:
            return padrao
        raise ValidationError("Informe um valor numérico válido.")
    try:
        return Decimal(texto)
    except InvalidOperation as exc:
        raise ValidationError(f"Valor numérico inválido: '{valor}'.") from exc


def _parse_time(valor: str) -> time | None:
    texto = (valor or "").strip()
    if not texto:
        return None
    try:
        return time.fromisoformat(texto)
    except ValueError as exc:
        raise ValidationError(f"Horário inválido: '{valor}'.") from exc


@login_required
def lista_funcionarios(request):
    hoje = timezone.localdate()

    if request.method == "POST":
        nome = request.POST.get("nome", "").strip()
        cpf = request.POST.get("cpf", "").strip()
        cargo = request.POST.get("cargo", "").strip()
        setor = request.POST.get("setor", Funcionario.SetorEmpresa.OPERACIONAL).strip()
        escala = request.POST.get("escala_trabalho", "").strip()
        telefone = request.POST.get("telefone", "").strip()
        email = request.POST.get("email", "").strip()
        chave_pix = request.POST.get("chave_pix", "").strip()
        pin_ponto = request.POST.get("pin_ponto", "").strip()
        senha_app = request.POST.get("senha_app", "").strip()
        confirmar_senha_app = request.POST.get("confirmar_senha_app", "").strip()
        admissao_str = request.POST.get("data_admissao", "").strip()

        try:
            if not nome or not cpf or not cargo:
                raise ValidationError("Informe nome, CPF e cargo do funcionário.")
            if not senha_app:
                raise ValidationError(
                    "Crie uma senha de acesso ao App Meu Ponto para o funcionário."
                )
            if senha_app != confirmar_senha_app:
                raise ValidationError(
                    "A confirmação da senha do App não confere com a senha informada."
                )
            if setor not in Funcionario.SetorEmpresa.values:
                raise ValidationError("Setor da empresa inválido.")

            salario_base = _parse_decimal(request.POST.get("salario_base", ""))
            horario_entrada = _parse_time(request.POST.get("horario_entrada", ""))
            horario_saida = _parse_time(request.POST.get("horario_saida", ""))

            try:
                carga = int(request.POST.get("carga_horaria_semanal", "44") or "44")
            except ValueError as exc:
                raise ValidationError("Carga horária deve ser um número inteiro.") from exc

            try:
                data_admissao = (
                    date.fromisoformat(admissao_str) if admissao_str else hoje
                )
            except ValueError as exc:
                raise ValidationError("Data de admissão inválida.") from exc

            func = Funcionario(
                nome=nome,
                cpf=cpf,
                cargo=cargo,
                setor=setor,
                salario_base=salario_base,
                horario_entrada=horario_entrada,
                horario_saida=horario_saida,
                carga_horaria_semanal=carga,
                escala_trabalho=escala,
                data_admissao=data_admissao,
                telefone=telefone,
                email=email,
                chave_pix=chave_pix,
                pin_ponto=pin_ponto,
            )
            func.definir_senha_app(senha_app)
            func.full_clean()
            func.save()
            messages.success(
                request,
                f"Funcionário '{func.nome}' cadastrado no setor {func.get_setor_display()} com acesso ao App Meu Ponto liberado!",
            )
            return redirect("rh:funcionarios")
        except IntegrityError:
            messages.error(request, f"Já existe um funcionário cadastrado com o CPF '{cpf}'.")
        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)

    setor_filtro = request.GET.get("setor", "").strip()
    qs = Funcionario.objects.order_by("-ativo", "nome")
    if setor_filtro in Funcionario.SetorEmpresa.values:
        qs = qs.filter(setor=setor_filtro)

    funcionarios = list(qs)
    ativos = [f for f in Funcionario.objects.filter(ativo=True)]
    folha_base_total = sum((f.salario_base for f in ativos), Decimal("0.00"))
    fgts_estimado_total = sum((f.fgts_mensal_estimado for f in ativos), Decimal("0.00"))
    qtd_adm = sum(
        1
        for f in ativos
        if f.setor
        in (Funcionario.SetorEmpresa.ADMINISTRATIVO, Funcionario.SetorEmpresa.FINANCEIRO)
    )
    qtd_operacional = len(ativos) - qtd_adm

    return render(
        request,
        "rh/funcionarios.html",
        {
            "funcionarios": funcionarios,
            "setor_filtro": setor_filtro,
            "setor_choices": Funcionario.SetorEmpresa.choices,
            "qtd_ativos": len(ativos),
            "qtd_adm": qtd_adm,
            "qtd_operacional": qtd_operacional,
            "folha_base_total": folha_base_total,
            "fgts_estimado_total": fgts_estimado_total,
            "hoje_iso": hoje.isoformat(),
        },
    )


@login_required
def editar_funcionario(request, pk):
    func = get_object_or_404(Funcionario, pk=pk)

    if request.method == "POST":
        try:
            func.nome = request.POST.get("nome", "").strip()
            func.cpf = request.POST.get("cpf", "").strip()
            func.cargo = request.POST.get("cargo", "").strip()
            func.setor = request.POST.get("setor", func.setor).strip()
            func.salario_base = _parse_decimal(request.POST.get("salario_base", ""))
            func.horario_entrada = _parse_time(request.POST.get("horario_entrada", ""))
            func.horario_saida = _parse_time(request.POST.get("horario_saida", ""))
            func.carga_horaria_semanal = int(
                request.POST.get("carga_horaria_semanal", "44") or "44"
            )
            func.escala_trabalho = request.POST.get("escala_trabalho", "").strip()
            func.telefone = request.POST.get("telefone", "").strip()
            func.email = request.POST.get("email", "").strip()
            func.chave_pix = request.POST.get("chave_pix", "").strip()
            func.pin_ponto = request.POST.get("pin_ponto", "").strip()
            func.ativo = request.POST.get("ativo") == "on"

            nova_senha_app = request.POST.get("nova_senha_app", "").strip()
            confirmar_nova_senha = request.POST.get("confirmar_nova_senha_app", "").strip()
            if nova_senha_app or confirmar_nova_senha:
                if nova_senha_app != confirmar_nova_senha:
                    raise ValidationError(
                        "A confirmação da nova senha do App não confere."
                    )
                func.definir_senha_app(nova_senha_app)

            demissao_str = request.POST.get("data_demissao", "").strip()
            func.data_demissao = (
                date.fromisoformat(demissao_str) if demissao_str else None
            )

            func.full_clean()
            func.save()
            messages.success(request, f"Cadastro de '{func.nome}' atualizado.")
            return redirect("rh:funcionarios")
        except (ValueError, ValidationError) as exc:
            msgs = exc.messages if hasattr(exc, "messages") else [str(exc)]
            for msg in msgs:
                messages.error(request, msg)

    return render(
        request,
        "rh/editar_funcionario.html",
        {
            "funcionario": func,
            "setor_choices": Funcionario.SetorEmpresa.choices,
        },
    )


@login_required
def lista_lancamentos_rh(request):
    hoje = timezone.localdate()
    funcionarios_ativos = list(Funcionario.objects.filter(ativo=True).order_by("nome"))
    funcionarios_json = [
        {
            "id": f.pk,
            "nome": f.nome,
            "setor": f.get_setor_display(),
            "salario_base": str(f.salario_base),
            "fgts": str(f.fgts_mensal_estimado),
        }
        for f in funcionarios_ativos
    ]

    if request.method == "POST":
        acao = request.POST.get("acao", "individual").strip()
        try:
            if acao == "lote_folha":
                ano = int(request.POST.get("ano", hoje.year))
                mes = int(request.POST.get("mes", hoje.month))
                venc_folha = date.fromisoformat(request.POST.get("vencimento_folha", "").strip())
                incluir_fgts = request.POST.get("incluir_fgts") == "on"
                venc_fgts_str = request.POST.get("vencimento_fgts", "").strip()
                venc_fgts = date.fromisoformat(venc_fgts_str) if venc_fgts_str else venc_folha
                forma = request.POST.get("forma_pagamento", ContaPagar.FormaPagamento.PIX).strip()

                criados = gerar_folha_mensal_lote(
                    ano=ano,
                    mes=mes,
                    data_vencimento_folha=venc_folha,
                    incluir_fgts=incluir_fgts,
                    data_vencimento_fgts=venc_fgts,
                    forma_pagamento=forma,
                    usuario=request.user,
                )
                messages.success(
                    request,
                    f"{len(criados)} lançamento(s) de Folha/FGTS gerados para {mes:02d}/{ano} no Contas a Pagar e na DRE.",
                )
                return redirect(f"{request.path}?ano={ano}&mes={mes}")

            if acao == "lote_13":
                ano = int(request.POST.get("ano", hoje.year))
                mes = int(request.POST.get("mes", 11))
                percentual = _parse_decimal(request.POST.get("percentual", "50"))
                venc = date.fromisoformat(request.POST.get("vencimento_13", "").strip())
                forma = request.POST.get("forma_pagamento", ContaPagar.FormaPagamento.PIX).strip()
                desc = request.POST.get("descricao_parcela", "13º Salário").strip()

                criados = gerar_decimo_terceiro_lote(
                    ano=ano,
                    mes=mes,
                    percentual=percentual,
                    data_vencimento=venc,
                    forma_pagamento=forma,
                    descricao_parcela=desc,
                    usuario=request.user,
                )
                messages.success(
                    request,
                    f"{len(criados)} lançamento(s) de 13º Salário gerados no Contas a Pagar e na DRE ({mes:02d}/{ano}).",
                )
                return redirect(f"{request.path}?ano={ano}&mes={mes}")

            # Lançamento individual
            func_id = request.POST.get("funcionario", "").strip()
            func = Funcionario.objects.filter(pk=func_id).first()
            if func is None:
                raise ValidationError("Selecione um funcionário.")

            tipo = request.POST.get("tipo", LancamentoRH.TipoLancamento.FOLHA).strip()
            if tipo not in LancamentoRH.TipoLancamento.values:
                raise ValidationError("Tipo de lançamento de RH inválido.")

            ano = int(request.POST.get("competencia_ano", hoje.year))
            mes = int(request.POST.get("competencia_mes", hoje.month))
            valor_bruto = _parse_decimal(request.POST.get("valor_bruto", ""))
            acrescimos = _parse_decimal(
                request.POST.get("acrescimos", "0"),
                padrao=Decimal("0.00"),
            )
            descontos = _parse_decimal(
                request.POST.get("descontos", "0"),
                padrao=Decimal("0.00"),
            )
            venc_str = request.POST.get("data_vencimento", "").strip()
            data_vencimento = date.fromisoformat(venc_str) if venc_str else hoje
            forma = request.POST.get("forma_pagamento", ContaPagar.FormaPagamento.PIX).strip()
            pago_a_vista = request.POST.get("pago_a_vista") == "on"
            observacao = request.POST.get("observacao", "").strip()

            lanc = LancamentoRH(
                funcionario=func,
                tipo=tipo,
                competencia_ano=ano,
                competencia_mes=mes,
                valor_bruto=valor_bruto,
                acrescimos=acrescimos,
                descontos=descontos,
                data_vencimento=data_vencimento,
                forma_pagamento=forma,
                pago_a_vista=pago_a_vista,
                observacao=observacao,
                usuario=request.user,
            )
            lanc.full_clean()
            lanc.save()
            confirmar_lancamento_rh(lanc, usuario=request.user)
            messages.success(
                request,
                f"{lanc.get_tipo_display()} de {func.nome} (R$ {lanc.valor_liquido:.2f}) lançado no Contas a Pagar e na DRE.",
            )
            return redirect(f"{request.path}?ano={ano}&mes={mes}")

        except (ValueError, ValidationError) as exc:
            msgs = exc.messages if hasattr(exc, "messages") else [str(exc)]
            for msg in msgs:
                messages.error(request, msg)

    ano_filtro = request.GET.get("ano", "").strip()
    mes_filtro = request.GET.get("mes", "").strip()
    tipo_filtro = request.GET.get("tipo", "").strip()
    setor_filtro = request.GET.get("setor", "").strip()

    qs = LancamentoRH.objects.select_related(
        "funcionario",
        "conta_pagar",
        "usuario",
    ).order_by("-competencia_ano", "-competencia_mes", "-id")

    if ano_filtro.isdigit():
        qs = qs.filter(competencia_ano=int(ano_filtro))
    if mes_filtro.isdigit():
        qs = qs.filter(competencia_mes=int(mes_filtro))
    if tipo_filtro in LancamentoRH.TipoLancamento.values:
        qs = qs.filter(tipo=tipo_filtro)
    if setor_filtro in Funcionario.SetorEmpresa.values:
        qs = qs.filter(funcionario__setor=setor_filtro)

    lancamentos = list(qs[:150])
    confirmados = [
        l for l in lancamentos if l.status == LancamentoRH.StatusLancamento.CONFIRMADO
    ]
    total_confirmado = sum((l.valor_liquido for l in confirmados), Decimal("0.00"))

    return render(
        request,
        "rh/lancamentos_rh.html",
        {
            "lancamentos": lancamentos,
            "funcionarios_ativos": funcionarios_ativos,
            "funcionarios_json": funcionarios_json,
            "tipo_choices": LancamentoRH.TipoLancamento.choices,
            "setor_choices": Funcionario.SetorEmpresa.choices,
            "formas_pagamento": ContaPagar.FormaPagamento.choices,
            "meses_choices": MESES_PT,
            "ano_atual": hoje.year,
            "mes_atual": hoje.month,
            "hoje_iso": hoje.isoformat(),
            "ano_filtro": ano_filtro,
            "mes_filtro": mes_filtro,
            "tipo_filtro": tipo_filtro,
            "setor_filtro": setor_filtro,
            "total_confirmado": total_confirmado,
        },
    )


@login_required
@require_POST
def cancelar_lancamento_rh_view(request, pk):
    lanc = get_object_or_404(LancamentoRH, pk=pk)
    try:
        cancelar_lancamento_rh(lanc, usuario=request.user)
        messages.success(
            request,
            f"Lançamento de RH #{lanc.pk} cancelado, Conta a Pagar cancelada e DRE estornada.",
        )
    except ValidationError as exc:
        for msg in exc.messages:
            messages.error(request, msg)
    return redirect("rh:lancamentos")


@login_required
def lista_folhas_ponto(request):
    hoje = timezone.localdate()
    funcionarios_ativos = list(Funcionario.objects.filter(ativo=True).order_by("nome"))
    funcionarios_ponto_json = [
        {
            "id": f.pk,
            "nome": f.nome,
            "setor": f.get_setor_display(),
            "salario_base": str(f.salario_base),
            "horas_mensais": str(f.horas_mensais_padrao),
        }
        for f in funcionarios_ativos
    ]

    if request.method == "POST":
        func_id = request.POST.get("funcionario", "").strip()
        try:
            func = Funcionario.objects.filter(pk=func_id).first()
            if func is None:
                raise ValidationError("Selecione um funcionário.")

            ano = int(request.POST.get("competencia_ano", hoje.year))
            mes = int(request.POST.get("competencia_mes", hoje.month))
            horas_previstas = _parse_decimal(
                request.POST.get("horas_previstas", ""),
                padrao=func.horas_mensais_padrao,
            )
            horas_trabalhadas = _parse_decimal(
                request.POST.get("horas_trabalhadas", "0"),
                padrao=Decimal("0.00"),
            )
            horas_extras_50 = _parse_decimal(
                request.POST.get("horas_extras_50", "0"),
                padrao=Decimal("0.00"),
            )
            horas_extras_100 = _parse_decimal(
                request.POST.get("horas_extras_100", "0"),
                padrao=Decimal("0.00"),
            )
            horas_falta = _parse_decimal(
                request.POST.get("horas_falta", "0"),
                padrao=Decimal("0.00"),
            )
            observacao = request.POST.get("observacao", "").strip()

            fp = criar_ou_atualizar_folha_ponto(
                funcionario=func,
                ano=ano,
                mes=mes,
                horas_previstas=horas_previstas,
                horas_trabalhadas=horas_trabalhadas,
                horas_extras_50=horas_extras_50,
                horas_extras_100=horas_extras_100,
                horas_falta=horas_falta,
                observacao=observacao,
                usuario=request.user,
            )
            messages.success(
                request,
                f"Folha de ponto de {func.nome} ({fp.competencia_label}) calculada: "
                f"R$ {fp.valor_total_apurado:.2f} (R$ {fp.valor_hora:.2f}/h).",
            )
            return redirect("rh:ponto_detalhe", pk=fp.pk)
        except (ValueError, ValidationError) as exc:
            msgs = exc.messages if hasattr(exc, "messages") else [str(exc)]
            for msg in msgs:
                messages.error(request, msg)

    folhas = list(
        FolhaPonto.objects.select_related(
            "funcionario",
            "lancamento_folha",
            "lancamento_fgts",
        ).order_by("-competencia_ano", "-competencia_mes", "funcionario__nome")[:100]
    )

    return render(
        request,
        "rh/folha_ponto_lista.html",
        {
            "folhas": folhas,
            "funcionarios_ativos": funcionarios_ativos,
            "funcionarios_ponto_json": funcionarios_ponto_json,
            "meses_choices": MESES_PT,
            "ano_atual": hoje.year,
            "mes_atual": hoje.month,
        },
    )


@login_required
def detalhe_folha_ponto(request, pk):
    fp = get_object_or_404(
        FolhaPonto.objects.select_related(
            "funcionario",
            "lancamento_folha__conta_pagar",
            "lancamento_fgts__conta_pagar",
        ),
        pk=pk,
    )
    hoje = timezone.localdate()

    if request.method == "POST":
        acao = request.POST.get("acao", "").strip()
        try:
            if acao == "adicionar_registro":
                data_reg = date.fromisoformat(request.POST.get("data", "").strip())
                falta = request.POST.get("falta") == "on"
                feriado = request.POST.get("feriado_ou_domingo") == "on"
                entrada = _parse_time(request.POST.get("entrada", ""))
                saida = _parse_time(request.POST.get("saida", ""))
                intervalo = int(request.POST.get("intervalo_minutos", "60") or "60")
                obs = request.POST.get("observacao", "").strip()

                adicionar_registro_ponto(
                    fp,
                    data_registro=data_reg,
                    entrada=entrada,
                    saida=saida,
                    intervalo_minutos=intervalo,
                    feriado_ou_domingo=feriado,
                    falta=falta,
                    observacao=obs,
                )
                messages.success(
                    request,
                    f"Registro de {data_reg.strftime('%d/%m/%Y')} salvo e salário recalculado.",
                )
                return redirect("rh:ponto_detalhe", pk=fp.pk)

            if acao == "excluir_registro":
                reg_id = request.POST.get("registro_id", "").strip()
                if fp.status != FolhaPonto.StatusFolha.ABERTA:
                    raise ValidationError("Folha já lançada não pode ser alterada.")
                reg = get_object_or_404(RegistroPonto, pk=reg_id, folha_ponto=fp)
                reg.delete()
                recalcular_folha_ponto(fp, recalcular_pelos_registros=True)
                messages.info(request, "Registro diário removido e folha recalculada.")
                return redirect("rh:ponto_detalhe", pk=fp.pk)

            if acao == "atualizar_totais":
                criar_ou_atualizar_folha_ponto(
                    funcionario=fp.funcionario,
                    ano=fp.competencia_ano,
                    mes=fp.competencia_mes,
                    horas_previstas=_parse_decimal(
                        request.POST.get("horas_previstas", ""),
                        padrao=fp.horas_previstas,
                    ),
                    horas_trabalhadas=_parse_decimal(
                        request.POST.get("horas_trabalhadas", "0"),
                        padrao=Decimal("0.00"),
                    ),
                    horas_extras_50=_parse_decimal(
                        request.POST.get("horas_extras_50", "0"),
                        padrao=Decimal("0.00"),
                    ),
                    horas_extras_100=_parse_decimal(
                        request.POST.get("horas_extras_100", "0"),
                        padrao=Decimal("0.00"),
                    ),
                    horas_falta=_parse_decimal(
                        request.POST.get("horas_falta", "0"),
                        padrao=Decimal("0.00"),
                    ),
                    observacao=request.POST.get("observacao", "").strip(),
                    usuario=request.user,
                )
                messages.success(request, "Totais de horas atualizados e salário recalculado.")
                return redirect("rh:ponto_detalhe", pk=fp.pk)

            if acao == "lancar_financeiro":
                venc = date.fromisoformat(request.POST.get("data_vencimento", "").strip())
                incluir_fgts = request.POST.get("incluir_fgts") == "on"
                venc_fgts_str = request.POST.get("data_vencimento_fgts", "").strip()
                venc_fgts = date.fromisoformat(venc_fgts_str) if venc_fgts_str else venc
                forma = request.POST.get("forma_pagamento", ContaPagar.FormaPagamento.PIX).strip()
                pago_a_vista = request.POST.get("pago_a_vista") == "on"

                fp = lancar_folha_ponto_no_financeiro(
                    fp,
                    data_vencimento=venc,
                    incluir_fgts=incluir_fgts,
                    data_vencimento_fgts=venc_fgts,
                    forma_pagamento=forma,
                    pago_a_vista=pago_a_vista,
                    usuario=request.user,
                )
                messages.success(
                    request,
                    f"Folha de ponto lançada com sucesso! Salário de R$ {fp.valor_total_apurado:.2f} "
                    f"enviado para o RH, Contas a Pagar e DRE.",
                )
                return redirect("rh:ponto_detalhe", pk=fp.pk)

        except (ValueError, ValidationError) as exc:
            msgs = exc.messages if hasattr(exc, "messages") else [str(exc)]
            for msg in msgs:
                messages.error(request, msg)

    registros = list(fp.registros.order_by("data"))
    data_padrao_reg = date(fp.competencia_ano, fp.competencia_mes, 1).isoformat()

    return render(
        request,
        "rh/folha_ponto_detalhe.html",
        {
            "fp": fp,
            "registros": registros,
            "formas_pagamento": ContaPagar.FormaPagamento.choices,
            "hoje_iso": hoje.isoformat(),
            "data_padrao_reg": data_padrao_reg,
        },
    )


def _ip_cliente(request) -> str | None:
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


@login_required
def relogio_ponto_view(request):
    comprovante = None

    if request.method == "POST":
        identificador = request.POST.get("identificador", "").strip()
        tipo = request.POST.get("tipo", "").strip()
        observacao = request.POST.get("observacao", "").strip()
        try:
            comprovante = registrar_batida_ponto(
                identificador=identificador,
                tipo=tipo,
                ip_origem=_ip_cliente(request),
                observacao=observacao,
            )
            dt_local = timezone.localtime(comprovante.data_hora)
            messages.success(
                request,
                f"Ponto registrado: {comprovante.funcionario.nome} — "
                f"{comprovante.get_tipo_display()} às {dt_local.strftime('%H:%M:%S')} "
                f"(NSR {comprovante.nsr_formatado}).",
            )
        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)

    hoje = timezone.localdate()
    inicio_dia = timezone.make_aware(datetime.combine(hoje, time.min))
    fim_dia = timezone.make_aware(datetime.combine(hoje, time.max))

    batidas_hoje = list(
        BatidaPonto.objects.select_related(
            "funcionario",
            "registro_ponto__folha_ponto",
        )
        .filter(data_hora__range=(inicio_dia, fim_dia))
        .order_by("-data_hora", "-id")[:100]
    )

    qtd_digitais = CredencialBiometrica.objects.filter(
        tipo=CredencialBiometrica.TipoBiometria.DIGITAL_WEBAUTHN,
        ativo=True,
        funcionario__ativo=True,
    ).count()
    qtd_faciais = CredencialBiometrica.objects.filter(
        tipo=CredencialBiometrica.TipoBiometria.FACIAL_CAMERA_USB,
        ativo=True,
        funcionario__ativo=True,
    ).count()
    funcionarios_ativos = list(
        Funcionario.objects.filter(ativo=True).order_by("nome")
    )

    return render(
        request,
        "rh/relogio_ponto.html",
        {
            "comprovante": comprovante,
            "batidas_hoje": batidas_hoje,
            "tipo_choices": BatidaPonto.TipoBatida.choices,
            "agora_servidor": timezone.localtime(timezone.now()),
            "qtd_digitais": qtd_digitais,
            "qtd_faciais": qtd_faciais,
            "funcionarios_ativos": funcionarios_ativos,
        },
    )


def _json_body(request) -> dict:
    try:
        raw = request.body.decode("utf-8") if request.body else "{}"
        data = json.loads(raw or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationError("Corpo JSON inválido.") from exc
    if not isinstance(data, dict):
        raise ValidationError("Payload JSON deve ser um objeto.")
    return data


def _rp_id(request) -> str:
    host = (request.get_host() or "localhost").split(":")[0].strip().lower()
    return host or "localhost"


def _serializar_comprovante(batida: BatidaPonto) -> dict:
    dt_local = timezone.localtime(batida.data_hora)
    folha_url = ""
    salario_apurado = None
    horas_dia = None
    if batida.registro_ponto_id and batida.registro_ponto.folha_ponto_id:
        fp = batida.registro_ponto.folha_ponto
        folha_url = reverse("rh:ponto_detalhe", args=[fp.pk])
        salario_apurado = f"{fp.valor_total_apurado:.2f}"
        horas_dia = f"{batida.registro_ponto.horas_dia:.2f}"

    return {
        "id": batida.pk,
        "nsr": batida.nsr_formatado,
        "funcionario": batida.funcionario.nome,
        "cargo": batida.funcionario.cargo,
        "setor": batida.funcionario.get_setor_display(),
        "tipo": batida.tipo,
        "tipo_label": batida.get_tipo_display(),
        "metodo": batida.metodo_validacao,
        "metodo_label": batida.get_metodo_validacao_display(),
        "confianca": (
            f"{batida.confianca_biometria:.1f}"
            if batida.confianca_biometria is not None
            else None
        ),
        "data_hora": dt_local.strftime("%d/%m/%Y %H:%M:%S"),
        "hora": dt_local.strftime("%H:%M:%S"),
        "codigo_autenticacao": batida.codigo_autenticacao,
        "folha_url": folha_url,
        "salario_apurado": salario_apurado,
        "horas_dia": horas_dia,
    }


@login_required
def biometria_usb_view(request):
    funcionarios_ativos = list(
        Funcionario.objects.filter(ativo=True).order_by("nome")
    )
    credenciais = list(
        CredencialBiometrica.objects.select_related("funcionario")
        .filter(ativo=True)
        .order_by("funcionario__nome", "tipo", "-criado_em")
    )
    dispositivos_usb = detectar_dispositivos_usb_locais()
    qtd_digitais = sum(
        1
        for c in credenciais
        if c.tipo == CredencialBiometrica.TipoBiometria.DIGITAL_WEBAUTHN
    )
    qtd_faciais = sum(
        1
        for c in credenciais
        if c.tipo == CredencialBiometrica.TipoBiometria.FACIAL_CAMERA_USB
    )
    qtd_externos = sum(
        1
        for c in credenciais
        if c.tipo == CredencialBiometrica.TipoBiometria.TEMPLATE_USB_EXTERNO
    )
    token_configurado = bool(os.environ.get("BIOMETRIA_API_TOKEN", "").strip())

    return render(
        request,
        "rh/biometria_usb.html",
        {
            "funcionarios_ativos": funcionarios_ativos,
            "credenciais": credenciais,
            "dispositivos_usb": dispositivos_usb,
            "qtd_digitais": qtd_digitais,
            "qtd_faciais": qtd_faciais,
            "qtd_externos": qtd_externos,
            "token_configurado": token_configurado,
            "api_endpoint_url": request.build_absolute_uri(
                reverse("rh:api_ponto_biometria")
            ),
        },
    )


@login_required
@require_POST
def excluir_credencial_biometrica_view(request, pk):
    cred = get_object_or_404(CredencialBiometrica, pk=pk)
    nome = cred.funcionario.nome
    tipo_label = cred.get_tipo_display()
    cred.delete()
    messages.success(
        request,
        f"Credencial '{tipo_label}' de {nome} removida com sucesso.",
    )
    return redirect("rh:biometria")


@login_required
@require_POST
def webauthn_cadastro_iniciar(request):
    try:
        dados = _json_body(request)
        func_id = dados.get("funcionario_id")
        func = Funcionario.objects.filter(pk=func_id, ativo=True).first()
        if func is None:
            raise ValidationError("Selecione um funcionário ativo para cadastrar a digital.")

        challenge = gerar_challenge_webauthn()
        request.session["webauthn_reg_challenge"] = challenge
        request.session["webauthn_reg_func_id"] = func.pk

        user_id_b64 = (
            base64.urlsafe_b64encode(f"erp-func-{func.pk}".encode("utf-8"))
            .rstrip(b"=")
            .decode("ascii")
        )
        existentes = list(
            CredencialBiometrica.objects.filter(
                funcionario=func,
                tipo=CredencialBiometrica.TipoBiometria.DIGITAL_WEBAUTHN,
                ativo=True,
            ).values_list("credential_id", flat=True)
        )

        return JsonResponse(
            {
                "ok": True,
                "publicKey": {
                    "rp": {"name": "ERP Empresarial", "id": _rp_id(request)},
                    "user": {
                        "id": user_id_b64,
                        "name": func.cpf,
                        "displayName": func.nome,
                    },
                    "challenge": challenge,
                    "pubKeyCredParams": [
                        {"type": "public-key", "alg": -7},
                        {"type": "public-key", "alg": -257},
                    ],
                    "timeout": 60000,
                    "attestation": "none",
                    "authenticatorSelection": {
                        "userVerification": "preferred",
                        "residentKey": "preferred",
                    },
                    "excludeCredentials": [
                        {"type": "public-key", "id": cid} for cid in existentes if cid
                    ],
                },
            }
        )
    except ValidationError as exc:
        return JsonResponse({"ok": False, "erro": "; ".join(exc.messages)}, status=400)


@login_required
@require_POST
def webauthn_cadastro_finalizar(request):
    try:
        dados = _json_body(request)
        challenge = request.session.pop("webauthn_reg_challenge", "")
        func_id = request.session.pop("webauthn_reg_func_id", None)
        if not challenge or not func_id:
            raise ValidationError("Sessão de cadastro biométrico expirada. Tente novamente.")

        func = Funcionario.objects.filter(pk=func_id, ativo=True).first()
        if func is None:
            raise ValidationError("Funcionário não encontrado ou inativo.")

        cred = cadastrar_credencial_webauthn(
            func,
            credential_id=dados.get("credential_id", ""),
            client_data_b64=dados.get("client_data_json", ""),
            attestation_b64=dados.get("attestation_object", ""),
            challenge_esperado=challenge,
            nome_dispositivo=dados.get("nome_dispositivo", ""),
        )
        return JsonResponse(
            {
                "ok": True,
                "credencial_id": cred.pk,
                "funcionario": func.nome,
                "dispositivo": cred.nome_dispositivo,
            }
        )
    except ValidationError as exc:
        return JsonResponse({"ok": False, "erro": "; ".join(exc.messages)}, status=400)


@login_required
@require_POST
def webauthn_autenticar_iniciar(request):
    try:
        dados = _json_body(request)
        func_id = dados.get("funcionario_id")

        qs = CredencialBiometrica.objects.filter(
            tipo=CredencialBiometrica.TipoBiometria.DIGITAL_WEBAUTHN,
            ativo=True,
            funcionario__ativo=True,
        )
        if func_id:
            qs = qs.filter(funcionario_id=func_id)

        cred_ids = [cid for cid in qs.values_list("credential_id", flat=True) if cid]
        if not cred_ids:
            raise ValidationError(
                "Nenhuma digital/biometria USB cadastrada ainda. Cadastre em Biometria USB primeiro."
            )

        challenge = gerar_challenge_webauthn()
        request.session["webauthn_auth_challenge"] = challenge

        return JsonResponse(
            {
                "ok": True,
                "publicKey": {
                    "challenge": challenge,
                    "rpId": _rp_id(request),
                    "timeout": 60000,
                    "userVerification": "preferred",
                    "allowCredentials": [
                        {"type": "public-key", "id": cid} for cid in cred_ids
                    ],
                },
            }
        )
    except ValidationError as exc:
        return JsonResponse({"ok": False, "erro": "; ".join(exc.messages)}, status=400)


@login_required
@require_POST
def webauthn_autenticar_finalizar(request):
    try:
        dados = _json_body(request)
        challenge = request.session.pop("webauthn_auth_challenge", "")
        if not challenge:
            raise ValidationError("Desafio de autenticação expirado. Tente ler a digital novamente.")

        batida = autenticar_batida_webauthn(
            credential_id=dados.get("credential_id", ""),
            client_data_b64=dados.get("client_data_json", ""),
            auth_data_b64=dados.get("authenticator_data", ""),
            challenge_esperado=challenge,
            tipo_batida=(dados.get("tipo") or "").strip(),
            ip_origem=_ip_cliente(request),
            observacao=(dados.get("observacao") or "").strip(),
        )
        return JsonResponse(
            {
                "ok": True,
                "comprovante": _serializar_comprovante(batida),
            }
        )
    except ValidationError as exc:
        return JsonResponse({"ok": False, "erro": "; ".join(exc.messages)}, status=400)


@login_required
@require_POST
def facial_cadastrar_view(request):
    try:
        dados = _json_body(request)
        func_id = dados.get("funcionario_id")
        func = Funcionario.objects.filter(pk=func_id, ativo=True).first()
        if func is None:
            raise ValidationError("Selecione um funcionário ativo para cadastrar o rosto.")

        foto = (dados.get("foto_referencia") or "").strip()
        if len(foto) > 250_000:
            raise ValidationError("Imagem de referência excede o limite permitido.")

        cred = cadastrar_facial_usb(
            func,
            vetor_facial=dados.get("vetor_facial"),
            foto_referencia=foto,
            nome_dispositivo=(dados.get("nome_dispositivo") or "").strip(),
        )
        return JsonResponse(
            {
                "ok": True,
                "credencial_id": cred.pk,
                "funcionario": func.nome,
                "dispositivo": cred.nome_dispositivo,
            }
        )
    except ValidationError as exc:
        return JsonResponse({"ok": False, "erro": "; ".join(exc.messages)}, status=400)


@login_required
@require_POST
def facial_autenticar_view(request):
    try:
        dados = _json_body(request)
        func_id = dados.get("funcionario_id") or None
        if func_id is not None and str(func_id).strip():
            try:
                func_id = int(func_id)
            except (TypeError, ValueError) as exc:
                raise ValidationError("Funcionário inválido.") from exc
        else:
            func_id = None

        foto = (dados.get("foto_registro") or "").strip()
        if len(foto) > 250_000:
            foto = ""

        batida, score = autenticar_batida_facial(
            vetor_facial=dados.get("vetor_facial"),
            foto_registro=foto,
            funcionario_id=func_id,
            tipo_batida=(dados.get("tipo") or "").strip(),
            ip_origem=_ip_cliente(request),
            observacao=(dados.get("observacao") or "").strip(),
        )
        return JsonResponse(
            {
                "ok": True,
                "confianca": f"{score:.1f}",
                "comprovante": _serializar_comprovante(batida),
            }
        )
    except ValidationError as exc:
        return JsonResponse({"ok": False, "erro": "; ".join(exc.messages)}, status=400)


@csrf_exempt
@require_POST
def api_ponto_biometria_usb(request):
    """
    Endpoint JSON para ponte/agente local de leitores biométricos USB proprietários
    (Control iD, Nitgen, Futronic, DigitalPersona, ZKTeco).
    Requer cabeçalho X-Biometria-Token igual à variável BIOMETRIA_API_TOKEN.
    """
    token_esperado = os.environ.get("BIOMETRIA_API_TOKEN", "").strip()
    token_recebido = (request.headers.get("X-Biometria-Token") or "").strip()
    if not token_esperado or not secrets.compare_digest(token_recebido, token_esperado):
        return JsonResponse(
            {
                "ok": False,
                "erro": "Token do leitor USB inválido ou BIOMETRIA_API_TOKEN não configurado.",
            },
            status=403,
        )

    try:
        dados = _json_body(request)
        cred_id = (dados.get("credential_id") or "").strip()
        identificador = (dados.get("identificador") or "").strip()
        dispositivo = (dados.get("dispositivo") or "Leitor Biométrico USB (Agente Local)").strip()
        tipo = (dados.get("tipo") or "").strip()
        observacao = (dados.get("observacao") or f"Validado via {dispositivo}").strip()

        confianca_raw = dados.get("confianca")
        confianca = None
        if confianca_raw is not None and str(confianca_raw).strip() != "":
            confianca = _parse_decimal(str(confianca_raw))

        cred = None
        funcionario = None
        if cred_id:
            cred = (
                CredencialBiometrica.objects.select_related("funcionario")
                .filter(credential_id=cred_id, ativo=True, funcionario__ativo=True)
                .first()
            )
            if cred is None:
                raise ValidationError(
                    "Credencial biométrica USB não encontrada ou inativa."
                )
            funcionario = cred.funcionario

        batida = registrar_batida_ponto(
            identificador=identificador,
            funcionario=funcionario,
            tipo=tipo,
            metodo_validacao=BatidaPonto.MetodoValidacao.API_USB,
            confianca_biometria=confianca,
            ip_origem=_ip_cliente(request),
            observacao=observacao[:150],
        )
        if cred is not None:
            cred.ultimo_uso_em = timezone.now()
            cred.save(update_fields=["ultimo_uso_em"])

        return JsonResponse(
            {
                "ok": True,
                "comprovante": _serializar_comprovante(batida),
            }
        )
    except ValidationError as exc:
        return JsonResponse({"ok": False, "erro": "; ".join(exc.messages)}, status=400)
