from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.validators import MinValueValidator
from django.db import models, transaction

from produtos.models import Produto


class MovimentacaoEstoque(models.Model):
    class TipoMovimentacao(models.TextChoices):
        ENTRADA = "E", "Entrada"
        SAIDA = "S", "Saída"
        AJUSTE = "A", "Ajuste de inventário"

    class MotivoMovimentacao(models.TextChoices):
        COMPRA = "COMPRA", "Compra"
        VENDA = "VENDA", "Venda"
        DEVOLUCAO = "DEVOLUCAO", "Devolução"
        PERDA = "PERDA", "Perda / Avaria"
        INVENTARIO = "INVENTARIO", "Inventário / Ajuste"
        ESTORNO = "ESTORNO", "Estorno"
        OUTROS = "OUTROS", "Outros"

    produto = models.ForeignKey(
        "produtos.Produto",
        on_delete=models.PROTECT,
        related_name="movimentacoes",
        verbose_name="Produto",
    )
    tipo = models.CharField(
        "Tipo",
        max_length=1,
        choices=TipoMovimentacao.choices,
    )
    motivo = models.CharField(
        "Motivo",
        max_length=20,
        choices=MotivoMovimentacao.choices,
        default=MotivoMovimentacao.OUTROS,
    )
    quantidade = models.DecimalField(
        "Quantidade",
        max_digits=10,
        decimal_places=3,
        validators=[MinValueValidator(Decimal("0.000"))],
        help_text=(
            "Para Entrada/Saída informe a quantidade movimentada (> 0). "
            "Para Ajuste de inventário, informe o novo saldo em estoque."
        ),
    )
    custo_unitario = models.DecimalField(
        "Custo unitário",
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    saldo_anterior = models.DecimalField(
        "Saldo anterior",
        max_digits=10,
        decimal_places=3,
        default=Decimal("0.000"),
        editable=False,
    )
    saldo_posterior = models.DecimalField(
        "Saldo posterior",
        max_digits=10,
        decimal_places=3,
        default=Decimal("0.000"),
        editable=False,
    )
    documento_referencia = models.CharField(
        "Documento de referência",
        max_length=60,
        blank=True,
        db_index=True,
    )
    observacao = models.TextField("Observação", blank=True)
    movimentacao_origem = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="estorno",
        verbose_name="Movimentação de origem",
    )
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="movimentacoes_estoque",
        verbose_name="Usuário",
    )
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)

    class Meta:
        ordering = ["-criado_em", "-id"]
        verbose_name = "movimentação de estoque"
        verbose_name_plural = "movimentações de estoque"
        indexes = [
            models.Index(fields=["produto", "-criado_em"]),
            models.Index(fields=["tipo", "-criado_em"]),
        ]

    def __str__(self):
        return f"{self.get_tipo_display()} | {self.produto.sku} ({self.quantidade})"

    @property
    def variacao(self) -> Decimal:
        """Diferença líquida aplicada ao estoque."""
        return self.saldo_posterior - self.saldo_anterior

    @property
    def foi_estornada(self) -> bool:
        try:
            return self.estorno is not None
        except ObjectDoesNotExist:
            return False

    def _validar_quantidade_por_tipo(self) -> None:
        if self.quantidade is None:
            return

        if self.tipo in (self.TipoMovimentacao.ENTRADA, self.TipoMovimentacao.SAIDA):
            if self.quantidade <= 0:
                raise ValidationError(
                    {
                        "quantidade": (
                            "A quantidade deve ser maior que zero para entradas e saídas."
                        )
                    }
                )
        elif self.tipo == self.TipoMovimentacao.AJUSTE:
            if self.quantidade < 0:
                raise ValidationError(
                    {"quantidade": "O saldo ajustado não pode ser negativo."}
                )
        else:
            raise ValidationError({"tipo": "Tipo de movimentação inválido."})

    def _calcular_novo_saldo(self, saldo_atual: Decimal) -> Decimal:
        self._validar_quantidade_por_tipo()

        if self.tipo == self.TipoMovimentacao.ENTRADA:
            return saldo_atual + self.quantidade

        if self.tipo == self.TipoMovimentacao.SAIDA:
            novo_saldo = saldo_atual - self.quantidade
            if novo_saldo < 0:
                raise ValidationError(
                    {
                        "quantidade": (
                            f"Estoque insuficiente para saída. Saldo atual: {saldo_atual}."
                        )
                    }
                )
            return novo_saldo

        return self.quantidade

    def _validar_estorno(self, origem: "MovimentacaoEstoque") -> None:
        if origem.movimentacao_origem_id is not None:
            raise ValidationError(
                {
                    "movimentacao_origem": (
                        "Não é possível estornar uma movimentação que já é um estorno."
                    )
                }
            )
        if self.produto_id and origem.produto_id != self.produto_id:
            raise ValidationError(
                {
                    "movimentacao_origem": (
                        "O estorno deve referenciar o mesmo produto da movimentação original."
                    )
                }
            )
        if MovimentacaoEstoque.objects.filter(movimentacao_origem_id=origem.pk).exists():
            raise ValidationError(
                {"movimentacao_origem": "Esta movimentação já foi estornada."}
            )

    def clean(self):
        super().clean()

        if not self._state.adding or self.pk is not None:
            raise ValidationError(
                "Movimentações de estoque são imutáveis e não podem ser alteradas. "
                "Registre um estorno ou novo ajuste."
            )

        self._validar_quantidade_por_tipo()

        if self.produto_id and self.quantidade is not None:
            saldo_atual = (
                Produto.objects.values_list("estoque_atual", flat=True)
                .filter(pk=self.produto_id)
                .first()
            )
            if saldo_atual is not None:
                self._calcular_novo_saldo(saldo_atual)

        if self.movimentacao_origem_id:
            origem = MovimentacaoEstoque.objects.filter(
                pk=self.movimentacao_origem_id
            ).first()
            if origem is not None:
                self._validar_estorno(origem)

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValidationError(
                "Movimentações de estoque são imutáveis e não podem ser alteradas. "
                "Registre um estorno ou novo ajuste."
            )

        if not self.produto_id:
            raise ValidationError({"produto": "Informe o produto da movimentação."})

        if self.quantidade is None:
            raise ValidationError({"quantidade": "Informe a quantidade da movimentação."})

        with transaction.atomic():
            produto = Produto.objects.select_for_update().get(pk=self.produto_id)

            if self.movimentacao_origem_id:
                origem = MovimentacaoEstoque.objects.select_for_update().get(
                    pk=self.movimentacao_origem_id
                )
                self._validar_estorno(origem)

            novo_saldo = self._calcular_novo_saldo(produto.estoque_atual)

            self.saldo_anterior = produto.estoque_atual
            self.saldo_posterior = novo_saldo

            super().save(*args, **kwargs)

            produto.estoque_atual = novo_saldo
            produto.save(update_fields=["estoque_atual", "atualizado_em"])

            cached_produto = self._state.fields_cache.get("produto")
            if cached_produto is not None:
                cached_produto.estoque_atual = novo_saldo

    def delete(self, *args, **kwargs):
        raise ValidationError(
            "Movimentações de estoque não podem ser excluídas. Registre um estorno."
        )
