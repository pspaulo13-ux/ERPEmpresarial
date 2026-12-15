from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from contabil.services import contabilizar_nota_fiscal, estornar_lancamentos_da_nf
from estoque.models import MovimentacaoEstoque
from estoque.services import estornar_movimentacao, registrar_movimentacao
from financeiro.services import (
    cancelar_contas_pagar_da_nf,
    gerar_contas_pagar_para_nf,
)
from produtos.models import Produto

from .models import ItemNotaFiscalEntrada, NotaFiscalEntrada


def _resolver_ou_criar_produto(
    item: ItemNotaFiscalEntrada,
    nota_fiscal: NotaFiscalEntrada,
) -> tuple[Produto, bool]:
    """Retorna o produto vinculado ao item ou cadastra um novo produto automaticamente."""
    if item.produto_id:
        produto = Produto.objects.select_for_update().get(pk=item.produto_id)
        campos_atualizados = []
        if produto.preco_custo != item.custo_unitario:
            produto.preco_custo = item.custo_unitario
            campos_atualizados.append("preco_custo")
        if (
            item.preco_venda_sugerido is not None
            and produto.preco_venda != item.preco_venda_sugerido
        ):
            produto.preco_venda = item.preco_venda_sugerido
            campos_atualizados.append("preco_venda")
        if produto.fornecedor_padrao_id is None and nota_fiscal.fornecedor_id:
            produto.fornecedor_padrao = nota_fiscal.fornecedor
            campos_atualizados.append("fornecedor_padrao")
        if campos_atualizados:
            campos_atualizados.append("atualizado_em")
            produto.save(update_fields=campos_atualizados)
        return produto, False

    sku = item.sku_produto.strip()
    nome = item.nome_produto.strip()
    if not sku or not nome:
        raise ValidationError(
            "Todo item sem produto vinculado precisa informar SKU e Nome para "
            "cadastro automático."
        )

    produto_existente = Produto.objects.select_for_update().filter(sku=sku).first()
    if produto_existente is not None:
        campos_atualizados = []
        if produto_existente.preco_custo != item.custo_unitario:
            produto_existente.preco_custo = item.custo_unitario
            campos_atualizados.append("preco_custo")
        if (
            item.preco_venda_sugerido is not None
            and produto_existente.preco_venda != item.preco_venda_sugerido
        ):
            produto_existente.preco_venda = item.preco_venda_sugerido
            campos_atualizados.append("preco_venda")
        if produto_existente.fornecedor_padrao_id is None and nota_fiscal.fornecedor_id:
            produto_existente.fornecedor_padrao = nota_fiscal.fornecedor
            campos_atualizados.append("fornecedor_padrao")
        if campos_atualizados:
            campos_atualizados.append("atualizado_em")
            produto_existente.save(update_fields=campos_atualizados)
        return produto_existente, False

    preco_venda = (
        item.preco_venda_sugerido
        if item.preco_venda_sugerido is not None
        else item.custo_unitario
    )
    novo_produto = Produto(
        nome=nome,
        sku=sku,
        codigo_barras=item.codigo_barras_produto.strip(),
        categoria=item.categoria_produto,
        fornecedor_padrao=nota_fiscal.fornecedor,
        unidade=item.unidade_produto or Produto.UnidadeMedida.UNIDADE,
        preco_custo=item.custo_unitario,
        preco_venda=preco_venda,
        estoque_atual=Decimal("0.000"),
    )
    novo_produto.full_clean()
    novo_produto.save()
    return novo_produto, True


def lancar_nota_fiscal(
    nota_fiscal: NotaFiscalEntrada,
    *,
    usuario=None,
) -> NotaFiscalEntrada:
    """
    Confirma a entrada da nota fiscal:
    - Se NF de Compra (COM_ESTOQUE): cadastra produtos novos, atualiza custos,
      gera movimentações de entrada no estoque e alimenta o Contas a Pagar.
    - Se Nota Avulsa (AVULSA): valida o valor e alimenta somente o Contas a Pagar
      (já quitado se pago à vista no ato, ou parcelado se a prazo).
    """
    with transaction.atomic():
        nf = (
            NotaFiscalEntrada.objects.select_for_update(of=("self",))
            .select_related("fornecedor")
            .get(pk=nota_fiscal.pk)
        )

        if nf.status != NotaFiscalEntrada.StatusNota.RASCUNHO:
            raise ValidationError(
                f"A {nf.documento_referencia} não pode ser lançada pois está "
                f"com status '{nf.get_status_display()}'."
            )

        responsavel = usuario or nf.usuario

        if nf.tipo_nota == NotaFiscalEntrada.TipoNota.COM_ESTOQUE:
            if not nf.fornecedor_id:
                raise ValidationError(
                    "Selecione um fornecedor para lançar uma nota fiscal de compra."
                )

            itens = list(
                nf.itens.select_related("produto", "categoria_produto").order_by("id")
            )
            if not itens:
                raise ValidationError(
                    "Adicione ao menos um item antes de lançar a nota fiscal."
                )

            for item in itens:
                produto, criado_automaticamente = _resolver_ou_criar_produto(item, nf)

                movimentacao = registrar_movimentacao(
                    produto=produto,
                    tipo=MovimentacaoEstoque.TipoMovimentacao.ENTRADA,
                    motivo=MovimentacaoEstoque.MotivoMovimentacao.COMPRA,
                    quantidade=item.quantidade,
                    custo_unitario=item.custo_unitario,
                    documento_referencia=nf.documento_referencia,
                    observacao=(
                        f"Entrada via {nf.documento_referencia} - "
                        f"Fornecedor: {nf.fornecedor.nome}"
                    ),
                    usuario=responsavel,
                )

                item.produto = produto
                item.sku_produto = produto.sku
                item.nome_produto = produto.nome
                item.unidade_produto = produto.unidade
                item.produto_criado_automaticamente = criado_automaticamente
                item.movimentacao_estoque = movimentacao
                item.save(
                    update_fields=[
                        "produto",
                        "sku_produto",
                        "nome_produto",
                        "unidade_produto",
                        "produto_criado_automaticamente",
                        "movimentacao_estoque",
                    ]
                )
        else:
            if nf.valor_total <= 0:
                raise ValidationError(
                    "Informe um valor maior que zero para lançar a nota avulsa."
                )

        gerar_contas_pagar_para_nf(nf, usuario=responsavel)
        contabilizar_nota_fiscal(nf, usuario=responsavel)

        nf.status = NotaFiscalEntrada.StatusNota.LANCADA
        nf.data_entrada = timezone.now()
        campos_nf = ["status", "data_entrada", "atualizado_em"]
        if responsavel and nf.usuario_id is None:
            nf.usuario = responsavel
            campos_nf.append("usuario")
        nf.save(update_fields=campos_nf)
        return nf


def cancelar_nota_fiscal(
    nota_fiscal: NotaFiscalEntrada,
    *,
    usuario=None,
    observacao: str = "",
) -> NotaFiscalEntrada:
    """
    Cancela a NF de entrada, estorna as movimentações de estoque (quando houver)
    e cancela os lançamentos vinculados no Contas a Pagar.
    """
    with transaction.atomic():
        nf = NotaFiscalEntrada.objects.select_for_update().get(pk=nota_fiscal.pk)

        if nf.status == NotaFiscalEntrada.StatusNota.CANCELADA:
            raise ValidationError(f"A {nf.documento_referencia} já está cancelada.")

        if nf.status == NotaFiscalEntrada.StatusNota.LANCADA:
            itens = list(
                nf.itens.select_related("movimentacao_estoque").order_by("id")
            )
            texto_obs = observacao.strip() or (
                f"Estorno por cancelamento da {nf.documento_referencia}."
            )
            for item in itens:
                if item.movimentacao_estoque_id:
                    estornar_movimentacao(
                        item.movimentacao_estoque,
                        usuario=usuario or nf.usuario,
                        observacao=texto_obs,
                    )

            cancelar_contas_pagar_da_nf(nf)
            estornar_lancamentos_da_nf(nf, usuario=usuario or nf.usuario)

        nf.status = NotaFiscalEntrada.StatusNota.CANCELADA
        nf.save(update_fields=["status", "atualizado_em"])
        return nf
