from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from cadastros.models import Cliente
from produtos.models import Produto

from .models import CaixaPDV, ItemVenda, MovimentoCaixaPDV, Venda
from .services import (
    abrir_caixa_pdv,
    calcular_resumo_caixa,
    cancelar_venda,
    fechar_caixa_pdv,
    finalizar_venda,
    obter_caixa_aberto,
    registrar_movimento_caixa,
)


def _parse_decimal(valor: str, padrao: Decimal | None = None) -> Decimal:
    texto = (valor or "").strip().replace(",", ".")
    if not texto:
        if padrao is not None:
            return padrao
        raise ValidationError("Valor numérico obrigatório.")
    try:
        return Decimal(texto)
    except InvalidOperation as exc:
        raise ValidationError(f"Valor numérico inválido: '{valor}'.") from exc


@login_required
def lista_vendas(request):
    status_filtro = request.GET.get("status", "").strip()
    vendas_qs = (
        Venda.objects.select_related("cliente", "usuario")
        .prefetch_related("itens__produto")
        .order_by("-criado_em", "-id")
    )
    if status_filtro in Venda.StatusVenda.values:
        vendas_qs = vendas_qs.filter(status=status_filtro)

    vendas = list(vendas_qs[:100])
    finalizadas = [v for v in vendas if v.status == Venda.StatusVenda.FINALIZADA]
    faturamento_total = sum(
        (v.valor_total for v in finalizadas),
        Decimal("0.00"),
    )

    return render(
        request,
        "vendas/lista_vendas.html",
        {
            "vendas": vendas,
            "status_filtro": status_filtro,
            "status_choices": Venda.StatusVenda.choices,
            "qtd_finalizadas": len(finalizadas),
            "faturamento_total": faturamento_total,
        },
    )


@login_required
def nova_venda(request):
    clientes = Cliente.objects.filter(ativo=True).order_by("nome")
    produtos = list(Produto.objects.filter(ativo=True).order_by("nome"))
    produtos_json = [
        {
            "id": p.pk,
            "sku": p.sku,
            "nome": p.nome,
            "codigo_barras": p.codigo_barras,
            "unidade": p.unidade,
            "preco_venda": str(p.preco_venda),
            "estoque_atual": str(p.estoque_atual),
            "estoque_baixo": p.estoque_baixo,
        }
        for p in produtos
    ]

    if request.method == "POST":
        cliente_id = request.POST.get("cliente", "").strip()
        forma_pagamento = request.POST.get(
            "forma_pagamento", Venda.FormaPagamento.PIX
        ).strip()
        observacao = request.POST.get("observacao", "").strip()
        acao = request.POST.get("acao", "finalizar").strip()

        produto_ids = request.POST.getlist("produto_id")
        quantidades = request.POST.getlist("quantidade")
        precos = request.POST.getlist("preco_unitario")

        try:
            desconto = _parse_decimal(
                request.POST.get("desconto", "0"),
                padrao=Decimal("0.00"),
            )
            if desconto < 0:
                raise ValidationError("O desconto não pode ser negativo.")

            if forma_pagamento not in Venda.FormaPagamento.values:
                raise ValidationError("Forma de pagamento inválida.")

            cliente = None
            if cliente_id:
                cliente = Cliente.objects.filter(pk=cliente_id, ativo=True).first()
                if cliente is None:
                    raise ValidationError("Cliente selecionado não encontrado.")

            itens_payload = []
            for prod_id, qtd_str, preco_str in zip(produto_ids, quantidades, precos):
                prod_id = prod_id.strip()
                if not prod_id:
                    continue
                produto = Produto.objects.filter(pk=prod_id).first()
                if produto is None:
                    raise ValidationError(f"Produto #{prod_id} não encontrado.")
                quantidade = _parse_decimal(qtd_str)
                if quantidade <= 0:
                    raise ValidationError(
                        f"Quantidade inválida para o produto {produto.nome}."
                    )
                preco_unitario = _parse_decimal(
                    preco_str,
                    padrao=produto.preco_venda,
                )
                if preco_unitario < 0:
                    raise ValidationError(
                        f"Preço unitário inválido para o produto {produto.nome}."
                    )
                itens_payload.append((produto, quantidade, preco_unitario))

            if not itens_payload:
                raise ValidationError(
                    "Adicione ao menos um produto ao carrinho da venda."
                )

            with transaction.atomic():
                venda = Venda.objects.create(
                    cliente=cliente,
                    forma_pagamento=forma_pagamento,
                    desconto=desconto,
                    observacao=observacao,
                    usuario=request.user,
                )
                for produto, quantidade, preco_unitario in itens_payload:
                    ItemVenda.objects.create(
                        venda=venda,
                        produto=produto,
                        quantidade=quantidade,
                        preco_unitario=preco_unitario,
                    )

                if acao == "finalizar":
                    finalizar_venda(venda, usuario=request.user)

            if acao == "finalizar":
                messages.success(
                    request,
                    f"Venda #{venda.pk} finalizada com sucesso! Estoque baixado automaticamente.",
                )
            else:
                messages.info(
                    request,
                    f"Venda #{venda.pk} salva em aberto (aguardando finalização).",
                )
            return redirect("vendas:detalhe", pk=venda.pk)

        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)

    return render(
        request,
        "vendas/nova_venda.html",
        {
            "clientes": clientes,
            "produtos": produtos,
            "produtos_json": produtos_json,
            "formas_pagamento": Venda.FormaPagamento.choices,
            "caixa_aberto": obter_caixa_aberto(),
        },
    )


@login_required
def detalhe_venda(request, pk):
    venda = get_object_or_404(
        Venda.objects.select_related("cliente", "usuario").prefetch_related(
            "itens__produto",
            "itens__movimentacao_estoque",
        ),
        pk=pk,
    )
    return render(request, "vendas/detalhe_venda.html", {"venda": venda})


@login_required
@require_POST
def finalizar_venda_view(request, pk):
    venda = get_object_or_404(Venda, pk=pk)
    try:
        finalizar_venda(venda, usuario=request.user)
        messages.success(
            request,
            f"Venda #{venda.pk} finalizada e baixada do estoque com sucesso.",
        )
    except ValidationError as exc:
        for msg in exc.messages:
            messages.error(request, msg)
    return redirect("vendas:detalhe", pk=venda.pk)


@login_required
@require_POST
def cancelar_venda_view(request, pk):
    venda = get_object_or_404(Venda, pk=pk)
    estava_finalizada = venda.status == Venda.StatusVenda.FINALIZADA
    try:
        cancelar_venda(venda, usuario=request.user)
        if estava_finalizada:
            messages.success(
                request,
                f"Venda #{venda.pk} cancelada e itens estornados ao estoque automaticamente.",
            )
        else:
            messages.success(request, f"Venda #{venda.pk} cancelada.")
    except ValidationError as exc:
        for msg in exc.messages:
            messages.error(request, msg)
    return redirect("vendas:detalhe", pk=venda.pk)


@login_required
def caixa_pdv_view(request):
    caixa_aberto = obter_caixa_aberto()

    if request.method == "POST":
        acao = request.POST.get("acao", "").strip()
        try:
            if acao == "abrir":
                valor_abertura = _parse_decimal(
                    request.POST.get("valor_abertura", "0"),
                    padrao=Decimal("0.00"),
                )
                obs = request.POST.get("observacao_abertura", "").strip()
                caixa = abrir_caixa_pdv(
                    valor_abertura=valor_abertura,
                    observacao=obs,
                    operador=request.user,
                )
                messages.success(
                    request,
                    f"Caixa #{caixa.pk} aberto com fundo de troco de R$ {caixa.valor_abertura:.2f}.",
                )
                return redirect("vendas:caixa")

            if acao == "movimento":
                if caixa_aberto is None:
                    raise ValidationError("Não há caixa aberto para registrar sangria/suprimento.")
                tipo = request.POST.get("tipo", MovimentoCaixaPDV.TipoMovimento.SANGRIA).strip()
                valor = _parse_decimal(request.POST.get("valor", ""))
                motivo = request.POST.get("motivo", "").strip()
                mov = registrar_movimento_caixa(
                    caixa_aberto,
                    tipo=tipo,
                    valor=valor,
                    motivo=motivo,
                    usuario=request.user,
                )
                messages.success(
                    request,
                    f"{mov.get_tipo_display()} de R$ {mov.valor:.2f} registrada no Caixa #{caixa_aberto.pk}.",
                )
                return redirect("vendas:caixa")

            if acao == "fechar":
                if caixa_aberto is None:
                    raise ValidationError("Não há caixa aberto para fechar.")
                conf_din = _parse_decimal(
                    request.POST.get("conferido_dinheiro", "0"),
                    padrao=Decimal("0.00"),
                )
                conf_pix = _parse_decimal(
                    request.POST.get("conferido_pix", "0"),
                    padrao=Decimal("0.00"),
                )
                conf_deb = _parse_decimal(
                    request.POST.get("conferido_debito", "0"),
                    padrao=Decimal("0.00"),
                )
                conf_cre = _parse_decimal(
                    request.POST.get("conferido_credito", "0"),
                    padrao=Decimal("0.00"),
                )
                obs_fech = request.POST.get("observacao_fechamento", "").strip()
                caixa_fechado = fechar_caixa_pdv(
                    caixa_aberto,
                    conferido_dinheiro=conf_din,
                    conferido_pix=conf_pix,
                    conferido_debito=conf_deb,
                    conferido_credito=conf_cre,
                    observacao=obs_fech,
                    usuario=request.user,
                )
                if caixa_fechado.diferenca_total == Decimal("0.00"):
                    messages.success(
                        request,
                        f"Caixa #{caixa_fechado.pk} fechado com sucesso! Conferência 100% batida (diferença R$ 0,00).",
                    )
                else:
                    messages.warning(
                        request,
                        f"Caixa #{caixa_fechado.pk} fechado com diferença de R$ {caixa_fechado.diferenca_total:+.2f}.",
                    )
                return redirect("vendas:detalhe_caixa", pk=caixa_fechado.pk)

        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)

    resumo = calcular_resumo_caixa(caixa_aberto) if caixa_aberto is not None else None
    historico_caixas = list(
        CaixaPDV.objects.select_related("operador", "fechado_por")
        .filter(status=CaixaPDV.StatusCaixa.FECHADO)
        .order_by("-fechado_em", "-id")[:30]
    )

    return render(
        request,
        "vendas/caixa_pdv.html",
        {
            "caixa_aberto": caixa_aberto,
            "resumo": resumo,
            "historico_caixas": historico_caixas,
        },
    )


@login_required
def detalhe_caixa_pdv_view(request, pk):
    caixa = get_object_or_404(
        CaixaPDV.objects.select_related("operador", "fechado_por"),
        pk=pk,
    )
    resumo = calcular_resumo_caixa(caixa)
    return render(
        request,
        "vendas/detalhe_caixa_pdv.html",
        {
            "caixa": caixa,
            "resumo": resumo,
        },
    )
