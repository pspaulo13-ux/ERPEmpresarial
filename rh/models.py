from decimal import Decimal

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

from financeiro.models import ContaPagar


class Funcionario(models.Model):
    class SetorEmpresa(models.TextChoices):
        ADMINISTRATIVO = "ADM", "Administrativo"
        OPERACIONAL = "OPERACIONAL", "Operacional"
        COMERCIAL = "COMERCIAL", "Comercial / Vendas"
        FINANCEIRO = "FINANCEIRO", "Financeiro / Contábil"
        LOGISTICA = "LOGISTICA", "Estoque / Logística"

    nome = models.CharField("Nome completo", max_length=200)
    cpf = models.CharField("CPF", max_length=14, unique=True)
    cargo = models.CharField("Cargo / Função", max_length=120)
    setor = models.CharField(
        "Setor / Área da empresa",
        max_length=15,
        choices=SetorEmpresa.choices,
        default=SetorEmpresa.OPERACIONAL,
        db_index=True,
    )
    salario_base = models.DecimalField(
        "Salário base (R$)",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    horario_entrada = models.TimeField("Horário de entrada", null=True, blank=True)
    horario_saida = models.TimeField("Horário de saída", null=True, blank=True)
    carga_horaria_semanal = models.PositiveSmallIntegerField(
        "Carga horária semanal (h)",
        default=44,
        validators=[MinValueValidator(1), MaxValueValidator(60)],
    )
    escala_trabalho = models.CharField(
        "Escala / Observação de horário",
        max_length=120,
        blank=True,
        help_text="Ex.: Seg a Sex (1h almoço), Escala 6x1...",
    )
    data_admissao = models.DateField("Data de admissão", default=timezone.localdate)
    data_demissao = models.DateField("Data de demissão", null=True, blank=True)
    telefone = models.CharField("Telefone", max_length=20, blank=True)
    email = models.EmailField("E-mail", blank=True)
    chave_pix = models.CharField("Chave PIX (pagamento)", max_length=120, blank=True)
    pin_ponto = models.CharField(
        "PIN do Relógio de Ponto",
        max_length=10,
        blank=True,
        db_index=True,
        help_text="Código numérico curto (ex.: 4 dígitos) para bater ponto rapidamente.",
    )
    senha_app = models.CharField(
        "Senha de acesso ao App (hash)",
        max_length=128,
        blank=True,
        editable=False,
        help_text="Hash criptográfico da senha criada no cadastro para acesso ao App Meu Ponto.",
    )
    ativo = models.BooleanField("Ativo", default=True, db_index=True)
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)
    atualizado_em = models.DateTimeField("Atualizado em", auto_now=True)

    class Meta:
        ordering = ["nome"]
        verbose_name = "funcionário"
        verbose_name_plural = "funcionários"

    def __str__(self):
        return f"{self.nome} ({self.cargo} · {self.get_setor_display()})"

    @property
    def horario_formatado(self) -> str:
        if self.horario_entrada and self.horario_saida:
            base = (
                f"{self.horario_entrada.strftime('%H:%M')} às "
                f"{self.horario_saida.strftime('%H:%M')}"
            )
            return f"{base} ({self.carga_horaria_semanal}h/sem)"
        return f"{self.carga_horaria_semanal}h/sem"

    @property
    def fgts_mensal_estimado(self) -> Decimal:
        """Alíquota padrão de 8% de FGTS sobre o salário base."""
        return (self.salario_base * Decimal("0.08")).quantize(Decimal("0.01"))

    @property
    def horas_mensais_padrao(self) -> Decimal:
        """Divisor mensal padrão CLT (carga semanal x 5, ex.: 44h -> 220h)."""
        return (Decimal(self.carga_horaria_semanal) * Decimal("5")).quantize(
            Decimal("0.01")
        )

    @property
    def jornada_diaria_padrao(self) -> Decimal:
        """Jornada diária estimada em horas (carga semanal / 5, ex.: 44h -> 8.80h ou 8h)."""
        return (Decimal(self.carga_horaria_semanal) / Decimal("5")).quantize(
            Decimal("0.01")
        )

    @property
    def possui_senha_app(self) -> bool:
        return bool(self.senha_app)

    def definir_senha_app(self, senha_texto: str) -> None:
        senha = (senha_texto or "").strip()
        if len(senha) < 4:
            raise ValidationError(
                "A senha de acesso ao App deve ter pelo menos 4 caracteres."
            )
        self.senha_app = make_password(senha)

    def verificar_senha_app(self, senha_texto: str) -> bool:
        if not self.senha_app or not senha_texto:
            return False
        return check_password(senha_texto.strip(), self.senha_app)


class LancamentoRH(models.Model):
    class TipoLancamento(models.TextChoices):
        FOLHA = "FOLHA", "Folha de Pagamento (Salário)"
        ADIANTAMENTO = "ADIANTAMENTO", "Adiantamento Salarial"
        DECIMO_TERCEIRO = "DECIMO_TERCEIRO", "13º Salário"
        FGTS = "FGTS", "FGTS (8%)"
        INSS = "INSS", "INSS / Encargos Previdenciários"
        FERIAS = "FERIAS", "Férias + 1/3 Constitucional"
        BENEFICIOS = "BENEFICIOS", "Benefícios (VT / VA / Plano)"
        RESCISAO = "RESCISAO", "Rescisão Trabalhista"
        OUTROS = "OUTROS", "Outros Encargos de RH"

    class StatusLancamento(models.TextChoices):
        ABERTO = "ABERTO", "Em aberto"
        CONFIRMADO = "CONFIRMADO", "Confirmado (Financeiro + DRE)"
        CANCELADO = "CANCELADO", "Cancelado"

    funcionario = models.ForeignKey(
        Funcionario,
        on_delete=models.PROTECT,
        related_name="lancamentos",
        verbose_name="Funcionário",
    )
    tipo = models.CharField("Tipo de lançamento", max_length=20, choices=TipoLancamento.choices)
    competencia_ano = models.PositiveSmallIntegerField(
        "Ano de competência",
        validators=[MinValueValidator(2000), MaxValueValidator(2100)],
    )
    competencia_mes = models.PositiveSmallIntegerField(
        "Mês de competência",
        validators=[MinValueValidator(1), MaxValueValidator(12)],
    )
    valor_bruto = models.DecimalField(
        "Valor bruto / base (R$)",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    acrescimos = models.DecimalField(
        "Adicionais / Horas extras (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    descontos = models.DecimalField(
        "Descontos (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    valor_liquido = models.DecimalField(
        "Valor líquido (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        editable=False,
    )
    data_vencimento = models.DateField(
        "Vencimento / Pagamento programado",
        default=timezone.localdate,
    )
    forma_pagamento = models.CharField(
        "Forma de pagamento",
        max_length=15,
        choices=ContaPagar.FormaPagamento.choices,
        default=ContaPagar.FormaPagamento.PIX,
    )
    pago_a_vista = models.BooleanField("Pago no ato", default=False)
    status = models.CharField(
        "Status",
        max_length=15,
        choices=StatusLancamento.choices,
        default=StatusLancamento.ABERTO,
        editable=False,
    )
    conta_pagar = models.OneToOneField(
        "financeiro.ContaPagar",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="lancamento_rh",
        verbose_name="Conta a pagar gerada",
        editable=False,
    )
    observacao = models.TextField("Observação", blank=True)
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lancamentos_rh",
        verbose_name="Usuário",
    )
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)
    atualizado_em = models.DateTimeField("Atualizado em", auto_now=True)

    class Meta:
        ordering = ["-competencia_ano", "-competencia_mes", "-id"]
        verbose_name = "lançamento de RH"
        verbose_name_plural = "lançamentos de RH"
        indexes = [
            models.Index(fields=["competencia_ano", "competencia_mes", "tipo"]),
        ]

    def __str__(self):
        return (
            f"{self.get_tipo_display()} | {self.funcionario.nome} "
            f"({self.competencia_label}) - R$ {self.valor_liquido:.2f}"
        )

    @property
    def competencia_label(self) -> str:
        return f"{self.competencia_mes:02d}/{self.competencia_ano}"

    def clean(self):
        super().clean()
        liquido = (
            (self.valor_bruto or Decimal("0.00"))
            + (self.acrescimos or Decimal("0.00"))
            - (self.descontos or Decimal("0.00"))
        )
        if liquido <= 0:
            raise ValidationError(
                {"descontos": "O valor líquido do lançamento deve ser maior que zero."}
            )

    def save(self, *args, **kwargs):
        self.valor_liquido = (
            (self.valor_bruto or Decimal("0.00"))
            + (self.acrescimos or Decimal("0.00"))
            - (self.descontos or Decimal("0.00"))
        ).quantize(Decimal("0.01"))
        super().save(*args, **kwargs)


class FolhaPonto(models.Model):
    class StatusFolha(models.TextChoices):
        ABERTA = "ABERTA", "Em apuração (aberta)"
        LANCADA = "LANCADA", "Lançada na Folha / Financeiro"

    funcionario = models.ForeignKey(
        Funcionario,
        on_delete=models.PROTECT,
        related_name="folhas_ponto",
        verbose_name="Funcionário",
    )
    competencia_ano = models.PositiveSmallIntegerField(
        "Ano de competência",
        validators=[MinValueValidator(2000), MaxValueValidator(2100)],
    )
    competencia_mes = models.PositiveSmallIntegerField(
        "Mês de competência",
        validators=[MinValueValidator(1), MaxValueValidator(12)],
    )
    horas_previstas = models.DecimalField(
        "Horas mensais previstas (divisor)",
        max_digits=6,
        decimal_places=2,
        default=Decimal("220.00"),
        validators=[MinValueValidator(Decimal("1.00"))],
    )
    horas_trabalhadas = models.DecimalField(
        "Horas trabalhadas no mês",
        max_digits=6,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    horas_extras_50 = models.DecimalField(
        "Horas extras 50%",
        max_digits=6,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    horas_extras_100 = models.DecimalField(
        "Horas extras 100% (dom/feriado)",
        max_digits=6,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    horas_falta = models.DecimalField(
        "Horas de falta / atraso",
        max_digits=6,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    salario_base_referencia = models.DecimalField(
        "Salário base de referência (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    valor_hora = models.DecimalField(
        "Valor da hora normal (R$)",
        max_digits=10,
        decimal_places=4,
        default=Decimal("0.0000"),
    )
    valor_salario_horas = models.DecimalField(
        "Salário pelas horas trabalhadas (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    valor_extras = models.DecimalField(
        "Total de horas extras (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    valor_descontos_falta = models.DecimalField(
        "Desconto por faltas/atrasos (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    valor_total_apurado = models.DecimalField(
        "Salário total apurado (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    status = models.CharField(
        "Status",
        max_length=15,
        choices=StatusFolha.choices,
        default=StatusFolha.ABERTA,
    )
    lancamento_folha = models.OneToOneField(
        LancamentoRH,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="folha_ponto_origem",
        verbose_name="Lançamento de folha gerado",
    )
    lancamento_fgts = models.OneToOneField(
        LancamentoRH,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="folha_ponto_fgts_origem",
        verbose_name="Lançamento de FGTS gerado",
    )
    observacao = models.TextField("Observação", blank=True)
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="folhas_ponto",
        verbose_name="Usuário",
    )
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)
    atualizado_em = models.DateTimeField("Atualizado em", auto_now=True)

    class Meta:
        ordering = ["-competencia_ano", "-competencia_mes", "funcionario__nome"]
        verbose_name = "folha de ponto"
        verbose_name_plural = "folhas de ponto"
        constraints = [
            models.UniqueConstraint(
                fields=["funcionario", "competencia_ano", "competencia_mes"],
                name="uniq_folha_ponto_funcionario_competencia",
            )
        ]

    def __str__(self):
        return f"Ponto {self.competencia_label} - {self.funcionario.nome}"

    @property
    def competencia_label(self) -> str:
        return f"{self.competencia_mes:02d}/{self.competencia_ano}"

    @property
    def fgts_apurado(self) -> Decimal:
        return (self.valor_total_apurado * Decimal("0.08")).quantize(Decimal("0.01"))


class RegistroPonto(models.Model):
    folha_ponto = models.ForeignKey(
        FolhaPonto,
        on_delete=models.CASCADE,
        related_name="registros",
        verbose_name="Folha de ponto",
    )
    data = models.DateField("Data")
    entrada = models.TimeField("Entrada", null=True, blank=True)
    saida = models.TimeField("Saída", null=True, blank=True)
    intervalo_minutos = models.PositiveSmallIntegerField(
        "Intervalo (min)",
        default=60,
    )
    feriado_ou_domingo = models.BooleanField("Domingo / Feriado (100%)", default=False)
    falta = models.BooleanField("Falta", default=False)
    horas_dia = models.DecimalField(
        "Horas no dia",
        max_digits=5,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    observacao = models.CharField("Observação", max_length=150, blank=True)

    class Meta:
        ordering = ["data"]
        verbose_name = "registro diário de ponto"
        verbose_name_plural = "registros diários de ponto"
        constraints = [
            models.UniqueConstraint(
                fields=["folha_ponto", "data"],
                name="uniq_registro_ponto_folha_data",
            )
        ]

    def __str__(self):
        return f"{self.data} - {self.horas_dia}h"


class LocalTrabalho(models.Model):
    """Localização autorizada da empresa (cerca eletrônica / geofencing) para ponto via App."""

    nome = models.CharField("Nome do local / unidade", max_length=120)
    endereco = models.CharField("Endereço (referência)", max_length=255, blank=True)
    latitude = models.DecimalField("Latitude", max_digits=9, decimal_places=6)
    longitude = models.DecimalField("Longitude", max_digits=9, decimal_places=6)
    raio_metros = models.PositiveIntegerField(
        "Raio permitido (metros)",
        default=150,
        validators=[MinValueValidator(10)],
        help_text="Distância máxima em metros a partir das coordenadas da empresa.",
    )
    exigir_selfie = models.BooleanField(
        "Exigir selfie na batida",
        default=False,
    )
    ips_wifi_autorizados = models.CharField(
        "IPs do Wi-Fi da empresa (opcional)",
        max_length=255,
        blank=True,
        help_text="Opcional: separe múltiplos IPs por vírgula para exigir conexão no Wi-Fi local.",
    )
    ativo = models.BooleanField("Ativo", default=True)
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)
    atualizado_em = models.DateTimeField("Atualizado em", auto_now=True)

    class Meta:
        ordering = ["-ativo", "nome"]
        verbose_name = "local de trabalho (GPS)"
        verbose_name_plural = "locais de trabalho (GPS)"

    def __str__(self):
        return f"{self.nome} (raio {self.raio_metros}m)"

    def clean(self):
        super().clean()
        if self.latitude is not None and not (Decimal("-90") <= self.latitude <= Decimal("90")):
            raise ValidationError({"latitude": "Latitude deve estar entre -90 e 90."})
        if self.longitude is not None and not (Decimal("-180") <= self.longitude <= Decimal("180")):
            raise ValidationError({"longitude": "Longitude deve estar entre -180 e 180."})
        if self.raio_metros is not None and self.raio_metros < 10:
            raise ValidationError({"raio_metros": "O raio mínimo permitido é de 10 metros."})

    @property
    def lista_ips_autorizados(self) -> list[str]:
        return [ip.strip() for ip in (self.ips_wifi_autorizados or "").split(",") if ip.strip()]


class BatidaPonto(models.Model):
    class TipoBatida(models.TextChoices):
        ENTRADA = "ENTRADA", "Entrada"
        SAIDA_INTERVALO = "SAIDA_INTERVALO", "Saída p/ Intervalo"
        RETORNO_INTERVALO = "RETORNO_INTERVALO", "Retorno do Intervalo"
        SAIDA = "SAIDA", "Saída"

    class MetodoValidacao(models.TextChoices):
        PIN_CPF = "PIN_CPF", "PIN / CPF"
        APP_GPS = "APP_GPS", "App Mobile (GPS)"
        DIGITAL_USB = "DIGITAL_USB", "Leitor Digital USB (WebAuthn)"
        FACIAL_USB = "FACIAL_USB", "Reconhecimento Facial (Câmera USB)"
        API_USB = "API_USB", "Leitor Biométrico USB (Agente Local)"

    funcionario = models.ForeignKey(
        Funcionario,
        on_delete=models.PROTECT,
        related_name="batidas_ponto",
        verbose_name="Funcionário",
    )
    tipo = models.CharField("Tipo de marcação", max_length=20, choices=TipoBatida.choices)
    metodo_validacao = models.CharField(
        "Método de validação",
        max_length=20,
        choices=MetodoValidacao.choices,
        default=MetodoValidacao.PIN_CPF,
    )
    data_hora = models.DateTimeField(
        "Data e hora oficial",
        default=timezone.now,
        db_index=True,
    )
    codigo_autenticacao = models.CharField(
        "Código de comprovação",
        max_length=16,
        editable=False,
    )
    ip_origem = models.GenericIPAddressField("IP de origem", null=True, blank=True)
    latitude = models.DecimalField(
        "Latitude GPS",
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
    )
    longitude = models.DecimalField(
        "Longitude GPS",
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
    )
    precisao_gps_metros = models.DecimalField(
        "Precisão GPS (m)",
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
    )
    distancia_empresa_metros = models.DecimalField(
        "Distância da empresa (m)",
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
    )
    local_trabalho = models.ForeignKey(
        LocalTrabalho,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="batidas",
        verbose_name="Local validado",
    )
    confianca_biometria = models.DecimalField(
        "Confiança biométrica (%)",
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
    )
    foto_registro = models.TextField(
        "Foto de auditoria (base64)",
        blank=True,
    )
    observacao = models.CharField("Observação", max_length=150, blank=True)
    registro_ponto = models.ForeignKey(
        RegistroPonto,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="batidas",
        verbose_name="Espelho diário vinculado",
    )
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)

    class Meta:
        ordering = ["-data_hora", "-id"]
        verbose_name = "batida de ponto"
        verbose_name_plural = "batidas de ponto"
        indexes = [
            models.Index(fields=["funcionario", "-data_hora"]),
        ]

    def __str__(self):
        dt = timezone.localtime(self.data_hora)
        return (
            f"NSR {self.nsr_formatado} | {self.funcionario.nome} - "
            f"{self.get_tipo_display()} ({dt.strftime('%d/%m/%Y %H:%M')})"
        )

    @property
    def nsr_formatado(self) -> str:
        return f"{self.pk or 0:06d}"

    def delete(self, *args, **kwargs):
        raise ValidationError(
            "Batidas do relógio de ponto são registros imutáveis de auditoria e não podem ser excluídas."
        )


class CredencialBiometrica(models.Model):
    class TipoBiometria(models.TextChoices):
        DIGITAL_WEBAUTHN = "DIGITAL_WEBAUTHN", "Leitor Digital / Windows Hello (WebAuthn)"
        FACIAL_CAMERA_USB = "FACIAL_CAMERA_USB", "Reconhecimento Facial (Câmera USB)"
        TEMPLATE_USB_EXTERNO = "TEMPLATE_USB_EXTERNO", "Template Leitor USB (SDK / Agente)"

    funcionario = models.ForeignKey(
        Funcionario,
        on_delete=models.CASCADE,
        related_name="credenciais_biometricas",
        verbose_name="Funcionário",
    )
    tipo = models.CharField("Tipo de biometria", max_length=25, choices=TipoBiometria.choices)
    nome_dispositivo = models.CharField(
        "Dispositivo USB / Identificação",
        max_length=150,
        blank=True,
    )
    # WebAuthn / FIDO2 (Digital USB ou Windows Hello)
    credential_id = models.CharField(
        "ID da credencial (WebAuthn / Template)",
        max_length=255,
        unique=True,
        null=True,
        blank=True,
    )
    chave_publica = models.TextField("Chave pública / Attestation", blank=True)
    contador_assinaturas = models.PositiveIntegerField("Contador (anti-replay)", default=0)
    # Reconhecimento Facial via Câmera USB
    vetor_facial = models.JSONField(
        "Assinatura facial (vetor normalizado)",
        null=True,
        blank=True,
    )
    foto_referencia = models.TextField("Foto de referência (base64)", blank=True)
    ativo = models.BooleanField("Ativo", default=True)
    criado_em = models.DateTimeField("Cadastrado em", auto_now_add=True)
    ultimo_uso_em = models.DateTimeField("Último uso", null=True, blank=True)

    class Meta:
        ordering = ["-criado_em", "-id"]
        verbose_name = "credencial biométrica"
        verbose_name_plural = "credenciais biométricas"

    def __str__(self):
        return f"{self.funcionario.nome} — {self.get_tipo_display()}"
