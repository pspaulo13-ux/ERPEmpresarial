from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from cadastros.models import Fornecedor
from contabil.models import ContaContabil
from contabil.services import garantir_plano_contas_padrao

from .models import ContaBancaria, ContaPagar, ContaReceber, MovimentoBancario
from .services import (
    atualizar_conta_pagar_aberta,
    baixar_conta_pagar,
    baixar_conta_receber,
    cancelar_conta_pagar,
    conciliar_movimento_com_conta_pagar,
    conciliar_movimento_com_conta_receber,
    conciliar_movimento_direto_dre,
    criar_conta_bancaria,
    criar_despesa_recorrente,
    criar_lancamento_avulso,
    desconciliar_movimento,
    excluir_movimento_bancario,
    gerar_relatorio_recebimentos,
    importar_extrato_csv,
    registrar_movimento_bancario,
)


def _parse_decimal(valor: str) -> Decimal:
    texto = (valor or "").strip().replace(",", ".")
    if not texto:
        raise ValidationError("Informe um valor válido.")
    try:
        return Decimal(texto)
    except InvalidOperation as exc:
        raise ValidationError(f"Valor numérico inválido: '{valor}'.") from exc


@login_required
def lista_contas_pagar(request):
    filtro = request.GET.get("filtro", "").strip()
    hoje = timezone.localdate()

    todas_qs = ContaPagar.objects.select_related(
        "fornecedor",
        "nota_fiscal_entrada",
        "conta_contabil",
        "usuario",
    ).order_by("data_vencimento", "-id")

    if filtro == "abertas":
        contas_qs = todas_qs.filter(status=ContaPagar.StatusConta.ABERTA)
    elif filtro == "vencidas":
        contas_qs = todas_qs.filter(
            status=ContaPagar.StatusConta.ABERTA,
            data_vencimento__lt=hoje,
        )
    elif filtro == "recorrentes":
        contas_qs = todas_qs.filter(recorrente=True).exclude(
            status=ContaPagar.StatusConta.CANCELADA
        )
    elif filtro == "pagas":
        contas_qs = todas_qs.filter(status=ContaPagar.StatusConta.PAGA)
    elif filtro == "a_vista":
        contas_qs = todas_qs.filter(
            status=ContaPagar.StatusConta.PAGA,
            pago_a_vista=True,
        )
    elif filtro == "canceladas":
        contas_qs = todas_qs.filter(status=ContaPagar.StatusConta.CANCELADA)
    else:
        contas_qs = todas_qs

    contas = list(contas_qs[:150])
    todas = list(todas_qs[:500])

    total_aberto = sum(
        (c.valor for c in todas if c.status == ContaPagar.StatusConta.ABERTA),
        Decimal("0.00"),
    )
    total_vencido = sum(
        (
            c.valor
            for c in todas
            if c.status == ContaPagar.StatusConta.ABERTA and c.data_vencimento < hoje
        ),
        Decimal("0.00"),
    )
    total_a_vista = sum(
        (
            c.valor
            for c in todas
            if c.status == ContaPagar.StatusConta.PAGA and c.pago_a_vista
        ),
        Decimal("0.00"),
    )
    total_pago = sum(
        (c.valor for c in todas if c.status == ContaPagar.StatusConta.PAGA),
        Decimal("0.00"),
    )

    return render(
        request,
        "financeiro/lista_contas_pagar.html",
        {
            "contas": contas,
            "filtro": filtro,
            "total_aberto": total_aberto,
            "total_vencido": total_vencido,
            "total_a_vista": total_a_vista,
            "total_pago": total_pago,
        },
    )


@login_required
def nova_conta_pagar(request):
    garantir_plano_contas_padrao()
    fornecedores = Fornecedor.objects.filter(ativo=True).order_by("nome")
    contas_despesa = ContaContabil.objects.filter(
        ativo=True,
        aceita_lancamento=True,
        tipo__in=(ContaContabil.TipoConta.DESPESA, ContaContabil.TipoConta.CUSTO),
    ).order_by("codigo")
    hoje = timezone.localdate()
    vencimento_padrao = (hoje + timedelta(days=30)).isoformat()

    if request.method == "POST":
        descricao = request.POST.get("descricao", "").strip()
        fornecedor_id = request.POST.get("fornecedor", "").strip()
        conta_contabil_id = request.POST.get("conta_contabil", "").strip()
        documento_referencia = request.POST.get("documento_referencia", "").strip()
        categoria = request.POST.get(
            "categoria", ContaPagar.CategoriaDespesa.NOTA_AVULSA
        ).strip()
        forma_pagamento = request.POST.get(
            "forma_pagamento", ContaPagar.FormaPagamento.BOLETO
        ).strip()
        condicao = request.POST.get("condicao_pagamento", "A_PRAZO").strip()
        data_emissao_str = request.POST.get("data_emissao", "").strip()
        vencimento_str = request.POST.get("primeiro_vencimento", "").strip()
        prog_str = request.POST.get("data_pagamento_programado", "").strip()
        observacao = request.POST.get("observacao", "").strip()

        try:
            valor = _parse_decimal(request.POST.get("valor", ""))
            fornecedor = None
            if fornecedor_id:
                fornecedor = Fornecedor.objects.filter(pk=fornecedor_id).first()
                if fornecedor is None:
                    raise ValidationError("Fornecedor selecionado não encontrado.")

            conta_contabil = None
            if conta_contabil_id:
                conta_contabil = ContaContabil.objects.filter(
                    pk=conta_contabil_id, ativo=True
                ).first()

            if categoria not in ContaPagar.CategoriaDespesa.values:
                raise ValidationError("Categoria inválida.")
            if forma_pagamento not in ContaPagar.FormaPagamento.values:
                raise ValidationError("Forma de pagamento inválida.")

            try:
                data_emissao = (
                    date.fromisoformat(data_emissao_str) if data_emissao_str else hoje
                )
                primeiro_vencimento = (
                    date.fromisoformat(vencimento_str) if vencimento_str else None
                )
                data_prog = date.fromisoformat(prog_str) if prog_str else None
            except ValueError as exc:
                raise ValidationError("Data informada é inválida.") from exc

            if condicao == "RECORRENTE":
                try:
                    qtd_meses = int(
                        request.POST.get("quantidade_meses", "12") or "12"
                    )
                except ValueError as exc:
                    raise ValidationError(
                        "A quantidade de meses deve ser um número inteiro."
                    ) from exc

                venc_base = primeiro_vencimento or hoje
                contas = criar_despesa_recorrente(
                    descricao=descricao,
                    valor_mensal=valor,
                    quantidade_meses=qtd_meses,
                    primeiro_vencimento=venc_base,
                    data_pagamento_programado=data_prog or venc_base,
                    fornecedor=fornecedor,
                    conta_contabil=conta_contabil,
                    documento_referencia=documento_referencia,
                    categoria=categoria,
                    forma_pagamento=forma_pagamento,
                    observacao=observacao,
                    usuario=request.user,
                )
                messages.success(
                    request,
                    f"{len(contas)} despesa(s) mensal(is) programada(s) para os próximos meses "
                    f"no Contas a Pagar e refletidas na DRE de cada mês.",
                )
                return redirect("financeiro:contas_pagar")

            try:
                qtd_parcelas = int(request.POST.get("quantidade_parcelas", "1") or "1")
                intervalo_dias = int(request.POST.get("intervalo_dias", "30") or "30")
            except ValueError as exc:
                raise ValidationError(
                    "Parcelas e intervalo devem ser números inteiros."
                ) from exc

            pago_a_vista = condicao == "A_VISTA"
            contas = criar_lancamento_avulso(
                descricao=descricao,
                valor=valor,
                fornecedor=fornecedor,
                conta_contabil=conta_contabil,
                documento_referencia=documento_referencia,
                categoria=categoria,
                forma_pagamento=forma_pagamento,
                pago_a_vista=pago_a_vista,
                data_emissao=data_emissao,
                primeiro_vencimento=primeiro_vencimento,
                data_pagamento_programado=data_prog,
                quantidade_parcelas=qtd_parcelas,
                intervalo_dias=intervalo_dias,
                observacao=observacao,
                usuario=request.user,
            )

            if pago_a_vista:
                messages.success(
                    request,
                    f"Lançamento à vista '{contas[0].descricao}' registrado como PAGO no ato e contabilizado na DRE.",
                )
            else:
                messages.success(
                    request,
                    f"{len(contas)} lançamento(s) criado(s) no Contas a Pagar e contabilizado(s) na DRE.",
                )
            return redirect("financeiro:contas_pagar")

        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)

    return render(
        request,
        "financeiro/nova_conta_pagar.html",
        {
            "fornecedores": fornecedores,
            "contas_despesa": contas_despesa,
            "categorias": ContaPagar.CategoriaDespesa.choices,
            "formas_pagamento": ContaPagar.FormaPagamento.choices,
            "hoje": hoje.isoformat(),
            "vencimento_padrao": vencimento_padrao,
        },
    )


@login_required
def editar_conta_pagar_view(request, pk):
    conta = get_object_or_404(ContaPagar, pk=pk)
    if conta.status != ContaPagar.StatusConta.ABERTA:
        messages.warning(
            request,
            "Somente contas em aberto podem ter valor ou data programada alterados.",
        )
        return redirect("financeiro:contas_pagar")

    if request.method == "POST":
        try:
            novo_valor = (
                _parse_decimal(request.POST.get("valor", ""))
                if conta.nota_fiscal_entrada_id is None
                else None
            )
            venc_str = request.POST.get("data_vencimento", "").strip()
            prog_str = request.POST.get("data_pagamento_programado", "").strip()
            observacao = request.POST.get("observacao", "").strip()

            try:
                nova_venc = date.fromisoformat(venc_str) if venc_str else None
                nova_prog = date.fromisoformat(prog_str) if prog_str else None
            except ValueError as exc:
                raise ValidationError("Data informada é inválida.") from exc

            atualizar_conta_pagar_aberta(
                conta,
                valor=novo_valor,
                data_vencimento=nova_venc,
                data_pagamento_programado=nova_prog,
                observacao=observacao,
                usuario=request.user,
            )
            messages.success(
                request,
                f"Conta '{conta.descricao}' atualizada com sucesso (DRE sincronizada).",
            )
            return redirect("financeiro:contas_pagar")
        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)

    return render(
        request,
        "financeiro/editar_conta_pagar.html",
        {
            "conta": conta,
            "vencimento_iso": conta.data_vencimento.isoformat(),
            "programado_iso": (
                conta.data_pagamento_programado.isoformat()
                if conta.data_pagamento_programado
                else conta.data_vencimento.isoformat()
            ),
        },
    )


@login_required
def lista_contas_receber(request):
    filtro = request.GET.get("filtro", "").strip()
    hoje = timezone.localdate()

    todas_qs = ContaReceber.objects.select_related(
        "cliente",
        "venda",
        "usuario",
    ).order_by("data_vencimento", "-id")

    if filtro == "abertas":
        contas_qs = todas_qs.filter(status=ContaReceber.StatusConta.ABERTA)
    elif filtro == "vencidas":
        contas_qs = todas_qs.filter(
            status=ContaReceber.StatusConta.ABERTA,
            data_vencimento__lt=hoje,
        )
    elif filtro == "recebidas":
        contas_qs = todas_qs.filter(status=ContaReceber.StatusConta.RECEBIDA)
    elif filtro == "a_vista":
        contas_qs = todas_qs.filter(
            status=ContaReceber.StatusConta.RECEBIDA,
            recebido_a_vista=True,
        )
    elif filtro == "canceladas":
        contas_qs = todas_qs.filter(status=ContaReceber.StatusConta.CANCELADA)
    else:
        contas_qs = todas_qs

    contas = list(contas_qs[:150])
    todas = list(todas_qs[:500])

    total_aberto = sum(
        (c.valor for c in todas if c.status == ContaReceber.StatusConta.ABERTA),
        Decimal("0.00"),
    )
    total_a_vista = sum(
        (
            c.valor
            for c in todas
            if c.status == ContaReceber.StatusConta.RECEBIDA and c.recebido_a_vista
        ),
        Decimal("0.00"),
    )
    total_recebido = sum(
        (c.valor for c in todas if c.status == ContaReceber.StatusConta.RECEBIDA),
        Decimal("0.00"),
    )

    return render(
        request,
        "financeiro/lista_contas_receber.html",
        {
            "contas": contas,
            "filtro": filtro,
            "total_aberto": total_aberto,
            "total_a_vista": total_a_vista,
            "total_recebido": total_recebido,
        },
    )


def _redirect_seguro(request, padrao="financeiro:contas_pagar"):
    proximo = request.POST.get("next", "").strip()
    if proximo and url_has_allowed_host_and_scheme(
        proximo,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(proximo)
    return redirect(padrao)


@login_required
@require_POST
def baixar_conta_view(request, pk):
    conta = get_object_or_404(ContaPagar, pk=pk)
    try:
        baixar_conta_pagar(conta, usuario=request.user)
        messages.success(request, f"Conta #{conta.pk} marcada como PAGA e contabilizada.")
    except ValidationError as exc:
        for msg in exc.messages:
            messages.error(request, msg)
    return _redirect_seguro(request, "financeiro:contas_pagar")


@login_required
@require_POST
def cancelar_conta_view(request, pk):
    conta = get_object_or_404(ContaPagar, pk=pk)
    try:
        cancelar_conta_pagar(conta, usuario=request.user)
        messages.success(request, f"Conta #{conta.pk} cancelada e estornada na contabilidade.")
    except ValidationError as exc:
        for msg in exc.messages:
            messages.error(request, msg)
    return _redirect_seguro(request, "financeiro:contas_pagar")


@login_required
@require_POST
def baixar_conta_receber_view(request, pk):
    conta = get_object_or_404(ContaReceber, pk=pk)
    try:
        baixar_conta_receber(conta, usuario=request.user)
        messages.success(
            request,
            f"Conta a receber #{conta.pk} marcada como RECEBIDA e contabilizada.",
        )
    except ValidationError as exc:
        for msg in exc.messages:
            messages.error(request, msg)
    return _redirect_seguro(request, "financeiro:contas_receber")


@login_required
def relatorio_recebimentos_view(request):
    hoje = timezone.localdate()
    atalho = request.GET.get("periodo", "").strip()

    if atalho == "ontem":
        ontem = hoje - timedelta(days=1)
        data_inicio, data_fim = ontem, ontem
    elif atalho == "7dias":
        data_inicio, data_fim = hoje - timedelta(days=6), hoje
    elif atalho == "mes":
        data_inicio, data_fim = date(hoje.year, hoje.month, 1), hoje
    else:
        data_inicio, data_fim = hoje, hoje
        dia_str = request.GET.get("data", "").strip()
        di_str = request.GET.get("data_inicio", "").strip()
        df_str = request.GET.get("data_fim", "").strip()
        try:
            if dia_str:
                d = date.fromisoformat(dia_str)
                data_inicio, data_fim = d, d
            elif di_str and df_str:
                di = date.fromisoformat(di_str)
                df = date.fromisoformat(df_str)
                if di > df:
                    messages.warning(
                        request,
                        "A data inicial não pode ser maior que a data final.",
                    )
                else:
                    data_inicio, data_fim = di, df
        except ValueError:
            messages.warning(request, "Data inválida. Exibindo o dia de hoje.")

    relatorio = gerar_relatorio_recebimentos(data_inicio, data_fim)

    return render(
        request,
        "financeiro/relatorio_recebimentos.html",
        {
            "relatorio": relatorio,
            "data_inicio_iso": data_inicio.isoformat(),
            "data_fim_iso": data_fim.isoformat(),
            "hoje_iso": hoje.isoformat(),
            "atalho": atalho,
        },
    )


@login_required
def lista_contas_bancarias(request):
    if request.method == "POST":
        nome = request.POST.get("nome", "").strip()
        banco = request.POST.get("banco", "").strip()
        agencia = request.POST.get("agencia", "").strip()
        numero_conta = request.POST.get("numero_conta", "").strip()
        tipo = request.POST.get("tipo", ContaBancaria.TipoConta.CORRENTE).strip()
        padrao = request.POST.get("padrao") == "on"
        saldo_str = request.POST.get("saldo_inicial", "0").strip()
        try:
            saldo_inicial = _parse_decimal(saldo_str) if saldo_str else Decimal("0.00")
            conta = criar_conta_bancaria(
                nome=nome,
                banco=banco,
                agencia=agencia,
                numero_conta=numero_conta,
                tipo=tipo,
                saldo_inicial=saldo_inicial,
                padrao=padrao,
            )
            messages.success(
                request,
                f"Conta bancária '{conta}' cadastrada com saldo inicial de R$ {conta.saldo_inicial:.2f}.",
            )
            return redirect("financeiro:bancos")
        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)

    contas = list(ContaBancaria.objects.filter(ativo=True).order_by("-padrao", "nome"))
    for c in contas:
        c.qtd_pendentes = c.movimentos.filter(conciliado=False).count()

    saldo_total = sum((c.saldo_atual for c in contas), Decimal("0.00"))

    return render(
        request,
        "financeiro/contas_bancarias.html",
        {
            "contas": contas,
            "saldo_total": saldo_total,
            "tipo_choices": ContaBancaria.TipoConta.choices,
        },
    )


@login_required
def conciliacao_bancaria_view(request):
    garantir_plano_contas_padrao()
    contas_bancarias = list(
        ContaBancaria.objects.filter(ativo=True).order_by("-padrao", "nome")
    )
    conta_id = request.GET.get("conta", "").strip() or request.POST.get("conta_bancaria", "").strip()
    conta_selecionada = None
    if conta_id:
        conta_selecionada = next(
            (c for c in contas_bancarias if str(c.pk) == str(conta_id)),
            None,
        )
    if conta_selecionada is None and contas_bancarias:
        conta_selecionada = contas_bancarias[0]

    if request.method == "POST":
        acao = request.POST.get("acao", "novo_movimento").strip()
        if conta_selecionada is None:
            messages.error(request, "Cadastre uma conta bancária antes de lançar movimentos.")
            return redirect("financeiro:bancos")

        if acao == "importar_csv":
            arquivo = request.FILES.get("arquivo_csv")
            conteudo = request.POST.get("conteudo_csv", "").strip()
            if arquivo is not None:
                conteudo = arquivo.read().decode("utf-8-sig", errors="replace")
            try:
                criados = importar_extrato_csv(
                    conta_selecionada,
                    conteudo,
                    usuario=request.user,
                )
                messages.success(
                    request,
                    f"{len(criados)} movimento(s) importado(s) para o extrato de {conta_selecionada.nome}.",
                )
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
            return redirect(f"{request.path}?conta={conta_selecionada.pk}")

        tipo = request.POST.get("tipo", MovimentoBancario.TipoMovimento.ENTRADA).strip()
        descricao = request.POST.get("descricao", "").strip()
        documento = request.POST.get("documento", "").strip()
        data_str = request.POST.get("data_movimento", "").strip()
        observacao = request.POST.get("observacao", "").strip()
        try:
            valor = _parse_decimal(request.POST.get("valor", ""))
            try:
                data_mov = (
                    date.fromisoformat(data_str) if data_str else timezone.localdate()
                )
            except ValueError as exc:
                raise ValidationError("Data do movimento inválida.") from exc

            registrar_movimento_bancario(
                conta_bancaria=conta_selecionada,
                tipo=tipo,
                valor=valor,
                descricao=descricao,
                data_movimento=data_mov,
                documento=documento,
                observacao=observacao,
                usuario=request.user,
            )
            messages.success(
                request,
                f"Movimento registrado no extrato de {conta_selecionada.nome}.",
            )
        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)
        return redirect(f"{request.path}?conta={conta_selecionada.pk}")

    filtro = request.GET.get("filtro", "").strip()
    movimentos = []
    total_entradas = Decimal("0.00")
    total_saidas = Decimal("0.00")
    qtd_pendentes = 0
    qtd_conciliados = 0

    if conta_selecionada is not None:
        base_qs = MovimentoBancario.objects.select_related(
            "conta_pagar",
            "conta_receber",
            "usuario",
        ).filter(conta_bancaria=conta_selecionada)

        todos_movs = list(base_qs[:500])
        for m in todos_movs:
            if m.tipo == MovimentoBancario.TipoMovimento.ENTRADA:
                total_entradas += m.valor
            else:
                total_saidas += m.valor
            if m.conciliado:
                qtd_conciliados += 1
            else:
                qtd_pendentes += 1

        if filtro == "pendentes":
            movs_qs = base_qs.filter(conciliado=False)
        elif filtro == "conciliados":
            movs_qs = base_qs.filter(conciliado=True)
        elif filtro == "entradas":
            movs_qs = base_qs.filter(tipo=MovimentoBancario.TipoMovimento.ENTRADA)
        elif filtro == "saidas":
            movs_qs = base_qs.filter(tipo=MovimentoBancario.TipoMovimento.SAIDA)
        else:
            movs_qs = base_qs

        movimentos = list(movs_qs[:150])

    # Títulos disponíveis para conciliação (ainda não vinculados a outro movimento conciliado)
    contas_pagar_disponiveis = list(
        ContaPagar.objects.exclude(status=ContaPagar.StatusConta.CANCELADA)
        .exclude(movimentos_bancarios__conciliado=True)
        .order_by("data_vencimento", "-id")[:200]
    )
    contas_receber_disponiveis = list(
        ContaReceber.objects.exclude(status=ContaReceber.StatusConta.CANCELADA)
        .exclude(movimentos_bancarios__conciliado=True)
        .order_by("data_vencimento", "-id")[:200]
    )
    contas_dre_despesa = list(
        ContaContabil.objects.filter(
            ativo=True,
            aceita_lancamento=True,
            tipo__in=(ContaContabil.TipoConta.DESPESA, ContaContabil.TipoConta.CUSTO),
        ).order_by("codigo")
    )
    contas_dre_receita = list(
        ContaContabil.objects.filter(
            ativo=True,
            aceita_lancamento=True,
            tipo=ContaContabil.TipoConta.RECEITA,
        ).order_by("codigo")
    )

    for mov in movimentos:
        if mov.tipo == MovimentoBancario.TipoMovimento.SAIDA:
            mov.opcoes_titulos = sorted(
                contas_pagar_disponiveis,
                key=lambda c: (0 if c.valor == mov.valor else 1, c.data_vencimento),
            )
            mov.tem_sugestao_exata = any(
                c.valor == mov.valor for c in contas_pagar_disponiveis
            )
        else:
            mov.opcoes_titulos = sorted(
                contas_receber_disponiveis,
                key=lambda c: (0 if c.valor == mov.valor else 1, c.data_vencimento),
            )
            mov.tem_sugestao_exata = any(
                c.valor == mov.valor for c in contas_receber_disponiveis
            )

    return render(
        request,
        "financeiro/conciliacao_bancaria.html",
        {
            "contas_bancarias": contas_bancarias,
            "conta_selecionada": conta_selecionada,
            "movimentos": movimentos,
            "filtro": filtro,
            "total_entradas": total_entradas,
            "total_saidas": total_saidas,
            "qtd_pendentes": qtd_pendentes,
            "qtd_conciliados": qtd_conciliados,
            "contas_dre_despesa": contas_dre_despesa,
            "contas_dre_receita": contas_dre_receita,
            "hoje_iso": timezone.localdate().isoformat(),
        },
    )


@login_required
@require_POST
def conciliar_movimento_view(request, pk):
    movimento = get_object_or_404(MovimentoBancario, pk=pk)
    modo = request.POST.get("modo", "titulo").strip()
    try:
        if modo == "dre":
            conta_contabil_id = request.POST.get("conta_contabil_id", "").strip()
            conta_contabil = ContaContabil.objects.filter(
                pk=conta_contabil_id, ativo=True
            ).first()
            if conta_contabil is None:
                raise ValidationError("Selecione uma conta contábil da DRE.")
            conciliar_movimento_direto_dre(
                movimento,
                conta_contabil=conta_contabil,
                usuario=request.user,
            )
            messages.success(
                request,
                f"Movimento #{movimento.pk} conciliado diretamente na DRE ({conta_contabil.codigo}).",
            )
        elif movimento.tipo == MovimentoBancario.TipoMovimento.SAIDA:
            cp_id = request.POST.get("titulo_id", "").strip()
            conta_pagar = ContaPagar.objects.filter(pk=cp_id).first()
            if conta_pagar is None:
                raise ValidationError("Selecione uma Conta a Pagar para conciliar.")
            conciliar_movimento_com_conta_pagar(
                movimento,
                conta_pagar,
                usuario=request.user,
            )
            messages.success(
                request,
                f"Saída #{movimento.pk} conciliada com '{conta_pagar.descricao}'.",
            )
        else:
            cr_id = request.POST.get("titulo_id", "").strip()
            conta_receber = ContaReceber.objects.filter(pk=cr_id).first()
            if conta_receber is None:
                raise ValidationError("Selecione uma Conta a Receber para conciliar.")
            conciliar_movimento_com_conta_receber(
                movimento,
                conta_receber,
                usuario=request.user,
            )
            messages.success(
                request,
                f"Entrada #{movimento.pk} conciliada com '{conta_receber.descricao}'.",
            )
    except ValidationError as exc:
        for msg in exc.messages:
            messages.error(request, msg)

    return redirect(f"/financeiro/conciliacao/?conta={movimento.conta_bancaria_id}")


@login_required
@require_POST
def desconciliar_movimento_view(request, pk):
    movimento = get_object_or_404(MovimentoBancario, pk=pk)
    try:
        desconciliar_movimento(movimento)
        messages.info(request, f"Movimento #{movimento.pk} desconciliado.")
    except ValidationError as exc:
        for msg in exc.messages:
            messages.error(request, msg)
    return redirect(f"/financeiro/conciliacao/?conta={movimento.conta_bancaria_id}")


@login_required
@require_POST
def excluir_movimento_view(request, pk):
    movimento = get_object_or_404(MovimentoBancario, pk=pk)
    conta_id = movimento.conta_bancaria_id
    try:
        excluir_movimento_bancario(movimento)
        messages.success(
            request,
            "Movimento removido do extrato e saldo bancário recalculado.",
        )
    except ValidationError as exc:
        for msg in exc.messages:
            messages.error(request, msg)
    return redirect(f"/financeiro/conciliacao/?conta={conta_id}")
