from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone


class ContaContabil(models.Model):
    class TipoConta(models.TextChoices):
        ATIVO = "ATIVO", "Ativo"
        PASSIVO = "PASSIVO", "Passivo"
        PATRIMONIO = "PATRIMONIO", "Patrimônio Líquido"
        RECEITA = "RECEITA", "Receita"
        CUSTO = "CUSTO", "Custo"
        DESPESA = "DESPESA", "Despesa"

    class Natureza(models.TextChoices):
        DEVEDORA = "D", "Devedora"
        CREDORA = "C", "Credora"

    class GrupoDRE(models.TextChoices):
        NAO_APLICA = "NAO_APLICA", "Não compõe DRE (Patrimonial / IVA por fora)"
        RECEITA_BRUTA = "RECEITA_BRUTA", "1. Operacional — (+) Receita Bruta"
        DEDUCAO_RECEITA = "DEDUCAO_RECEITA", "1. Operacional — (-) Deduções da Receita"
        CMV = "CMV", "1. Operacional — (-) Custo das Mercadorias Vendidas (CMV)"
        DESPESA_OPERACIONAL = "DESPESA_OPERACIONAL", "1. Operacional — (-) Despesas Operacionais"
        RECEITA_INVESTIMENTO = "RECEITA_INVESTIMENTO", "2. Investimentos — (+) Receitas de Investimentos"
        DESPESA_INVESTIMENTO = "DESPESA_INVESTIMENTO", "2. Investimentos — (-) Despesas de Investimentos"
        RECEITA_FINANCIAMENTO = "RECEITA_FINANCIAMENTO", "3. Financiamentos — (+) Receitas de Financiamentos"
        DESPESA_FINANCIAMENTO = "DESPESA_FINANCIAMENTO", "3. Financiamentos — (-) Despesas de Financiamentos"
        IMPOSTO_SOBRE_LUCRO = "IMPOSTO_SOBRE_LUCRO", "4. Tributos sobre o Lucro — (-) IRPJ / CSLL"
        OPERACAO_DESCONTINUADA = "OPERACAO_DESCONTINUADA", "5. Operações Descontinuadas — (+/-) Resultado"

    codigo = models.CharField("Código", max_length=20, unique=True)
    nome = models.CharField("Nome da conta", max_length=150)
    tipo = models.CharField("Tipo", max_length=15, choices=TipoConta.choices)
    natureza = models.CharField("Natureza", max_length=1, choices=Natureza.choices)
    grupo_dre = models.CharField(
        "Grupo na DRE",
        max_length=25,
        choices=GrupoDRE.choices,
        default=GrupoDRE.NAO_APLICA,
    )
    aceita_lancamento = models.BooleanField("Aceita lançamento", default=True)
    ativo = models.BooleanField("Ativo", default=True)
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)

    class Meta:
        ordering = ["codigo"]
        verbose_name = "conta contábil"
        verbose_name_plural = "plano de contas"

    def __str__(self):
        return f"{self.codigo} - {self.nome}"


class LancamentoContabil(models.Model):
    class OrigemLancamento(models.TextChoices):
        VENDA = "VENDA", "Venda"
        COMPRA_NF = "COMPRA_NF", "Nota Fiscal de Entrada"
        CONTA_PAGAR = "CONTA_PAGAR", "Contas a Pagar"
        CONTA_RECEBER = "CONTA_RECEBER", "Contas a Receber"
        MANUAL = "MANUAL", "Lançamento Manual"
        ESTORNO = "ESTORNO", "Estorno"

    data_competencia = models.DateField(
        "Data de competência",
        default=timezone.localdate,
        db_index=True,
    )
    historico = models.CharField("Histórico", max_length=255)
    documento_referencia = models.CharField(
        "Documento",
        max_length=60,
        blank=True,
        db_index=True,
    )
    origem = models.CharField(
        "Origem",
        max_length=20,
        choices=OrigemLancamento.choices,
        default=OrigemLancamento.MANUAL,
    )
    lancamento_origem = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="estorno",
        verbose_name="Lançamento de origem",
    )
    venda = models.ForeignKey(
        "vendas.Venda",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="lancamentos_contabeis",
        verbose_name="Venda",
    )
    nota_fiscal_entrada = models.ForeignKey(
        "compras.NotaFiscalEntrada",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="lancamentos_contabeis",
        verbose_name="Nota fiscal de entrada",
    )
    conta_pagar = models.ForeignKey(
        "financeiro.ContaPagar",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="lancamentos_contabeis",
        verbose_name="Conta a pagar",
    )
    conta_receber = models.ForeignKey(
        "financeiro.ContaReceber",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="lancamentos_contabeis",
        verbose_name="Conta a receber",
    )
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lancamentos_contabeis",
        verbose_name="Usuário",
    )
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)

    class Meta:
        ordering = ["-data_competencia", "-id"]
        verbose_name = "lançamento contábil"
        verbose_name_plural = "lançamentos contábeis"

    def __str__(self):
        return f"#{self.pk or 'novo'} | {self.data_competencia} - {self.historico}"

    @property
    def total_debitos(self) -> Decimal:
        return sum(
            (
                p.valor
                for p in self.partidas.all()
                if p.tipo == PartidaContabil.TipoPartida.DEBITO
            ),
            Decimal("0.00"),
        ).quantize(Decimal("0.01"))

    @property
    def total_creditos(self) -> Decimal:
        return sum(
            (
                p.valor
                for p in self.partidas.all()
                if p.tipo == PartidaContabil.TipoPartida.CREDITO
            ),
            Decimal("0.00"),
        ).quantize(Decimal("0.01"))

    @property
    def foi_estornado(self) -> bool:
        try:
            return self.estorno is not None
        except ObjectDoesNotExist:
            return False

    def delete(self, *args, **kwargs):
        raise ValidationError(
            "Lançamentos contábeis não podem ser excluídos. Registre um estorno."
        )


class PartidaContabil(models.Model):
    class TipoPartida(models.TextChoices):
        DEBITO = "D", "Débito"
        CREDITO = "C", "Crédito"

    lancamento = models.ForeignKey(
        LancamentoContabil,
        on_delete=models.CASCADE,
        related_name="partidas",
        verbose_name="Lançamento",
    )
    conta = models.ForeignKey(
        ContaContabil,
        on_delete=models.PROTECT,
        related_name="partidas",
        verbose_name="Conta contábil",
    )
    tipo = models.CharField("Tipo", max_length=1, choices=TipoPartida.choices)
    valor = models.DecimalField(
        "Valor (R$)",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )

    class Meta:
        ordering = ["id"]
        verbose_name = "partida contábil"
        verbose_name_plural = "partidas contábeis"
        indexes = [
            models.Index(fields=["conta", "tipo"]),
        ]

    def __str__(self):
        return f"{self.get_tipo_display()} {self.conta.codigo} R$ {self.valor:.2f}"
