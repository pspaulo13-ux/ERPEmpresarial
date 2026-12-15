from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone


class ContaBancaria(models.Model):
    class TipoConta(models.TextChoices):
        CORRENTE = "CORRENTE", "Conta Corrente"
        POUPANCA = "POUPANCA", "Poupança"
        PAGAMENTO = "PAGAMENTO", "Conta Digital / Pagamento"
        CAIXA = "CAIXA", "Caixa Físico"

    nome = models.CharField("Nome da conta", max_length=120)
    banco = models.CharField("Banco / Instituição", max_length=100, blank=True)
    agencia = models.CharField("Agência", max_length=20, blank=True)
    numero_conta = models.CharField("Número da conta", max_length=30, blank=True)
    tipo = models.CharField(
        "Tipo",
        max_length=15,
        choices=TipoConta.choices,
        default=TipoConta.CORRENTE,
    )
    saldo_inicial = models.DecimalField(
        "Saldo inicial (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    saldo_atual = models.DecimalField(
        "Saldo atual (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    padrao = models.BooleanField("Conta padrão", default=False)
    ativo = models.BooleanField("Ativo", default=True)
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)
    atualizado_em = models.DateTimeField("Atualizado em", auto_now=True)

    class Meta:
        ordering = ["-padrao", "nome"]
        verbose_name = "conta bancária"
        verbose_name_plural = "contas bancárias"

    def __str__(self):
        if self.banco:
            return f"{self.nome} ({self.banco})"
        return self.nome


class ContaPagar(models.Model):
    class StatusConta(models.TextChoices):
        ABERTA = "ABERTA", "Em aberto"
        PAGA = "PAGA", "Paga"
        CANCELADA = "CANCELADA", "Cancelada"

    class CategoriaDespesa(models.TextChoices):
        COMPRA = "COMPRA", "Compra de mercadorias"
        NOTA_AVULSA = "NOTA_AVULSA", "Nota avulsa"
        AGUA = "AGUA", "Água / Saneamento"
        ENERGIA = "ENERGIA", "Energia elétrica (Luz)"
        INTERNET_TELEFONE = "INTERNET_TELEFONE", "Internet e Telefone"
        ALUGUEL = "ALUGUEL", "Aluguel e Condomínio"
        RH = "RH", "Folha de Pagamento / RH"
        OPERACIONAL = "OPERACIONAL", "Outras despesas operacionais"
        IMPOSTOS = "IMPOSTOS", "Impostos e taxas"
        OUTROS = "OUTROS", "Outros"

    class FormaPagamento(models.TextChoices):
        DINHEIRO = "DINHEIRO", "Dinheiro"
        PIX = "PIX", "PIX"
        DEBITO = "DEBITO", "Cartão de débito"
        CREDITO = "CREDITO", "Cartão de crédito"
        BOLETO = "BOLETO", "Boleto"
        TRANSFERENCIA = "TRANSFERENCIA", "Transferência bancária"
        OUTROS = "OUTROS", "Outros"

    descricao = models.CharField("Descrição", max_length=255)
    fornecedor = models.ForeignKey(
        "cadastros.Fornecedor",
        on_delete=models.PROTECT,
        related_name="contas_pagar",
        verbose_name="Fornecedor",
        null=True,
        blank=True,
    )
    nota_fiscal_entrada = models.ForeignKey(
        "compras.NotaFiscalEntrada",
        on_delete=models.PROTECT,
        related_name="contas_pagar",
        verbose_name="Nota fiscal de entrada",
        null=True,
        blank=True,
    )
    conta_bancaria = models.ForeignKey(
        ContaBancaria,
        on_delete=models.PROTECT,
        related_name="contas_pagar",
        verbose_name="Conta bancária",
        null=True,
        blank=True,
    )
    conta_contabil = models.ForeignKey(
        "contabil.ContaContabil",
        on_delete=models.PROTECT,
        related_name="contas_pagar",
        verbose_name="Conta contábil (DRE)",
        null=True,
        blank=True,
        help_text="Opcional. Se vazio, usa a conta padrão da categoria.",
    )
    categoria = models.CharField(
        "Categoria",
        max_length=20,
        choices=CategoriaDespesa.choices,
        default=CategoriaDespesa.COMPRA,
    )
    documento_referencia = models.CharField(
        "Documento",
        max_length=60,
        blank=True,
        db_index=True,
    )
    numero_parcela = models.PositiveSmallIntegerField("Parcela", default=1)
    total_parcelas = models.PositiveSmallIntegerField("Total de parcelas", default=1)
    forma_pagamento = models.CharField(
        "Forma de pagamento",
        max_length=15,
        choices=FormaPagamento.choices,
        default=FormaPagamento.BOLETO,
    )
    valor = models.DecimalField(
        "Valor (R$)",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    data_emissao = models.DateField("Data de emissão", default=timezone.localdate)
    data_vencimento = models.DateField("Data de vencimento", default=timezone.localdate)
    data_pagamento_programado = models.DateField(
        "Pagamento programado",
        null=True,
        blank=True,
        db_index=True,
    )
    data_pagamento = models.DateField("Data de pagamento", null=True, blank=True)
    status = models.CharField(
        "Status",
        max_length=15,
        choices=StatusConta.choices,
        default=StatusConta.ABERTA,
    )
    pago_a_vista = models.BooleanField("Pago à vista (no ato)", default=False)
    recorrente = models.BooleanField("Despesa recorrente (mensal)", default=False)
    recorrencia_codigo = models.CharField(
        "Código da recorrência",
        max_length=36,
        blank=True,
        db_index=True,
    )
    observacao = models.TextField("Observação", blank=True)
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="contas_pagar",
        verbose_name="Usuário",
    )
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)
    atualizado_em = models.DateTimeField("Atualizado em", auto_now=True)

    class Meta:
        ordering = ["data_vencimento", "-id"]
        verbose_name = "conta a pagar"
        verbose_name_plural = "contas a pagar"
        indexes = [
            models.Index(fields=["status", "data_vencimento"]),
            models.Index(fields=["pago_a_vista", "-criado_em"]),
        ]

    def __str__(self):
        return f"{self.descricao} - R$ {self.valor:.2f} ({self.get_status_display()})"

    @property
    def esta_vencida(self) -> bool:
        return (
            self.status == self.StatusConta.ABERTA
            and self.data_vencimento < timezone.localdate()
        )

    @property
    def parcela_label(self) -> str:
        return f"{self.numero_parcela}/{self.total_parcelas}"


class ContaReceber(models.Model):
    class StatusConta(models.TextChoices):
        ABERTA = "ABERTA", "Em aberto"
        RECEBIDA = "RECEBIDA", "Recebida"
        CANCELADA = "CANCELADA", "Cancelada"

    descricao = models.CharField("Descrição", max_length=255)
    cliente = models.ForeignKey(
        "cadastros.Cliente",
        on_delete=models.PROTECT,
        related_name="contas_receber",
        verbose_name="Cliente",
        null=True,
        blank=True,
    )
    venda = models.ForeignKey(
        "vendas.Venda",
        on_delete=models.PROTECT,
        related_name="contas_receber",
        verbose_name="Venda",
        null=True,
        blank=True,
    )
    conta_bancaria = models.ForeignKey(
        ContaBancaria,
        on_delete=models.PROTECT,
        related_name="contas_receber",
        verbose_name="Conta bancária",
        null=True,
        blank=True,
    )
    conta_contabil = models.ForeignKey(
        "contabil.ContaContabil",
        on_delete=models.PROTECT,
        related_name="contas_receber",
        verbose_name="Conta contábil (DRE)",
        null=True,
        blank=True,
    )
    documento_referencia = models.CharField(
        "Documento",
        max_length=60,
        blank=True,
        db_index=True,
    )
    forma_pagamento = models.CharField(
        "Forma de pagamento",
        max_length=15,
        choices=ContaPagar.FormaPagamento.choices,
        default=ContaPagar.FormaPagamento.PIX,
    )
    valor = models.DecimalField(
        "Valor (R$)",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    data_emissao = models.DateField("Data de emissão", default=timezone.localdate)
    data_vencimento = models.DateField("Data de vencimento", default=timezone.localdate)
    data_recebimento = models.DateField("Data de recebimento", null=True, blank=True)
    status = models.CharField(
        "Status",
        max_length=15,
        choices=StatusConta.choices,
        default=StatusConta.ABERTA,
    )
    recebido_a_vista = models.BooleanField("Recebido à vista (no ato)", default=False)
    observacao = models.TextField("Observação", blank=True)
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="contas_receber",
        verbose_name="Usuário",
    )
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)
    atualizado_em = models.DateTimeField("Atualizado em", auto_now=True)

    class Meta:
        ordering = ["data_vencimento", "-id"]
        verbose_name = "conta a receber"
        verbose_name_plural = "contas a receber"
        indexes = [
            models.Index(fields=["status", "data_vencimento"]),
            models.Index(fields=["recebido_a_vista", "-criado_em"]),
        ]

    def __str__(self):
        return f"{self.descricao} - R$ {self.valor:.2f} ({self.get_status_display()})"

    @property
    def esta_vencida(self) -> bool:
        return (
            self.status == self.StatusConta.ABERTA
            and self.data_vencimento < timezone.localdate()
        )


class MovimentoBancario(models.Model):
    class TipoMovimento(models.TextChoices):
        ENTRADA = "E", "Entrada (Crédito)"
        SAIDA = "S", "Saída (Débito)"

    conta_bancaria = models.ForeignKey(
        ContaBancaria,
        on_delete=models.PROTECT,
        related_name="movimentos",
        verbose_name="Conta bancária",
    )
    tipo = models.CharField("Tipo", max_length=1, choices=TipoMovimento.choices)
    data_movimento = models.DateField(
        "Data do movimento",
        default=timezone.localdate,
        db_index=True,
    )
    descricao = models.CharField("Descrição / Histórico", max_length=255)
    documento = models.CharField(
        "Documento / NSU / ID PIX",
        max_length=60,
        blank=True,
        db_index=True,
    )
    valor = models.DecimalField(
        "Valor (R$)",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    conciliado = models.BooleanField("Conciliado", default=False, db_index=True)
    conciliado_em = models.DateTimeField(
        "Conciliado em",
        null=True,
        blank=True,
        editable=False,
    )
    conta_pagar = models.ForeignKey(
        ContaPagar,
        on_delete=models.PROTECT,
        related_name="movimentos_bancarios",
        verbose_name="Conta a pagar conciliada",
        null=True,
        blank=True,
    )
    conta_receber = models.ForeignKey(
        ContaReceber,
        on_delete=models.PROTECT,
        related_name="movimentos_bancarios",
        verbose_name="Conta a receber conciliada",
        null=True,
        blank=True,
    )
    observacao = models.TextField("Observação", blank=True)
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="movimentos_bancarios",
        verbose_name="Usuário",
    )
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)

    class Meta:
        ordering = ["-data_movimento", "-id"]
        verbose_name = "movimento bancário"
        verbose_name_plural = "movimentos bancários"
        indexes = [
            models.Index(fields=["conta_bancaria", "conciliado", "-data_movimento"]),
        ]

    def __str__(self):
        sinal = "+" if self.tipo == self.TipoMovimento.ENTRADA else "-"
        return f"{self.data_movimento} | {sinal}R$ {self.valor:.2f} - {self.descricao}"

    @property
    def valor_assinado(self) -> Decimal:
        if self.tipo == self.TipoMovimento.SAIDA:
            return -self.valor
        return self.valor
