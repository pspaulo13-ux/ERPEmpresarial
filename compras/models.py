from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

from financeiro.models import ContaPagar
from produtos.models import Produto


class NotaFiscalEntrada(models.Model):
    class TipoNota(models.TextChoices):
        COM_ESTOQUE = "COM_ESTOQUE", "NF de Compra (estoque + financeiro)"
        AVULSA = "AVULSA", "Nota Avulsa (somente financeiro)"

    class CondicaoPagamento(models.TextChoices):
        A_PRAZO = "A_PRAZO", "A prazo (Contas a pagar)"
        A_VISTA = "A_VISTA", "À vista (Pago no ato)"

    class StatusNota(models.TextChoices):
        RASCUNHO = "RASCUNHO", "Rascunho"
        LANCADA = "LANCADA", "Lançada"
        CANCELADA = "CANCELADA", "Cancelada"

    tipo_nota = models.CharField(
        "Tipo de lançamento",
        max_length=15,
        choices=TipoNota.choices,
        default=TipoNota.COM_ESTOQUE,
    )
    fornecedor = models.ForeignKey(
        "cadastros.Fornecedor",
        on_delete=models.PROTECT,
        related_name="notas_entrada",
        verbose_name="Fornecedor",
        null=True,
        blank=True,
    )
    numero = models.CharField("Número da NF", max_length=20)
    serie = models.CharField("Série", max_length=10, default="1")
    chave_acesso = models.CharField(
        "Chave de acesso",
        max_length=44,
        blank=True,
        db_index=True,
    )
    data_emissao = models.DateField("Data de emissão", default=timezone.localdate)
    data_entrada = models.DateTimeField(
        "Data de entrada",
        null=True,
        blank=True,
        editable=False,
    )
    condicao_pagamento = models.CharField(
        "Condição de pagamento",
        max_length=10,
        choices=CondicaoPagamento.choices,
        default=CondicaoPagamento.A_PRAZO,
    )
    forma_pagamento = models.CharField(
        "Forma de pagamento",
        max_length=15,
        choices=ContaPagar.FormaPagamento.choices,
        default=ContaPagar.FormaPagamento.BOLETO,
    )
    quantidade_parcelas = models.PositiveSmallIntegerField(
        "Parcelas",
        default=1,
        validators=[MinValueValidator(1)],
    )
    primeiro_vencimento = models.DateField(
        "1º vencimento",
        null=True,
        blank=True,
        help_text="Usado quando a condição for A prazo.",
    )
    intervalo_dias = models.PositiveSmallIntegerField(
        "Intervalo entre parcelas (dias)",
        default=30,
        validators=[MinValueValidator(1)],
    )
    descricao_avulsa = models.CharField(
        "Descrição (nota avulsa)",
        max_length=200,
        blank=True,
    )
    valor_avulso = models.DecimalField(
        "Valor da nota avulsa (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    status = models.CharField(
        "Status",
        max_length=15,
        choices=StatusNota.choices,
        default=StatusNota.RASCUNHO,
        editable=False,
    )
    observacao = models.TextField("Observação", blank=True)
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="notas_entrada",
        verbose_name="Usuário",
    )
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)
    atualizado_em = models.DateTimeField("Atualizado em", auto_now=True)

    class Meta:
        ordering = ["-criado_em", "-id"]
        verbose_name = "nota fiscal de entrada"
        verbose_name_plural = "notas fiscais de entrada"
        constraints = [
            models.UniqueConstraint(
                fields=["fornecedor", "numero", "serie"],
                condition=models.Q(fornecedor__isnull=False),
                name="uniq_nf_entrada_fornecedor_numero_serie",
            )
        ]

    def __str__(self):
        origem = (
            self.fornecedor.nome
            if self.fornecedor_id
            else (self.descricao_avulsa or "Nota avulsa")
        )
        return f"NF {self.numero}/{self.serie} - {origem}"

    @property
    def documento_referencia(self) -> str:
        prefixo = "NF Avulsa" if self.tipo_nota == self.TipoNota.AVULSA else "NF"
        return f"{prefixo} {self.numero}/{self.serie}"

    @property
    def valor_total(self) -> Decimal:
        itens = list(self.itens.all()) if self.pk else []
        if itens:
            total = sum((item.subtotal for item in itens), Decimal("0.00"))
            return total.quantize(Decimal("0.01"))
        if self.tipo_nota == self.TipoNota.AVULSA:
            return self.valor_avulso.quantize(Decimal("0.01"))
        return Decimal("0.00")

    def clean(self):
        super().clean()
        erros = {}
        if self.tipo_nota == self.TipoNota.COM_ESTOQUE and not self.fornecedor_id:
            erros["fornecedor"] = (
                "Selecione um fornecedor para notas fiscais de compra com estoque."
            )
        if (
            self.tipo_nota == self.TipoNota.AVULSA
            and not self.fornecedor_id
            and not self.descricao_avulsa.strip()
        ):
            erros["descricao_avulsa"] = (
                "Informe o fornecedor ou uma descrição para a nota avulsa."
            )
        if erros:
            raise ValidationError(erros)


class ItemNotaFiscalEntrada(models.Model):
    nota_fiscal = models.ForeignKey(
        NotaFiscalEntrada,
        on_delete=models.CASCADE,
        related_name="itens",
        verbose_name="Nota fiscal",
    )
    produto = models.ForeignKey(
        "produtos.Produto",
        on_delete=models.PROTECT,
        related_name="itens_nota_entrada",
        verbose_name="Produto existente",
        null=True,
        blank=True,
        help_text=(
            "Selecione um produto já cadastrado ou deixe em branco e preencha "
            "SKU e Nome para cadastrar automaticamente ao lançar a NF."
        ),
    )
    sku_produto = models.CharField("SKU (novo produto)", max_length=50, blank=True)
    nome_produto = models.CharField("Nome do produto", max_length=200, blank=True)
    codigo_barras_produto = models.CharField(
        "Código de barras (EAN)",
        max_length=50,
        blank=True,
    )
    categoria_produto = models.ForeignKey(
        "produtos.Categoria",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="itens_nota_entrada",
        verbose_name="Categoria (novo produto)",
    )
    unidade_produto = models.CharField(
        "Unidade",
        max_length=2,
        choices=Produto.UnidadeMedida.choices,
        default=Produto.UnidadeMedida.UNIDADE,
    )
    preco_venda_sugerido = models.DecimalField(
        "Preço de venda",
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.00"))],
        help_text="Opcional. Se vazio ao criar produto novo, usa o custo unitário.",
    )
    quantidade = models.DecimalField(
        "Quantidade",
        max_digits=10,
        decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    custo_unitario = models.DecimalField(
        "Custo unitário",
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    produto_criado_automaticamente = models.BooleanField(
        "Produto cadastrado na NF",
        default=False,
        editable=False,
    )
    movimentacao_estoque = models.OneToOneField(
        "estoque.MovimentacaoEstoque",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="item_nota_entrada",
        verbose_name="Movimentação de estoque",
        editable=False,
    )

    class Meta:
        ordering = ["id"]
        verbose_name = "item da nota fiscal"
        verbose_name_plural = "itens da nota fiscal"

    def __str__(self):
        descricao = self.produto.nome if self.produto_id else self.nome_produto
        return f"{descricao} ({self.quantidade})"

    @property
    def subtotal(self) -> Decimal:
        return (self.quantidade * self.custo_unitario).quantize(Decimal("0.01"))

    def clean(self):
        super().clean()

        if self.produto_id:
            if not self.sku_produto:
                self.sku_produto = self.produto.sku
            if not self.nome_produto:
                self.nome_produto = self.produto.nome
            if not self.unidade_produto:
                self.unidade_produto = self.produto.unidade
        else:
            erros = {}
            if not self.sku_produto.strip():
                erros["sku_produto"] = (
                    "Informe o SKU para cadastrar o produto automaticamente "
                    "ou selecione um produto existente."
                )
            if not self.nome_produto.strip():
                erros["nome_produto"] = (
                    "Informe o nome para cadastrar o produto automaticamente "
                    "ou selecione um produto existente."
                )
            if erros:
                raise ValidationError(erros)

        if self.quantidade is not None and self.quantidade <= 0:
            raise ValidationError(
                {"quantidade": "A quantidade deve ser maior que zero."}
            )
