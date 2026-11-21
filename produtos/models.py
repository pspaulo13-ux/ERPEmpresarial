from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models


class Categoria(models.Model):
    nome = models.CharField("Nome", max_length=100, unique=True)
    descricao = models.CharField("Descrição", max_length=255, blank=True)
    ativo = models.BooleanField("Ativo", default=True)
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)

    class Meta:
        ordering = ["nome"]
        verbose_name = "categoria"
        verbose_name_plural = "categorias"

    def __str__(self):
        return self.nome


class Produto(models.Model):
    class UnidadeMedida(models.TextChoices):
        UNIDADE = "UN", "Unidade"
        CAIXA = "CX", "Caixa"
        PACOTE = "PC", "Pacote"
        QUILOGRAMA = "KG", "Quilograma"
        GRAMA = "G", "Grama"
        LITRO = "L", "Litro"
        MILILITRO = "ML", "Mililitro"
        METRO = "M", "Metro"

    nome = models.CharField("Nome", max_length=200)
    sku = models.CharField("SKU / Código interno", max_length=50, unique=True)
    codigo_barras = models.CharField(
        "Código de barras (EAN)",
        max_length=50,
        blank=True,
        db_index=True,
    )
    categoria = models.ForeignKey(
        Categoria,
        on_delete=models.PROTECT,
        related_name="produtos",
        verbose_name="Categoria",
        null=True,
        blank=True,
    )
    fornecedor_padrao = models.ForeignKey(
        "cadastros.Fornecedor",
        on_delete=models.SET_NULL,
        related_name="produtos",
        verbose_name="Fornecedor padrão",
        null=True,
        blank=True,
    )
    descricao = models.TextField("Descrição", blank=True)
    unidade = models.CharField(
        "Unidade",
        max_length=2,
        choices=UnidadeMedida.choices,
        default=UnidadeMedida.UNIDADE,
    )
    preco_custo = models.DecimalField(
        "Preço de custo",
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    preco_venda = models.DecimalField(
        "Preço de venda",
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    estoque_atual = models.DecimalField(
        "Estoque atual",
        max_digits=10,
        decimal_places=3,
        default=Decimal("0.000"),
    )
    estoque_minimo = models.DecimalField(
        "Estoque mínimo",
        max_digits=10,
        decimal_places=3,
        default=Decimal("0.000"),
        validators=[MinValueValidator(Decimal("0.000"))],
    )
    ativo = models.BooleanField("Ativo", default=True)
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)
    atualizado_em = models.DateTimeField("Atualizado em", auto_now=True)

    class Meta:
        ordering = ["nome"]
        verbose_name = "produto"
        verbose_name_plural = "produtos"

    def __str__(self):
        return f"{self.sku} - {self.nome}"

    @property
    def margem_lucro(self) -> Decimal:
        """Percentual de margem de lucro sobre o preço de venda."""
        if self.preco_venda <= 0:
            return Decimal("0.00")
        margem = ((self.preco_venda - self.preco_custo) / self.preco_venda) * Decimal("100")
        return margem.quantize(Decimal("0.01"))

    @property
    def estoque_baixo(self) -> bool:
        return self.estoque_atual <= self.estoque_minimo
