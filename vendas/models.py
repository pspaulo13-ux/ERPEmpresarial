from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models


class CaixaPDV(models.Model):
    class StatusCaixa(models.TextChoices):
        ABERTO = "ABERTO", "Aberto"
        FECHADO = "FECHADO", "Fechado"

    status = models.CharField(
        "Status",
        max_length=10,
        choices=StatusCaixa.choices,
        default=StatusCaixa.ABERTO,
        db_index=True,
    )
    operador = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="caixas_abertos",
        verbose_name="Operador",
    )
    fechado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="caixas_fechados",
        verbose_name="Fechado por",
    )
    valor_abertura = models.DecimalField(
        "Fundo de troco / Abertura (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    # Valores esperados (gravados no fechamento para auditoria)
    esperado_dinheiro = models.DecimalField(
        "Esperado em Dinheiro (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    esperado_pix = models.DecimalField(
        "Esperado em PIX (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    esperado_debito = models.DecimalField(
        "Esperado em Débito (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    esperado_credito = models.DecimalField(
        "Esperado em Crédito (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    total_sangrias = models.DecimalField(
        "Total de Sangrias (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    total_suprimentos = models.DecimalField(
        "Total de Suprimentos (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    # Valores conferidos pelo operador no fechamento
    conferido_dinheiro = models.DecimalField(
        "Conferido em Dinheiro (R$)",
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
    )
    conferido_pix = models.DecimalField(
        "Conferido em PIX (R$)",
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
    )
    conferido_debito = models.DecimalField(
        "Conferido em Débito (R$)",
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
    )
    conferido_credito = models.DecimalField(
        "Conferido em Crédito (R$)",
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
    )
    diferenca_total = models.DecimalField(
        "Diferença total (Sobra/Falta)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    observacao_abertura = models.CharField(
        "Observação da abertura",
        max_length=255,
        blank=True,
    )
    observacao_fechamento = models.TextField("Observação do fechamento", blank=True)
    aberto_em = models.DateTimeField("Aberto em", auto_now_add=True)
    fechado_em = models.DateTimeField("Fechado em", null=True, blank=True)

    class Meta:
        ordering = ["-aberto_em", "-id"]
        verbose_name = "caixa do PDV"
        verbose_name_plural = "caixas do PDV"

    def __str__(self):
        return f"Caixa #{self.pk or 'novo'} ({self.get_status_display()})"


class MovimentoCaixaPDV(models.Model):
    class TipoMovimento(models.TextChoices):
        SANGRIA = "SANGRIA", "Sangria (Retirada)"
        SUPRIMENTO = "SUPRIMENTO", "Suprimento (Reforço)"

    caixa = models.ForeignKey(
        CaixaPDV,
        on_delete=models.PROTECT,
        related_name="movimentos",
        verbose_name="Caixa do PDV",
    )
    tipo = models.CharField("Tipo", max_length=15, choices=TipoMovimento.choices)
    valor = models.DecimalField(
        "Valor (R$)",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    motivo = models.CharField("Motivo / Descrição", max_length=255)
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="movimentos_caixa_pdv",
        verbose_name="Usuário",
    )
    criado_em = models.DateTimeField("Registrado em", auto_now_add=True)

    class Meta:
        ordering = ["-criado_em", "-id"]
        verbose_name = "movimento de caixa (sangria/suprimento)"
        verbose_name_plural = "movimentos de caixa (sangrias/suprimentos)"

    def __str__(self):
        return f"{self.get_tipo_display()} R$ {self.valor:.2f} - {self.motivo}"


class Venda(models.Model):
    class StatusVenda(models.TextChoices):
        ABERTA = "ABERTA", "Em aberto"
        FINALIZADA = "FINALIZADA", "Finalizada"
        CANCELADA = "CANCELADA", "Cancelada"

    class FormaPagamento(models.TextChoices):
        DINHEIRO = "DINHEIRO", "Dinheiro"
        PIX = "PIX", "PIX"
        DEBITO = "DEBITO", "Cartão de débito"
        CREDITO = "CREDITO", "Cartão de crédito"
        BOLETO = "BOLETO", "Boleto"
        OUTROS = "OUTROS", "Outros"

    cliente = models.ForeignKey(
        "cadastros.Cliente",
        on_delete=models.PROTECT,
        related_name="vendas",
        verbose_name="Cliente",
        null=True,
        blank=True,
        help_text="Opcional (consumidor final).",
    )
    caixa = models.ForeignKey(
        CaixaPDV,
        on_delete=models.PROTECT,
        related_name="vendas",
        verbose_name="Caixa do PDV",
        null=True,
        blank=True,
    )
    status = models.CharField(
        "Status",
        max_length=15,
        choices=StatusVenda.choices,
        default=StatusVenda.ABERTA,
        editable=False,
    )
    forma_pagamento = models.CharField(
        "Forma de pagamento",
        max_length=15,
        choices=FormaPagamento.choices,
        default=FormaPagamento.PIX,
    )
    desconto = models.DecimalField(
        "Desconto (R$)",
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    observacao = models.TextField("Observação", blank=True)
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="vendas",
        verbose_name="Vendedor",
    )
    codigo_offline = models.CharField(
        "Código de sincronização offline",
        max_length=64,
        unique=True,
        null=True,
        blank=True,
        db_index=True,
        editable=False,
        help_text="UUID gerado pelo PDV para evitar duplicidade na sincronização offline.",
    )
    criado_offline_em = models.DateTimeField(
        "Registrado offline em",
        null=True,
        blank=True,
        editable=False,
    )
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)
    finalizada_em = models.DateTimeField(
        "Finalizada em",
        null=True,
        blank=True,
        editable=False,
    )
    atualizado_em = models.DateTimeField("Atualizado em", auto_now=True)

    class Meta:
        ordering = ["-criado_em", "-id"]
        verbose_name = "venda"
        verbose_name_plural = "vendas"

    def save(self, *args, **kwargs):
        if self.codigo_offline is not None:
            self.codigo_offline = self.codigo_offline.strip() or None
        super().save(*args, **kwargs)

    def __str__(self):
        nome_cliente = self.cliente.nome if self.cliente_id else "Consumidor final"
        return f"Venda #{self.pk or 'nova'} - {nome_cliente}"

    @property
    def documento_referencia(self) -> str:
        return f"VENDA-{self.pk}"

    @property
    def subtotal_itens(self) -> Decimal:
        total = sum(
            (item.subtotal for item in self.itens.all()),
            Decimal("0.00"),
        )
        return total.quantize(Decimal("0.01"))

    @property
    def valor_total(self) -> Decimal:
        total = self.subtotal_itens - self.desconto
        if total < 0:
            return Decimal("0.00")
        return total.quantize(Decimal("0.01"))


class ItemVenda(models.Model):
    venda = models.ForeignKey(
        Venda,
        on_delete=models.CASCADE,
        related_name="itens",
        verbose_name="Venda",
    )
    produto = models.ForeignKey(
        "produtos.Produto",
        on_delete=models.PROTECT,
        related_name="itens_venda",
        verbose_name="Produto",
    )
    quantidade = models.DecimalField(
        "Quantidade",
        max_digits=10,
        decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    preco_unitario = models.DecimalField(
        "Preço unitário",
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.00"))],
        help_text="Se vazio, utiliza o preço de venda atual do produto.",
    )
    movimentacao_estoque = models.OneToOneField(
        "estoque.MovimentacaoEstoque",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="item_venda",
        verbose_name="Movimentação de estoque",
        editable=False,
    )

    class Meta:
        ordering = ["id"]
        verbose_name = "item da venda"
        verbose_name_plural = "itens da venda"

    def __str__(self):
        return f"{self.produto.nome} ({self.quantidade})"

    @property
    def subtotal(self) -> Decimal:
        preco = self.preco_unitario if self.preco_unitario is not None else Decimal("0.00")
        return (self.quantidade * preco).quantize(Decimal("0.01"))

    def clean(self):
        super().clean()
        if self.quantidade is not None and self.quantidade <= 0:
            raise ValidationError(
                {"quantidade": "A quantidade deve ser maior que zero."}
            )

    def save(self, *args, **kwargs):
        if self.preco_unitario is None and self.produto_id:
            self.preco_unitario = self.produto.preco_venda
        super().save(*args, **kwargs)
