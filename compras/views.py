from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from cadastros.models import Fornecedor
from financeiro.models import ContaPagar
from produtos.models import Categoria, Produto

from .models import ItemNotaFiscalEntrada, NotaFiscalEntrada
from .services import cancelar_nota_fiscal, lancar_nota_fiscal


def _parse_decimal(valor: str, padrao: Decimal | None = None) -> Decimal | None:
    texto = (valor or "").strip().replace(",", ".")
    if not texto:
        return padrao
    try:
        return Decimal(texto)
    except InvalidOperation as exc:
        raise ValidationError(f"Valor numérico inválido: '{valor}'.") from exc


@login_required
def lista_notas(request):
    status_filtro = request.GET.get("status", "").strip()
    tipo_filtro = request.GET.get("tipo", "").strip()
    notas_qs = (
        NotaFiscalEntrada.objects.select_related("fornecedor", "usuario")
        .prefetch_related("itens__produto", "contas_pagar")
        .order_by("-criado_em", "-id")
    )
    if status_filtro in NotaFiscalEntrada.StatusNota.values:
        notas_qs = notas_qs.filter(status=status_filtro)
    if tipo_filtro in NotaFiscalEntrada.TipoNota.values:
        notas_qs = notas_qs.filter(tipo_nota=tipo_filtro)

    notas = list(notas_qs[:100])
    lancadas = [n for n in notas if n.status == NotaFiscalEntrada.StatusNota.LANCADA]
    total_compras = sum((n.valor_total for n in lancadas), Decimal("0.00"))

    return render(
        request,
        "compras/lista_notas.html",
        {
            "notas": notas,
            "status_filtro": status_filtro,
            "tipo_filtro": tipo_filtro,
            "status_choices": NotaFiscalEntrada.StatusNota.choices,
            "tipo_choices": NotaFiscalEntrada.TipoNota.choices,
            "qtd_lancadas": len(lancadas),
            "total_compras": total_compras,
        },
    )


@login_required
def nova_nota(request):
    fornecedores = Fornecedor.objects.filter(ativo=True).order_by("nome")
    categorias = Categoria.objects.filter(ativo=True).order_by("nome")
    produtos = list(Produto.objects.filter(ativo=True).order_by("nome"))
    produtos_json = [
        {
            "id": p.pk,
            "sku": p.sku,
            "nome": p.nome,
            "unidade": p.unidade,
            "preco_custo": str(p.preco_custo),
            "preco_venda": str(p.preco_venda),
            "estoque_atual": str(p.estoque_atual),
        }
        for p in produtos
    ]
    categorias_json = [{"id": c.pk, "nome": c.nome} for c in categorias]
    unidades_json = [
        {"codigo": codigo, "rotulo": rotulo}
        for codigo, rotulo in Produto.UnidadeMedida.choices
    ]
    hoje = timezone.localdate()
    vencimento_padrao = (hoje + timedelta(days=30)).isoformat()

    if request.method == "POST":
        tipo_nota = request.POST.get(
            "tipo_nota", NotaFiscalEntrada.TipoNota.COM_ESTOQUE
        ).strip()
        fornecedor_id = request.POST.get("fornecedor", "").strip()
        numero = request.POST.get("numero", "").strip()
        serie = request.POST.get("serie", "1").strip() or "1"
        chave_acesso = request.POST.get("chave_acesso", "").strip()
        data_emissao_str = request.POST.get("data_emissao", "").strip()
        condicao_pagamento = request.POST.get(
            "condicao_pagamento", NotaFiscalEntrada.CondicaoPagamento.A_PRAZO
        ).strip()
        forma_pagamento = request.POST.get(
            "forma_pagamento", ContaPagar.FormaPagamento.BOLETO
        ).strip()
        primeiro_vencimento_str = request.POST.get("primeiro_vencimento", "").strip()
        descricao_avulsa = request.POST.get("descricao_avulsa", "").strip()
        valor_avulso_str = request.POST.get("valor_avulso", "").strip()
        observacao = request.POST.get("observacao", "").strip()
        acao = request.POST.get("acao", "lancar").strip()

        produto_ids = request.POST.getlist("produto_id")
        skus = request.POST.getlist("sku_produto")
        nomes = request.POST.getlist("nome_produto")
        codigos_barras = request.POST.getlist("codigo_barras_produto")
        categoria_ids = request.POST.getlist("categoria_produto")
        unidades = request.POST.getlist("unidade_produto")
        precos_venda = request.POST.getlist("preco_venda_sugerido")
        quantidades = request.POST.getlist("quantidade")
        custos = request.POST.getlist("custo_unitario")

        try:
            if tipo_nota not in NotaFiscalEntrada.TipoNota.values:
                raise ValidationError("Tipo de nota fiscal inválido.")
            if condicao_pagamento not in NotaFiscalEntrada.CondicaoPagamento.values:
                raise ValidationError("Condição de pagamento inválida.")
            if forma_pagamento not in ContaPagar.FormaPagamento.values:
                raise ValidationError("Forma de pagamento inválida.")

            fornecedor = None
            if fornecedor_id:
                fornecedor = Fornecedor.objects.filter(pk=fornecedor_id, ativo=True).first()
                if fornecedor is None:
                    raise ValidationError("Fornecedor selecionado não encontrado.")
            elif tipo_nota == NotaFiscalEntrada.TipoNota.COM_ESTOQUE:
                raise ValidationError(
                    "Selecione um fornecedor para notas fiscais de compra com estoque."
                )

            if not numero:
                raise ValidationError("Informe o número da nota fiscal.")

            try:
                data_emissao = (
                    date.fromisoformat(data_emissao_str) if data_emissao_str else hoje
                )
                primeiro_vencimento = (
                    date.fromisoformat(primeiro_vencimento_str)
                    if primeiro_vencimento_str
                    else None
                )
            except ValueError as exc:
                raise ValidationError("Data informada é inválida.") from exc

            try:
                quantidade_parcelas = int(
                    request.POST.get("quantidade_parcelas", "1") or "1"
                )
                intervalo_dias = int(request.POST.get("intervalo_dias", "30") or "30")
            except ValueError as exc:
                raise ValidationError(
                    "Parcelas e intervalo devem ser números inteiros."
                ) from exc

            if quantidade_parcelas < 1 or intervalo_dias < 1:
                raise ValidationError(
                    "Parcelas e intervalo de dias devem ser maiores que zero."
                )

            valor_avulso = _parse_decimal(valor_avulso_str, padrao=Decimal("0.00"))
            if valor_avulso < 0:
                raise ValidationError("O valor da nota avulsa não pode ser negativo.")

            itens_para_salvar = []
            if tipo_nota == NotaFiscalEntrada.TipoNota.COM_ESTOQUE:
                total_linhas = max(
                    len(produto_ids),
                    len(skus),
                    len(nomes),
                    len(quantidades),
                    len(custos),
                )
                for idx in range(total_linhas):
                    prod_id = (produto_ids[idx] if idx < len(produto_ids) else "").strip()
                    sku = (skus[idx] if idx < len(skus) else "").strip()
                    nome = (nomes[idx] if idx < len(nomes) else "").strip()
                    ean = (
                        codigos_barras[idx] if idx < len(codigos_barras) else ""
                    ).strip()
                    cat_id = (
                        categoria_ids[idx] if idx < len(categoria_ids) else ""
                    ).strip()
                    unidade = (
                        unidades[idx]
                        if idx < len(unidades)
                        else Produto.UnidadeMedida.UNIDADE
                    ).strip() or Produto.UnidadeMedida.UNIDADE
                    pv_str = (
                        precos_venda[idx] if idx < len(precos_venda) else ""
                    ).strip()
                    qtd_str = (quantidades[idx] if idx < len(quantidades) else "").strip()
                    custo_str = (custos[idx] if idx < len(custos) else "").strip()

                    if not prod_id and not sku and not nome and not qtd_str:
                        continue

                    produto = None
                    if prod_id:
                        produto = Produto.objects.filter(pk=prod_id).first()
                        if produto is None:
                            raise ValidationError(
                                f"Item {idx + 1}: produto selecionado não encontrado."
                            )

                    categoria = None
                    if cat_id:
                        categoria = Categoria.objects.filter(pk=cat_id).first()

                    quantidade = _parse_decimal(qtd_str)
                    if quantidade is None or quantidade <= 0:
                        raise ValidationError(
                            f"Item {idx + 1}: informe uma quantidade maior que zero."
                        )

                    custo_unitario = _parse_decimal(custo_str)
                    if custo_unitario is None or custo_unitario < 0:
                        raise ValidationError(
                            f"Item {idx + 1}: informe um custo unitário válido."
                        )

                    preco_venda_sugerido = _parse_decimal(pv_str, padrao=None)
                    if preco_venda_sugerido is not None and preco_venda_sugerido < 0:
                        raise ValidationError(
                            f"Item {idx + 1}: o preço de venda não pode ser negativo."
                        )

                    itens_para_salvar.append(
                        ItemNotaFiscalEntrada(
                            produto=produto,
                            sku_produto=sku,
                            nome_produto=nome,
                            codigo_barras_produto=ean,
                            categoria_produto=categoria,
                            unidade_produto=unidade,
                            preco_venda_sugerido=preco_venda_sugerido,
                            quantidade=quantidade,
                            custo_unitario=custo_unitario,
                        )
                    )

                if not itens_para_salvar:
                    raise ValidationError("Adicione ao menos um item na nota fiscal.")
            else:
                if valor_avulso <= 0:
                    raise ValidationError(
                        "Informe um valor maior que zero para a nota avulsa."
                    )

            with transaction.atomic():
                nf = NotaFiscalEntrada(
                    tipo_nota=tipo_nota,
                    fornecedor=fornecedor,
                    numero=numero,
                    serie=serie,
                    chave_acesso=chave_acesso,
                    data_emissao=data_emissao,
                    condicao_pagamento=condicao_pagamento,
                    forma_pagamento=forma_pagamento,
                    quantidade_parcelas=(
                        1
                        if condicao_pagamento == NotaFiscalEntrada.CondicaoPagamento.A_VISTA
                        else quantidade_parcelas
                    ),
                    primeiro_vencimento=(
                        None
                        if condicao_pagamento == NotaFiscalEntrada.CondicaoPagamento.A_VISTA
                        else primeiro_vencimento
                    ),
                    intervalo_dias=intervalo_dias,
                    descricao_avulsa=descricao_avulsa,
                    valor_avulso=valor_avulso,
                    observacao=observacao,
                    usuario=request.user,
                )
                nf.full_clean()
                nf.save()

                for item in itens_para_salvar:
                    item.nota_fiscal = nf
                    item.full_clean()
                    item.save()

                if acao == "lancar":
                    lancar_nota_fiscal(nf, usuario=request.user)

            if acao == "lancar":
                if nf.condicao_pagamento == NotaFiscalEntrada.CondicaoPagamento.A_VISTA:
                    fin_msg = "lançamento À VISTA já registrado como PAGO no financeiro"
                else:
                    qtd_contas = nf.contas_pagar.count()
                    fin_msg = f"{qtd_contas} parcela(s) gerada(s) no Contas a Pagar"

                if nf.tipo_nota == NotaFiscalEntrada.TipoNota.COM_ESTOQUE:
                    qtd_novos = nf.itens.filter(
                        produto_criado_automaticamente=True
                    ).count()
                    detalhe_novos = (
                        f" ({qtd_novos} produto(s) novo(s) cadastrado(s))"
                        if qtd_novos
                        else ""
                    )
                    messages.success(
                        request,
                        f"{nf.documento_referencia} lançada! Estoque atualizado{detalhe_novos} e {fin_msg}.",
                    )
                else:
                    messages.success(
                        request,
                        f"{nf.documento_referencia} lançada! {fin_msg.capitalize()}.",
                    )
            else:
                messages.info(
                    request,
                    f"{nf.documento_referencia} salva como rascunho.",
                )
            return redirect("compras:detalhe", pk=nf.pk)

        except IntegrityError:
            messages.error(
                request,
                f"Já existe uma nota fiscal {numero}/{serie} cadastrada para este fornecedor.",
            )
        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)

    return render(
        request,
        "compras/nova_nota.html",
        {
            "fornecedores": fornecedores,
            "hoje": hoje.isoformat(),
            "vencimento_padrao": vencimento_padrao,
            "tipo_choices": NotaFiscalEntrada.TipoNota.choices,
            "condicao_choices": NotaFiscalEntrada.CondicaoPagamento.choices,
            "formas_pagamento": ContaPagar.FormaPagamento.choices,
            "produtos_json": produtos_json,
            "categorias_json": categorias_json,
            "unidades_json": unidades_json,
        },
    )


@login_required
def detalhe_nota(request, pk):
    nota = get_object_or_404(
        NotaFiscalEntrada.objects.select_related("fornecedor", "usuario").prefetch_related(
            "itens__produto",
            "itens__movimentacao_estoque",
            "contas_pagar",
        ),
        pk=pk,
    )
    return render(request, "compras/detalhe_nota.html", {"nota": nota})


@login_required
@require_POST
def lancar_nota_view(request, pk):
    nota = get_object_or_404(NotaFiscalEntrada, pk=pk)
    try:
        lancar_nota_fiscal(nota, usuario=request.user)
        if nota.condicao_pagamento == NotaFiscalEntrada.CondicaoPagamento.A_VISTA:
            fin_msg = "lançamento à vista já quitado no financeiro"
        else:
            fin_msg = f"{nota.contas_pagar.count()} parcela(s) gerada(s) no Contas a Pagar"

        if nota.tipo_nota == NotaFiscalEntrada.TipoNota.COM_ESTOQUE:
            messages.success(
                request,
                f"{nota.documento_referencia} lançada no estoque com sucesso ({fin_msg}).",
            )
        else:
            messages.success(
                request,
                f"{nota.documento_referencia} lançada com sucesso ({fin_msg}).",
            )
    except ValidationError as exc:
        for msg in exc.messages:
            messages.error(request, msg)
    return redirect("compras:detalhe", pk=nota.pk)


@login_required
@require_POST
def cancelar_nota_view(request, pk):
    nota = get_object_or_404(NotaFiscalEntrada, pk=pk)
    estava_lancada = nota.status == NotaFiscalEntrada.StatusNota.LANCADA
    try:
        cancelar_nota_fiscal(nota, usuario=request.user)
        if estava_lancada:
            messages.success(
                request,
                f"{nota.documento_referencia} cancelada, estoque estornado e contas a pagar canceladas.",
            )
        else:
            messages.success(request, f"{nota.documento_referencia} cancelada.")
    except ValidationError as exc:
        for msg in exc.messages:
            messages.error(request, msg)
    return redirect("compras:detalhe", pk=nota.pk)
