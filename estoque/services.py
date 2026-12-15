from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from produtos.models import Produto

from .models import MovimentacaoEstoque


def registrar_movimentacao(
    *,
    produto: Produto,
    tipo: str,
    quantidade: Decimal,
    motivo: str = MovimentacaoEstoque.MotivoMovimentacao.OUTROS,
    custo_unitario: Decimal | None = None,
    documento_referencia: str = "",
    observacao: str = "",
    usuario=None,
) -> MovimentacaoEstoque:
    """Valida e registra uma nova movimentação de estoque de forma atômica."""
    movimentacao = MovimentacaoEstoque(
        produto=produto,
        tipo=tipo,
        motivo=motivo,
        quantidade=quantidade,
        custo_unitario=custo_unitario,
        documento_referencia=documento_referencia,
        observacao=observacao,
        usuario=usuario,
    )
    movimentacao.full_clean()
    movimentacao.save()
    return movimentacao


def estornar_movimentacao(
    movimentacao: MovimentacaoEstoque,
    *,
    usuario=None,
    observacao: str = "",
) -> MovimentacaoEstoque:
    """Cria uma movimentação inversa para estornar um lançamento anterior."""
    with transaction.atomic():
        Produto.objects.select_for_update().get(pk=movimentacao.produto_id)
        origem = (
            MovimentacaoEstoque.objects.select_for_update(of=("self",))
            .select_related("produto")
            .get(pk=movimentacao.pk)
        )

        if origem.movimentacao_origem_id is not None:
            raise ValidationError(
                "Não é possível estornar uma movimentação que já é um estorno."
            )

        if MovimentacaoEstoque.objects.filter(movimentacao_origem_id=origem.pk).exists():
            raise ValidationError("Esta movimentação já foi estornada.")

        variacao = origem.variacao
        if variacao == 0:
            raise ValidationError(
                "Não há variação de saldo para estornar nesta movimentação."
            )

        if variacao > 0:
            tipo_estorno = MovimentacaoEstoque.TipoMovimentacao.SAIDA
            quantidade_estorno = variacao
        else:
            tipo_estorno = MovimentacaoEstoque.TipoMovimentacao.ENTRADA
            quantidade_estorno = abs(variacao)

        texto_observacao = observacao.strip() or (
            f"Estorno da movimentação #{origem.pk}."
        )

        estorno = MovimentacaoEstoque(
            produto=origem.produto,
            tipo=tipo_estorno,
            motivo=MovimentacaoEstoque.MotivoMovimentacao.ESTORNO,
            quantidade=quantidade_estorno,
            custo_unitario=origem.custo_unitario,
            documento_referencia=origem.documento_referencia,
            observacao=texto_observacao,
            movimentacao_origem=origem,
            usuario=usuario,
        )
        estorno.full_clean()
        estorno.save()
        return estorno
